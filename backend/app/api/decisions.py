from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from datetime import date, datetime, timezone
from threading import Lock
from typing import Literal
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from app.agents.action_schemas import ActionProposal
from app.agents.decision_agent import (
    DecisionRuleConfig,
    evidence_is_stale,
)
from app.agents.decision_schemas import DecisionAnalysisReport, DecisionRecommendation
from app.agents.safety_validator import validate_action
from app.agents.workflow import build_airport_workflow
from app.config import settings as app_settings
from app.core.dependencies import get_current_user
from app.core.permissions import require_roles
from app.database.connection import get_db_connection
from app.research_agent.config import settings as research_settings
from app.research_agent.tools import airport_lookup
from app.tools.weather_data_tool import get_weather_data
from app.api import airport_board


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/decisions", tags=["AI Decisions"])
_analysis_locks: dict[str, Lock] = {}
_analysis_locks_guard = Lock()


def _analysis_lock_for(key: str) -> Lock:
    with _analysis_locks_guard:
        return _analysis_locks.setdefault(key, Lock())


class DecisionAnalysisRequest(BaseModel):
    airport_code: str = Field(min_length=3, max_length=4)

    @field_validator("airport_code", mode="before")
    @classmethod
    def normalize_airport_code(cls, value):
        if not isinstance(value, str):
            raise ValueError("airport_code must be a string.")
        code = value.strip().upper()
        if not code.isascii() or not code.isalpha() or len(code) not in (3, 4):
            raise ValueError("airport_code must be a 3- or 4-letter IATA/ICAO code.")
        return code


