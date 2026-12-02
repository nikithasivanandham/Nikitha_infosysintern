import math

from datetime import datetime, timezone
from typing import TypedDict, NotRequired

from langgraph.graph import StateGraph, START, END

from app.agents.planning_agent import run_planning_agent, generate_fallback_plan
from app.agents.decision_agent import (
    DecisionRuleConfig,
    analyze_airport_snapshot,
    evidence_is_stale,
    generate_decision_recommendations,
)
from app.agents.decision_schemas import DecisionContext, DecisionEvidence, DecisionFinding

from app.rule_engine.engine import evaluate_operational_rules
from app.rule_engine.schemas import (
    OperationalInput,
    GateAssignmentInput,
)
from app.database.connection import get_db_connection

from app.tools.gate_availability_tool import (
    GateAvailabilityRequest,
    check_gate_availability,
    find_alternative_gates,
)

from app.database.flight_database import get_all_flights
from app.database.runway_database import get_runway_status

from app.tools.weather_data_tool import get_weather_data
from app.research_agent.agent import run_research_agent
from app.research_agent.config import settings as research_settings
from app.research_agent.schemas import (
    DataMode, DisruptionType, ResearchRequest,
)
from app.config import settings as app_settings
from app.agents.analysis_agent import (
    resolve_snapshot_flight_selections,
    run_analysis,
)
from app.agents.analysis_tools import model_available
from app.agents.resource_agent import run_resource_agent
from app.agents.resource_capacity import ResourceRequest, evaluate_resource_requests
from app.logger import logger
from uuid import uuid4
import hashlib


# =========================================================
# WORKFLOW STATE
# =========================================================

class AirportWorkflowState(TypedDict):
    workflow_id: str
    airport: str
    disruption: str
    planning_objective: NotRequired[str]
    affected_flights: list[str]
    flight_identity_warnings: NotRequired[list[str]]

    planning_result: NotRequired[dict]
    research_result: NotRequired[dict]
    analysis_result: NotRequired[dict]
    resource_result: NotRequired[dict]

    gate_request: NotRequired[dict]
    gate_result: NotRequired[dict]
    permission_request_id: NotRequired[str]
    requested_by: NotRequired[str]
    staff_availability_checks: NotRequired[list[dict]]
    resource_requests: NotRequired[list[dict]]

    runway_code: NotRequired[str | None]

    rule_results: NotRequired[list[dict]]
    decision_snapshot: NotRequired[dict]
    snapshot_flight_matches: NotRequired[list[dict]]
    snapshot_flight_gaps: NotRequired[list[dict]]
    decision_findings: NotRequired[list[dict]]
    airport_wide_decision_findings: NotRequired[list[dict]]
    decision_recommendations: NotRequired[list[dict]]
    decision_analysis_status: NotRequired[str]
    decision_rules_evaluated: NotRequired[int]
    decision_diagnostics: NotRequired[dict]
    decision_context: NotRequired[dict]
    decision_model_status: NotRequired[str]
    decision_model_identifier: NotRequired[str | None]
    decision_sources: NotRequired[list[dict]]
    decision_missing_information: NotRequired[list[str]]
    decision_errors: NotRequired[list[dict]]
    historical_memory_status: NotRequired[str]
    historical_memory_references: NotRequired[list[dict]]
    short_term_memory_status: NotRequired[str]
    short_term_memory_context: NotRequired[dict]

    status: NotRequired[str]


# =========================================================
# PLANNING AGENT
# =========================================================

def planning_node(state: AirportWorkflowState) -> dict:
    """Generate a planning result from evaluated operational data."""

    affected_keys = {
        "".join(
            character
            for character in str(flight or "").upper()
            if character.isalnum()
        )
        for flight in state.get("affected_flights", [])
    }
    relevant_findings = []
    for finding in state.get(
        "airport_wide_decision_findings",
        state.get("decision_findings", []),
    ):
        if not isinstance(finding, dict):
            continue
        related = finding.get("related_flights")
        if not isinstance(related, list):
            continue
        related_keys = {
            "".join(
                character
                for character in str(flight or "").upper()
                if character.isalnum()
            )
            for flight in related
        }
        if affected_keys.intersection(related_keys):
            relevant_findings.append(finding)

    operational_information = {
        "rule_results": state.get("rule_results", []),
        "decision_findings": relevant_findings,
        "research_result": state.get("research_result"),
        "analysis_result": state.get("analysis_result"),
        "resource_result": state.get("resource_result"),
        "advisory_only": True,
        "flight_identity_warnings": state.get("flight_identity_warnings", []),
    }

    research_status = (state.get("research_result") or {}).get("status")
    degraded = research_status != "success"
    mode = DataMode(research_settings.DATA_MODE)
    completed_flight = False
    for match in (state.get("research_result") or {}).get(
        "affected_flight_matches", []
    ):
        if not isinstance(match, dict):
            continue
        row = match.get("row")
        operational = row.get("operational_data") if isinstance(row, dict) else {}
        operational = operational if isinstance(operational, dict) else {}
        direction = match.get("direction")
        actual_timestamp = (
            operational.get("actual_arrival")
            if direction == "arrival"
            else operational.get("actual_departure")
        )
        if (
            str(operational.get("status") or "").lower()
            in {"landed", "cancelled", "diverted"}
            or actual_timestamp is not None
        ):
            completed_flight = True
            break
    # Use a deterministic investigation-only plan when evidence is incomplete
    # live data must not be forwarded, or the affected flight is completed.
    planner = (
        generate_fallback_plan
        if degraded or mode == DataMode.live or completed_flight
        else run_planning_agent
    )
    result = planner(
        workflow_id=state["workflow_id"],
        airport=state["airport"],
        disruption=state["disruption"],
        planning_objective=state.get("planning_objective"),
        affected_flights=state["affected_flights"],
        gate_information=state.get("gate_result") or {},
        operational_information=operational_information,
    )
    capacity_assessments = (
        state.get("resource_result", {}).get("capacity_assessments", [])
        if isinstance(state.get("resource_result"), dict)
        else []
    )
    if capacity_assessments:
        constraints = [
            {
                "category": assessment.get("category"),
                "resource_id": assessment.get("resource_id"),
                "status": assessment.get("status", "INSUFFICIENT_EVIDENCE"),
                "requested_capacity": assessment.get("requested_capacity"),
                "available_capacity": assessment.get("available_capacity"),
                "reasons": assessment.get("reasons", []),
            }
            for assessment in capacity_assessments
            if isinstance(assessment, dict)
        ]
        blocked = [
            item for item in constraints if item["status"] != "FEASIBLE"
        ]
        result = result.model_copy(update={
            "resource_constraints": constraints,
            "resource_requirements": list(result.resource_requirements) + [
                (
                    f"Do not recommend allocating {item['category']} "
                    f"{item['resource_id']} for this request: "
                    f"{item['status']} ({'; '.join(item['reasons'])})."
                )
                for item in blocked
            ],
            "proposed_steps": list(result.proposed_steps) + [
                (
                    "Treat configured resource capacity as an advisory constraint; "
                    "obtain fresh authorized verification before any allocation."
                )
            ],
        })
    if degraded:
        status = "planning_degraded_research_pending_review"
    elif planner is generate_fallback_plan or result.status == "fallback_planning_used_pending_review":
        status = "fallback_planning_used_pending_review"
    else:
        status = "planning_gates_and_rules_completed_pending_review"
    return {"planning_result": result.model_dump(), "status": status}


# =========================================================
# GATE AVAILABILITY
# =========================================================

