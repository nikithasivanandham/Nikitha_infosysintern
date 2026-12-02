import json
import logging

import httpx

from app.agents.llm import get_llm
from app.agents.prompts import PLANNING_AGENT_PROMPT
from app.agents.schemas import PlanningResult


logger = logging.getLogger(__name__)


def is_temporary_llm_error(error: Exception) -> bool:
    """
    Identify temporary LLM service and connectivity errors.
    """

    if isinstance(error, (httpx.NetworkError, httpx.TimeoutException)):
        return True

    error_message = str(error).lower()

    temporary_error_codes = [
        "429",
        "500",
        "502",
        "503",
        "504",
        "resource_exhausted",
        "service_unavailable",
        "internal_server_error",
        "deadline_exceeded",
    ]

    return any(
        code in error_message
        for code in temporary_error_codes
    )


def _flight_key(value: object) -> str:
    return "".join(character for character in str(value or "").upper() if character.isalnum())


def _resource_status_summary(resource_result: dict, affected_flights: set[str]) -> dict:
    summary = resource_result.get("resource_summary")
    if isinstance(summary, dict) and isinstance(summary.get("airport_wide"), dict):
        return summary

    def grouped(items, status_for, *, flight_number=None):
        counts = {}
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            if flight_number is not None and _flight_key(item.get("flight_number")) != flight_number:
                continue
            status = status_for(item)
            counts[status] = counts.get(status, 0) + 1
        return counts

    gates = resource_result.get("gate_assessments", [])
    permissions = resource_result.get("permission_assessments", [])
    runways = resource_result.get("runway_assessments", [])
    staff = resource_result.get("staff_assessments", [])

    def gate_status(item):
        return str(item.get("status") or "unknown").lower()

    airport_wide = {
        "gate": grouped(gates, gate_status),
        "gate_assignment": grouped(
            gates,
            lambda item: "reported" if item.get("assigned_gate") else "missing",
        ),
        "runway": grouped(runways, lambda item: str(item.get("status") or "unknown").lower()),
        "staff": grouped(staff, lambda item: str(item.get("status") or "unknown").lower()),
        "permission": grouped(permissions, lambda item: str(item.get("status") or "unavailable").lower()),
    }
    per_flight = {}
    for number in affected_flights:
        original_number = next(
            (
                str(item.get("flight_number") or "").upper()
                for item in gates + permissions
                if isinstance(item, dict)
                and _flight_key(item.get("flight_number")) == number
                and item.get("flight_number")
            ),
            number,
        )
        per_flight[original_number] = {
            "gate": grouped(gates, gate_status, flight_number=number),
            "gate_assignment": grouped(
                gates,
                lambda item: "reported" if item.get("assigned_gate") else "missing",
                flight_number=number,
            ),
            "permission": grouped(
                permissions,
                lambda item: str(item.get("status") or "unavailable").lower(),
                flight_number=number,
            ),
        }
    related_conflicts = sum(
        bool(
            affected_flights.intersection(
                _flight_key(number)
                for number in item.get("affected_flights", [])
            )
        )
        for item in resource_result.get("conflicts", [])
        if isinstance(item, dict)
    )
    return {
        "airport_wide": airport_wide,
        "affected_flights": per_flight,
        "related_conflicts": related_conflicts,
        "airport_wide_conflicts": len(resource_result.get("conflicts", [])),
    }