def _read_local_data(airport: str) -> dict:
    connection = None
    try:
        connection = get_db_connection()
        rows = connection.execute(
            """
            SELECT id, flight_number, origin_code, destination_code,
                   scheduled_departure, estimated_departure, actual_departure,
                   scheduled_arrival, estimated_arrival, actual_arrival,
                   status, delay_minutes, gate, terminal, risk_score, updated_at
            FROM flights
            WHERE UPPER(origin_code) = ? OR UPPER(destination_code) = ?
            ORDER BY updated_at DESC
            LIMIT 200
            """,
            (airport, airport),
        ).fetchall()
        flights = [dict(row) for row in rows]
        dependencies = []
        if flights:
            ids = [row["id"] for row in flights]
            placeholders = ",".join("?" for _ in ids)
            dependencies = [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT id, flight_id, dependent_flight_id, dependency_type,
                           minimum_turnaround_minutes
                    FROM flight_dependencies
                    WHERE flight_id IN ({placeholders})
                       OR dependent_flight_id IN ({placeholders})
                    LIMIT 200
                    """,
                    (*ids, *ids),
                ).fetchall()
            ]
        return {
            "available": True,
            "flights": flights,
            "dependencies": dependencies,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "source": "local_sqlite",
        }
    except sqlite3.Error as exc:
        logger.info("Local operational records unavailable: %s", type(exc).__name__)
        return {
            "available": False,
            "error": type(exc).__name__,
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "source": "local_sqlite",
        }
    finally:
        if connection is not None:
            connection.close()


def _snapshot_fingerprint(airport: str, user_id: str, snapshot: dict) -> str:
    rows = []
    snapshot_rows = snapshot.get("rows")
    for row in snapshot_rows if isinstance(snapshot_rows, list) else []:
        if not isinstance(row, dict):
            rows.append({"invalid_row": row})
            continue
        operational = row.get("operational_data") or {}
        rows.append({
            "flight_id": row.get("flight_id"),
            "direction": row.get("direction"),
            "operational_data": operational,
        })
    sources = snapshot.get("sources")
    stable_sources = sorted(
        (
            str(source.get("provider") or "").lower(),
            str(source.get("data_type") or "").lower(),
        )
        for source in sources
        if isinstance(source, dict)
    ) if isinstance(sources, list) else []
    snapshot_status = snapshot.get("snapshot_status")
    if snapshot_status in {"LIVE", "FRESH_CACHED", "SYNTHETIC_CACHED"}:
        snapshot_status = "CURRENT"
    errors = sorted(
        (
            str(error.get("code") or ""),
            str(error.get("message") or ""),
        )
        for error in snapshot.get("errors", [])
        if isinstance(error, dict)
    ) if isinstance(snapshot.get("errors"), list) else []
    material = {
        "airport": airport,
        "user_id": user_id,
        "data_mode": snapshot.get("data_mode"),
        "snapshot_status": snapshot_status,
        "stale": snapshot.get("stale") is True or snapshot.get("snapshot_status") == "STALE_CACHED",
        "errors": errors,
        "sources": stable_sources,
        "rows": rows,
        "weather": {
            key: (snapshot.get("weather") or {}).get(key)
            for key in ("airport_code", "observation_time", "wind_gusts_kmh", "visibility_m", "precipitation_mm")
        },
        "local_data": {
            "available": (snapshot.get("local_data") or {}).get("available"),
            "flights": (snapshot.get("local_data") or {}).get("flights", []),
            "dependencies": (snapshot.get("local_data") or {}).get("dependencies", []),
        },
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _recommendation_fingerprint(
    airport: str,
    finding,
    recommendation: DecisionRecommendation,
) -> str:
    evidence = [
        {
            "provider": item.provider,
            "observed_at": item.observed_at,
            "stale": item.stale,
            "facts": item.facts,
            "limitations": item.limitations,
        }
        for item in finding.evidence
    ]
    material = {
        "airport": airport,
        "finding_id": finding.finding_id,
        "rule_id": finding.rule_id,
        "rule_version": finding.rule_version,
        "evidence": evidence,
        "affected_flights": sorted(
            flight.strip().upper() for flight in recommendation.affected_flights
        ),
        "decision_title": " ".join(recommendation.decision_title.casefold().split()),
        "proposed_action": " ".join(recommendation.proposed_action.casefold().split()),
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _proposal_action_id(fingerprint: str, collision_index: int = 0) -> str:
    suffix = f":{collision_index}" if collision_index else ""
    return str(uuid5(NAMESPACE_URL, f"aoce-proposal:{fingerprint}{suffix}"))


def _decision_analysis_mode(snapshot: dict, findings: list[dict]) -> str:
    has_fresh_evidence = any(
        not evidence.get("stale", False)
        for finding in findings
        for evidence in finding.get("evidence", [])
    )
    has_stale_evidence = any(
        evidence.get("stale", False)
        for finding in findings
        for evidence in finding.get("evidence", [])
    )
    if snapshot.get("snapshot_status") == "STALE_CACHED":
        return "mixed" if has_fresh_evidence else "retrospective"
    if has_fresh_evidence and has_stale_evidence:
        return "mixed"
    return "retrospective" if has_stale_evidence else "current"


def _load_report(row) -> DecisionAnalysisReport:
    try:
        return DecisionAnalysisReport.model_validate_json(row["planning_result"])
    except (TypeError, ValueError) as exc:
        logger.exception("Stored decision analysis report is invalid.")
        raise HTTPException(status_code=500, detail="Stored decision analysis is invalid.") from exc


def _get_analysis_row(analysis_id: str, user: dict):
    connection = get_db_connection()
    try:
        row = connection.execute(
            """
            SELECT workflow_id, requested_by, status, planning_result,
                   research_result, rule_results, created_at, updated_at
            FROM workflows
            WHERE workflow_id = ?
              AND workflow_type = 'operational_decision_analysis'
              AND (requested_by = ? OR ? = 'admin')
            """,
            (analysis_id, user["user_id"], user["role"]),
        ).fetchone()
        return row
    finally:
        connection.close()


def _analysis_with_actions(row) -> dict:
    report = _load_report(row).model_dump(mode="json")
    recommendation_ids = list(dict.fromkeys(
        item["decision_id"]
        for item in report["recommendations"]
        if item.get("decision_id")
    ))
    action_filter = "workflow_id = ?"
    action_parameters = [row["workflow_id"]]
    if recommendation_ids:
        placeholders = ",".join("?" for _ in recommendation_ids)
        action_filter += f" OR action_id IN ({placeholders})"
        action_parameters.extend(recommendation_ids)
    connection = get_db_connection()
    try:
        actions = connection.execute(
            f"""
            SELECT action_id, action_type, description, target_flight,
                   validation_status, approval_status, execution_status,
                   proposed_by, reviewed_by, review_comment, version, created_at,
                   updated_at
            FROM action_proposals
            WHERE {action_filter}
            ORDER BY created_at, action_id
            """,
            action_parameters,
        ).fetchall()
        statuses = {item["action_id"]: dict(item) for item in actions}
    finally:
        connection.close()
    for recommendation in report["recommendations"]:
        action = statuses.get(recommendation["decision_id"])
        if action:
            recommendation["approval_status"] = action["approval_status"]
            recommendation["validation_status"] = action["validation_status"]
            recommendation["reviewed_by"] = action["reviewed_by"]
            recommendation["review_comment"] = action["review_comment"]
            recommendation["version"] = action["version"]
            recommendation["updated_at"] = action["updated_at"]
        else:
            recommendation["approval_status"] = "not_submitted"
    report["workflow_status"] = row["status"]
    report["created_at"] = row["created_at"]
    report["updated_at"] = row["updated_at"]
    report["actions"] = list(statuses.values())
    return report


def _persist_report(
    report: DecisionAnalysisReport,
    *,
    user: dict,
    research_result: dict,
    workflow_status: str,
) -> None:
    connection = get_db_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT workflow_id FROM workflows WHERE workflow_id = ?",
            (report.workflow_id,),
        ).fetchone()
        if existing:
            connection.commit()
            return
        connection.execute(
            """
            INSERT INTO workflows (
                workflow_id, workflow_type, status, requested_by, input_data,
                decision, planning_result, research_result, rule_results
            )
            VALUES (?, 'operational_decision_analysis', ?, ?, ?, NULL, ?, ?, ?)
            """,
            (
                report.workflow_id,
                workflow_status,
                user["user_id"],
                json.dumps({
                    "airport": report.airport,
                    "analysis_kind": "airport_snapshot",
                    "disruption": (
                        "Synthetic test scenario: cached airport snapshot analysis; "
                        "not a verified live incident."
                        if report.data_mode == "synthetic"
                        else "Cached airport snapshot analysis."
                    ),
                }),
                report.model_dump_json(),
                json.dumps(research_result),
                json.dumps([finding.model_dump(mode="json") for finding in report.findings]),
            ),
        )

        for recommendation in report.recommendations:
            finding = next(
                item for item in report.findings
                if item.finding_id == recommendation.finding_id
            )
            target_flight = recommendation.affected_flights[0] if recommendation.affected_flights else None
            if target_flight:
                action = ActionProposal(
                    action_type="recommend_flight_review",
                    description=(recommendation.decision_title + ": " + recommendation.proposed_action)[:500],
                    target_flight=target_flight,
                    payload={
                        "reason": (
                            f"{finding.rule_id}; evidence: "
                            + ", ".join(recommendation.evidence_refs[:5])
                        )[:500],
                        "risk_level": (
                            "high" if recommendation.severity in {"high", "critical"}
                            else "medium" if recommendation.severity == "medium"
                            else "low"
                        ),
                    },
                )
            else:
                action = ActionProposal(
                    action_type="notify_operations_team",
                    description=(recommendation.decision_title + ": " + recommendation.proposed_action)[:500],
                    payload={
                        "team": app_settings.default_notification_team,
                        "message": (
                            f"Review {finding.rule_id} for airport {report.airport}; "
                            f"evidence: {', '.join(recommendation.evidence_refs[:5])}"
                        )[:500],
                    },
                )
            validation = validate_action(action)
            if not validation.is_valid:
                recommendation.approval_status = "not_submitted"
                report.errors.append({
                    "code": "PROPOSAL_VALIDATION_FAILED",
                    "message": f"Recommendation {recommendation.finding_id} failed action validation.",
                })
                continue
            fingerprint = _recommendation_fingerprint(report.airport, finding, recommendation)
            collision_index = 0
            while True:
                action_id = _proposal_action_id(fingerprint, collision_index)
                existing_action = connection.execute(
                    """
                    SELECT workflow_id, airport, action_type, description, target_flight
                    FROM action_proposals
                    WHERE action_id = ?
                    """,
                    (action_id,),
                ).fetchone()
                if existing_action is None:
                    connection.execute(
                        """
                        INSERT INTO action_proposals (
                            action_id, workflow_id, airport, action_type, description,
                            target_flight, payload, validation_status, approval_status,
                            execution_status, proposed_by
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'validated', 'pending', 'not_started', ?)
                        """,
                        (
                            action_id,
                            report.workflow_id,
                            report.airport,
                            action.action_type,
                            action.description,
                            action.target_flight,
                            json.dumps(action.payload),
                            user["user_id"],
                        ),
                    )
                    recommendation.decision_id = action_id
                    break

                if (
                    existing_action["airport"] == report.airport
                    and existing_action["action_type"] == action.action_type
                    and existing_action["description"] == action.description
                    and existing_action["target_flight"] == action.target_flight
                ):
                    recommendation.decision_id = action_id
                    recommendation.proposal_reused = (
                        existing_action["workflow_id"] != report.workflow_id
                    )
                    if recommendation.proposal_reused:
                        recommendation.reused_from_analysis_id = existing_action["workflow_id"]
                    break
                collision_index += 1

        connection.execute(
            "UPDATE workflows SET planning_result = ? WHERE workflow_id = ?",
            (report.model_dump_json(), report.workflow_id),
        )
        connection.execute(
            """
            INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details)
            VALUES (?, 'AI_DECISION_ANALYSIS_CREATED', 'decision_analysis', ?, ?)
            """,
            (
                user["user_id"],
                report.workflow_id,
                json.dumps({
                    "airport": report.airport,
                    "status": report.status,
                    "finding_count": len(report.findings),
                    "recommendation_count": len(report.recommendations),
                    "data_mode": report.data_mode,
                }),
            ),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    try:
        from app.services.memory_service import (
            save_automatic_memory,
            upsert_short_term_memory,
        )

        upsert_short_term_memory(
            workflow_id=report.workflow_id,
            user_id=user["user_id"],
            airport=report.airport,
            active_disruption=(
                f"{len(report.findings)} operational finding(s)"
                if report.findings
                else "Cirium snapshot analyzed"
            ),
            affected_flights=sorted(
                {
                    flight.strip().upper()
                    for finding in report.findings
                    for flight in finding.related_flights
                    if isinstance(flight, str) and flight.strip()
                }
            ),
            research_findings={
                "snapshot_status": getattr(report, "snapshot_status", None),
                "data_mode": getattr(report, "data_mode", None),
                "finding_count": len(report.findings),
                "decision_context": report.decision_context.model_dump(mode="json"),
            },
            planning_context=report.model_dump(mode="json"),
            agent_execution_state={
                "status": "completed",
                "stage": "decision_agent",
                "provider": "cirium",
                "analysis_status": report.decision_context.analysis_status,
                "historical_memory_status": report.decision_context.historical_memory_status,
            },
            generated_proposals=[
                recommendation.model_dump(mode="json")
                for recommendation in report.recommendations
            ],
            evidence_references=[
                ref
                for finding in report.findings
                for evidence in finding.evidence
                for ref in (evidence.evidence_id, evidence.source_id)
                if ref
            ],
            checkpoint_metadata={
                "mechanism": "workflow_state",
                "provider": "cirium",
                "persistent": False,
            },
        )

        for finding in report.findings:
            affected = sorted(
                flight.strip().upper()
                for flight in finding.related_flights
                if isinstance(flight, str) and flight.strip()
            )
            source_providers = list(dict.fromkeys(
                evidence.provider
                for evidence in finding.evidence
                if evidence.provider
            ))
            evidence_payload = [
                evidence.model_dump(mode="json")
                for evidence in finding.evidence
            ]
            save_automatic_memory(
                workflow_id=report.workflow_id,
                airport=report.airport,
                memory_type="incident",
                summary=f"{finding.rule_id}: {finding.explanation}"[:500],
                created_by=user["user_id"],
                deduplication_key=(
                    f"incident:cirium:{report.workflow_id}:{finding.finding_id}"
                ),
                evidence={
                    "source": "decision_agent",
                    "source_providers": source_providers,
                    "finding_id": finding.finding_id,
                    "rule_id": finding.rule_id,
                    "severity": finding.severity,
                    "affected_flights": affected,
                    "evidence": evidence_payload,
                    "analysis_predictions": [
                        prediction.model_dump(mode="json")
                        for recommendation in report.recommendations
                        if recommendation.finding_id == finding.finding_id
                        for prediction in recommendation.model_predictions
                    ],
                    "decision_context": report.decision_context.model_dump(mode="json"),
                    "confirmed_operational_event": False,
                    "advisory_only": True,
                },
                flight_instance_identity=affected[0] if len(affected) == 1 else None,
                source_freshness=(
                    "synthetic_test"
                    if report.data_mode == "synthetic"
                    else "cirium_cached"
                    if getattr(report, "snapshot_status", None) in {"STALE_CACHED", "PARTIAL"}
                    else (
                        "application_records"
                        if "local_sqlite" in source_providers
                        else "cirium"
                    )
                ),
            )

        for recommendation in report.recommendations:
            action_id = recommendation.decision_id
            if not action_id:
                continue
            affected = sorted(
                flight.strip().upper()
                for flight in recommendation.affected_flights
                if isinstance(flight, str) and flight.strip()
            )
            save_automatic_memory(
                workflow_id=report.workflow_id,
                airport=report.airport,
                memory_type="action",
                summary=(
                    f"{recommendation.decision_title}: "
                    f"{recommendation.proposed_action}"
                ),
                created_by=user["user_id"],
                deduplication_key=f"action:{action_id}",
                evidence={
                    "source": "decision_agent",
                    "finding_id": recommendation.finding_id,
                    "evidence_refs": recommendation.evidence_refs,
                    "approval_status": "pending",
                    "execution_status": "not_started",
                    "provider": "cirium",
                    "analysis_predictions": [
                        prediction.model_dump(mode="json")
                        for prediction in recommendation.model_predictions
                    ],
                    "decision_context": recommendation.decision_context.model_dump(
                        mode="json"
                    ),
                },
                action_id=action_id,
                proposal_id=action_id,
                flight_instance_identity=affected[0] if len(affected) == 1 else None,
                source_freshness=(
                    "synthetic_test"
                    if report.data_mode == "synthetic"
                    else "application_generated"
                ),
            )
    except Exception:
        logger.exception(
            "Cirium memory integration failed for decision workflow %s",
            report.workflow_id,
        )


def _run_airport_analysis(airport, user: dict, started: float) -> dict:
    try:
        board_snapshot = airport_board.board(airport.code, snapshot_only=True)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Airport board snapshot failed during decision analysis.")
        board_snapshot = {
            "rows": [],
            "sources": [],
            "errors": [{"code": "AIRPORT_BOARD_UNAVAILABLE", "message": "Cached airport-board data could not be retrieved."}],
            "data_mode": research_settings.DATA_MODE,
            "cache_status": "unknown",
        }

    try:
        weather = get_weather_data(airport.code)
    except Exception as exc:
        logger.exception("Weather data collection failed during decision analysis.")
        weather = {
            "success": False,
            "airport_code": airport.code,
            "reason": "Weather provider failed.",
            "cached": False,
            "stale": False,
        }
        board_snapshot.setdefault("errors", []).append({
            "code": "WEATHER_UNAVAILABLE",
            "message": "Weather provider failed; the analysis continues without weather evidence.",
        })

    local_data = _read_local_data(airport.code)
    if not local_data.get("available"):
        board_snapshot.setdefault("errors", []).append({
            "code": "LOCAL_DATABASE_UNAVAILABLE",
            "message": "Application-local flight or dependency records were unavailable.",
        })
    board_snapshot["infrastructure"] = {
        "runways": airport_lookup.airport_runways(airport),
        "status": "UNKNOWN",
    }
    snapshot = {
        **board_snapshot,
        "weather": weather,
        "local_data": local_data,
    }
    fingerprint = _snapshot_fingerprint(airport.code, user["user_id"], snapshot)
    workflow_id = str(uuid5(NAMESPACE_URL, f"aoce-decision:{fingerprint}"))

    existing = _get_analysis_row(workflow_id, user)
    if existing is not None:
        return _analysis_with_actions(existing)

    affected_flights = []
    snapshot_rows = snapshot.get("rows")
    if not isinstance(snapshot_rows, list):
        snapshot_rows = []
    for row in snapshot_rows:
        if not isinstance(row, dict):
            continue
        operational = row.get("operational_data")
        operational = operational if isinstance(operational, dict) else {}
        flight_number = operational.get("flight_number") or row.get("flight_id")
        if isinstance(flight_number, str) and flight_number.strip():
            affected_flights.append(flight_number.strip().upper())
    for row in (local_data.get("flights") or []):
        if isinstance(row, dict):
            flight_number = row.get("flight_number")
            if isinstance(flight_number, str) and flight_number.strip():
                affected_flights.append(flight_number.strip().upper())
    affected_flights = list(dict.fromkeys(affected_flights))
    affected_flight_numbers_received = len(affected_flights)
    affected_flight_numbers_unprocessed = 0

    historical_memory_status = "not_found"
    historical_memory_references = []
    short_term_memory_status = "not_found"
    short_term_memory_context = {}
    try:
        from app.services.memory_service import (
            get_short_term_memory,
            get_verified_memories,
        )

        memories = get_verified_memories(
            airport=airport.code,
            limit=5,
            disruption_terms=["delay", "disruption"],
            flight_number=affected_flights[0] if affected_flights else None,
        )
        historical_memory_references = [
            {
                "memory_id": memory["memory_id"],
                "memory_type": memory["memory_type"],
                "summary": memory["summary"],
                "verified_at": memory.get("verified_at"),
                "source_freshness": memory.get("source_freshness", "unknown"),
                "flight_instance_identity": memory.get("flight_instance_identity"),
            }
            for memory in memories
            if memory.get("verification_status") == "verified"
            and memory.get("record_class") != "synthetic_test"
        ]
        historical_memory_status = (
            "available" if historical_memory_references else "not_found"
        )
    except Exception:
        logger.exception(
            "Verified long-term memory retrieval failed for airport %s.",
            airport.code,
        )
        historical_memory_status = "unavailable"

    try:
        short_term_memory = get_short_term_memory(
            workflow_id, user["user_id"], airport.code
        )
        if short_term_memory:
            short_term_memory_status = "available"
            short_term_memory_context = {
                "context_id": short_term_memory.get("context_id"),
                "workflow_id": short_term_memory.get("workflow_id"),
                "active_disruption": short_term_memory.get("active_disruption"),
                "affected_flights": short_term_memory.get("affected_flights", []),
                "rule_result_count": len(
                    short_term_memory.get("rule_results") or []
                ),
                "proposal_count": len(
                    short_term_memory.get("generated_proposals") or []
                ),
                "expires_at": short_term_memory.get("expires_at"),
            }
    except Exception:
        logger.exception(
            "Short-term memory retrieval failed for workflow %s.",
            workflow_id,
        )
        short_term_memory_status = "unavailable"

    initial_state = {
        "workflow_id": workflow_id,
        "airport": airport.code,
        "disruption": "Operator-requested review of the cached airport operations snapshot.",
        "affected_flights": affected_flights,
        "requested_by": user["user_id"],
        "decision_snapshot": snapshot,
        "historical_memory_status": historical_memory_status,
        "historical_memory_references": historical_memory_references,
        "short_term_memory_status": short_term_memory_status,
        "short_term_memory_context": short_term_memory_context,
        "planning_result": {},
        "rule_results": [],
        "status": "running",
    }
    try:
        result = build_airport_workflow().invoke(initial_state)
    except Exception as exc:
        logger.exception("Decision analysis workflow failed for airport %s.", airport.code)
        raise HTTPException(
            status_code=502,
            detail=f"Decision analysis failed ({type(exc).__name__}); no decision was stored.",
        ) from exc

    analysis_status = result.get("decision_analysis_status", "INSUFFICIENT_EVIDENCE")
    if result.get("decision_errors") and analysis_status == "COMPLETED":
        analysis_status = "DEGRADED"
    elapsed_ms = int((time.monotonic() - started) * 1000)
    report = DecisionAnalysisReport(
        workflow_id=workflow_id,
        airport=airport.code,
        status=analysis_status,
        data_mode=snapshot.get("data_mode") if snapshot.get("data_mode") in {"live", "synthetic", "stale_cached"} else "unknown",
        cache_status=snapshot.get("cache_status", "unknown"),
        snapshot_status=snapshot.get("snapshot_status", "unknown"),
        analysis_mode=_decision_analysis_mode(snapshot, result.get("decision_findings", [])),
        provider_retrieved_at=snapshot.get("provider_retrieved_at"),
        cache_timestamp=snapshot.get("cache_timestamp"),
        evidence_age_seconds=snapshot.get("provider_age_seconds"),
        evaluated_at=result.get("decision_findings", [{}])[0].get("evaluated_at", datetime.now(timezone.utc).isoformat()) if result.get("decision_findings") else datetime.now(timezone.utc).isoformat(),
        sources=result.get("decision_sources", []),
        findings=result.get("decision_findings", []),
        rules_evaluated=result.get("decision_rules_evaluated", 0),
        diagnostics={
            **result.get("decision_diagnostics", {}),
            "airport_code": airport.code,
            "snapshot_rows_received": len(snapshot_rows) if isinstance(snapshot_rows, list) else 0,
            "affected_flight_numbers_received": affected_flight_numbers_received,
            "affected_flight_numbers_included": len(affected_flights),
            "affected_flight_numbers_unprocessed": affected_flight_numbers_unprocessed,
            "rules_evaluated": result.get("decision_rules_evaluated", 0),
            "findings_count": len(result.get("decision_findings", [])),
        },
        recommendations=[],
        analysis_result=result.get("analysis_result", {}),
        decision_context=result.get("decision_context", {}),
        missing_information=result.get("decision_missing_information", []),
        errors=result.get("decision_errors", []),
        model_status=result.get("decision_model_status", "not_run"),
        model_identifier=result.get("decision_model_identifier"),
        duration_ms=elapsed_ms,
    )
    if report.model_status.startswith("deterministic_fallback_") and report.findings:
        if report.model_status == "deterministic_fallback_finding_limit":
            report.errors.append({
                "code": "MODEL_INPUT_LIMIT",
                "message": "Finding count exceeded the configured Gemini input limit; deterministic recommendations are labeled as fallback.",
            })
        else:
            report.errors.append({
                "code": "MODEL_DEGRADED_MODE",
                "message": "Gemini was unavailable or returned invalid output; deterministic recommendations are labeled as fallback.",
            })
        report.status = "DEGRADED"
    finding_ids = {item.finding_id for item in report.findings}
    seen_recommendation_ids = set()
    findings_by_id = {item.finding_id: item for item in report.findings}
    for raw_recommendation in result.get("decision_recommendations", []):
        if raw_recommendation.get("finding_id") not in finding_ids:
            continue
        recommendation = DecisionRecommendation.model_validate(raw_recommendation)
        recommendation.decision_id = _proposal_action_id(
            _recommendation_fingerprint(
                airport.code,
                findings_by_id[recommendation.finding_id],
                recommendation,
            )
        )
        if recommendation.decision_id in seen_recommendation_ids:
            report.errors.append({
                "code": "DUPLICATE_RECOMMENDATION_SUPPRESSED",
                "message": f"An equivalent recommendation for {recommendation.finding_id} was suppressed.",
            })
            continue
        seen_recommendation_ids.add(recommendation.decision_id)
        report.recommendations.append(recommendation)
    report.diagnostics.findings_count = len(report.findings)
    report.diagnostics.recommendations_count = len(report.recommendations)
    if report.status == "INSUFFICIENT_EVIDENCE" and report.diagnostics.outcome not in {
        "PROVIDER_UNAVAILABLE",
        "INSUFFICIENT_EVIDENCE",
    }:
        report.diagnostics.outcome = "INSUFFICIENT_EVIDENCE"
        report.diagnostics.insufficient_evidence_reasons = (
            report.diagnostics.insufficient_evidence_reasons
            or report.missing_information
        )
    workflow_status = (
        "decision_analysis_insufficient_evidence"
        if report.status == "INSUFFICIENT_EVIDENCE"
        else "decision_analysis_completed_pending_review"
    )
    research_result = {
        "data_mode": report.data_mode,
        "sources": report.sources,
        "weather_provider": weather.get("source") if weather.get("success") else None,
        "weather_retrieved_at": weather.get("retrieved_at") if weather.get("success") else None,
        "local_database_available": local_data.get("available"),
        "opensky_requested": False,
        "cache_status": report.cache_status,
    }
    _persist_report(
        report,
        user=user,
        research_result=research_result,
        workflow_status=workflow_status,
    )
    row = _get_analysis_row(workflow_id, user)
    if row is None:
        raise HTTPException(status_code=500, detail="Decision analysis was not persisted.")
    return _analysis_with_actions(row)


@router.post("/analyze")
def analyze_operations(
    request: DecisionAnalysisRequest,
    user: dict = Depends(require_roles("admin", "operator")),
):
    try:
        started = time.monotonic()
        try:
            airport = airport_lookup.get_airport(request.airport_code)
        except airport_lookup.AirportNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Airport not found in the local registry.") from exc

        lock_key = f"{user['user_id']}:{airport.code}"
        with _analysis_lock_for(lock_key):
            return _run_airport_analysis(airport, user, started)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(
            "Unhandled Decision Agent request failure for airport %s.",
            request.airport_code,
        )
        raise HTTPException(
            status_code=500,
            detail={
                "code": "DECISION_ANALYSIS_FAILED",
                "message": "Decision analysis failed unexpectedly. Check the backend logs for details.",
            },
        ) from exc


def _visible_rows(user: dict, limit: int):
    connection = get_db_connection()
    try:
        return connection.execute(
            """
            SELECT workflow_id, requested_by, status, planning_result,
                   created_at, updated_at
            FROM workflows
            WHERE workflow_type = 'operational_decision_analysis'
              AND (requested_by = ? OR ? = 'admin')
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (user["user_id"], user["role"], limit),
        ).fetchall()
    finally:
        connection.close()