def gate_availability_node(
    state: AirportWorkflowState,
) -> dict:
    """
    Check gate availability using existing SQLite assignments.
    """

    gate_data = state.get("gate_request")

    if not gate_data:
        return {
            "gate_result": {
                "status": "skipped",
                "reason": "No gate availability request provided",
            }
        }

    request = GateAvailabilityRequest.model_validate(
        gate_data
    )

    if request.airport_code.upper() != state["airport"].upper():
        raise ValueError(
            "Gate request airport does not match workflow airport"
        )

    affected_flights = {
        str(flight).strip().upper()
        for flight in state.get("affected_flights", [])
        if isinstance(flight, str) and flight.strip()
    }
    if request.flight_number.strip().upper() not in affected_flights:
        raise ValueError(
            "Gate request flight is not in affected flights"
        )

    result = check_gate_availability(request)

    if not result.available:
        result.alternative_gates = find_alternative_gates(
            request,
            ["G1", "G2", "G3"],
        )

    return {
        "gate_result": result.model_dump(),
        "status": "gate_availability_checked",
    }


# =========================================================
# RUNWAY AVAILABILITY LOOKUP
# =========================================================

def resolve_runway_availability(
    airport_code: str,
    runway_code: str | None,
) -> dict:
    """
    Retrieve runway status from SQLite.

    Reports older than 30 minutes are treated as stale.

    Manual reports are advisory and unverified.
    """

    if not runway_code:
        return {
            "status": "UNKNOWN",
            "available": None,
            "reason": "No runway specified.",
            "source": "NO_RUNWAY_SELECTED",
            "verified": False,
        }

    airport_code = airport_code.strip().upper()
    runway_code = runway_code.strip().upper()

    runway = get_runway_status(
        airport_code=airport_code,
        runway_code=runway_code,
    )

    status = runway.get("status", "UNKNOWN")
    updated_at = runway.get("updated_at")

    if status == "UNKNOWN" or not updated_at:
        return {
            "status": "UNKNOWN",
            "available": None,
            "reason": runway.get(
                "reason",
                "No recorded runway status.",
            ),
            "source": "NO_CONFIRMED_STATUS",
            "verified": False,
            "runway_code": runway_code,
        }

    try:
        timestamp = datetime.fromisoformat(
            updated_at.replace("Z", "+00:00")
        )

        if timestamp.tzinfo is None:
            raise ValueError(
                "Runway timestamp has no timezone."
            )

        timestamp = timestamp.astimezone(timezone.utc)

        age_minutes = (
            datetime.now(timezone.utc) - timestamp
        ).total_seconds() / 60

    except (ValueError, TypeError, AttributeError):
        return {
            "status": "UNKNOWN",
            "available": None,
            "reason": "Invalid runway status timestamp.",
            "source": "INVALID_TIMESTAMP",
            "verified": False,
            "runway_code": runway_code,
        }

    # Development freshness threshold.
    # Not an aviation-certified operational standard.

    if age_minutes < -5 or age_minutes > 30:
        return {
            "status": "UNKNOWN",
            "available": None,
            "reason": (
                "Runway status report is stale or invalid."
            ),
            "source": "STALE_MANUAL_REPORT",
            "verified": False,
            "runway_code": runway_code,
            "age_minutes": round(age_minutes, 2),
        }

    if status not in ("AVAILABLE", "UNAVAILABLE"):
        return {
            "status": "UNKNOWN",
            "available": None,
            "reason": "Unsupported runway status.",
            "source": "INVALID_STATUS",
            "verified": False,
            "runway_code": runway_code,
        }

    return {
        "status": status,
        "available": status == "AVAILABLE",
        "reason": runway.get("reason"),
        "source": "MANUAL_USER_REPORT",
        "verified": False,
        "runway_code": runway_code,
        "updated_by": runway.get("updated_by"),
        "updated_at": updated_at,
        "age_minutes": round(age_minutes, 2),
    }


def get_overlapping_gate_assignments(
    request: GateAvailabilityRequest,
) -> list[GateAssignmentInput]:
    """
    Retrieve existing SQLite gate assignments that overlap
    with the requested flight's gate and time interval.
    """

    connection = get_db_connection()

    try:
        rows = connection.execute(
            """
            SELECT
                airport_code,
                flight_number,
                gate_id,
                start_minute,
                end_minute
            FROM gate_assignments
            WHERE airport_code = ?
              AND gate_id = ?
              AND start_minute < ?
              AND end_minute > ?
              AND flight_number != ?
            """,
            (
                request.airport_code,
                request.gate_id,
                request.end_minute,
                request.start_minute,
                request.flight_number,
            ),
        ).fetchall()

        return [
            GateAssignmentInput.model_validate(dict(row))
            for row in rows
        ]

    finally:
        connection.close()


# =========================================================
# RULE ENGINE
# =========================================================

def synthetic_delay_evidence(state, flight_number):
    """Use only structured, attributed synthetic evidence for this workflow."""
    result = state.get("research_result") or {}
    if (result.get("data_mode") != "synthetic"
        or result.get("workflow_id") != state["workflow_id"]
        or result.get("airport_code") != state["airport"].strip().upper()
        or result.get("status") not in ("success", "partial_success")):
        return None, "UNAVAILABLE_SYNTHETIC_EVIDENCE"
    matches = [f for f in result.get("flights", [])
               if f.get("requested_identifier", "").strip().upper() == flight_number]
    if len(matches) != 1 or matches[0].get("status") != "found":
        return None, "UNAVAILABLE_SYNTHETIC_EVIDENCE"
    f = matches[0]
    op = f.get("operational_data") or {}
    if op.get("flight_number") != flight_number:
        return None, "UNAVAILABLE_SYNTHETIC_EVIDENCE"
    airport = state["airport"].strip().upper()
    sources = {v.get("source_id"): v for v in result.get("sources", [])}
    values = []
    for endpoint, field in (("destination_airport", "arrival_delay_minutes"),
                            ("origin_airport", "departure_delay_minutes")):
        if op.get(endpoint) != airport:
            continue
        value = op.get(field)
        if type(value) is not int or value < 0:
            continue
        if any(c.get("field_name") in (field, "operational_data." + field) and not c.get("resolved")
               for c in f.get("conflicts", [])):
            continue
        provenance = (f.get("field_sources") or {}).get("operational_data." + field) or {}
        source = sources.get(provenance.get("source_id")) or {}
        if (provenance.get("provider", "").lower() == "cirium-synthetic"
            and source.get("provider", "").lower() == "cirium-synthetic"
            and source.get("data_type", "").lower() == "synthetic"):
            values.append((value, "SYNTHETIC_CIRIUM:" + field + ":" + source["source_id"]))
    return max(values, key=lambda pair: pair[0]) if values else (None, "UNAVAILABLE_SYNTHETIC_EVIDENCE")


