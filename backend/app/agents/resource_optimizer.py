from __future__ import annotations

from typing import Any

from app.agents.resource_schemas import ResourceOptimizationResult


def optimize_gate_candidates(
    airport_code: str,
    flight_number: str,
    assigned_gate: str | None,
    candidate_gates: list[str],
    gate_records: list[dict[str, Any]],
    *,
    start_minute: int,
    end_minute: int,
) -> ResourceOptimizationResult:
    known = sorted({str(gate).strip().upper() for gate in candidate_gates if str(gate).strip()})
    feasible: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for gate in known:
        reasons: list[str] = []
        if gate == (assigned_gate or "").strip().upper():
            reasons.append("This is the existing assigned gate; no unnecessary reassignment is preferred.")
        conflicts = [
            str(row["flight_number"])
            for row in gate_records
            if str(row.get("gate_id") or "").strip().upper() == gate
            and str(row.get("flight_number") or "").strip().upper() != flight_number.strip().upper()
            and start_minute < int(row["end_minute"]) 
            and int(row["start_minute"]) < end_minute
        ]
        if conflicts:
            reasons.append("Verified or recorded interval overlap.")
        if reasons and gate != (assigned_gate or "").strip().upper():
            rejected.append({"candidate": gate, "reasons": reasons, "conflicting_flights": conflicts})
        elif not conflicts:
            score = 100 if gate == (assigned_gate or "").strip().upper() else 80
            feasible.append({"candidate": gate, "objective_score": score, "constraint_evidence": "No overlapping gate assignment record was found."})

    feasible.sort(key=lambda item: (-item["objective_score"], item["candidate"]))
    recommended = feasible[0]["candidate"] if feasible else None
    status = "FEASIBLE" if recommended else ("UNKNOWN" if not known else "INFEASIBLE")
    return ResourceOptimizationResult(
        optimization_status=status,
        optimization_method="Deterministic interval filtering and weighted candidate ranking",
        recommended_candidate=recommended,
        feasible_candidates=feasible,
        rejected_candidates=rejected,
        hard_constraints=[
            "Airport scope",
            "Known authorized gate inventory",
            "Assignment interval non-overlap",
            "No automatic reassignment",
        ],
        soft_objectives=[
            "Prefer the existing gate",
            "Reduce avoidable contention",
        ],
        unresolved_constraints=[] if known else ["Known gate inventory is unavailable."],
        assumptions=["Gate inventory is limited to recorded gate IDs; absence of inventory is not availability."],
        requires_human_review=True,
    )