def _all_visible_analysis_rows(user: dict):
    connection = get_db_connection()
    try:
        return connection.execute(
            """
            SELECT workflow_id, requested_by, status, planning_result,
                   created_at, updated_at
            FROM workflows
            WHERE workflow_type = 'operational_decision_analysis'
              AND (requested_by = ? OR ? = 'admin')
            ORDER BY created_at DESC, rowid DESC
            """,
            (user["user_id"], user["role"]),
        ).fetchall()
    finally:
        connection.close()


def _aware_datetime(value) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _evidence_is_stale(evidence: dict, now: datetime, config: DecisionRuleConfig) -> bool:
    return evidence_is_stale(evidence, now, config)


def _queue_case_key(airport: str, recommendation: dict, finding: dict) -> str:
    evidence = finding.get("evidence") or []
    stable_evidence = []
    for item in evidence:
        if not isinstance(item, dict):
            continue
        stable_evidence.append({
            "provider": item.get("provider"),
            "observed_at": item.get("observed_at"),
            "facts": item.get("facts") or {},
        })
    material = {
        "airport": airport,
        "flights": sorted({
            str(flight).strip().upper()
            for flight in recommendation.get("affected_flights", [])
            if str(flight).strip()
        }),
        "issue_type": finding.get("category") or recommendation.get("operational_category"),
        "rule_id": finding.get("rule_id"),
        "evidence": sorted(
            stable_evidence,
            key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":"), default=str),
        ),
    }
    if not material["evidence"]:
        material["finding_id"] = finding.get("finding_id")
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _decision_queue_data(user: dict, now: datetime | None = None) -> tuple[list[dict], list[dict], dict]:
    now = now or datetime.now(timezone.utc)
    config = DecisionRuleConfig.from_environment()
    rows = _all_visible_analysis_rows(user)
    reports = []
    proposal_ids = set()
    for row in rows:
        report = _load_report(row).model_dump(mode="json")
        report["created_at"] = row["created_at"]
        report["updated_at"] = row["updated_at"]
        reports.append(report)
        proposal_ids.update(
            item.get("decision_id")
            for item in report.get("recommendations", [])
            if item.get("decision_id")
        )

    proposals_by_id = {}
    connection = get_db_connection()
    try:
        proposal_list = sorted(proposal_ids)
        for start in range(0, len(proposal_list), 400):
            batch = proposal_list[start:start + 400]
            placeholders = ",".join("?" for _ in batch)
            for row in connection.execute(
                f"""
                SELECT action_id, workflow_id, validation_status, approval_status,
                       execution_status, proposed_by, reviewed_by, review_comment,
                       version, created_at, updated_at
                FROM action_proposals
                WHERE action_id IN ({placeholders})
                """,
                batch,
            ).fetchall():
                proposals_by_id[row["action_id"]] = dict(row)
    finally:
        connection.close()

    grouped = {}
    for report in reports:
        findings = {
            item.get("finding_id"): item
            for item in report.get("findings", [])
        }
        for raw_recommendation in report.get("recommendations", []):
            recommendation = dict(raw_recommendation)
            finding = findings.get(recommendation.get("finding_id"), {})
            proposal_id = recommendation.get("decision_id")
            action = proposals_by_id.get(proposal_id)
            evidence = finding.get("evidence") or []
            stale = (
                report.get("analysis_mode") == "retrospective"
                or not evidence
                or any(_evidence_is_stale(item, now, config) for item in evidence)
            )
            status = (
                action.get("approval_status")
                if action
                else recommendation.get("approval_status", "not_submitted")
            )
            recommendation.update({
                "approval_status": status,
                "validation_status": action.get("validation_status") if action else "not_submitted",
                "execution_status": action.get("execution_status") if action else "not_started",
                "reviewed_by": action.get("reviewed_by") if action else None,
                "review_comment": action.get("review_comment") if action else None,
                "version": action.get("version") if action else None,
            })
            key = _queue_case_key(report["airport"], recommendation, finding)
            entry = {
                "analysis_id": report["workflow_id"],
                "analysis_at": report.get("created_at") or report.get("evaluated_at"),
                "recommendation": recommendation,
                "finding": finding,
                "stale": stale,
                "proposal": action,
            }
            grouped.setdefault(key, []).append(entry)

    severity_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    cases = []
    for key, entries in grouped.items():
        entries.sort(key=lambda item: item["analysis_at"] or "", reverse=True)
        latest = entries[0]
        recommendations = [
            {
                "analysis_id": item["analysis_id"],
                "analysis_at": item["analysis_at"],
                "recommendation": item["recommendation"],
                "finding": item["finding"],
                "stale": item["stale"],
            }
            for item in entries
        ]
        unique_proposals = {}
        for item in entries:
            recommendation = item["recommendation"]
            proposal_id = recommendation.get("decision_id")
            if not proposal_id or item["proposal"] is None:
                continue
            existing = unique_proposals.get(proposal_id)
            if existing is None or item["analysis_at"] > existing["analysis_at"]:
                unique_proposals[proposal_id] = {
                    "proposal_id": proposal_id,
                    "approval_status": recommendation["approval_status"],
                    "validation_status": recommendation["validation_status"],
                    "execution_status": recommendation["execution_status"],
                    "reviewed_by": recommendation["reviewed_by"],
                    "review_comment": recommendation["review_comment"],
                    "version": recommendation["version"],
                    "stale": item["stale"],
                    "analysis_at": item["analysis_at"],
                    "recommendation": recommendation,
                    "finding": item["finding"],
                }
        proposals = list(unique_proposals.values())
        fresh_pending = [
            item for item in proposals
            if item["approval_status"] == "pending" and not item["stale"]
        ]
        stale_pending = [
            item for item in proposals
            if item["approval_status"] == "pending" and item["stale"]
        ]
        statuses = {str(item["approval_status"]).lower() for item in proposals}
        severity = max(
            (item["recommendation"].get("severity", "low") for item in entries),
            key=lambda item: severity_rank.get(item, 0),
        )
        if fresh_pending:
            review_state = "PENDING"
        elif stale_pending:
            review_state = "NEEDS_REVALIDATION"
        elif statuses == {"approved"}:
            review_state = "APPROVED"
        elif statuses == {"rejected"}:
            review_state = "REJECTED"
        elif statuses:
            review_state = "MIXED"
        else:
            review_state = "NOT_SUBMITTED"
        active = bool(fresh_pending) or (
            not proposals and not any(item["stale"] for item in entries)
        )
        flights = sorted({
            str(flight).strip().upper()
            for item in entries
            for flight in item["recommendation"].get("affected_flights", [])
            if str(flight).strip()
        })
        analyses = sorted(
            {item["analysis_id"] for item in entries},
            key=lambda analysis_id: max(
                (item["analysis_at"] or "" for item in entries if item["analysis_id"] == analysis_id),
                default="",
            ),
            reverse=True,
        )
        evidence = []
        seen_evidence = set()
        alternatives = []
        proposed_actions = []
        for item in entries:
            recommendation = item["recommendation"]
            finding = item["finding"]
            for evidence_item in finding.get("evidence") or []:
                identity = json.dumps(
                    {
                        "provider": evidence_item.get("provider"),
                        "observed_at": evidence_item.get("observed_at"),
                        "facts": evidence_item.get("facts") or {},
                        "retrieved_at": evidence_item.get("retrieved_at"),
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                    default=str,
                )
                if identity not in seen_evidence:
                    evidence.append(evidence_item)
                    seen_evidence.add(identity)
            for alternative in recommendation.get("alternatives") or []:
                if alternative not in alternatives:
                    alternatives.append(alternative)
            action_text = recommendation.get("proposed_action")
            if action_text and action_text not in proposed_actions:
                proposed_actions.append(action_text)
        latest_recommendation = latest["recommendation"]
        latest_finding = latest["finding"]
        latest_times = [
            _aware_datetime(item.get("retrieved_at"))
            for item in evidence
            if _aware_datetime(item.get("retrieved_at")) is not None
        ]
        cases.append({
            "case_id": key,
            "airport": latest_recommendation["airport"],
            "title": latest_recommendation["decision_title"],
            "summary": latest_recommendation["problem_description"],
            "issue_type": latest_finding.get("category") or latest_recommendation.get("operational_category"),
            "rule_id": latest_finding.get("rule_id"),
            "severity": severity,
            "affected_flights": flights,
            "review_state": review_state,
            "is_active": active,
            "is_informational": severity == "low",
            "is_stale": not any(not item["stale"] for item in entries),
            "latest_analysis_at": latest["analysis_at"],
            "analysis_ids": analyses,
            "analysis_count": len(analyses),
            "freshest_evidence_at": max(latest_times).isoformat() if latest_times else None,
            "proposal_count": len(proposals),
            "proposals": proposals,
            "recommendations": recommendations,
            "evidence": evidence,
            "alternatives": alternatives,
            "proposed_actions": proposed_actions,
            "explanation": latest_finding.get("explanation"),
        })

    latest_report = reports[0] if reports else None
    history_runs = []
    for report in reports:
        history_runs.append({
            "workflow_id": report["workflow_id"],
            "airport": report["airport"],
            "status": report["status"],
            "analysis_mode": report.get("analysis_mode", "current"),
            "evaluated_at": report.get("evaluated_at"),
            "created_at": report.get("created_at"),
            "data_mode": report.get("data_mode"),
            "findings_count": len(report.get("findings", [])),
            "recommendations_count": len(report.get("recommendations", [])),
            "diagnostics": report.get("diagnostics", {}),
        })
    return cases, history_runs, latest_report


def _filter_queue_cases(
    cases: list[dict],
    *,
    airport: str | None,
    severity: str | None,
    status: str | None,
    flight_number: str | None,
    issue_type: str | None,
    analysis_date: date | None,
) -> list[dict]:
    severity_values = {
        item.strip().lower()
        for item in (severity or "").split(",")
        if item.strip()
    }
    status_value = status.strip().upper() if status else None
    airport_value = airport.strip().upper() if airport else None
    flight_value = flight_number.strip().upper() if flight_number else None
    issue_value = issue_type.strip().casefold() if issue_type else None
    return [
        case for case in cases
        if (not airport_value or case["airport"].upper() == airport_value)
        and (not severity_values or case["severity"].lower() in severity_values)
        and (not status_value or case["review_state"] == status_value)
        and (not flight_value or any(flight_value in item for item in case["affected_flights"]))
        and (
            not issue_value
            or issue_value in str(case["issue_type"] or "").casefold()
            or issue_value in str(case["rule_id"] or "").casefold()
        )
        and (
            analysis_date is None
            or str(case["latest_analysis_at"] or "")[:10] == analysis_date.isoformat()
        )
    ]


@router.get("/queue")
def decision_management_queue(
    user: dict = Depends(get_current_user),
    view: Literal["active", "history"] = "active",
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=10, le=20),
    history_page: int = Query(1, ge=1),
    history_page_size: int = Query(10, ge=10, le=20),
    airport: str | None = None,
    severity: str | None = None,
    status: str | None = None,
    flight_number: str | None = None,
    issue_type: str | None = None,
    analysis_date: date | None = None,
    sort_by: Literal["severity", "freshness", "analysis"] = "severity",
):
    cases, history_runs, latest_report = _decision_queue_data(user)
    active_cases = [item for item in cases if item["is_active"]]
    archived_cases = [item for item in cases if not item["is_active"]]
    filtered_cases = _filter_queue_cases(
        active_cases if view == "active" else archived_cases,
        airport=airport,
        severity=severity,
        status=status,
        flight_number=flight_number,
        issue_type=issue_type,
        analysis_date=analysis_date,
    )
    severity_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    if sort_by == "severity":
        filtered_cases.sort(
            key=lambda item: (
                severity_rank.get(item["severity"], 0),
                item["latest_analysis_at"] or "",
            ),
            reverse=True,
        )
    elif sort_by == "freshness":
        filtered_cases.sort(
            key=lambda item: (
                not item["is_stale"],
                item["freshest_evidence_at"] or "",
            ),
            reverse=True,
        )
    else:
        filtered_cases.sort(key=lambda item: item["latest_analysis_at"] or "", reverse=True)

    offset = (page - 1) * page_size
    history_offset = (history_page - 1) * history_page_size
    paged_runs = history_runs[history_offset:history_offset + history_page_size]
    unique_proposals = {}
    for case in cases:
        for proposal in case["proposals"]:
            current = unique_proposals.get(proposal["proposal_id"])
            if current is None or proposal["analysis_at"] > current["analysis_at"]:
                unique_proposals[proposal["proposal_id"]] = proposal
    all_proposals = list(unique_proposals.values())
    current_pending = [
        item for item in all_proposals
        if item["approval_status"] == "pending" and not item["stale"]
    ]
    counters = {
        "findings_in_latest_analysis": len(latest_report.get("findings", [])) if latest_report else 0,
        "unique_active_review_cases": len(active_cases),
        "critical_high_review_cases": sum(
            item["severity"] in {"critical", "high"} for item in active_cases
        ),
        "informational_advisories": sum(
            item["is_informational"] for item in active_cases
        ),
        "pending_action_proposals": len(current_pending),
        "approved_proposals": sum(item["approval_status"] == "approved" for item in all_proposals),
        "rejected_proposals": sum(item["approval_status"] == "rejected" for item in all_proposals),
        "historical_proposals": sum(
            not (item["approval_status"] == "pending" and not item["stale"])
            for item in all_proposals
        ),
    }
    latest_summary = None
    if latest_report:
        latest_summary = {
            "workflow_id": latest_report["workflow_id"],
            "airport": latest_report["airport"],
            "status": latest_report["status"],
            "analysis_mode": latest_report.get("analysis_mode", "current"),
            "evaluated_at": latest_report.get("evaluated_at"),
            "created_at": latest_report.get("created_at"),
            "data_mode": latest_report.get("data_mode"),
            "snapshot_status": latest_report.get("snapshot_status"),
            "diagnostics": latest_report.get("diagnostics", {}),
            "airport_analysis_summary": (
                latest_report.get("analysis_result", {}).get("airport_summary")
                if isinstance(latest_report.get("analysis_result"), dict)
                else None
            ),
            "findings_count": len(latest_report.get("findings", [])),
            "recommendations_count": len(latest_report.get("recommendations", [])),
        }
    return {
        "latest_analysis": latest_summary,
        "counters": counters,
        "view": view,
        "cases": {
            "items": filtered_cases[offset:offset + page_size],
            "total": len(filtered_cases),
            "page": page,
            "page_size": page_size,
        },
        "history_cases": {
            "items": archived_cases[history_offset:history_offset + history_page_size],
            "total": len(archived_cases),
            "page": history_page,
            "page_size": history_page_size,
        },
        "history_runs": {
            "items": paged_runs,
            "total": len(history_runs),
            "page": history_page,
            "page_size": history_page_size,
        },
    }