def live_delay_evidence(state, flight_number):
    """Use only structured, attributed live evidence for this workflow."""
    result = state.get("research_result") or {}
    if (result.get("data_mode") != "live"
        or result.get("workflow_id") != state["workflow_id"]
        or result.get("airport_code") != state["airport"].strip().upper()
        or result.get("status") not in ("success", "partial_success")):
        return None, "UNAVAILABLE_LIVE_EVIDENCE"
    matches = [f for f in result.get("flights", [])
               if f.get("requested_identifier", "").strip().upper() == flight_number]
    if len(matches) != 1 or matches[0].get("status") != "found":
        return None, "UNAVAILABLE_LIVE_EVIDENCE"
    f = matches[0]
    if f.get("conflicts") or result.get("errors") or f.get("provider") != "cirium":
        return None, "UNAVAILABLE_LIVE_EVIDENCE"
    op = f.get("operational_data") or {}
    if op.get("flight_number") != flight_number:
        return None, "UNAVAILABLE_LIVE_EVIDENCE"
    airport = state["airport"].strip().upper()
    sources = {v.get("source_id"): v for v in result.get("sources", [])}
    values = []
    for endpoint, field in (("destination_airport", "arrival_delay_minutes"),
                            ("origin_airport", "departure_delay_minutes")):
        if op.get(endpoint) != airport:
            continue
        value = op.get(field)
        if type(value) is not int or value < 0:
            continue
        if any(c.get("field_name") in (field, "operational_data." + field) and not c.get("resolved")
               for c in f.get("conflicts", [])):
            continue
        provenance = (f.get("field_sources") or {}).get("operational_data." + field) or {}
        source = sources.get(provenance.get("source_id")) or {}
        if (provenance.get("provider", "").lower() == "cirium"
            and source.get("provider", "").lower() == "cirium"
            and source.get("data_type", "").lower() == "live"):
            try:
                retrieved = datetime.fromisoformat(source["retrieved_at"].replace("Z", "+00:00"))
                if not 0 <= (datetime.now(timezone.utc) - retrieved).total_seconds() <= 300:
                    continue
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            values.append((value, "LIVE_CIRIUM:" + field + ":" + source["source_id"]))
    return max(values, key=lambda pair: pair[0]) if values else (None, "UNAVAILABLE_LIVE_EVIDENCE")


def _snapshot_legacy_rule_results(state: AirportWorkflowState) -> list[dict]:
    snapshot = state.get("decision_snapshot") or {}
    matches = state.get("snapshot_flight_matches") or []
    matches_by_number = {
        str(item.get("flight_number") or "").strip().upper(): item
        for item in matches
        if isinstance(item, dict)
    }
    source_map = {
        str(item.get("source_id")): item
        for item in snapshot.get("sources", [])
        if isinstance(item, dict) and item.get("source_id")
    }
    runway_info = resolve_runway_availability(
        state["airport"],
        state.get("runway_code"),
    )
    runway_available = (
        runway_info.get("available")
        if runway_info.get("verified") is True
        else None
    )
    result = []
    for requested in state.get("affected_flights", []):
        flight_number = str(requested).strip().upper()
        match = matches_by_number.get(flight_number)
        row = match.get("row") if isinstance(match, dict) else None
        operational = row.get("operational_data") if isinstance(row, dict) else {}
        operational = operational if isinstance(operational, dict) else {}
        direction = match.get("direction") if isinstance(match, dict) else None
        delay_key = (
            "arrival_delay_minutes" if direction == "arrival"
            else "departure_delay_minutes" if direction == "departure"
            else None
        )
        delay = operational.get(delay_key) if delay_key else None
        if isinstance(delay, bool) or not isinstance(delay, int) or delay < 0:
            delay = None

        gate_assignment = None
        existing_gate_assignments = None
        gate_data = state.get("gate_request")
        if isinstance(gate_data, dict) and (
            str(gate_data.get("flight_number") or "").strip().upper()
            == flight_number
        ):
            request = GateAvailabilityRequest.model_validate(gate_data)
            gate_assignment = GateAssignmentInput(
                airport_code=request.airport_code,
                flight_number=request.flight_number,
                gate_id=request.gate_id,
                start_minute=request.start_minute,
                end_minute=request.end_minute,
            )
            existing_gate_assignments = get_overlapping_gate_assignments(request)

        source_id = row.get("source_id") if isinstance(row, dict) else None
        source = source_map.get(str(source_id or ""), {})
        operational_input = OperationalInput(
            airport_code=state["airport"].strip().upper(),
            flight_number=flight_number,
            delay_minutes=delay,
            rainfall_mm=None,
            runway_available=runway_available,
            gate_assignment=gate_assignment,
            existing_gate_assignments=existing_gate_assignments,
            staff_availability_checks=state.get("staff_availability_checks"),
            permission_request_id=state.get("permission_request_id"),
            requested_by=state.get("requested_by"),
        )
        evaluation = evaluate_operational_rules(operational_input)
        result.append({
            **evaluation.model_dump(),
            "flight_identity": (
                {
                    "flight_number": flight_number,
                    "flight_instance_id": match.get("flight_instance_id"),
                    "direction": direction,
                    "operating_date": match.get("operating_date"),
                    "source_id": source_id,
                    "source_retrieved_at": source.get("retrieved_at"),
                }
                if isinstance(match, dict)
                else {
                    "flight_number": flight_number,
                    "status": "insufficient_evidence",
                }
            ),
            "operational_inputs": {
                "delay_minutes": delay,
                "rainfall_mm": None,
                "runway_available": runway_available,
                "gate_assignment": (
                    gate_assignment.model_dump() if gate_assignment else None
                ),
                "existing_gate_assignments": (
                    [item.model_dump() for item in existing_gate_assignments]
                    if existing_gate_assignments is not None
                    else None
                ),
                "staff_availability_checks": state.get("staff_availability_checks"),
                "permission_request_supplied": bool(
                    state.get("permission_request_id")
                ),
            },
            "input_sources": {
                "delay_minutes": (
                    f"{source.get('provider', 'unknown')}:{source_id}"
                    if delay is not None and source_id
                    else "UNAVAILABLE_SNAPSHOT_EVIDENCE"
                ),
                "rainfall_mm": "NOT_PROVIDED",
                "runway_available": runway_info.get("source"),
            },
            "source_provenance": {
                "provider": source.get("provider"),
                "data_type": source.get("data_type"),
                "source_id": source_id,
                "retrieved_at": source.get("retrieved_at"),
                "field_sources": (
                    row.get("field_sources", {})
                    if isinstance(row, dict)
                    and isinstance(row.get("field_sources"), dict)
                    else {}
                ),
            },
            "snapshot_fingerprint": snapshot.get("fingerprint"),
            "advisory_only": True,
        })
    return result