def generate_fallback_plan(
    workflow_id: str,
    airport: str,
    disruption: str,
    affected_flights: list[str],
    gate_information: dict,
    operational_information: dict,
    planning_objective: str | None = None,
) -> PlanningResult:
    """
    Generate a deterministic planning result when
    the Gemini service is temporarily unavailable.

    This fallback does not claim that live operational
    checks have been completed.
    """

    logger.warning(
        "Generating fallback planning result for workflow %s",
        workflow_id,
    )

    research = operational_information.get("research_result") or {}
    matches = research.get("affected_flight_matches") or []
    gaps = research.get("affected_flight_gaps") or []
    rule_results = operational_information.get("rule_results") or []
    resource_result = operational_information.get("resource_result") or {}
    snapshot = research.get("airport_snapshot") or {}
    stale = snapshot.get("stale") is True
    requested_flights = {_flight_key(item) for item in affected_flights}
    observed_facts = []
    triggered_findings = []
    missing_evidence = []
    retrospective_steps = []
    active_delays = []
    completed_flights = []
    matched_numbers = set()
    objective_facts = []
    triggered_finding_keys = set()

    for match in matches:
        if not isinstance(match, dict):
            continue
        row = match.get("row") or {}
        operational = row.get("operational_data") or {}
        number = str(match.get("flight_number") or "").strip().upper()
        if not number or (requested_flights and _flight_key(number) not in requested_flights):
            continue
        matched_numbers.add(_flight_key(number))
        direction = match.get("direction")
        status_value = str(operational.get("status") or "unknown").strip().lower()
        delay_key = (
            "arrival_delay_minutes" if direction == "arrival"
            else "departure_delay_minutes" if direction == "departure"
            else None
        )
        delay = operational.get(delay_key) if delay_key else None
        delay_text = (
            f"{delay} minutes"
            if isinstance(delay, int) and not isinstance(delay, bool) and delay >= 0
            else "not reported"
        )
        origin = str(operational.get("origin_airport") or "unknown").upper()
        destination = str(operational.get("destination_airport") or "unknown").upper()
        route = f"{origin}-{destination}"
        actual_timestamp = (
            operational.get("actual_arrival")
            if direction == "arrival"
            else operational.get("actual_departure")
        )
        completed = status_value in {"landed", "cancelled", "diverted"} or actual_timestamp is not None
        observed_facts.append(
            f"{number}: {route}, {direction or 'direction unknown'}, status {status_value}, "
            f"reported {direction or 'flight'} delay {delay_text}."
        )
        objective_facts.append((number, route, status_value))
        if completed:
            completed_flights.append(number)
            retrospective_steps.append(
                f"Review {number}'s recorded {status_value} status and reported {delay_text} delay "
                "against available historical operational records; document verified cause and outcome."
            )
        elif isinstance(delay, int) and not isinstance(delay, bool) and delay > 0:
            active_delays.append(number)

    for flight in rule_results:
        if not isinstance(flight, dict):
            continue
        number = str(flight.get("flight_number") or "").strip().upper()
        if requested_flights and _flight_key(number) not in requested_flights:
            continue
        for rule in flight.get("results", []):
            if not isinstance(rule, dict):
                continue
            if (
                rule.get("evaluation_status") == "EVALUATED"
                and rule.get("triggered") is True
            ):
                finding_key = (str(rule.get("rule_id") or ""), (_flight_key(number),))
                if finding_key not in triggered_finding_keys:
                    triggered_finding_keys.add(finding_key)
                    triggered_findings.append(
                        f"{number}: {rule.get('rule_id')} ({rule.get('severity')}): "
                        f"{rule.get('message') or 'Triggered rule requires review.'}"
                    )
            elif rule.get("evaluation_status") == "NOT_EVALUATED" and rule.get("message"):
                missing_evidence.append(
                    f"{number}: {rule['message']}"
                )

    for finding in operational_information.get("decision_findings", []) or []:
        if not isinstance(finding, dict):
            continue
        related_flights = finding.get("related_flights")
        if not isinstance(related_flights, list):
            continue
        if requested_flights and not requested_flights.intersection(
            _flight_key(number) for number in related_flights
        ):
            continue
        finding_key = (
            str(finding.get("rule_id") or ""),
            tuple(sorted(_flight_key(number) for number in related_flights)),
        )
        if finding_key not in triggered_finding_keys:
            triggered_finding_keys.add(finding_key)
            triggered_findings.append(
                f"{', '.join(str(number) for number in related_flights)}: "
                f"{finding.get('rule_id') or 'finding'} "
                f"({finding.get('severity') or 'unknown'}): "
                f"{finding.get('explanation') or 'Relevant airport finding requires review.'}"
            )

    for gap in gaps:
        if (
            isinstance(gap, dict)
            and gap.get("message")
            and (
                not requested_flights
                or _flight_key(gap.get("flight_number")) in requested_flights
            )
        ):
            missing_evidence.append(
                f"{gap.get('flight_number') or 'Affected flight'}: {gap['message']}"
            )

    scoped_resource_numbers = {
        _flight_key(number) for number in matched_numbers
    }
    resource_summary = _resource_status_summary(
        resource_result, scoped_resource_numbers
    )
    for number, summary in (
        resource_summary.get("affected_flights") or {}
    ).items():
        gate_assignment_counts = summary.get("gate_assignment") or {}
        if gate_assignment_counts.get("missing", 0):
            missing_evidence.append(f"{number}: gate assignment is missing from the snapshot.")
        permission_counts = summary.get("permission") or {}
        if permission_counts.get("missing", 0):
            missing_evidence.append(f"{number}: no applicable permission request was recorded.")
        if permission_counts.get("unavailable", 0):
            missing_evidence.append(f"{number}: permission evidence is unavailable.")

    if stale:
        missing_evidence.append(
            "The saved snapshot is stale; use these records only for retrospective review, not current operations."
        )

    affected_set = {str(item).upper() for item in affected_flights}
    for conflict in resource_result.get("conflicts", []) or []:
        if not isinstance(conflict, dict):
            continue
        conflict_flights = {
            str(item).upper() for item in conflict.get("affected_flights", [])
        }
        related = affected_set.intersection(conflict_flights)
        if related:
            triggered_findings.append(
                f"Related {conflict.get('resource_type', 'resource')} conflict "
                f"({conflict.get('status', 'UNKNOWN')}): "
                f"{conflict.get('description') or 'Review recorded conflict.'}"
            )

    observed_facts = list(dict.fromkeys(observed_facts))
    triggered_findings = list(dict.fromkeys(triggered_findings))
    missing_evidence = list(dict.fromkeys(missing_evidence))
    retrospective_steps = list(dict.fromkeys(retrospective_steps))

    if completed_flights:
        retrospective_steps.append(
            "Record RULE-009 HOLD as an advisory review state only; it is not an instruction to physically hold an aircraft."
        )
        proposed_steps = retrospective_steps
    elif active_delays and not stale:
        proposed_steps = [
            f"Verify current status and relevant resource evidence for {', '.join(sorted(set(active_delays)))} with authorized personnel.",
            "Only when supported by current evidence, present conditional coordination options for human approval; do not assign resources or execute actions.",
        ]
    else:
        proposed_steps = [
            "Request a user-initiated snapshot refresh before considering current operational mitigation."
        ]
    proposed_steps.append(
        "Recommendations are advisory; executable proposals require separate validation and human approval."
    )

    if objective_facts:
        number, route, status_value = objective_facts[0]
        generated_objective = (
            f"Retrospective review of {number} ({route}), reported status {status_value}, at {airport}."
            if completed_flights
            else f"Review validated evidence for {number} ({route}) at {airport}."
        )
    else:
        generated_objective = (
            f"Review validated evidence for the reported disruption at {airport} "
            "with human operational review."
        )

    return PlanningResult(
        workflow_id=workflow_id,
        airport=airport,

        planning_objective=(
            planning_objective.strip()
            if isinstance(planning_objective, str) and planning_objective.strip()
            else generated_objective
        ),
        research_requirements=[
            "Review the affected flight's saved provider record and retrieval timestamp."
        ],
        analysis_requirements=[
            "Review only triggered or unevaluated findings linked to the affected flight."
        ],
        resource_requirements=[
            "Use the scoped affected-flight findings and airport-wide status counts in Resource Agent Results."
        ],
        proposed_steps=proposed_steps,
        observed_facts=observed_facts or [
            "No affected-flight instance was validated in the saved snapshot."
        ],
        triggered_findings=triggered_findings,
        relevant_evidence_gaps=missing_evidence,

        status="fallback_planning_used_pending_review",
    )