@router.get("/overview")
def decision_overview(
    user: dict = Depends(get_current_user),
    limit: int = Query(100, ge=1, le=500),
):
    rows = _visible_rows(user, limit)
    analyses = [_analysis_with_actions(row) for row in rows]
    recommendations_by_id = {
        item["decision_id"]: item
        for report in analyses
        for item in report["recommendations"]
    }
    recommendations = list(recommendations_by_id.values())
    overview = {
        "total_decisions": len(recommendations),
        "pending_review": sum(1 for item in recommendations if item.get("approval_status") == "pending"),
        "high_severity_findings": sum(
            1 for report in analyses for finding in report["findings"]
            if finding["severity"] in {"high", "critical"}
        ),
        "approved_decisions": sum(1 for item in recommendations if item.get("approval_status") == "approved"),
        "rejected_decisions": sum(1 for item in recommendations if item.get("approval_status") == "rejected"),
        "last_analysis_at": rows[0]["created_at"] if rows else None,
    }
    return overview


@router.get("/runs")
def decision_agent_runs(
    user: dict = Depends(get_current_user),
    limit: int = Query(20, ge=1, le=100),
):
    rows = _visible_rows(user, limit)
    runs = []
    for row in rows:
        report = _load_report(row)
        runs.append({
            "workflow_id": report.workflow_id,
            "agent_name": "AOCE Decision Agent",
            "status": report.status,
            "start_time": row["created_at"],
            "end_time": row["updated_at"],
            "duration_ms": report.duration_ms,
            "data_sources": sorted({source.get("provider", "unknown") for source in report.sources}),
            "rules_evaluated": report.rules_evaluated,
            "findings_generated": len(report.findings),
            "decisions_proposed": len(report.recommendations),
            "errors": report.errors,
            "model_status": report.model_status,
        })
    return {"runs": runs, "agent_name": "AOCE Decision Agent"}