def rule_engine_node(
    state: AirportWorkflowState,
) -> dict:
    """
    Evaluate operational rules using:

    1. Flight delays from SQLite.
    2. Rainfall measurements from Open-Meteo.
    3. Reported runway availability from SQLite.

    Results are advisory only.
    """

    airport = state["airport"].strip().upper()

    snapshot = state.get("decision_snapshot")
    if snapshot is not None:
        analysis = analyze_airport_snapshot(
            airport,
            snapshot,
            weather=snapshot.get("weather"),
            local_data=snapshot.get("local_data"),
        )
        rule_results = _snapshot_legacy_rule_results(state)
        return {
            "decision_findings": analysis["findings"],
            "airport_wide_decision_findings": analysis["findings"],
            "decision_sources": analysis["sources"],
            "decision_missing_information": analysis["missing_information"],
            "decision_errors": analysis["errors"],
            "decision_analysis_status": analysis["status"],
            "decision_rules_evaluated": analysis["rules_evaluated"],
            "decision_diagnostics": analysis["diagnostics"],
            "rule_results": rule_results,
            "status": "deterministic_decision_rules_completed",
        }

    # -----------------------------------------------------
    # 1. RETRIEVE FLIGHT DATA
    # -----------------------------------------------------

    database_flights = get_all_flights()

    flight_lookup = {}

    for flight in database_flights:
        number = flight["flight_number"].strip().upper()

        flight_lookup.setdefault(
            number,
            [],
        ).append(flight)

    # -----------------------------------------------------
    # 2. RETRIEVE WEATHER DATA
    # -----------------------------------------------------

    # Do not call the live weather tool during synthetic execution.
    mode = DataMode(research_settings.DATA_MODE)
    if mode == DataMode.synthetic:
        weather = {"source": "SYNTHETIC_MODE_NO_RAINFALL_MEASUREMENT"}
        rainfall_mm = None
        observation_time = None
        observation_age_minutes = None
    else:
        weather = get_weather_data(airport)

        if not weather.get("success"):
            raise ValueError(
                "Weather data unavailable: "
                + str(
                    weather.get(
                        "reason",
                        "Unknown weather provider error",
                    )
                )
            )

        rainfall_value = weather.get("rain_mm")

        if rainfall_value is None:
            raise ValueError(
                "Weather data unavailable: "
                "rain_mm measurement is missing."
            )

        try:
            rainfall_mm = float(rainfall_value)

        except (TypeError, ValueError):
            raise ValueError(
                "Weather data unavailable: "
                "rain_mm is not a valid numeric measurement."
            )

        if not math.isfinite(rainfall_mm) or rainfall_mm < 0:
            raise ValueError(
                "Weather data unavailable: "
                "rain_mm must be finite and non-negative."
            )

        # -----------------------------------------------------
        # 3. VALIDATE WEATHER OBSERVATION TIME
        # -----------------------------------------------------

        observation_time = weather.get("observation_time")

        if not observation_time:
            raise ValueError(
                "Weather observation time is missing."
            )

        try:
            observed_at = datetime.fromisoformat(
                observation_time.replace("Z", "+00:00")
            )

            # Open-Meteo is requested with timezone="UTC".
            # Its timestamps may omit an explicit UTC offset.

            if observed_at.tzinfo is None:
                observed_at = observed_at.replace(
                    tzinfo=timezone.utc
                )
            else:
                observed_at = observed_at.astimezone(
                    timezone.utc
                )

        except (TypeError, AttributeError, ValueError) as exc:
            raise ValueError(
                f"Invalid weather observation time: {exc}"
            )

        observation_age_minutes = (
            datetime.now(timezone.utc) - observed_at
        ).total_seconds() / 60

        # Configurable development freshness threshold.

        if not -5 <= observation_age_minutes <= 60:
            raise ValueError(
                "Weather observation is outside the "
                "configured 60-minute freshness window."
            )

    # -----------------------------------------------------
    # 4. RETRIEVE RUNWAY STATUS
    # -----------------------------------------------------

    runway_info = resolve_runway_availability(
        airport_code=airport,
        runway_code=state.get("runway_code"),
    )

    runway_available = runway_info["available"]
    if runway_available is True and not runway_info.get("verified"):
        runway_available = None

    # -----------------------------------------------------
    # 5. EVALUATE RULES FOR EACH FLIGHT
    # -----------------------------------------------------

    rule_results = []

    for flight_number in state["affected_flights"]:
        normalized_number = flight_number.strip().upper()
        matches = flight_lookup.get(normalized_number, [])

        if mode == DataMode.live and len(matches) > 1:
            raise ValueError(
                f"Multiple database records found for flight {flight_number}."
            )

        # Determine delay information from SQLite when available.
        if mode == DataMode.synthetic:
            delay_minutes, delay_source = synthetic_delay_evidence(state, normalized_number)
        else:
            delay_minutes, delay_source = live_delay_evidence(state, normalized_number)

        # -------------------------------------------------
        # 5A. RETRIEVE GATE ASSIGNMENT EVIDENCE
        # -------------------------------------------------

        gate_assignment = None
        existing_gate_assignments = None

        gate_data = state.get("gate_request")

        if gate_data:
            gate_request = GateAvailabilityRequest.model_validate(
                gate_data
            )

            if (
                gate_request.flight_number.strip().upper()
                == normalized_number
            ):
                gate_assignment = GateAssignmentInput(
                    airport_code=gate_request.airport_code,
                    flight_number=gate_request.flight_number,
                    gate_id=gate_request.gate_id,
                    start_minute=gate_request.start_minute,
                    end_minute=gate_request.end_minute,
                )

                existing_gate_assignments = (
                    get_overlapping_gate_assignments(gate_request)
                )

        # -------------------------------------------------
        # 5B. BUILD OPERATIONAL INPUT
        # -------------------------------------------------

        operational_input = OperationalInput(
            airport_code=airport,
            flight_number=normalized_number,
            delay_minutes=delay_minutes,
            rainfall_mm=rainfall_mm,
            runway_available=runway_available,
            gate_assignment=gate_assignment,
            existing_gate_assignments=existing_gate_assignments,
            staff_availability_checks=state.get(
                "staff_availability_checks"
            ),
            permission_request_id=state.get("permission_request_id"),
            requested_by=state.get("requested_by"),
        )

        result = evaluate_operational_rules(operational_input)

        rule_results.append({
            **result.model_dump(),
            "operational_inputs": {
                "delay_minutes": delay_minutes,
                "rainfall_mm": rainfall_mm,
                "runway_available": runway_available,
                "gate_assignment": (
                    gate_assignment.model_dump()
                    if gate_assignment else None
                ),
                "existing_gate_assignments": (
                    [
                        assignment.model_dump()
                        for assignment in existing_gate_assignments
                    ]
                    if existing_gate_assignments is not None
                    else None
                ),
                "staff_availability_checks": (
                    state.get("staff_availability_checks") or []
                ),
                "permission_request_supplied": bool(
                    state.get("permission_request_id")
                ),
            },
            "input_sources": {
                "delay_minutes": delay_source,
                "rainfall_mm": ("OPEN_METEO" if mode == DataMode.live else "UNAVAILABLE_SYNTHETIC_MODE"),
                "runway_available": runway_info["source"],
            },
            "weather_metadata": {
                "source": weather.get("source"),
                "observation_time": observation_time,
                "retrieved_at": weather.get("retrieved_at"),
                "cached": weather.get("cached", False),
                "observation_age_minutes": (round(observation_age_minutes, 2) if observation_age_minutes is not None else None),
            },
            "runway_metadata": runway_info,
            "advisory_only": True,
        })


    return {
        "rule_results": rule_results,
        "status": (
            "planning_gates_and_rules_completed_pending_review"
        ),
    }


# =========================================================
# RESEARCH AGENT
# =========================================================

def _classify_disruption(value: str) -> DisruptionType:
    text = value.lower()
    if any(word in text for word in ("weather", "rain", "wind", "storm", "fog", "visibility")):
        return DisruptionType.weather
    if any(word in text for word in ("delay", "late", "schedule")):
        return DisruptionType.delay
    if any(word in text for word in ("runway", "closure", "surface")):
        return DisruptionType.runway
    return DisruptionType.other


def _snapshot_evidence_is_stale(snapshot: dict, matches: list[dict]) -> bool:
    if snapshot.get("stale") is True:
        return True
    sources = snapshot.get("sources")
    sources = sources if isinstance(sources, list) else []
    source_map = {
        str(source.get("source_id")): source
        for source in sources
        if isinstance(source, dict) and source.get("source_id")
    }
    config = DecisionRuleConfig.from_environment()
    now = datetime.now(timezone.utc)
    if not matches:
        return True
    for match in matches:
        row = match.get("row") if isinstance(match, dict) else None
        source_id = row.get("source_id") if isinstance(row, dict) else None
        source = source_map.get(str(source_id or ""))
        if source is None or evidence_is_stale(
            {
                "provider": source.get("provider"),
                "retrieved_at": source.get("retrieved_at"),
                "stale": False,
            },
            now,
            config,
        ):
            return True
    return False


