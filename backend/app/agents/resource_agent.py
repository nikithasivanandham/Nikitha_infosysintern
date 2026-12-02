from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from app.agents.analysis_schemas import AnalysisFlightInstance, AnalysisResourceContext
from app.agents.resource_forecasting import forecast_resource_demand
from app.agents.resource_optimizer import optimize_gate_candidates
from app.agents.resource_schemas import (
    GateAssessment,
    PermissionAssessment,
    ResourceAgentResult,
    ResourceConflict,
    ResourceEvidence,
    ResourceRecommendation,
    RunwayAssessment,
    StaffAssessment,
)
from app.agents.resource_tools import (
    get_gate_inventory,
    get_gate_records,
    get_latest_permission_records,
    get_staff_resource_records,
)
from app.database.runway_database import get_airport_runways
from app.research_agent.tools import airport_lookup


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _evidence(source: str, source_type: str, *, fresh: bool | None = None, synthetic: bool = False, provenance: dict[str, Any] | None = None) -> ResourceEvidence:
    return ResourceEvidence(
        source=source,
        source_type=source_type,
        provenance=provenance or {},
        retrieved_at=datetime.now(timezone.utc).isoformat(),
        fresh=fresh,
        synthetic=synthetic,
    )


def _analysis_context(analysis_result: dict[str, Any] | None) -> AnalysisResourceContext | None:
    if not isinstance(analysis_result, dict):
        return None
    context = analysis_result.get("resource_context")
    if isinstance(context, AnalysisResourceContext):
        return context
    if not isinstance(context, dict):
        return None
    try:
        return AnalysisResourceContext.model_validate(context)
    except Exception:
        return None


def _flight_instances(
    context: AnalysisResourceContext | None,
    airport: str,
    data_mode: str | None,
) -> list[AnalysisFlightInstance]:
    if context is None or context.airport_code.upper() != airport.upper():
        return []

    mode = str(data_mode or "").strip().lower()
    if mode in {"live", "stale_cached"}:
        expected_provider, expected_type = "cirium", "live"
    elif mode == "synthetic":
        expected_provider, expected_type = "cirium-synthetic", "synthetic"
    else:
        return []

    sources = {
        str(source.get("source_id")): source
        for source in context.source_provenance
        if isinstance(source, dict) and source.get("source_id")
    }
    valid_sources = {
        source_id
        for source_id, source in sources.items()
        if source.get("provider") == expected_provider
        and source.get("data_type") == expected_type
    }
    result = []
    for item in context.flight_instances:
        provenance = item.source_provenance
        source_id = str(provenance.get("source_id") or "")
        source = sources.get(source_id)
        if (
            item.airport_code.upper() == airport.upper()
            and (item.flight_number or item.flight_instance_id)
            and source_id in valid_sources
            and source is not None
            and provenance.get("provider") == expected_provider
            and provenance.get("data_type") == expected_type
        ):
            result.append(item)
    return result