@router.get("/{analysis_id}/audit")
def decision_audit(
    analysis_id: str,
    user: dict = Depends(get_current_user),
):
    analysis = _get_analysis_row(analysis_id, user)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Decision analysis not found.")
    report = _load_report(analysis)
    recommendation_ids = list(dict.fromkeys(
        item.decision_id for item in report.recommendations if item.decision_id
    ))
    action_audit_filter = ""
    audit_parameters = [analysis_id, analysis_id]
    if recommendation_ids:
        placeholders = ",".join("?" for _ in recommendation_ids)
        action_audit_filter = f" OR (resource_type = 'action_proposal' AND resource_id IN ({placeholders}))"
        audit_parameters.extend(recommendation_ids)
    connection = get_db_connection()
    try:
        rows = connection.execute(
            f"""
            SELECT user_id, action, resource_type, resource_id, details, created_at
            FROM audit_logs
            WHERE (resource_type = 'decision_analysis' AND resource_id = ?)
               OR (resource_type = 'action_proposal' AND resource_id IN (
                    SELECT action_id FROM action_proposals WHERE workflow_id = ?
               )){action_audit_filter}
            ORDER BY created_at, id
            """,
            audit_parameters,
        ).fetchall()
        return {"analysis_id": analysis_id, "audit": [dict(row) for row in rows]}
    finally:
        connection.close()