def research_agent_node(state: AirportWorkflowState) -> dict:
    """Collect weather/flight evidence before the Planning Agent reasons."""
    snapshot = state.get("decision_snapshot")
    if snapshot is not None:
        matches = state.get("snapshot_flight_matches")
        gaps = state.get("snapshot_flight_gaps")
        if not isinstance(matches, list) or not isinstance(gaps, list):
            matches, gaps = resolve_snapshot_flight_selections(
                state["airport"],
                snapshot,
                state.get("affected_flights", []),
            )
        historical_memory_status = state.get(
            "historical_memory_status", "not_found"
        )
        missing_information = [
            str(item)
            for item in snapshot.get("missing_information", [])
            if item
        ]
        missing_information.extend(
            str(item.get("message") or "Affected-flight identity is unavailable.")
            for item in gaps
            if isinstance(item, dict)
        )
        stale = _snapshot_evidence_is_stale(snapshot, matches)
        if stale:
            missing_information.append(
                "The saved airport snapshot is stale; request a user-initiated refresh before current operational mitigation."
            )
        snapshot_available = (
            snapshot.get("snapshot_status") != "UNAVAILABLE"
            and bool(snapshot.get("fingerprint"))
            and bool(snapshot.get("rows"))
        )
        complete = (
            snapshot_available
            and not gaps
            and len(matches) == len(state.get("affected_flights", []))
            and not stale
            and not state.get("flight_identity_warnings")
        )
        if historical_memory_status == "not_found":
            missing_information.append(
                "No relevant verified long-term memory was found."
            )
        elif historical_memory_status == "unavailable":
            missing_information.append(
                "Verified long-term memory could not be retrieved."
            )
        airport_snapshot = {
            "airport_code": state["airport"].strip().upper(),
            "rows": snapshot.get("rows", []),
            "sources": snapshot.get("sources", []),
            "errors": snapshot.get("errors", []),
            "data_mode": snapshot.get("data_mode", "unknown"),
            "snapshot_status": snapshot.get("snapshot_status", "unknown"),
            "cache_status": snapshot.get("cache_status", "unknown"),
            "stale": stale,
            "snapshot_stale": snapshot.get("stale") is True,
            "provider_retrieved_at": snapshot.get("provider_retrieved_at"),
            "cache_timestamp": snapshot.get("cache_timestamp"),
            "provider_age_seconds": snapshot.get("provider_age_seconds"),
            "fingerprint": snapshot.get("fingerprint"),
            "snapshot_fingerprint": snapshot.get("fingerprint"),
            "weather": snapshot.get("weather", {}),
            "missing_information": list(dict.fromkeys(missing_information)),
        }
        selected_summaries = []
        for item in matches:
            row = item.get("row")
            if not isinstance(row, dict):
                continue
            selected_summaries.append({
                **{key: value for key, value in item.items() if key != "row"},
                "row": row,
            })
        return {
            "research_result": {
                "status": "success" if complete else "partial_success",
                "airport_code": state["airport"].strip().upper(),
                "data_mode": snapshot.get("data_mode", "unknown"),
                "sources": snapshot.get("sources", []),
                "airport_snapshot": airport_snapshot,
                "affected_flight_matches": selected_summaries,
                "affected_flight_gaps": gaps,
                "open_sky": "not requested",
                "summary": (
                    "Using the validated saved airport-board snapshot."
                    if snapshot_available
                    else "No validated saved airport-board snapshot is available."
                ),
                "historical_memories": state.get(
                    "historical_memory_references", []
                ),
                "historical_memory_status": historical_memory_status,
                "missing_information": missing_information,
            },
            "status": "cached_operational_snapshot_loaded",
        }
    flight_requirements = [
        "current weather conditions, wind, visibility and precipitation",
        "Cirium flight status, schedule, delay, gate and terminal information",
    ]
    if (
        str(research_settings.FLIGHT_TRACKING_PROVIDER).strip().lower()
        not in {"", "none", "cirium"}
    ):
        flight_requirements.extend([
            "current aircraft position for affected flights",
            "aircraft altitude and velocity",
            "aircraft heading and ground status",
        ])
    request = ResearchRequest(
        request_id=str(uuid4()),
        workflow_id=state["workflow_id"],
        airport_code=state["airport"],
        disruption_type=_classify_disruption(state["disruption"]),
        disruption_description=state["disruption"],
        affected_flights=state["affected_flights"],
        research_requirements=flight_requirements,
        planning_objective=(
            state.get("planning_objective")
            or "Gather evidence to support the airport disruption planning workflow."
        ),
        as_of=datetime.now(timezone.utc),
        data_mode=DataMode(research_settings.DATA_MODE),
    )
    result = run_research_agent(request)
    research = result.model_dump(mode="json")
    warnings = state.get("flight_identity_warnings", [])
    if warnings:
        missing = list(research.get("missing_information", []))
        missing.extend(warnings)
        research["missing_information"] = missing
    return {
        "research_result": research,
        "status": "research_completed_" + result.status.value,
    }


def _rule_outcome(state: AirportWorkflowState, rule_id: str) -> str:
    flight_results = state.get("rule_results", [])
    if not isinstance(flight_results, list):
        return "unknown"
    matches = [
        rule
        for flight in flight_results if isinstance(flight, dict)
        for rule in (
            flight.get("results")
            if isinstance(flight.get("results"), list)
            else []
        ) if isinstance(rule, dict)
        if rule.get("rule_id") == rule_id
    ]
    if not matches:
        return "unknown"
    evaluated = [
        rule for rule in matches
        if rule.get("evaluation_status") == "EVALUATED"
    ]
    if not evaluated:
        return "not_evaluated"
    if any(rule.get("triggered") is True for rule in evaluated):
        return "evaluated_triggered"
    if len(evaluated) == len(matches):
        return "evaluated_not_triggered"
    return "partially_evaluated"


def _operational_context(state: AirportWorkflowState) -> dict:
    gate_result = state.get("gate_result") or {}
    if not isinstance(gate_result, dict):
        gate_result = {}
    if gate_result.get("status") == "skipped":
        gate_status = "not_evaluated"
    elif gate_result.get("available") is True:
        gate_status = "no_recorded_conflict"
    elif gate_result.get("available") is False:
        gate_status = "conflict_recorded"
    else:
        gate_status = _rule_outcome(state, "RULE-004")

    flight_results = state.get("rule_results", [])
    if not isinstance(flight_results, list):
        flight_results = []
    runway_metadata = [
        flight.get("runway_metadata")
        for flight in flight_results if isinstance(flight, dict)
        if isinstance(flight.get("runway_metadata"), dict)
    ]
    if any(
        item.get("source") == "STALE_MANUAL_REPORT"
        for item in runway_metadata
    ):
        runway_status = "stale_unverified"
    elif any(
        item.get("status") in {"AVAILABLE", "UNAVAILABLE"}
        and item.get("verified") is False
        for item in runway_metadata
    ):
        runway_status = "unverified_report"
    elif runway_metadata:
        runway_status = _rule_outcome(state, "RULE-003")
    else:
        runway_status = "unknown"

    staff_status = (
        _rule_outcome(state, "RULE-007")
        if state.get("staff_availability_checks")
        else "not_evaluated"
    )
    permission_status = (
        _rule_outcome(state, "RULE-008")
        if state.get("permission_request_id")
        else "not_evaluated"
    )

    resource_rules = []
    for flight in flight_results:
        if not isinstance(flight, dict):
            continue
        for rule in (
            flight.get("results")
            if isinstance(flight.get("results"), list)
            else []
        ):
            if (
                isinstance(rule, dict)
                and rule.get("rule_id") in {
                    "RULE-003", "RULE-004", "RULE-007", "RULE-008"
                }
            ):
                resource_rules.append({
                    "flight_number": flight.get("flight_number"),
                    "rule_id": rule.get("rule_id"),
                    "evaluation_status": rule.get("evaluation_status"),
                    "triggered": rule.get("triggered"),
                    "message": rule.get("message"),
                })

    return {
        "gate_status": gate_status,
        "runway_status": runway_status,
        "staff_availability_status": staff_status,
        "permission_status": permission_status,
        "resources": {
            "gate_result": gate_result,
            "gate_request": state.get("gate_request"),
            "runway_metadata": runway_metadata,
            "staff_availability_checks": (
                state.get("staff_availability_checks") or []
            ),
            "permission_request_supplied": bool(
                state.get("permission_request_id")
            ),
            "rule_results": resource_rules,
            "resource_result": state.get("resource_result"),
        },
    }


