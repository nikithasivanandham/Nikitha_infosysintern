import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.database.audit import log_audit_event
from app.database.connection import get_db_connection


MEMORY_TYPES = {"incident", "decision", "action", "outcome", "lesson"}
VERIFICATION_STATUSES = {"pending", "verified", "rejected"}


def _json_load(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _row(row) -> dict | None:
    if row is None:
        return None
    item = dict(row)
    item["evidence"] = _json_load(item.get("evidence"), {})
    item["related_memory_ids"] = _json_load(item.get("related_memory_ids"), [])
    item["verification_evidence"] = _json_load(item.get("verification_evidence"), None)
    synthetic = _is_synthetic_memory(item)
    item["record_class"] = "synthetic_test" if synthetic else "operational"
    item["real_world_eligible"] = not synthetic
    verified_at = item.get("verified_at")
    if not verified_at:
        item["freshness_status"] = "unverified"
    else:
        try:
            timestamp = datetime.fromisoformat(str(verified_at).replace("Z", "+00:00"))
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            age_days = (datetime.now(timezone.utc) - timestamp).total_seconds() / 86400
            if age_days < 0:
                item["freshness_status"] = "unknown"
            elif age_days <= 30:
                item["freshness_status"] = "fresh"
            elif age_days <= 180:
                item["freshness_status"] = "aging"
            else:
                item["freshness_status"] = "stale"
        except (TypeError, ValueError):
            item["freshness_status"] = "unknown"
    return item


def _is_synthetic_memory(memory: dict) -> bool:
    evidence = memory.get("evidence")
    if isinstance(evidence, str):
        evidence = _json_load(evidence, {})
    if not isinstance(evidence, dict):
        evidence = {}
    if evidence.get("scenario_class") == "synthetic_test":
        return True
    if evidence.get("synthetic") is True:
        return True
    if evidence.get("confirmed_operational_event") is False:
        return True
    text = " ".join([
        str(memory.get("summary") or ""),
        str(evidence.get("disruption") or ""),
        json.dumps(evidence, default=str),
    ]).lower()
    markers = (
        "synthetic disruption test",
        "synthetic planning test",
        "simulation purposes only",
        "testing purposes only",
        "test scenario",
        "not a verified live incident",
        "synthetic test",
        "mocked",
    )
    if any(marker in text for marker in markers):
        return True
    workflow_id = memory.get("workflow_id")
    if workflow_id:
        connection = get_db_connection()
        try:
            workflow = connection.execute(
                "SELECT input_data FROM workflows WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchone()
            if workflow:
                try:
                    workflow_input = json.loads(workflow["input_data"])
                except (TypeError, json.JSONDecodeError):
                    workflow_input = {}
                disruption_text = str(workflow_input.get("disruption") or "").lower()
                return any(marker in disruption_text for marker in (
                    "synthetic disruption test",
                    "synthetic planning test",
                    "simulation purposes only",
                    "testing purposes only",
                    "test scenario",
                    "not a verified live incident",
                    "synthetic test",
                ))
        finally:
            connection.close()
    return False


def upsert_short_term_memory(
    workflow_id: str,
    user_id: str,
    airport: str,
    *,
    active_disruption: str | None = None,
    affected_flights: list[str] | None = None,
    research_findings: dict | None = None,
    rule_results: list | None = None,
    planning_context: dict | None = None,
    agent_execution_state: dict | None = None,
    generated_proposals: list | None = None,
    evidence_references: list | None = None,
    checkpoint_metadata: dict | None = None,
    retention_minutes: int = 1440,
) -> dict:
    if not workflow_id or not user_id or not airport:
        raise ValueError("workflow_id, user_id, and airport are required")
    if retention_minutes < 1 or retention_minutes > 10080:
        raise ValueError("retention_minutes must be between 1 and 10080")

    normalized_airport = airport.strip().upper()
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=retention_minutes)
    expires_at_sqlite = expires_at.strftime("%Y-%m-%d %H:%M:%S")
    context_id = str(uuid.uuid4())
    is_create = False
    connection = get_db_connection()
    try:
        source_workflow = connection.execute(
            "SELECT workflow_id, input_data FROM workflows WHERE workflow_id = ?",
            (workflow_id,),
        ).fetchone()
        if source_workflow is None:
            raise LookupError("Source workflow not found")
        try:
            workflow_input = json.loads(source_workflow["input_data"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Source workflow input_data is invalid JSON") from exc
        source_airport = workflow_input.get("airport")
        if not isinstance(source_airport, str) or source_airport.strip().upper() != normalized_airport:
            raise ValueError("Short-term memory airport does not match source workflow")

        existing = connection.execute(
            "SELECT context_id FROM short_term_memories WHERE workflow_id = ?",
            (workflow_id,),
        ).fetchone()
        if existing:
            context_id = existing["context_id"]
            connection.execute(
                """
                UPDATE short_term_memories
                SET user_id = ?, airport = ?, active_disruption = ?,
                    affected_flights = ?, research_findings = ?, rule_results = ?,
                    planning_context = ?, agent_execution_state = ?, generated_proposals = ?,
                    evidence_references = ?, checkpoint_metadata = ?, expires_at = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE workflow_id = ? AND user_id = ? AND airport = ?
                """,
                (
                    user_id,
                    normalized_airport,
                    active_disruption,
                    json.dumps(affected_flights or []),
                    json.dumps(research_findings or {}),
                    json.dumps(rule_results or []),
                    json.dumps(planning_context or {}),
                    json.dumps(agent_execution_state or {}),
                    json.dumps(generated_proposals or []),
                    json.dumps(evidence_references or []),
                    json.dumps(checkpoint_metadata or {}),
                    expires_at_sqlite,
                    workflow_id,
                    user_id,
                    normalized_airport,
                ),
            )
        else:
            is_create = True
            connection.execute(
                """
                INSERT INTO short_term_memories (
                    context_id, workflow_id, user_id, airport, active_disruption,
                    affected_flights, research_findings, rule_results, planning_context,
                    agent_execution_state, generated_proposals, evidence_references,
                    checkpoint_metadata, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    context_id,
                    workflow_id,
                    user_id,
                    normalized_airport,
                    active_disruption,
                    json.dumps(affected_flights or []),
                    json.dumps(research_findings or {}),
                    json.dumps(rule_results or []),
                    json.dumps(planning_context or {}),
                    json.dumps(agent_execution_state or {}),
                    json.dumps(generated_proposals or []),
                    json.dumps(evidence_references or []),
                    json.dumps(checkpoint_metadata or {}),
                    expires_at_sqlite,
                ),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    result = get_short_term_memory(workflow_id, user_id, normalized_airport)
    log_audit_event(
        user_id,
        "short_term_memory_created" if is_create else "short_term_memory_updated",
        "short_term_memory",
        context_id,
        {
            "workflow_id": workflow_id,
            "airport": normalized_airport,
            "expires_at": expires_at_sqlite,
        },
    )
    return result


def get_short_term_memory(workflow_id: str, user_id: str, airport: str | None = None) -> dict | None:
    connection = get_db_connection()
    try:
        row = connection.execute(
            """
            SELECT * FROM short_term_memories
            WHERE workflow_id = ? AND user_id = ?
              AND (? IS NULL OR airport = ?)
            """,
            (workflow_id, user_id, airport.upper() if airport else None, airport.upper() if airport else None),
        ).fetchone()
        if row is None:
            return None
        expires_at = row["expires_at"]
        if expires_at:
            try:
                expiry = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                if expiry <= datetime.now(timezone.utc):
                    connection.execute(
                        "DELETE FROM short_term_memories WHERE context_id = ?",
                        (row["context_id"],),
                    )
                    connection.commit()
                    return None
            except (TypeError, ValueError):
                pass
        item = dict(row)
        item["affected_flights"] = _json_load(item["affected_flights"], [])
        item["research_findings"] = _json_load(item["research_findings"], {})
        item["rule_results"] = _json_load(item["rule_results"], [])
        item["planning_context"] = _json_load(item["planning_context"], {})
        item["agent_execution_state"] = _json_load(item["agent_execution_state"], {})
        item["generated_proposals"] = _json_load(item["generated_proposals"], [])
        item["evidence_references"] = _json_load(item["evidence_references"], [])
        item["checkpoint_metadata"] = _json_load(item["checkpoint_metadata"], {})
        return item
    finally:
        connection.close()


def expire_short_term_memories() -> int:
    connection = get_db_connection()
    try:
        cursor = connection.execute(
            "DELETE FROM short_term_memories WHERE expires_at IS NOT NULL AND expires_at < CURRENT_TIMESTAMP"
        )
        connection.commit()
        return cursor.rowcount
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def save_automatic_memory(
    workflow_id: str,
    airport: str,
    memory_type: str,
    summary: str,
    created_by: str,
    deduplication_key: str,
    evidence: dict | None = None,
    action_id: str | None = None,
    incident_id: str | None = None,
    proposal_id: str | None = None,
    flight_instance_identity: str | None = None,
    source_freshness: str = "unknown",
    related_memory_ids: list[str] | None = None,
) -> dict:
    if memory_type not in MEMORY_TYPES:
        raise ValueError("Invalid memory_type")
    if not deduplication_key:
        raise ValueError("deduplication_key is required")

    evidence = dict(evidence or {})
    evidence["_automatic_deduplication_key"] = deduplication_key
    evidence.setdefault("scenario_class", "operational")
    memory_id = str(uuid.uuid4())
    normalized_airport = airport.strip().upper()
    connection = get_db_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        workflow = connection.execute(
            """
            SELECT workflow_id, input_data, research_result, analysis_result
            FROM workflows
            WHERE workflow_id = ?
            """,
            (workflow_id,),
        ).fetchone()
        if workflow is None:
            if memory_type not in {"action", "decision"} or action_id is None:
                raise LookupError("Source workflow not found")
            action = connection.execute(
                """
                SELECT action_id, workflow_id, airport
                FROM action_proposals
                WHERE action_id = ?
                """,
                (action_id,),
            ).fetchone()
            if action is None:
                raise LookupError("Source action proposal not found")
            if action["workflow_id"] != workflow_id:
                raise ValueError("Source action does not belong to the supplied workflow")
            if action["airport"].strip().upper() != normalized_airport:
                raise ValueError("Source action airport does not match memory airport")
        else:
            try:
                workflow_input = json.loads(workflow["input_data"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError("Source workflow input_data is invalid JSON") from exc
            source_airport = workflow_input.get("airport")
            if not isinstance(source_airport, str) or source_airport.strip().upper() != normalized_airport:
                raise ValueError("Memory airport does not match source workflow")
            disruption_text = str(workflow_input.get("disruption") or "")
            synthetic_text = disruption_text.lower()
            research_result = _json_load(workflow["research_result"], {})
            analysis_result = _json_load(workflow["analysis_result"], {})
            synthetic_workflow = (
                workflow_input.get("data_mode") == "synthetic"
                or (
                    isinstance(research_result, dict)
                    and research_result.get("data_mode") == "synthetic"
                )
                or (
                    isinstance(analysis_result, dict)
                    and analysis_result.get("input_data_mode") == "synthetic"
                )
            )
            synthetic_markers = (
                "synthetic disruption test",
                "synthetic planning test",
                "simulation purposes only",
                "testing purposes only",
                "test scenario",
                "not a verified live incident",
                "synthetic test",
            )
            if synthetic_workflow or any(
                marker in synthetic_text for marker in synthetic_markers
            ):
                evidence["scenario_class"] = "synthetic_test"
                evidence["synthetic"] = True
                evidence["confirmed_operational_event"] = False
                evidence["real_world_eligible"] = False
                source_freshness = "synthetic_test"

        if action_id is not None:
            action = connection.execute(
                """
                SELECT action_id, workflow_id, airport
                FROM action_proposals
                WHERE action_id = ?
                """,
                (action_id,),
            ).fetchone()
            if action is None:
                raise LookupError("Source action proposal not found")
            if action["workflow_id"] != workflow_id:
                raise ValueError("Source action does not belong to the supplied workflow")
            if action["airport"].strip().upper() != normalized_airport:
                raise ValueError("Source action airport does not match memory airport")
        elif memory_type == "action":
            raise ValueError("An action memory must reference an action proposal")

        existing = connection.execute(
            "SELECT memory_id, evidence FROM operational_memories"
        ).fetchall()
        duplicate_id = None
        for row in existing:
            old_evidence = _json_load(row["evidence"], {})
            if old_evidence.get("_automatic_deduplication_key") == deduplication_key:
                duplicate_id = row["memory_id"]
                break
        if duplicate_id is None:
            connection.execute(
                """
                INSERT INTO operational_memories (
                    memory_id, workflow_id, action_id, incident_id, proposal_id,
                    airport, memory_type, summary, evidence, source_freshness,
                    flight_instance_identity, related_memory_ids, verification_status,
                    lifecycle_status, created_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'active', ?)
                """,
                (
                    memory_id,
                    workflow_id,
                    action_id,
                    incident_id,
                    proposal_id or action_id,
                    airport.strip().upper(),
                    memory_type,
                    summary.strip(),
                    json.dumps(evidence),
                    source_freshness,
                    flight_instance_identity,
                    json.dumps(related_memory_ids or []),
                    created_by,
                ),
            )
            result_id = memory_id
        else:
            result_id = duplicate_id
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    if duplicate_id is None:
        log_audit_event(created_by, "operational_memory_created", "operational_memory", result_id, {
            "workflow_id": workflow_id,
            "memory_type": memory_type,
            "source": "automatic",
            "deduplication_key": deduplication_key,
        })
    return get_memory_by_id(result_id)


def get_memory_by_id(memory_id: str) -> dict | None:
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT * FROM operational_memories WHERE memory_id = ?",
            (memory_id,),
        ).fetchone()
        return _row(row)
    finally:
        connection.close()


def get_all_memories(
    *,
    verification_status: str | None = None,
    airport: str | None = None,
    memory_type: str | None = None,
    workflow_id: str | None = None,
    flight_number: str | None = None,
    incident_id: str | None = None,
    proposal_id: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict], int]:
    if limit < 1 or limit > 100:
        raise ValueError("limit must be between 1 and 100")
    if offset < 0:
        raise ValueError("offset must be non-negative")
    if verification_status and verification_status not in VERIFICATION_STATUSES:
        raise ValueError("Invalid verification_status")
    if memory_type and memory_type not in MEMORY_TYPES:
        raise ValueError("Invalid memory_type")

    clauses = ["1 = 1"]
    params: list[Any] = []
    if verification_status:
        clauses.append("verification_status = ?")
        params.append(verification_status)
    if airport:
        clauses.append("airport = ?")
        params.append(airport.strip().upper())
    if memory_type:
        clauses.append("memory_type = ?")
        params.append(memory_type)
    if workflow_id:
        clauses.append("workflow_id = ?")
        params.append(workflow_id)
    if flight_number:
        clauses.append("flight_instance_identity = ?")
        params.append(flight_number.strip().upper())
    if incident_id:
        clauses.append("incident_id = ?")
        params.append(incident_id)
    if proposal_id:
        clauses.append("(proposal_id = ? OR action_id = ?)")
        params.extend([proposal_id, proposal_id])
    if date_from:
        clauses.append("created_at >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("created_at <= ?")
        params.append(date_to)

    where = " AND ".join(clauses)
    connection = get_db_connection()
    try:
        total = connection.execute(
            f"SELECT COUNT(*) AS count FROM operational_memories WHERE {where}",
            params,
        ).fetchone()["count"]
        rows = connection.execute(
            f"""
            SELECT * FROM operational_memories
            WHERE {where}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()
        return [_row(row) for row in rows], total
    finally:
        connection.close()


def get_memory_summary() -> dict:
    connection = get_db_connection()
    try:
        total = connection.execute("SELECT COUNT(*) AS count FROM operational_memories").fetchone()["count"]
        verified = connection.execute(
            "SELECT COUNT(*) AS count FROM operational_memories WHERE verification_status = 'verified'"
        ).fetchone()["count"]
        unverified = connection.execute(
            "SELECT COUNT(*) AS count FROM operational_memories WHERE verification_status != 'verified'"
        ).fetchone()["count"]
        active_contexts = connection.execute(
            """
            SELECT COUNT(*) AS count FROM short_term_memories
            WHERE expires_at IS NULL OR expires_at >= CURRENT_TIMESTAMP
            """
        ).fetchone()["count"]
        category_counts = {
            row["memory_type"]: row["count"]
            for row in connection.execute(
                "SELECT memory_type, COUNT(*) AS count FROM operational_memories GROUP BY memory_type"
            ).fetchall()
        }
        return {
            "total_memories": total,
            "short_term_active_contexts": active_contexts,
            "long_term_memories": total,
            "verified_memories": verified,
            "unverified_memories": unverified,
            "incidents": category_counts.get("incident", 0),
            "decisions": category_counts.get("decision", 0),
            "actions": category_counts.get("action", 0),
            "outcomes": category_counts.get("outcome", 0),
            "lessons": category_counts.get("lesson", 0),
        }
    finally:
        connection.close()


def verify_memory(
    memory_id: str,
    verifier_id: str,
    verification_status: str,
    evidence: dict,
) -> dict:
    if verification_status not in {"verified", "rejected"}:
        raise ValueError("verification_status must be verified or rejected")
    if not evidence:
        raise ValueError("verification evidence is required")

    connection = get_db_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM operational_memories WHERE memory_id = ?",
            (memory_id,),
        ).fetchone()
        if row is None:
            raise LookupError("Operational memory not found")
        existing = _json_load(row["evidence"], {})
        row_for_classification = dict(row)
        row_for_classification["evidence"] = existing
        if _is_synthetic_memory(row_for_classification):
            raise ValueError(
                "Synthetic/test memories cannot be verified as real-world operational evidence"
            )
        if row["verification_status"] != "pending":
            raise ValueError("Only pending memories can be reviewed")
        cursor = connection.execute(
            """
            UPDATE operational_memories
            SET evidence = ?, verification_evidence = ?, verification_status = ?,
                verified_by = ?, verified_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE memory_id = ? AND verification_status = 'pending'
            """,
            (
                json.dumps(existing),
                json.dumps(evidence),
                verification_status,
                verifier_id,
                memory_id,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("Memory review conflict")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

    log_audit_event(verifier_id, f"operational_memory_{verification_status}", "operational_memory", memory_id, {
        "verification_status": verification_status,
        "evidence": evidence,
    })
    return get_memory_by_id(memory_id)


def record_outcome(
    *,
    memory_id: str,
    workflow_id: str,
    airport: str,
    outcome_status: str,
    summary: str,
    confirmer_id: str,
    evidence: dict,
    incident_id: str | None = None,
    proposal_id: str | None = None,
    source_freshness: str = "human_confirmed",
) -> dict:
    allowed = {"resolved", "continued", "not_implemented", "unknown", "partially_resolved"}
    if outcome_status not in allowed:
        raise ValueError("Invalid outcome_status")
    if not evidence:
        raise ValueError("Outcome confirmation evidence is required")
    synthetic_outcome = False
    evidence = dict(evidence)
    evidence_text = json.dumps(evidence, default=str).lower()
    if any(marker in evidence_text for marker in (
        "synthetic",
        "test scenario",
        "mock",
    )):
        synthetic_outcome = True
    connection = get_db_connection()
    try:
        workflow = connection.execute(
            "SELECT workflow_id, input_data FROM workflows WHERE workflow_id = ?",
            (workflow_id,),
        ).fetchone()
        if workflow is None:
            raise LookupError("Source workflow not found")
        try:
            workflow_input = json.loads(workflow["input_data"])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Source workflow input_data is invalid JSON") from exc
        source_airport = workflow_input.get("airport")
        if not isinstance(source_airport, str) or source_airport.strip().upper() != airport.strip().upper():
            raise ValueError("Outcome airport does not match source workflow")
        disruption_text = str(workflow_input.get("disruption") or "").lower()
        if any(marker in disruption_text for marker in (
            "synthetic disruption test",
            "synthetic planning test",
            "simulation purposes only",
            "testing purposes only",
            "test scenario",
            "not a verified live incident",
            "synthetic test",
        )):
            synthetic_outcome = True

        if proposal_id:
            proposal = connection.execute(
                """
                SELECT action_id, workflow_id, airport
                FROM action_proposals
                WHERE action_id = ?
                """,
                (proposal_id,),
            ).fetchone()
            if proposal is None:
                raise LookupError("Source action proposal not found")
            if proposal["workflow_id"] != workflow_id:
                raise ValueError("Outcome proposal does not belong to the supplied workflow")
            if proposal["airport"].strip().upper() != airport.strip().upper():
                raise ValueError("Outcome airport does not match proposal airport")
        if incident_id:
            incident = connection.execute(
                """
                SELECT memory_id, memory_type, airport, verification_status
                FROM operational_memories
                WHERE memory_id = ? AND memory_type = 'incident'
                """,
                (incident_id,),
            ).fetchone()
            if incident is None:
                raise LookupError("Source incident memory not found")
            if incident["airport"].strip().upper() != airport.strip().upper():
                raise ValueError("Outcome airport does not match incident airport")
            incident_memory = get_memory_by_id(incident_id)
            if incident_memory and incident_memory["record_class"] == "synthetic_test":
                synthetic_outcome = True
    finally:
        connection.close()

    if synthetic_outcome:
        evidence.update({
            "scenario_class": "synthetic_test",
            "synthetic": True,
            "confirmed_operational_event": False,
            "real_world_eligible": False,
        })
        source_freshness = "synthetic_test"

    dedup_key = f"outcome:{memory_id}:{outcome_status}"
    saved = save_automatic_memory(
        workflow_id=workflow_id,
        airport=airport,
        memory_type="outcome",
        summary=summary,
        created_by=confirmer_id,
        deduplication_key=dedup_key,
        evidence={**evidence, "outcome_status": outcome_status, "confirmed_by": confirmer_id},
        incident_id=incident_id,
        proposal_id=proposal_id,
        source_freshness=source_freshness,
    )
    connection = get_db_connection()
    try:
        connection.execute(
            """
            UPDATE operational_memories
            SET outcome_status = ?, confirmed_by = ?, confirmed_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE memory_id = ?
            """,
            (outcome_status, confirmer_id, saved["memory_id"]),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    saved_status = saved["verification_status"]
    if saved_status == "pending" and not synthetic_outcome:
        saved = verify_memory(
            saved["memory_id"],
            confirmer_id,
            "verified",
            evidence,
        )
    log_audit_event(confirmer_id, "outcome_memory_recorded", "operational_memory", saved["memory_id"], {
        "outcome_status": outcome_status,
        "incident_id": incident_id,
        "proposal_id": proposal_id,
    })
    return get_memory_by_id(saved["memory_id"])


def capture_human_decision(
    *,
    workflow_id: str,
    airport: str,
    action_id: str,
    decision: str,
    reviewer_id: str,
    review_comment: str,
    target_flight: str | None = None,
) -> dict:
    if decision not in {"approved", "rejected"}:
        raise ValueError("decision must be approved or rejected")

    action_memory = None
    connection = get_db_connection()
    try:
        row = connection.execute(
            """
            SELECT memory_id, evidence
            FROM operational_memories
            WHERE action_id = ? AND memory_type = 'action'
            ORDER BY id DESC
            LIMIT 1
            """,
            (action_id,),
        ).fetchone()
        if row:
            action_memory = dict(row)
    finally:
        connection.close()

    evidence = {
        "source": "human_action_review",
        "action_id": action_id,
        "decision": decision,
        "reviewer_id": reviewer_id,
        "review_comment": review_comment,
        "approval_status": decision,
        "execution_status": "not_started",
    }
    connection = get_db_connection()
    try:
        workflow = connection.execute(
            "SELECT input_data FROM workflows WHERE workflow_id = ?",
            (workflow_id,),
        ).fetchone()
        if workflow:
            try:
                workflow_input = json.loads(workflow["input_data"])
            except (TypeError, json.JSONDecodeError):
                workflow_input = {}
            disruption_text = str(workflow_input.get("disruption") or "").lower()
            synthetic_markers = (
                "synthetic disruption test",
                "synthetic planning test",
                "simulation purposes only",
                "testing purposes only",
                "test scenario",
                "not a verified live incident",
                "synthetic test",
            )
            if any(marker in disruption_text for marker in synthetic_markers):
                evidence["scenario_class"] = "synthetic_test"
                evidence["synthetic"] = True
                evidence["confirmed_operational_event"] = False
                evidence["real_world_eligible"] = False
    finally:
        connection.close()
    saved = save_automatic_memory(
        workflow_id=workflow_id,
        airport=airport,
        memory_type="decision",
        summary=f"Human decision: {decision} action proposal {action_id}.",
        created_by=reviewer_id,
        deduplication_key=f"decision:{action_id}:{decision}",
        evidence=evidence,
        action_id=action_id,
        proposal_id=action_id,
        flight_instance_identity=target_flight,
        source_freshness="human_confirmed",
    )
    if evidence.get("scenario_class") == "synthetic_test":
        return saved
    return verify_memory(
        saved["memory_id"],
        reviewer_id,
        "verified",
        evidence,
    )


def update_action_memory_review(action_id: str, approval_status: str) -> None:
    connection = get_db_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT memory_id, evidence FROM operational_memories WHERE action_id = ? AND memory_type = 'action'",
            (action_id,),
        ).fetchone()
        if row:
            evidence = _json_load(row["evidence"], {})
            evidence["approval_status"] = approval_status
            evidence["human_reviewed"] = True
            connection.execute(
                """
                UPDATE operational_memories
                SET evidence = ?, summary = ?, updated_at = CURRENT_TIMESTAMP
                WHERE memory_id = ?
                """,
                (
                    json.dumps(evidence),
                    f"Action proposal {action_id}. Human decision: {approval_status}; execution status: not_started.",
                    row["memory_id"],
                ),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def verify_lesson(memory_id: str, verifier_id: str, evidence: dict) -> dict:
    memory = get_memory_by_id(memory_id)
    if memory is None:
        raise LookupError("Operational memory not found")
    if memory["memory_type"] != "lesson":
        raise ValueError("Only lesson memories can be validated through lesson verification")
    if memory["record_class"] == "synthetic_test":
        raise ValueError("Synthetic/test lesson candidates cannot be verified as real-world lessons")
    return verify_memory(memory_id, verifier_id, "verified", evidence)


def get_verified_memories(
    airport: str | None = None,
    memory_type: str | None = None,
    limit: int = 10,
    disruption_terms: list[str] | None = None,
    flight_number: str | None = None,
) -> list[dict]:
    if limit < 1 or limit > 20:
        raise ValueError("limit must be between 1 and 20")
    memories, _ = get_all_memories(
        verification_status="verified",
        airport=airport,
        memory_type=memory_type,
        limit=100,
        offset=0,
    )

    terms = [term.lower() for term in (disruption_terms or []) if term]
    ranked = []
    now = datetime.now(timezone.utc)
    for memory in memories:
        if _is_synthetic_memory(memory):
            continue
        score = 0
        if airport and memory["airport"].upper() == airport.upper():
            score += 20
        if flight_number and (
            memory.get("flight_instance_identity") or ""
        ).upper() == flight_number.strip().upper():
            score += 15
        evidence_text = json.dumps(memory["evidence"], default=str).lower()
        summary_text = memory["summary"].lower()
        score += sum(5 for term in terms if term in summary_text or term in evidence_text)
        if memory["memory_type"] == "lesson":
            score += 12
        if memory["memory_type"] == "outcome":
            score += 8
        if memory["source_freshness"] in {"live", "human_confirmed", "verified"}:
            score += 4
        if memory.get("freshness_status") == "stale":
            score -= 20
        if memory["verified_at"]:
            try:
                verified_at = datetime.fromisoformat(memory["verified_at"].replace("Z", "+00:00"))
                if verified_at.tzinfo is None:
                    verified_at = verified_at.replace(tzinfo=timezone.utc)
                age_days = (now - verified_at).total_seconds() / 86400
                if age_days >= 0:
                    score += max(0, 5 - int(age_days / 30))
            except (TypeError, ValueError):
                pass
        ranked.append((score, memory))

    ranked.sort(key=lambda item: (-item[0], item[1].get("verified_at") or "", item[1]["memory_id"]), reverse=False)
    return [memory for _, memory in ranked[:limit]]