@router.get("/{analysis_id}")
def get_decision_analysis(
    analysis_id: str,
    user: dict = Depends(get_current_user),
):
    row = _get_analysis_row(analysis_id, user)
    if row is None:
        raise HTTPException(status_code=404, detail="Decision analysis not found.")
    return _analysis_with_actions(row)


@router.get("")
def list_decisions(
    user: dict = Depends(get_current_user),
    limit: int = Query(100, ge=1, le=500),
):
    rows = _visible_rows(user, limit)
    analyses = [_analysis_with_actions(row) for row in rows]
    recommendations_by_id = {
        item["decision_id"]: item
        for report in analyses
        for item in report["recommendations"]
    }
    unique_recommendations = list(recommendations_by_id.values())
    counts = {
        "total_decisions": len(unique_recommendations),
        "pending_review": sum(
            1 for item in unique_recommendations
            if item.get("approval_status") == "pending"
        ),
        "high_severity_findings": sum(
            1 for report in analyses for finding in report["findings"]
            if finding["severity"] in {"high", "critical"}
        ),
        "approved_decisions": sum(
            1 for item in unique_recommendations
            if item.get("approval_status") == "approved"
        ),
        "rejected_decisions": sum(
            1 for item in unique_recommendations
            if item.get("approval_status") == "rejected"
        ),
        "last_analysis_at": rows[0]["created_at"] if rows else None,
    }
    return {"overview": counts, "analyses": analyses}