def decision_agent_node(state: AirportWorkflowState) -> dict:
    """Generate evidence-bounded recommendations after deterministic rules."""
    airport_findings = state.get(
        "airport_wide_decision_findings",
        state.get("decision_findings", []),
    )
    airport_findings = [
        item for item in airport_findings
        if isinstance(item, dict)
    ]
    affected_keys = {
        "".join(
            character
            for character in str(flight or "").upper()
            if character.isalnum()
        )
        for flight in state.get("affected_flights", [])
    }

    def relevant_finding(item):
        related = item.get("related_flights")
        if not isinstance(related, list):
            return False
        return bool(affected_keys.intersection(
            "".join(
                character
                for character in str(flight or "").upper()
                if character.isalnum()
            )
            for flight in related
        ))

    findings = [item for item in airport_findings if relevant_finding(item)]
    related_cross_flight_findings = sum(
        1
        for item in findings
        if len({
            "".join(
                character
                for character in str(flight or "").upper()
                if character.isalnum()
            )
            for flight in item.get("related_flights", [])
        } - affected_keys) > 0
    )
    finding_counts = {
        "airport_wide": len(airport_findings),
        "affected_flight": len(findings),
        "related_cross_flight": related_cross_flight_findings,
    }
    evaluated_at = datetime.now(timezone.utc).isoformat()
    for flight in state.get("rule_results", []):
        if not isinstance(flight, dict):
            continue
        identity = flight.get("flight_identity")
        identity = identity if isinstance(identity, dict) else {}
        flight_number = str(
            identity.get("flight_number") or flight.get("flight_number") or ""
        ).strip().upper()
        for rule in flight.get("results", []):
            if (
                not isinstance(rule, dict)
                or rule.get("evaluation_status") != "EVALUATED"
                or rule.get("triggered") is not True
            ):
                continue
            rule_id = str(rule.get("rule_id") or "")
            if not rule_id:
                continue
            finding_id = "legacy-rule-" + hashlib.sha256(
                f"{state['airport']}|{flight_number}|{identity.get('flight_instance_id')}|{rule_id}".encode()
            ).hexdigest()[:16]
            findings.append(DecisionFinding(
                finding_id=finding_id,
                rule_id=rule_id,
                rule_version="legacy",
                airport=state["airport"].strip().upper(),
                category="flight_operations",
                severity=str(rule.get("severity") or "medium").lower(),
                related_flights=[flight_number] if flight_number else [],
                evidence=[DecisionEvidence(
                    evidence_id=f"{finding_id}-evidence",
                    provider="legacy_rule_engine",
                    source_id=identity.get("source_id"),
                    retrieved_at=(
                        identity.get("source_retrieved_at")
                        or (state.get("decision_snapshot") or {}).get(
                            "provider_retrieved_at"
                        )
                    ),
                    cached=True,
                    stale=(
                        (
                            (state.get("research_result") or {}).get(
                                "airport_snapshot"
                            ) or {}
                        ).get("stale") is True
                    ),
                    facts={
                        "rule_id": rule_id,
                        "rule_name": rule.get("rule_name"),
                        "severity": rule.get("severity"),
                        "triggered": True,
                        "message": rule.get("message"),
                        "flight_identity": identity,
                        "operational_inputs": flight.get("operational_inputs", {}),
                        "input_sources": flight.get("input_sources", {}),
                        "source_provenance": flight.get(
                            "source_provenance", {}
                        ),
                        "snapshot_fingerprint": flight.get("snapshot_fingerprint"),
                    },
                    limitations=[
                        "Advisory finding only; human operational review is required."
                    ],
                )],
                missing_data=[],
                explanation=str(rule.get("message") or "Triggered legacy operational rule."),
                evaluated_at=evaluated_at,
            ).model_dump())
    resource_result = state.get("resource_result") or {}
    related_resource_conflicts = 0
    if isinstance(resource_result, dict):
        evaluated_at = str(resource_result.get("assessment_timestamp") or datetime.now(timezone.utc).isoformat())
        for conflict in resource_result.get("conflicts", []):
            if not isinstance(conflict, dict):
                continue
            conflict_flights = conflict.get("affected_flights")
            conflict_keys = {
                "".join(
                    character
                    for character in str(flight or "").upper()
                    if character.isalnum()
                )
                for flight in conflict_flights
            } if isinstance(conflict_flights, list) else set()
            if not affected_keys.intersection(conflict_keys):
                continue
            related_resource_conflicts += 1
            status = str(conflict.get("status") or "UNKNOWN").upper()
            if status not in {"CONFIRMED", "POTENTIAL"}:
                continue
            airport = str(conflict.get("airport_code") or state["airport"]).upper()
            resource_type = str(conflict.get("resource_type") or "resource")
            resource_id = str(conflict.get("resource_id") or "unknown")
            raw_flights = conflict.get("affected_flights")
            affected = [str(item) for item in raw_flights if isinstance(raw_flights, list) and str(item)]
            finding_id = "resource-" + hashlib.sha256(
                f"{airport}|{resource_type}|{resource_id}|{status}".encode()
            ).hexdigest()[:16]
            findings.append(DecisionFinding(
                finding_id=finding_id,
                rule_id="RESOURCE-CONFLICT",
                rule_version="1.0",
                airport=airport,
                category=resource_type,
                severity=str(conflict.get("severity") or "medium"),
                related_flights=affected,
                evidence=[DecisionEvidence(
                    evidence_id=f"{finding_id}-evidence",
                    provider="local_resource_database",
                    facts={"status": status, "resource_id": resource_id, "description": conflict.get("description")},
                    limitations=list(conflict.get("missing_information") or []),
                )],
                missing_data=list(conflict.get("missing_information") or []),
                explanation=str(conflict.get("description") or "Resource condition requires review."),
                evaluated_at=evaluated_at,
            ).model_dump())
        for shortage in resource_result.get("shortages", []):
            if not isinstance(shortage, dict):
                continue
            airport = str(state["airport"]).upper()
            resource_type = str(shortage.get("resource_type") or "resource")
            resource_id = str(shortage.get("resource_id") or "unknown")
            finding_id = "resource-" + hashlib.sha256(
                f"{airport}|{resource_type}|{resource_id}|CONFIRMED_SHORTAGE".encode()
            ).hexdigest()[:16]
            findings.append(DecisionFinding(
                finding_id=finding_id,
                rule_id="RESOURCE-SHORTAGE",
                rule_version="1.0",
                airport=airport,
                category=resource_type,
                severity="high",
                related_flights=[],
                evidence=[DecisionEvidence(
                    evidence_id=f"{finding_id}-evidence",
                    provider="local_resource_database",
                    facts={"status": "CONFIRMED_SHORTAGE", "resource_id": resource_id},
                    limitations=["Authorized operational verification may still be required."],
                )],
                missing_data=[],
                explanation=f"Recorded {resource_type} shortage requires authorized human review.",
                evaluated_at=evaluated_at,
            ).model_dump())
        for assessment in resource_result.get("capacity_assessments", []):
            if not isinstance(assessment, dict):
                continue
            status_value = str(
                assessment.get("status") or "INSUFFICIENT_EVIDENCE"
            ).upper()
            if status_value == "FEASIBLE":
                continue
            category = str(assessment.get("category") or "resource")
            resource_id = str(assessment.get("resource_id") or "unknown")
            finding_id = "resource-capacity-" + hashlib.sha256(
                f"{state['airport']}|{category}|{resource_id}|{status_value}".encode()
            ).hexdigest()[:16]
            reasons = [
                str(reason)
                for reason in assessment.get("reasons", [])
                if isinstance(reason, str)
            ]
            is_unknown = status_value == "INSUFFICIENT_EVIDENCE"
            findings.append(DecisionFinding(
                finding_id=finding_id,
                rule_id="RESOURCE-CAPACITY",
                rule_version="1.0",
                airport=str(state["airport"]).upper(),
                category=category,
                severity="high" if status_value == "INFEASIBLE" else "medium",
                related_flights=[],
                evidence=[DecisionEvidence(
                    evidence_id=f"{finding_id}-evidence",
                    provider="resource_capacity_inventory",
                    retrieved_at=assessment.get("assessment_timestamp"),
                    stale=assessment.get("freshness") != "fresh",
                    facts={
                        "resource_id": resource_id,
                        "status": status_value,
                        "requested_capacity": assessment.get("requested_capacity"),
                        "available_capacity": assessment.get("available_capacity"),
                        "reasons": reasons,
                    },
                    limitations=[
                        "Assessment is advisory; it does not reserve or assign a resource."
                    ],
                )],
                missing_data=reasons if is_unknown else [],
                explanation=(
                    f"{category} {resource_id} feasibility is {status_value.lower()}: "
                    + ("; ".join(reasons) or "resource constraints require review.")
                ),
                evaluated_at=evaluated_at,
            ).model_dump())
    finding_counts["affected_flight"] = len(findings)
    finding_counts["related_cross_flight"] = sum(
        1
        for item in findings
        if isinstance(item, dict)
        and len({
            "".join(
                character
                for character in str(flight or "").upper()
                if character.isalnum()
            )
            for flight in item.get("related_flights", [])
        } - affected_keys) > 0
    )
    finding_counts["airport_wide_resource_conflicts"] = int(
        (resource_result.get("resource_summary") or {}).get(
            "airport_wide_conflicts",
            len(resource_result.get("conflicts", [])),
        )
    ) if isinstance(resource_result, dict) else 0
    finding_counts["related_resource_conflicts"] = related_resource_conflicts
    snapshot = state.get("decision_snapshot") or {}
    research = state.get("research_result") or {}
    analysis = state.get("analysis_result") or {}
    planning = state.get("planning_result") or {}
    memories = research.get("historical_memories") or state.get(
        "historical_memory_references", []
    )
    operational_context = _operational_context(state)
    missing_information = []
    airport_wide_evidence_gaps = []
    if not state.get("decision_snapshot"):
        missing_information.extend(
            state.get("decision_missing_information", [])
        )
        missing_information.extend(research.get("missing_information", []))
        missing_information.extend(
            (state.get("resource_result") or {}).get("missing_information", [])
        )
    else:
        for finding in findings:
            missing_information.extend(finding.get("missing_data", []))
        for gap in research.get("affected_flight_gaps", []):
            if (
                isinstance(gap, dict)
                and gap.get("message")
                and (
                    not affected_keys
                    or "".join(
                        character
                        for character in str(gap.get("flight_number") or "").upper()
                        if character.isalnum()
                    ) in affected_keys
                )
            ):
                missing_information.append(str(gap["message"]))
        if (
            (research.get("airport_snapshot") or {}).get("stale") is True
        ):
            missing_information.append(
                "The saved snapshot is stale; recommendations are limited to retrospective review."
            )
        airport_wide_evidence_gaps.extend(
            (state.get("resource_result") or {}).get("missing_information", [])
        )
    for flight in state.get("rule_results", []):
        if not isinstance(flight, dict):
            continue
        for rule in flight.get("results", []):
            if (
                isinstance(rule, dict)
                and rule.get("evaluation_status") == "NOT_EVALUATED"
                and rule.get("message")
            ):
                missing_information.append(str(rule["message"]))
    rule_ids = [
        str(rule.get("rule_id"))
        for flight in state.get("rule_results", [])
        if isinstance(flight, dict)
        for rule in flight.get("results", [])
        if isinstance(rule, dict) and rule.get("rule_id")
    ]
    rule_ids.extend(
        str(item.get("rule_id"))
        for item in findings
        if isinstance(item, dict) and item.get("rule_id")
    )
    affected_matches = research.get("affected_flight_matches") or []
    affected_gaps = research.get("affected_flight_gaps") or []
    expected_flights = state.get("affected_flights", [])
    if (
        not affected_matches
        or affected_gaps
        or len(affected_matches) < len(expected_flights)
    ):
        workflow_outcome_type = "insufficient_evidence"
    else:
        completed_count = 0
        for match in affected_matches:
            row = match.get("row") if isinstance(match, dict) else None
            operational = row.get("operational_data") if isinstance(row, dict) else {}
            operational = operational if isinstance(operational, dict) else {}
            direction = match.get("direction") if isinstance(match, dict) else None
            actual_time = (
                operational.get("actual_arrival")
                if direction == "arrival"
                else operational.get("actual_departure")
            )
            status_value = str(operational.get("status") or "").lower()
            completed_count += (
                status_value in {"landed", "cancelled", "diverted"}
                or actual_time is not None
            )
        if completed_count == len(affected_matches):
            workflow_outcome_type = "retrospective_review"
        elif (
            research.get("status") != "success"
            or (
                (research.get("airport_snapshot") or {}).get("stale") is True
            )
        ):
            workflow_outcome_type = "insufficient_evidence"
        else:
            workflow_outcome_type = "active_operational_advisory"
    context = DecisionContext(
        research_status=str(research.get("status") or "unavailable"),
        workflow_outcome_type=workflow_outcome_type,
        research_sources=[
            {
                key: source.get(key)
                for key in ("provider", "data_type", "retrieved_at", "fresh")
                if source.get(key) is not None
            }
            for source in research.get("sources", [])
            if isinstance(source, dict)
        ],
        analysis_status=str(analysis.get("status") or "not_run"),
        analysis_data_mode=(
            analysis.get("input_data_mode")
            if analysis.get("input_data_mode") in {"live", "synthetic"}
            else "unknown"
        ),
        model_provenance="unconfirmed",
        analysis_limitations=(
            str(analysis["limitations"])
            if analysis.get("limitations")
            else None
        ),
        rule_ids=list(dict.fromkeys(rule_ids)),
        finding_counts=finding_counts,
        planning_status=str(planning.get("status") or "not_run"),
        gate_status=operational_context["gate_status"],
        runway_status=operational_context["runway_status"],
        staff_availability_status=operational_context[
            "staff_availability_status"
        ],
        permission_status=operational_context["permission_status"],
        operational_resources=operational_context["resources"],
        short_term_memory_status=str(
            state.get("short_term_memory_status")
            or (
                "available"
                if state.get("short_term_memory_context")
                else "not_found"
            )
        ),
        short_term_memory_summary=state.get(
            "short_term_memory_context", {}
        ),
        historical_memory_status=str(
            research.get("historical_memory_status")
            or state.get("historical_memory_status")
            or ("available" if memories else "not_found")
        ),
        historical_memories=memories,
        missing_information=list(dict.fromkeys(
            str(item) for item in missing_information if item
        )),
        airport_wide_evidence_gaps=list(dict.fromkeys(
            str(item) for item in airport_wide_evidence_gaps if item
        )),
    )
    recommendations, model_status, model_identifier = generate_decision_recommendations(
        findings,
        data_mode=str(snapshot.get("data_mode") or research_settings.DATA_MODE),
        analysis_result=analysis,
        decision_context=context,
    )
    return {
        "decision_recommendations": recommendations,
        "decision_context": context.model_dump(mode="json"),
        "decision_model_status": model_status,
        "decision_model_identifier": model_identifier,
        "status": state.get("decision_analysis_status", state.get("status", "completed")),
    }