def run_planning_agent(
    workflow_id: str,
    airport: str,
    disruption: str,
    affected_flights: list[str],
    gate_information: dict | None = None,
    operational_information: dict | None = None,
    planning_objective: str | None = None,
) -> PlanningResult:

    # ---------------------------------
    # INPUT VALIDATION
    # ---------------------------------

    if not workflow_id.strip():
        raise ValueError("Workflow ID cannot be empty.")

    airport = airport.strip().upper()

    if not 3 <= len(airport) <= 4:
        raise ValueError(
            "Airport code must contain 3 or 4 characters."
        )

    if not disruption.strip():
        raise ValueError(
            "Disruption description cannot be empty."
        )

    if not affected_flights:
        raise ValueError(
            "At least one affected flight must be provided."
        )

    # ---------------------------------
    # OPERATIONAL INFORMATION
    # ---------------------------------

    gate_data = (
        gate_information
        if gate_information is not None
        else {
            "status": "not_checked",
            "reason": "No gate request was provided",
        }
    )

    operational_data = (
        operational_information
        if operational_information is not None
        else {
            "status": "not_available",
            "reason": (
                "Operational rule evaluation "
                "has not been provided."
            ),
        }
    )

    # ---------------------------------
    # PRIMARY: CONFIGURED LLM PLANNING
    # ---------------------------------

    try:

        logger.info(
            "Starting configured LLM planning for workflow %s",
            workflow_id,
        )

        llm = get_llm()

        structured_llm = llm.with_structured_output(
            PlanningResult,
            method="function_calling",
        )

        planning_chain = (
            PLANNING_AGENT_PROMPT | structured_llm
        )

        result = planning_chain.invoke(
            {
                "workflow_id": workflow_id,
                "airport": airport,
                "planning_objective": planning_objective or (
                    "Coordinate a response to the reported airport disruption."
                ),
                "disruption": disruption,
                "affected_flights": ", ".join(
                    affected_flights
                ),
                "gate_information": json.dumps(
                    gate_data,
                    indent=2,
                ),
                "operational_information": json.dumps(
                    operational_data,
                    indent=2,
                ),
            }
        )

        if not isinstance(result, PlanningResult):
            raise TypeError(
                "Planning Agent did not return "
                "a valid PlanningResult."
            )

        logger.info(
            "Configured LLM planning completed successfully "
            "for workflow %s",
            workflow_id,
        )

        return result

    # ---------------------------------
    # FALLBACK FOR TEMPORARY LLM ERRORS
    # ---------------------------------

    except Exception as error:

        if not is_temporary_llm_error(error):

            logger.exception(
                "Planning Agent failed due to a "
                "non-temporary error."
            )

            raise

        logger.warning(
            "Configured LLM temporarily unavailable for workflow %s. "
            "Using deterministic fallback. Error: %s",
            workflow_id,
            error,
        )

        return generate_fallback_plan(
            workflow_id=workflow_id,
            airport=airport,
            disruption=disruption,
            affected_flights=affected_flights,
            gate_information=gate_data,
            operational_information=operational_data,
            planning_objective=planning_objective,
        )