def run_resource_agent(
    *,
    workflow_id: str | None = None,
    airport: str,
    analysis_result: dict[str, Any] | None = None,
    research_result: dict[str, Any] | None = None,
    operational_context: dict[str, Any] | None = None,
    runway_code: str | None = None,
    permission_request_id: str | None = None,
    staff_availability_checks: list[dict[str, Any]] | None = None,
    forecast_horizon_minutes: int = 240,
    forecast_bucket_minutes: int = 60,
    now: datetime | None = None,
) -> ResourceAgentResult:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    airport = airport.strip().upper()
    context = _analysis_context(analysis_result)
    airport_summary = (
        analysis_result.get("airport_summary")
        if isinstance(analysis_result, dict)
        and isinstance(analysis_result.get("airport_summary"), dict)
        else {}
    )
    mode_value = (
        research_result.get("data_mode")
        if isinstance(research_result, dict)
        else None
    )
    flights = _flight_instances(context, airport, mode_value)

    gate_records = get_gate_records(airport)
    gate_records_by_id = defaultdict(list)
    for record in gate_records:
        gate_records_by_id[str(record.get("gate_id") or "").upper()].append(record)
    gate_inventory = get_gate_inventory(airport)
    flight_times = {
        flight.flight_instance_id: _parse(
            flight.actual_arrival or flight.estimated_arrival or flight.scheduled_arrival
            if flight.direction == "arrival"
            else flight.actual_departure or flight.estimated_departure or flight.scheduled_departure
        )
        for flight in flights
    }
    gate_assessments: list[GateAssessment] = []
    conflicts: list[ResourceConflict] = []
    recommendations: list[ResourceRecommendation] = []
    unknown_resource_conditions: list[dict[str, Any]] = []

    for flight in flights:
        assigned = (
            str(flight.gate).strip().upper()
            if flight.gate and str(flight.gate).strip()
            else None
        )
        direction = flight.direction
        scheduled_time_value = (
            flight.scheduled_arrival
            if direction == "arrival"
            else flight.scheduled_departure
        )
        movement_time_type = (
            "actual" if (
                flight.actual_arrival if direction == "arrival"
                else flight.actual_departure
            )
            else "estimated" if (
                flight.estimated_arrival if direction == "arrival"
                else flight.estimated_departure
            )
            else "scheduled" if (
                flight.scheduled_arrival if direction == "arrival"
                else flight.scheduled_departure
            )
            else None
        )
        time_value = (
            flight.actual_arrival or flight.estimated_arrival or flight.scheduled_arrival
            if direction == "arrival"
            else flight.actual_departure or flight.estimated_departure or flight.scheduled_departure
        )
        timestamp = _parse(time_value)
        missing: list[str] = []
        if not gate_inventory:
            missing.append("No verified gate inventory; only recorded assignments are visible.")
        if timestamp is None:
            missing.append("No timezone-aware estimated or scheduled time is available.")

        start_minute = timestamp.hour * 60 + timestamp.minute if timestamp else 0
        end_minute = min(1440, start_minute + 60)
        conflicting = []
        if assigned and timestamp:
            conflicting = [
                str(row["flight_number"])
                for row in gate_records_by_id.get(assigned, ())
                if str(row.get("flight_number") or "").upper() != (flight.flight_number or "").upper()
                and start_minute < int(row["end_minute"])
                and int(row["start_minute"]) < end_minute
            ]

        status = "CONFLICT" if conflicting else "UNKNOWN"
        alternatives = [] if not gate_inventory else [gate for gate in gate_inventory if gate != assigned]
        flight_id = flight.flight_instance_id or flight.flight_number or "unknown-flight"
        gate_assessments.append(GateAssessment(
            flight_instance_id=flight.flight_instance_id,
            flight_number=flight.flight_number,
            airline_code=flight.airline_code,
            airport_code=airport,
            direction=direction,
            movement_timestamp=time_value,
            movement_time_type=movement_time_type,
            scheduled_movement_timestamp=scheduled_time_value,
            flight_status=flight.flight_status,
            provenance=flight.source_provenance,
            terminal=flight.terminal,
            assigned_gate=assigned,
            status=status,
            conflicting_flights=sorted(set(conflicting)),
            alternative_candidates=alternatives,
            evidence=[
                _evidence("recorded_gate_assignments", "database", fresh=timestamp is not None, provenance={"airport": airport}),
            ],
            missing_information=missing,
            assumptions=["A 60-minute potential occupancy window is a configurable advisory assumption, not an established turnaround interval."],
        ))

        if conflicting:
            conflict_id = "gate-" + hashlib.sha256(f"{airport}|{flight_id}|{assigned}|{','.join(sorted(set(conflicting)))}".encode()).hexdigest()[:16]
            conflicts.append(ResourceConflict(
                conflict_id=conflict_id,
                airport_code=airport,
                resource_type="gate",
                resource_id=assigned,
                affected_flights=[value for value in (flight.flight_number,) if value],
                status="CONFIRMED",
                severity="high",
                description=f"Recorded gate assignment overlap detected at gate {assigned}.",
                evidence=[_evidence("gate_assignments", "database", provenance={"flight_instance_id": flight_id})],
                missing_information=["Actual occupancy status if it differs from the recorded assignment."],
            ))
            recommendations.append(ResourceRecommendation(
                recommendation_id="review-" + conflict_id,
                airport_code=airport,
                affected_flights=[value for value in (flight.flight_number,) if value],
                affected_resource=assigned,
                issue_description=f"Potential or recorded gate conflict for {flight.flight_number or flight_id}.",
                operational_implication="Recorded assignments overlap in time; actual gate occupancy is not established.",
                severity="high",
                recommended_advisory_action="Review the recorded gate conflict and verify the current gate status with authorized airport personnel.",
                alternatives=alternatives,
                evidence=[_evidence("gate_assignments", "database", provenance={"recorded_conflicts": conflicting})],
                missing_information=missing,
                constraints=["Airport scope", "No automatic reassignment", "Known authorized inventory only"],
                requires_human_review=True,
            ))

    runway_assessments: list[RunwayAssessment] = []
    runway_records = get_airport_runways(airport)
    try:
        static_runways = airport_lookup.airport_runways(
            airport_lookup.get_airport(airport)
        )
    except airport_lookup.AirportNotFoundError:
        static_runways = []

    manual_by_code = {
        str(row.get("runway_code") or "").strip().upper(): row
        for row in runway_records
        if str(row.get("runway_code") or "").strip()
    }
    static_by_code = {
        str(row.get("code") or "").strip().upper(): row
        for row in static_runways
        if str(row.get("code") or "").strip()
    }
    runway_codes = sorted(set(manual_by_code) | set(static_by_code))
    if runway_code:
        runway_codes = [runway_code.strip().upper()]
    if not runway_codes:
        runway_codes = ["UNKNOWN"]
    for code in runway_codes:
        if code == "UNKNOWN":
            unknown_resource_conditions.append({
                "resource_type": "runway",
                "resource_id": code,
                "status": "UNKNOWN",
                "reason": "No static runway identifier or manual status is recorded.",
            })
            runway_assessments.append(RunwayAssessment(
                runway_code=code,
                airport_code=airport,
                infrastructure_listed=False,
                status="UNKNOWN",
                reason="No static runway identifier or manual status is recorded.",
                freshness="unknown",
                evidence=[_evidence("runway_status", "database", fresh=False)],
                constraints=[
                    "Static infrastructure entries are not operational clearance.",
                    "Manual status is advisory and unverified.",
                ],
            ))
            continue
        manual = manual_by_code.get(code)
        static = static_by_code.get(code)
        if manual is None:
            status_value = "UNKNOWN"
            updated = None
            stale = False
            reason = (
                "Static runway infrastructure is listed; no manual operational status is recorded."
                if static
                else "No runway status is recorded."
            )
        else:
            status_value = str(manual.get("status") or "UNKNOWN").upper()
            updated = _parse(manual.get("updated_at"))
            stale = (
                status_value != "UNKNOWN"
                and (updated is None or (now - updated) > timedelta(minutes=30))
            )
            reason = (
                "Manual report does not verify operational status."
                if status_value == "UNKNOWN"
                else manual.get("reason") or "Manual status is advisory and unverified."
            )
        status = "STALE" if stale else status_value
        if status not in {"AVAILABLE", "UNAVAILABLE", "STALE", "UNKNOWN"}:
            status = "UNKNOWN"

        evidence = []
        if static:
            evidence.append(_evidence(
                "local_airport_registry",
                "static_infrastructure",
                fresh=False,
                provenance={"airport": airport, "runway_code": code},
            ))
        if manual:
            evidence.append(_evidence(
                "runway_status",
                "manual_user_report",
                fresh=not stale,
                provenance={"updated_by": manual.get("updated_by")},
            ))
        runway_assessments.append(RunwayAssessment(
            runway_code=code,
            airport_code=airport,
            infrastructure_listed=static is not None,
            status=status,
            reason=reason,
            updated_at=updated.isoformat() if updated else None,
            freshness="stale" if stale else ("fresh" if updated else "unknown"),
            verified=False,
            evidence=evidence or [_evidence("runway_status", "database", fresh=False)],
            constraints=[
                "Static infrastructure and dataset closed flags do not establish current availability.",
                "Manual status is advisory and unverified.",
                "Do not issue ATC or landing/takeoff clearance.",
            ],
        ))
        if manual is None or status == "UNKNOWN":
            unknown_resource_conditions.append({
                "resource_type": "runway",
                "resource_id": code,
                "status": status,
                "reason": reason,
            })
        elif status in {"AVAILABLE", "UNAVAILABLE"}:
            unknown_resource_conditions.append({
                "resource_type": "runway",
                "resource_id": code,
                "status": "UNVERIFIED",
                "reason": (
                    "Manual runway status is unverified and does not establish "
                    "current operational availability."
                ),
            })
        elif status == "STALE":
            unknown_resource_conditions.append({
                "resource_type": "runway",
                "resource_id": code,
                "status": "STALE",
                "reason": "Recorded runway status is stale.",
            })

    resource_staff = get_staff_resource_records(airport)
    staff_assessments: list[StaffAssessment] = []
    staff = resource_staff["staff"]
    shifts = resource_staff["shifts"]
    allocations = resource_staff["allocations"]
    shifts_by_staff = defaultdict(list)
    allocations_by_staff = defaultdict(list)
    for shift in shifts:
        shifts_by_staff[shift["staff_id"]].append(shift)
    for allocation in allocations:
        allocations_by_staff[allocation["staff_id"]].append(allocation)
    if not staff:
        unknown_resource_conditions.append({"resource_type":"staff","resource_id":"airport_staff","status":"UNKNOWN","reason":"No airport-assigned staff records were found."})
        staff_assessments.append(StaffAssessment(
            airport_code=airport,
            status="UNKNOWN",
            verified=False,
            missing_information=["No airport-assigned staff records were found; this does not establish that no staff exist."],
            evidence=[_evidence(
                "staff_airport_assignments",
                "local_operational_database",
                fresh=None,
                provenance={"airport_code": airport},
            )],
        ))
        recommendations.append(ResourceRecommendation(
            recommendation_id="staff-records-review-" + hashlib.sha256(
                f"{airport}|no-staff-records".encode()
            ).hexdigest()[:16],
            airport_code=airport,
            issue_description="No airport-assigned staff records were found in the local database.",
            operational_implication="Missing local records do not establish that airport staff are absent.",
            severity="low",
            recommended_advisory_action="Ask authorized ground-operations personnel to verify staffing and record provenance.",
            evidence=[_evidence(
                "staff_airport_assignments",
                "local_operational_database",
                fresh=None,
                provenance={"airport_code": airport},
            )],
            missing_information=["The local database contains no airport-assigned staff records."],
            constraints=["No staffing shortage is inferred.", "Human review required."],
            requires_human_review=True,
        ))
    else:
        for member in staff:
            staff_id = str(member["staff_id"])
            member_shifts = shifts_by_staff.get(staff_id, [])
            member_allocations = allocations_by_staff.get(staff_id, [])
            airport_allocations = [
                allocation
                for allocation in member_allocations
                if str(allocation.get("airport_code") or "").strip().upper() == airport
            ]
            full_name = member.get("full_name")
            if not full_name:
                full_name = next(
                    (
                        allocation.get("full_name")
                        for allocation in airport_allocations
                        if allocation.get("full_name")
                    ),
                    None,
                )
            overlapping: list[str] = []
            for index, left in enumerate(member_allocations):
                for right in member_allocations[index + 1:]:
                    if left["assignment_date"] == right["assignment_date"] and int(left["start_minute"]) < int(right["end_minute"]) and int(right["start_minute"]) < int(left["end_minute"]):
                        overlapping.append(f"{left['task_name']} / {right['task_name']}")
            status = "CONFLICT" if overlapping else "NOT_EVALUATED"
            missing_staff_information = [
                "Local roster and shift records do not verify current attendance or availability."
            ]
            if not member_shifts:
                missing_staff_information.append("No shift record is available for this staff member.")
            staff_assessments.append(StaffAssessment(
                staff_id=staff_id,
                full_name=full_name,
                role=member.get("role"),
                airport_code=airport,
                status=status,
                verified=False,
                shift_coverage=[{"shift_date": s["shift_date"], "start_minute": s["start_minute"], "end_minute": s["end_minute"]} for s in member_shifts],
                allocations=[{"airport_code": a["airport_code"], "task_name": a["task_name"], "assignment_date": a["assignment_date"], "start_minute": a["start_minute"], "end_minute": a["end_minute"]} for a in airport_allocations],
                overlapping_allocations=sorted(set(overlapping)),
                qualifications=[],
                missing_information=missing_staff_information,
                evidence=[_evidence(
                    "staff_database",
                    "local_operational_database",
                    fresh=None,
                    provenance={
                        "staff_id": staff_id,
                        "airport_code": member.get("airport_code") or airport,
                        "record_created_at": member.get("created_at"),
                        "shift_dates": sorted({
                            str(shift.get("shift_date"))
                            for shift in member_shifts
                            if shift.get("shift_date")
                        }),
                        "assignment_dates": sorted({
                            str(allocation.get("assignment_date"))
                            for allocation in member_allocations
                            if allocation.get("assignment_date")
                        }),
                    },
                )],
            ))
            if overlapping:
                conflict_id = "staff-" + hashlib.sha256(
                    f"{airport}|{staff_id}|{','.join(overlapping)}".encode()
                ).hexdigest()[:16]
                conflicts.append(ResourceConflict(
                    conflict_id=conflict_id,
                    airport_code=airport,
                    resource_type="staff",
                    resource_id=staff_id,
                    affected_flights=[f.flight_number for f in flights if f.flight_number],
                    status="CONFIRMED",
                    severity="high",
                    description=f"Overlapping staff allocations are recorded for {staff_id}.",
                    evidence=[_evidence("staff_assignments", "database", provenance={"overlaps": overlapping})],
                    missing_information=["Whether a rest or work-hour exemption applies."],
                ))
                recommendations.append(ResourceRecommendation(
                    recommendation_id="review-" + conflict_id,
                    airport_code=airport,
                    affected_resource=staff_id,
                    issue_description=f"Recorded staff allocations overlap for {staff_id}.",
                    operational_implication="The local schedule contains an overlap; actual staff availability and approved exceptions are not verified.",
                    severity="high",
                    recommended_advisory_action="Ask authorized ground-operations personnel to review the recorded assignments and confirm coverage.",
                    evidence=[_evidence(
                        "staff_assignments",
                        "local_operational_database",
                        fresh=None,
                        provenance={"staff_id": staff_id, "overlaps": overlapping},
                    )],
                    missing_information=["Whether a rest or work-hour exemption applies."],
                    constraints=["No staff allocation is changed automatically.", "Human review required."],
                    requires_human_review=True,
                ))
        unknown_resource_conditions.append({
            "resource_type": "staff",
            "resource_id": "staff_schedule",
            "status": "UNVERIFIED",
            "reason": "Local staff roster and shift records do not verify current attendance or availability.",
        })
        staff_evidence = [
            evidence
            for member in staff_assessments
            for evidence in member.evidence
        ]
        recommendations.append(ResourceRecommendation(
            recommendation_id="staff-verification-" + hashlib.sha256(
                f"{airport}|{len(staff_assessments)}".encode()
            ).hexdigest()[:16],
            airport_code=airport,
            issue_description=(
                f"Local roster and shift evidence is recorded for {len(staff)} staff members."
            ),
            operational_implication="Database schedules do not confirm current attendance, qualification, or operational availability.",
            severity="low",
            recommended_advisory_action="Have authorized ground-operations personnel verify current staffing and shift coverage.",
            evidence=staff_evidence,
            missing_information=["Current attendance and availability are not verified by the local staff database."],
            constraints=["No staff availability is inferred.", "Human review required."],
            requires_human_review=True,
        ))

    permission_assessments: list[PermissionAssessment] = []
    permission_flights = [f for f in flights if f.flight_number]
    permission_records = get_latest_permission_records([
        flight.flight_number for flight in permission_flights
        if flight.flight_number
    ])
    if not permission_flights and not permission_request_id:
        permission_assessments.append(PermissionAssessment(
            resource_type="flight_operation",
            status="unavailable",
            missing_information=["No flight-specific permission context was available."],
        ))
    for flight in permission_flights:
        record = permission_records.get(flight.flight_number or "")
        status = str(record["status"]).lower() if record else "missing"
        if status not in {"pending", "approved", "rejected", "missing"}:
            status = "unavailable"
        permission_assessments.append(PermissionAssessment(
            resource_type="flight_operation",
            flight_number=flight.flight_number,
            operation=record.get("requested_action") if record else None,
            request_id=record.get("request_id") if record else permission_request_id,
            status=status,
            stale=False,
            requires_human_review=status != "approved",
            evidence=[_evidence("permission_requests", "database", fresh=True, provenance={"flight": flight.flight_number})] if record else [],
            missing_information=[] if record else ["No applicable permission request was found."],
        ))

    snapshot_freshness = {
        "snapshot_status": context.snapshot_status,
        **context.data_freshness,
    } if context else {}
    forecasts = forecast_resource_demand(
        flights,
        airport,
        now=now,
        horizon_minutes=forecast_horizon_minutes,
        bucket_minutes=forecast_bucket_minutes,
        source_freshness=snapshot_freshness,
    )

    unassigned_gate_assessments = [
        gate for gate in gate_assessments if not gate.assigned_gate
    ]
    if unassigned_gate_assessments:
        affected_flights = [
            gate.flight_number or gate.flight_instance_id or "Unidentified flight"
            for gate in unassigned_gate_assessments
        ]
        recommendations.append(ResourceRecommendation(
            recommendation_id="gate-assignment-review-" + hashlib.sha256(
                f"{airport}|{','.join(affected_flights)}".encode()
            ).hexdigest()[:16],
            airport_code=airport,
            affected_flights=affected_flights,
            issue_description=(
                f"Gate assignments were not reported for "
                f"{len(unassigned_gate_assessments)} assessed flight reports."
            ),
            operational_implication="Unreported assignments leave the snapshot incomplete for gate coordination; no gate availability is inferred.",
            severity="low",
            recommended_advisory_action="Ask authorized airport personnel to verify and record the local gate assignment for these flights.",
            evidence=[_evidence(
                "normalized_flight_snapshot",
                "reported_gate_assignment_coverage",
                fresh=(
                    None if snapshot_freshness.get("stale") is None
                    else not snapshot_freshness.get("stale")
                ),
                synthetic=str(mode_value or "").lower() == "synthetic",
                provenance={
                    "airport_code": airport,
                    "assessed_flight_reports": len(gate_assessments),
                    "reported_gate_assignments": len(gate_assessments) - len(unassigned_gate_assessments),
                    "unreported_gate_assignments": len(unassigned_gate_assessments),
                },
            )],
            missing_information=["A valid local-side gate assignment is absent from the flight report."],
            constraints=["No gate assignment is inferred.", "Human review required."],
            requires_human_review=True,
        ))

    positive_forecasts = [
        forecast for forecast in forecasts
        if forecast.demand_status in {"available", "partial"}
        and (forecast.arrival_count + forecast.departure_count) > 0
    ]
    if positive_forecasts:
        peak_forecast = max(
            positive_forecasts,
            key=lambda forecast: (
                forecast.gate_demand,
                forecast.arrival_count + forecast.departure_count,
            ),
        )
        recommendations.append(ResourceRecommendation(
            recommendation_id="movement-demand-review-" + hashlib.sha256(
                f"{airport}|{peak_forecast.bucket_start}".encode()
            ).hexdigest()[:16],
            airport_code=airport,
            issue_description=(
                f"Snapshot-derived movement demand peaks during "
                f"{peak_forecast.bucket_start}–{peak_forecast.bucket_end} UTC "
                f"({peak_forecast.arrival_count} arrivals, "
                f"{peak_forecast.departure_count} departures)."
            ),
            operational_implication="Concentrated flight demand may require coordination; this forecast does not establish resource capacity or a shortage.",
            severity="low",
            recommended_advisory_action="Review the peak period with authorized gate and ground-operations personnel against current local plans.",
            evidence=[_evidence(
                "resource_demand_forecast",
                "derived_from_flight_snapshot",
                fresh=(
                    None if snapshot_freshness.get("stale") is None
                    else not snapshot_freshness.get("stale")
                ),
                synthetic=str(mode_value or "").lower() == "synthetic",
                provenance={
                    "bucket_start": peak_forecast.bucket_start,
                    "bucket_end": peak_forecast.bucket_end,
                    "arrival_count": peak_forecast.arrival_count,
                    "departure_count": peak_forecast.departure_count,
                    "gate_demand": peak_forecast.gate_demand,
                    "demand_basis": peak_forecast.demand_basis,
                    "forecast_scope": peak_forecast.forecast_scope,
                },
            )],
            constraints=["Forecast demand is not verified capacity.", "Human review required."],
            requires_human_review=True,
        ))

    physical_runways = [
        runway for runway in runway_assessments if runway.infrastructure_listed
    ]
    verified_runways = [
        runway for runway in runway_assessments if runway.verified
    ]
    if physical_runways and len(verified_runways) < len(physical_runways):
        recommendations.append(ResourceRecommendation(
            recommendation_id="runway-verification-" + hashlib.sha256(
                f"{airport}|{','.join(runway.runway_code for runway in physical_runways)}".encode()
            ).hexdigest()[:16],
            airport_code=airport,
            issue_description=(
                f"Operational status is unverified for "
                f"{len(physical_runways) - len(verified_runways)} of "
                f"{len(physical_runways)} identified runways."
            ),
            operational_implication="Physical runway identifiers do not establish current operational status or clearance.",
            severity="low",
            recommended_advisory_action="Obtain and verify current runway status through authorized airport operational channels.",
            evidence=[_evidence(
                "airport_runway_registry",
                "static_infrastructure",
                fresh=False,
                provenance={
                    "airport_code": airport,
                    "identified_runways": [runway.runway_code for runway in physical_runways],
                    "verified_runways": [runway.runway_code for runway in verified_runways],
                },
            )],
            missing_information=["No authoritative verified operational runway status is available."],
            constraints=["Static infrastructure is not operational clearance.", "Human review required."],
            requires_human_review=True,
        ))
    elif not physical_runways:
        recommendations.append(ResourceRecommendation(
            recommendation_id="runway-infrastructure-review-" + hashlib.sha256(
                f"{airport}|no-runway-identifiers".encode()
            ).hexdigest()[:16],
            airport_code=airport,
            issue_description="No physical runway identifiers are available from the airport registry.",
            operational_implication="The assessment cannot describe runway infrastructure or operational status from the available registry evidence.",
            severity="low",
            recommended_advisory_action="Verify the airport's runway infrastructure record with an authorized airport data source.",
            evidence=[_evidence(
                "airport_runway_registry",
                "static_infrastructure",
                fresh=False,
                provenance={"airport_code": airport},
            )],
            missing_information=["The airport registry returned no runway identifiers."],
            constraints=["No runway absence or operational status is inferred.", "Human review required."],
            requires_human_review=True,
        ))

    if snapshot_freshness.get("stale") is True:
        recommendations.append(ResourceRecommendation(
            recommendation_id="stale-snapshot-review-" + hashlib.sha256(
                f"{airport}|{snapshot_freshness.get('provider_retrieved_at')}".encode()
            ).hexdigest()[:16],
            airport_code=airport,
            issue_description="The flight snapshot is stale.",
            operational_implication="Current airport movements may differ from the cached snapshot.",
            severity="medium",
            recommended_advisory_action="Have authorized personnel verify current flight and resource information before operational use.",
            evidence=[_evidence(
                "cirium_airport_snapshot",
                "cached_snapshot",
                fresh=False,
                provenance={
                    "airport_code": airport,
                    "provider_retrieved_at": snapshot_freshness.get("provider_retrieved_at"),
                    "snapshot_status": snapshot_freshness.get("snapshot_status"),
                },
            )],
            constraints=["No automatic provider refresh.", "Human review required."],
            requires_human_review=True,
        ))

    shortages: list[dict[str, Any]] = []
    for runway in runway_assessments:
        if runway.status == "UNAVAILABLE" and runway.verified:
            shortages.append({"resource_type": "runway", "resource_id": runway.runway_code, "status": "CONFIRMED_UNAVAILABLE", "review_required": True})
    if not gate_inventory:
        unknown_resource_conditions.append({"resource_type":"gate","resource_id":"inventory","status":"UNKNOWN","reason":"No gate inventory is established."})

    if unknown_resource_conditions:
        resource_types = sorted({
            str(item.get("resource_type") or "resource")
            for item in unknown_resource_conditions
        })
        gap_key = f"{airport}|{','.join(resource_types)}"
        recommendations.append(ResourceRecommendation(
            recommendation_id="evidence-gap-" + hashlib.sha256(
                gap_key.encode()
            ).hexdigest()[:16],
            airport_code=airport,
            issue_description=(
                "Evidence gaps remain across "
                f"{', '.join(resource_types)} resource categories."
            ),
            operational_implication="Missing or unverified evidence prevents conclusions about current resource availability.",
            severity="low",
            recommended_advisory_action=(
                "Ask authorized airport personnel to verify current resource "
                "status before making operational decisions."
            ),
            evidence=[_evidence(
                "resource_assessment",
                "evidence_gap",
                fresh=False,
                provenance={"resource_types": resource_types},
            )],
            missing_information=sorted({
                str(item.get("reason"))
                for item in unknown_resource_conditions
                if item.get("reason")
            }),
            constraints=[
                "Advisory only.",
                "No resource availability or shortage is inferred.",
                "Human review required.",
            ],
            requires_human_review=True,
        ))

    optimization_results = []
    for gate_assessment in gate_assessments:
        timestamp = flight_times.get(gate_assessment.flight_instance_id)
        start = timestamp.hour * 60 + timestamp.minute if timestamp else 0
        optimization_results.append(optimize_gate_candidates(
            airport,
            gate_assessment.flight_number or "",
            gate_assessment.assigned_gate,
            gate_inventory,
            gate_records,
            start_minute=start,
            end_minute=min(1440, start + 60),
        ))

    missing = []
    if context is None:
        missing.append("Analysis Agent resource_context is missing or unavailable.")
    if not flights:
        missing.append("No normalized flight instances were available to the Resource Agent.")
    if not gate_inventory:
        missing.append("No gate inventory is established.")
    if not runway_records:
        missing.append("No manual runway operational status is recorded.")
    if not staff:
        missing.append("No airport-assigned staff records are available.")

    assessment_status = "failed" if analysis_result is not None and analysis_result.get("status") == "failed" else ("complete" if not missing else "partial")
    if not gate_assessments and not runway_assessments and not staff_assessments:
        assessment_status = "unavailable"

    data_sources = ["local_resource_database"]
    if context:
        data_sources.append(context.data_source)

    affected_flight_numbers = {
        str(match.get("flight_number") or "").strip().upper()
        for match in (research_result or {}).get("affected_flight_matches", [])
        if isinstance(match, dict) and match.get("flight_number")
    } if isinstance(research_result, dict) else set()

    def status_counts(items, status_for):
        return dict(sorted(Counter(status_for(item) for item in items).items()))

    def gate_status(gate):
        return gate.status.lower()

    def scoped_counts(flight_number=None):
        gate_rows = [
            item for item in gate_assessments
            if flight_number is None or item.flight_number == flight_number
        ]
        permission_rows = [
            item for item in permission_assessments
            if flight_number is None or item.flight_number == flight_number
        ]
        return {
            "gate": status_counts(gate_rows, gate_status),
            "gate_assignment": status_counts(
                gate_rows,
                lambda item: "reported" if item.assigned_gate else "missing",
            ),
            "runway": status_counts(
                runway_assessments if flight_number is None else [],
                lambda item: item.status.lower(),
            ),
            "staff": status_counts(
                staff_assessments if flight_number is None else [],
                lambda item: item.status.lower(),
            ),
            "permission": status_counts(
                permission_rows,
                lambda item: item.status.lower(),
            ),
        }

    related_conflicts = [
        item for item in conflicts
        if affected_flight_numbers.intersection(item.affected_flights)
    ]

    return ResourceAgentResult(
        workflow_or_analysis_id=workflow_id,
        airport_code=airport,
        assessment_timestamp=now.isoformat(),
        assessment_status=assessment_status,
        data_mode=(research_result or {}).get("data_mode", "unknown") if isinstance(research_result, dict) else "unknown",
        data_sources=sorted(set(value for value in data_sources if value)),
        data_freshness=snapshot_freshness,
        snapshot_fingerprint=context.snapshot_fingerprint if context else None,
        flight_coverage={
            "available": len(flights),
            "records_received": int(
                airport_summary.get(
                    "total_flight_instances_received",
                    len(context.flight_instances) if context else 0,
                )
            ),
            "assessed": len(flights),
            "excluded": max(
                0,
                int(airport_summary.get(
                    "total_flight_instances_received",
                    len(context.flight_instances) if context else 0,
                )) - len(flights) - int(airport_summary.get("not_processed", 0)),
            ),
            "duplicates_removed": int(
                airport_summary.get("duplicates_removed", 0)
            ),
            "malformed_rows": int(
                airport_summary.get("malformed_rows", 0)
            ),
            "unprocessed": int(
                airport_summary.get("not_processed", 0)
            ),
            "flight_instances_assessed": len(flights),
            "flight_numbers_assessed": len({
                flight.flight_number for flight in flights if flight.flight_number
            }),
            "bounded": not bool(airport_summary)
            or bool(airport_summary.get("not_processed", 0)),
        },
        resource_coverage={
            "gate_records": len(gate_records),
            "gate_inventory_ids": len(gate_inventory),
            "gate_assignments_reported": sum(
                1 for gate in gate_assessments if gate.assigned_gate
            ),
            "gate_assignments_missing": sum(
                1 for gate in gate_assessments if not gate.assigned_gate
            ),
            "gate_assignment_coverage_percentage": (
                round(
                    100 * sum(1 for gate in gate_assessments if gate.assigned_gate)
                    / len(gate_assessments),
                    1,
                )
                if gate_assessments else None
            ),
            "runway_records": len(runway_records),
            "runway_identifiers": len(runway_assessments),
            "physical_runways": len(physical_runways),
            "verified_operational_runways": len(verified_runways),
            "staff_records": len(staff),
            "staff_with_shift_evidence": sum(
                1 for member in staff
                if shifts_by_staff.get(str(member["staff_id"]))
            ),
            "staff_availability_verified": sum(
                1 for member in staff_assessments if member.verified
            ),
        },
        resource_summary={
            "airport_wide": scoped_counts(),
            "affected_flights": {
                flight_number: scoped_counts(flight_number)
                for flight_number in sorted(affected_flight_numbers)
            },
            "related_conflicts": len(related_conflicts),
            "airport_wide_conflicts": len(conflicts),
        },
        gate_assessments=gate_assessments,
        runway_assessments=runway_assessments,
        staff_assessments=staff_assessments,
        permission_assessments=permission_assessments,
        demand_forecasts=forecasts,
        conflicts=conflicts,
        shortages=shortages,
        confirmed_conflicts=sum(
            1 for conflict in conflicts if conflict.status == "CONFIRMED"
        ),
        potential_conflicts=sum(
            1 for conflict in conflicts if conflict.status == "POTENTIAL"
        ),
        confirmed_shortages=len(shortages),
        unknown_resource_conditions=unknown_resource_conditions,
        missing_evidence_count=len(set(missing)),
        optimization_results=optimization_results,
        advisory_recommendations=recommendations,
        missing_information=sorted(set(missing)),
        assumptions=[
            "Gate occupancy assumptions are not actual reservations.",
            "Runway manual statuses are not operational clearance.",
            "No staff are allocated automatically.",
            "ML timing predictions are not added to provider estimates.",
        ],
        warnings=["Resource inventory may be incomplete.", "Unknown availability must not be interpreted as zero or confirmed availability."],
        human_review_requirements=["Authorize all resource review and proposals through the existing human approval workflow."],
    )