def analysis_agent_node(state: AirportWorkflowState) -> dict:
    """Add optional ML delay estimates without changing the established workflow fallback."""
    operational_context = _operational_context(state)
    analysis_enabled = bool(app_settings.analysis_agent_enabled)
    if not state.get("decision_snapshot") and not analysis_enabled:
        return {
            "analysis_result": {
                "status": "disabled",
                "flights_analysed": 0,
                "assessments": [],
                "counts": {"High": 0, "Medium": 0, "Low": 0, "failed": 0},
                "average_delay_probability": None,
                "highest_risk": [],
                "notes": ["Analysis Agent is disabled; the existing workflow continues unchanged."],
                "summary": "Analysis Agent disabled.",
                "summary_source": "template",
                "estimate": True,
                "model_available": model_available(),
                "model_loading_status": "disabled",
                "input_data_mode": "unknown",
                "model_version": None,
                "source_provenance": "not_requested",
                "operational_context": operational_context,
                "disclaimer": "Estimate for decision support only. A person makes the final decision.",
            }
        }

    try:
        matches = state.get("snapshot_flight_matches") or []
        prediction_identity_keys = [
            item.get("identity_key")
            for item in matches
            if isinstance(item, dict) and item.get("identity_key")
        ]
        result = run_analysis(
            state.get("affected_flights", []),
            extra_notes=["Operational Rules and Research Agent evidence remain authoritative."],
            input_data_mode=(state.get("research_result") or {}).get(
                "data_mode", "unknown"
            ),
            research_result=state.get("research_result"),
            workflow_id=state.get("workflow_id"),
            airport=state.get("airport"),
            operational_context=operational_context,
            include_snapshot_predictions=analysis_enabled,
            prediction_identity_keys=prediction_identity_keys,
        )
        if not isinstance(result, dict):
            raise TypeError("Analysis Agent returned a non-object result.")
        if not analysis_enabled:
            result = {
                **result,
                "status": "disabled",
                "flights_analysed": 0,
                "assessments": [],
                "counts": {
                    "High": 0, "Medium": 0, "Low": 0, "failed": 0,
                    "unsupported": 0, "missing_features": 0,
                    "unavailable": 0, "not_eligible": 0,
                },
                "average_delay_probability": None,
                "highest_risk": [],
                "notes": [
                    "ML inference is disabled; the validated flight snapshot was normalized for deterministic resource analysis."
                ],
                "summary": "ML inference disabled; snapshot normalization completed.",
                "summary_source": "template",
                "model_available": model_available(),
                "model_loading_status": "disabled",
                "input_data_mode": (
                    state.get("research_result") or {}
                ).get("data_mode", "unknown"),
            }
        result = {
            **result,
            "operational_context": operational_context,
        }
        return {"analysis_result": result}
    except Exception as exc:
        logger.exception("Analysis Agent failed; continuing with the existing workflow")
        return {
            "analysis_result": {
                "status": "failed",
                "flights_analysed": 0,
                "assessments": [],
                "counts": {"High": 0, "Medium": 0, "Low": 0, "failed": 0},
                "average_delay_probability": None,
                "highest_risk": [],
                "notes": [f"Analysis Agent failed safely: {exc}"],
                "summary": "The delay analysis could not be completed.",
                "summary_source": "template",
                "estimate": True,
                "model_available": model_available(),
                "model_loading_status": "failed",
                "input_data_mode": "unknown",
                "model_version": None,
                "source_provenance": "unconfirmed",
                "operational_context": operational_context,
                "disclaimer": "Estimate for decision support only. A person makes the final decision.",
            }
        }


def resource_agent_node(state: AirportWorkflowState) -> dict:
    """Run deterministic resource assessment after Analysis Agent normalization."""
    try:
        result = run_resource_agent(
            workflow_id=state.get("workflow_id"),
            airport=state["airport"],
            analysis_result=state.get("analysis_result"),
            research_result=state.get("research_result"),
            operational_context=state.get("decision_context"),
            runway_code=state.get("runway_code"),
            permission_request_id=state.get("permission_request_id"),
            staff_availability_checks=state.get("staff_availability_checks"),
        )
        resource_result = result.model_dump()
        requests = [
            ResourceRequest.model_validate(item)
            for item in state.get("resource_requests", [])
        ]
        resource_result["capacity_assessments"] = evaluate_resource_requests(
            state["airport"],
            requests,
        )
        return {"resource_result": resource_result, "status": "resource_assessment_completed"}
    except Exception as exc:
        logger.exception("Resource Agent failed safely; preserving the existing workflow")
        return {
            "resource_result": {
                "workflow_or_analysis_id": state.get("workflow_id"),
                "airport_code": state["airport"].strip().upper(),
                "assessment_timestamp": datetime.now(timezone.utc).isoformat(),
                "assessment_status": "failed",
                "data_mode": "unknown",
                "data_sources": ["local_resource_database"],
                "data_freshness": {},
                "flight_coverage": {"available": 0, "records_received": 0, "bounded": True},
                "resource_coverage": {},
                "gate_assessments": [],
                "runway_assessments": [],
                "staff_assessments": [],
                "permission_assessments": [],
                "demand_forecasts": [],
                "conflicts": [],
                "shortages": [],
                "optimization_results": [],
                "capacity_assessments": [],
                "advisory_recommendations": [],
                "missing_information": ["Resource assessment failed before completion."],
                "assumptions": [],
                "warnings": [f"Resource Agent failed safely: {exc}"],
                "human_review_requirements": ["Human review is required; no resource state was assumed."],
            },
            "status": "resource_assessment_failed_pending_review",
        }


# =========================================================
# BUILD LANGGRAPH WORKFLOW
# =========================================================

def build_airport_workflow():

    graph = StateGraph(AirportWorkflowState)

    graph.add_node(
        "research_agent",
        research_agent_node,
    )

    graph.add_node(
        "planning_agent",
        planning_node,
    )

    graph.add_node(
        "decision_agent",
        decision_agent_node,
    )

    graph.add_node(
        "gate_availability",
        gate_availability_node,
    )

    graph.add_node(
        "rule_engine",
        rule_engine_node,
    )
    graph.add_node(
        "analysis_agent",
        analysis_agent_node,
    )
    graph.add_node(
        "resource_agent",
        resource_agent_node,
    )

    graph.add_edge(
        START,
        "gate_availability",
    )

    graph.add_edge(
        "gate_availability",
        "research_agent",
    )

    graph.add_edge(
        "research_agent",
        "rule_engine",
    )

    graph.add_edge(
        "rule_engine",
        "analysis_agent",
    )

    graph.add_edge(
        "analysis_agent",
        "resource_agent",
    )

    graph.add_edge(
        "resource_agent",
        "planning_agent",
    )

    graph.add_edge(
        "planning_agent",
        "decision_agent",
    )

    graph.add_edge(
        "decision_agent",
        END,
    )

    return graph.compile()