import json
import uuid
import re

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import ValidationError

from app.core.dependencies import get_current_user
from app.database.connection import get_db_connection
from app.schemas.workflow import WorkflowCreate, WorkflowResponse
from app.agents.workflow import build_airport_workflow
from app.tools.gate_availability_tool import GateAvailabilityRequest
from app.rule_engine.schemas import StaffAvailabilityInput
from app.agents.analysis_agent import resolve_snapshot_flight_selections
from app.agents.resource_capacity import ResourceRequest


router = APIRouter(
    prefix="/workflows",
    tags=["Workflows"],
)


_FLIGHT_NUMBER_PATTERN = re.compile(r"(?<![A-Z0-9])[A-Z]{2}\d{1,4}(?![A-Z0-9])")


def _flight_identity_warnings(disruption: str, affected_flights: list[str]) -> list[str]:
    selected = {
        str(flight).strip().upper()
        for flight in affected_flights
        if isinstance(flight, str) and flight.strip()
    }
    explicitly_named = set(
        match.upper()
        for match in _FLIGHT_NUMBER_PATTERN.findall(disruption.upper())
    )
    mismatches = sorted(explicitly_named - selected)
    if not mismatches:
        return []
    return [
        (
            "Flight identity mismatch: disruption text explicitly names "
            f"{', '.join(mismatches)}, but affected_flights selects "
            f"{', '.join(sorted(selected))}. The affected_flights selection "
            "was preserved; no flight was replaced automatically."
        )
    ]


@router.post(
    "/",
    response_model=WorkflowResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_workflow(
    request: WorkflowCreate,
    current_user: dict = Depends(get_current_user),
):
    # Validate the input required by the Planning Agent.
    input_data = dict(request.input_data)

    required_fields = [
        "airport",
        "disruption",
        "affected_flights",
    ]

    missing_fields = [
        field
        for field in required_fields
        if field not in input_data
    ]

    if missing_fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "Missing required planning inputs.",
                "missing_fields": missing_fields,
            },
        )

    if not isinstance(input_data["airport"], str):
        raise HTTPException(
            status_code=422,
            detail="airport must be a string.",
        )
    airport = input_data["airport"].strip().upper()
    if not airport:
        raise HTTPException(status_code=422, detail="airport cannot be empty.")
    input_data["airport"] = airport

    if not isinstance(input_data["disruption"], str):
        raise HTTPException(
            status_code=422,
            detail="disruption must be a string.",
        )
    input_data["disruption"] = input_data["disruption"].strip()
    if not input_data["disruption"]:
        raise HTTPException(status_code=422, detail="disruption cannot be empty.")

    planning_objective = input_data.get("planning_objective")
    if planning_objective is not None:
        if not isinstance(planning_objective, str):
            raise HTTPException(status_code=422, detail="planning_objective must be a string.")
        planning_objective = planning_objective.strip()
        if not planning_objective:
            raise HTTPException(status_code=422, detail="planning_objective cannot be empty.")
        if len(planning_objective) > 500:
            raise HTTPException(status_code=422, detail="planning_objective cannot exceed 500 characters.")
    else:
        planning_objective = (
            f"Coordinate a response to the reported disruption at {airport}."
        )
    input_data["planning_objective"] = planning_objective

    if (
        not isinstance(input_data["affected_flights"], list)
        or not input_data["affected_flights"]
        or not all(
            isinstance(flight, str) and flight.strip()
            for flight in input_data["affected_flights"]
        )
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                "affected_flights must be a non-empty "
                "list of non-empty strings."
            ),
        )
    input_data["affected_flights"] = [
        flight.strip().upper()
        for flight in input_data["affected_flights"]
    ]

    selectors = input_data.get("affected_flight_identities", [])
    if not isinstance(selectors, list):
        raise HTTPException(
            status_code=422,
            detail="affected_flight_identities must be a list.",
        )
    normalized_selectors = []
    for selector in selectors:
        if not isinstance(selector, dict):
            raise HTTPException(
                status_code=422,
                detail="Each affected flight identity must be an object.",
            )
        flight_number = selector.get("flight_number")
        if (
            not isinstance(flight_number, str)
            or flight_number.strip().upper() not in input_data["affected_flights"]
        ):
            raise HTTPException(
                status_code=422,
                detail="Each flight identity must match an affected flight.",
            )
        direction = selector.get("direction")
        if direction is not None and direction not in {"arrival", "departure"}:
            raise HTTPException(
                status_code=422,
                detail="Flight identity direction must be arrival or departure.",
            )
        operating_date = selector.get("operating_date")
        if operating_date is not None:
            if not isinstance(operating_date, str):
                raise HTTPException(status_code=422, detail="operating_date must be an ISO date.")
            try:
                from datetime import date
                date.fromisoformat(operating_date)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="operating_date must be an ISO date.") from exc
        flight_instance_id = selector.get("flight_instance_id")
        if flight_instance_id is not None and not isinstance(flight_instance_id, str):
            raise HTTPException(status_code=422, detail="flight_instance_id must be a string.")
        normalized_selectors.append({
            "flight_number": flight_number.strip().upper(),
            "direction": direction,
            "operating_date": operating_date,
            "flight_instance_id": (
                flight_instance_id.strip() if flight_instance_id else None
            ),
        })
    input_data["affected_flight_identities"] = normalized_selectors

    identity_warnings = _flight_identity_warnings(
        input_data["disruption"],
        input_data["affected_flights"],
    )

    try:
        from app.api.airport_board import board

        board_result = board(airport, snapshot_only=True)
    except HTTPException:
        raise
    except Exception as exc:
        from app.logger import logger
        logger.exception("Could not load the saved airport snapshot for workflow.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The saved airport snapshot could not be loaded.",
        ) from exc
    decision_snapshot = {
        "airport_code": airport,
        "airport": board_result.get("airport"),
        "rows": board_result.get("rows", []),
        "sources": board_result.get("sources", []),
        "errors": board_result.get("errors", []),
        "data_mode": board_result.get("data_mode", "unknown"),
        "snapshot_status": board_result.get("snapshot_status", "UNAVAILABLE"),
        "cache_status": board_result.get("cache_status", "miss"),
        "stale": board_result.get("stale", False),
        "provider_retrieved_at": board_result.get("provider_retrieved_at"),
        "cache_timestamp": board_result.get("cache_timestamp"),
        "provider_age_seconds": board_result.get("provider_age_seconds"),
        "snapshot_age_seconds": board_result.get("snapshot_age_seconds"),
        "fingerprint": board_result.get("snapshot_fingerprint"),
        "missing_information": [
            str(item.get("message") or item.get("code") or "Snapshot evidence unavailable.")
            for item in board_result.get("errors", [])
            if isinstance(item, dict)
        ],
    }
    snapshot_flight_matches, snapshot_flight_gaps = resolve_snapshot_flight_selections(
        airport,
        decision_snapshot,
        input_data["affected_flights"],
        normalized_selectors,
    )
    for gap in snapshot_flight_gaps:
        identity_warnings.append(
            f"{gap['flight_number']}: {gap['message']}"
        )
    # Validate optional gate availability input.
    gate_request = input_data.get("gate_request")

    if gate_request is not None:
        try:
            validated_gate_request = GateAvailabilityRequest.model_validate(
                gate_request
            )

        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=exc.errors(
                    include_context=False,
                    include_input=False,
                ),
            ) from exc

        if validated_gate_request.airport_code.upper() != airport:
            raise HTTPException(
                status_code=422,
                detail="Gate request airport must match workflow airport.",
            )

        if (
            validated_gate_request.flight_number.strip().upper()
            not in input_data["affected_flights"]
        ):
            raise HTTPException(
                status_code=422,
                detail="Gate request flight must be an affected flight.",
            )

        gate_request = validated_gate_request.model_copy(
            update={
                "airport_code": airport,
                "flight_number": (
                    validated_gate_request.flight_number.strip().upper()
                ),
                "gate_id": validated_gate_request.gate_id.strip().upper(),
            }
        ).model_dump()
        input_data["gate_request"] = gate_request

    runway_code = input_data.get("runway_code")
    if runway_code is not None:
        if not isinstance(runway_code, str):
            raise HTTPException(status_code=422, detail="runway_code must be a string.")
        runway_code = runway_code.strip().upper() or None
        input_data["runway_code"] = runway_code

    staff_checks = input_data.get("staff_availability_checks")
    if staff_checks is not None:
        if not isinstance(staff_checks, list):
            raise HTTPException(
                status_code=422,
                detail="staff_availability_checks must be a list.",
            )
        try:
            input_data["staff_availability_checks"] = [
                StaffAvailabilityInput.model_validate(item).model_dump()
                for item in staff_checks
            ]
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=exc.errors(
                    include_context=False,
                    include_input=False,
                ),
            ) from exc

    resource_requests = input_data.get("resource_requests", [])
    if not isinstance(resource_requests, list) or len(resource_requests) > 100:
        raise HTTPException(
            status_code=422,
            detail="resource_requests must be a list containing at most 100 requests.",
        )
    try:
        input_data["resource_requests"] = [
            ResourceRequest.model_validate(item).model_dump(mode="json")
            for item in resource_requests
        ]
    except ValidationError as exc:
        raise HTTPException(
            status_code=422,
            detail=exc.errors(include_context=False, include_input=False),
        ) from exc

    permission_request_id = input_data.get("permission_request_id")
    if permission_request_id is not None:
        if not isinstance(permission_request_id, str):
            raise HTTPException(
                status_code=422,
                detail="permission_request_id must be a string.",
            )
        permission_request_id = permission_request_id.strip() or None
        input_data["permission_request_id"] = permission_request_id

    workflow_id = str(uuid.uuid4())
    user_id = current_user["user_id"]

    connection = get_db_connection()

    try:
        # Save the workflow before invoking Gemini.
        connection.execute(
            """
            INSERT INTO workflows (
                workflow_id,
                workflow_type,
                status,
                requested_by,
                input_data,
                decision,
                planning_result,
                analysis_result
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                workflow_id,
                request.workflow_type,
                "pending",
                user_id,
                json.dumps(input_data),
                None,
                None,
                None,
            ),
        )

        connection.commit()

        try:
            from app.services.memory_service import upsert_short_term_memory

            upsert_short_term_memory(
                workflow_id=workflow_id,
                user_id=user_id,
                airport=input_data["airport"],
                active_disruption=input_data["disruption"],
                affected_flights=input_data["affected_flights"],
                agent_execution_state={"status": "started", "stage": "langgraph"},
                checkpoint_metadata={
                    "mechanism": "workflow_state",
                    "persistent": False,
                    "flight_identity_warnings": identity_warnings,
                },
            )
        except Exception:
            from app.logger import logger
            logger.exception("Failed to create short-term memory for workflow %s", workflow_id)

        # Invoke the existing LangGraph workflow.
        initial_state = {
            "workflow_id": workflow_id,
            "airport": input_data["airport"],
            "disruption": input_data["disruption"],
            "planning_objective": planning_objective,
            "affected_flights": input_data["affected_flights"],
            "gate_request": gate_request,
            "permission_request_id": input_data.get("permission_request_id"),
            "requested_by": user_id,
            "planning_result": {},
            "rule_results": [],
            "staff_availability_checks": input_data.get(
                "staff_availability_checks"
            ),
            "flight_identity_warnings": identity_warnings,
            "status": "pending",
            "runway_code": input_data.get("runway_code"),
            "resource_requests": input_data["resource_requests"],
            "decision_snapshot": decision_snapshot,
            "snapshot_flight_matches": snapshot_flight_matches,
            "snapshot_flight_gaps": snapshot_flight_gaps,
        }

        try:
            workflow = build_airport_workflow()
            result = workflow.invoke(initial_state)

        except Exception:
            connection.execute(
                """
                UPDATE workflows
                SET status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE workflow_id = ?
                  AND requested_by = ?
                """,
                (
                    "failed",
                    workflow_id,
                    user_id,
                ),
            )

            connection.commit()

            # Log the full exception server-side.
            from app.logger import logger

            logger.exception(
                "Planning workflow execution failed: %s",
                workflow_id,
            )

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={
                    "message": (
                        "The planning workflow could not "
                        "complete. Check the server logs."
                    ),
                    "workflow_id": workflow_id,
                    "status": "failed",
                },
            )

        research_result = result.get("research_result")
        planning_result = result.get("planning_result")
        analysis_result = result.get("analysis_result")
        rule_results = result.get("rule_results", [])
        gate_result = result.get("gate_result")
        resource_result = result.get("resource_result")
        decision_context = result.get("decision_context")
        decision_recommendations = result.get(
            "decision_recommendations", []
        )
        
        # Extract consolidated RULE-009 decisions.
        decision_supports = [
            item.get("decision_support")
            for item in rule_results
            if item.get("decision_support")
        ]

        decision_priority = {
            "GRANT": 1,
            "HOLD": 3,
            "DELAY": 2,
        }

        final_decision = None

        if decision_supports:
            final_decision = max(
                decision_supports,
                key=lambda item: decision_priority.get(
                    item.get("decision"),
                    0,
                ),
            ).get("decision")

        research_complete = (research_result or {}).get("status") == "success"
        snapshot_is_stale = bool(
            ((research_result or {}).get("airport_snapshot") or {}).get("stale")
        )
        if final_decision == "GRANT" and (
            not research_complete
            or snapshot_is_stale
            or (research_result or {}).get("data_mode") in {"live", "stale_cached"}
        ):
            final_decision = "HOLD"

        if not isinstance(planning_result, dict) or not planning_result:
            connection.execute(
                """
                UPDATE workflows
                SET status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE workflow_id = ?
                  AND requested_by = ?
                """,
                (
                    "failed",
                    workflow_id,
                    user_id,
                ),
            )

            connection.commit()

            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={
                    "message": (
                        "The Planning Agent returned "
                        "no valid planning result."
                    ),
                    "workflow_id": workflow_id,
                    "status": "failed",
                },
            )

        # Store the planning result separately from the decision.
        final_status = result.get(
            "status",
            "planning_completed_pending_review",
        )

        has_resource_column = any(
            row["name"] == "resource_result"
            for row in connection.execute("PRAGMA table_info(workflows)").fetchall()
        )
        if has_resource_column:
            update_sql = """
                UPDATE workflows
                SET status = ?,
                    decision = ?,
                    research_result = ?,
                    planning_result = ?,
                    rule_results = ?,
                    analysis_result = ?,
                    gate_result = ?,
                    resource_result = ?,
                    decision_context = ?,
                    decision_recommendations = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE workflow_id = ?
                AND requested_by = ?
            """
            update_parameters = (
                final_status,
                final_decision,
                json.dumps(research_result) if research_result is not None else None,
                json.dumps(planning_result),
                json.dumps(rule_results),
                json.dumps(analysis_result) if analysis_result is not None else None,
                json.dumps(gate_result) if gate_result is not None else None,
                json.dumps(resource_result) if resource_result is not None else None,
                json.dumps(decision_context) if decision_context is not None else None,
                json.dumps(decision_recommendations),
                workflow_id,
                user_id,
            )
        else:
            update_sql = """
                UPDATE workflows
                SET status = ?,
                    decision = ?,
                    research_result = ?,
                    planning_result = ?,
                    rule_results = ?,
                    analysis_result = ?,
                    gate_result = ?,
                    decision_context = ?,
                    decision_recommendations = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE workflow_id = ?
                AND requested_by = ?
            """
            update_parameters = (
                final_status,
                final_decision,
                json.dumps(research_result) if research_result is not None else None,
                json.dumps(planning_result),
                json.dumps(rule_results),
                json.dumps(analysis_result) if analysis_result is not None else None,
                json.dumps(gate_result) if gate_result is not None else None,
                json.dumps(decision_context) if decision_context is not None else None,
                json.dumps(decision_recommendations),
                workflow_id,
                user_id,
            )
        connection.execute(update_sql, update_parameters)

        connection.commit()

        try:
            from app.services.memory_service import (
                save_automatic_memory,
                upsert_short_term_memory,
            )

            upsert_short_term_memory(
                workflow_id=workflow_id,
                user_id=user_id,
                airport=input_data["airport"],
                active_disruption=input_data["disruption"],
                affected_flights=input_data["affected_flights"],
                research_findings=research_result or {},
                rule_results=rule_results,
                planning_context={
                    "planning": planning_result or {},
                    "analysis": analysis_result or {},
                    "gate_result": gate_result or {},
                    "resource_result": resource_result or {},
                    "decision_context": decision_context or {},
                    "decision_recommendations": decision_recommendations,
                },
                agent_execution_state={"status": "completed", "stage": "decision_agent"},
                evidence_references=[
                    source.get("source_id")
                    for source in (research_result or {}).get("sources", [])
                    if source.get("source_id")
                ],
                checkpoint_metadata={
                    "mechanism": "workflow_state",
                    "persistent": False,
                    "provider": "cirium",
                    "flight_identity_warnings": identity_warnings,
                },
            )

            for flight_result in rule_results:
                if not isinstance(flight_result, dict):
                    continue
                flight_number = flight_result.get("flight_number")
                for rule in flight_result.get("results", []) or []:
                    if (
                        not isinstance(rule, dict)
                        or rule.get("triggered") is not True
                        or rule.get("evaluation_status") != "EVALUATED"
                    ):
                        continue
                    rule_id = rule.get("rule_id") or rule.get("rule_name") or "unknown-rule"
                    dedup_key = f"incident:{workflow_id}:{flight_number}:{rule_id}"
                    save_automatic_memory(
                        workflow_id=workflow_id,
                        airport=input_data["airport"],
                        memory_type="incident",
                        summary=(
                            f"{rule.get('rule_name') or rule_id} triggered for "
                            f"{flight_number or 'an affected flight'}."
                        ),
                        created_by=user_id,
                        deduplication_key=dedup_key,
                        evidence={
                            "source": "rule_engine",
                            "rule_id": rule_id,
                            "rule_name": rule.get("rule_name"),
                            "severity": rule.get("severity"),
                            "triggered": True,
                            "flight_number": flight_number,
                            "operational_inputs": (
                                flight_result.get("operational_inputs", {})
                                if isinstance(flight_result.get("operational_inputs"), dict)
                                else {}
                            ),
                            "advisory_only": True,
                        },
                        flight_instance_identity=flight_number,
                        source_freshness="application_observed",
                    )

            disruption = input_data.get("disruption")
            if isinstance(disruption, str) and disruption.strip():
                affected = sorted(
                    {
                        str(flight).strip().upper()
                        for flight in input_data.get("affected_flights", [])
                        if isinstance(flight, str) and flight.strip()
                    }
                )
                save_automatic_memory(
                    workflow_id=workflow_id,
                    airport=input_data["airport"],
                    memory_type="incident",
                    summary=f"Workflow disruption reported: {disruption.strip()}.",
                    created_by=user_id,
                    deduplication_key=(
                        f"incident:workflow-input:{workflow_id}:"
                        f"{disruption.strip().lower()}"
                    ),
                    evidence={
                        "source": "workflow_input",
                        "source_type": "application_or_user_reported",
                        "disruption": disruption.strip(),
                        "affected_flights": affected,
                        "operational_resources": (
                            decision_context.get("operational_resources", {})
                            if isinstance(decision_context, dict)
                            else {}
                        ),
                        "source_status": "unverified_workflow_report",
                        "confirmed_operational_event": False,
                        "advisory_only": True,
                    },
                    flight_instance_identity=(
                        affected[0] if len(affected) == 1 else None
                    ),
                    source_freshness="workflow_reported",
                )
        except Exception:
            from app.logger import logger
            logger.exception("Memory integration failed for workflow %s", workflow_id)

        return WorkflowResponse(
            workflow_id=workflow_id,
            workflow_type=request.workflow_type,
            status=final_status,
            requested_by=user_id,
            input_data=input_data,
            decision=final_decision,
            research_result=research_result,
            planning_result=planning_result,
            analysis_result=analysis_result,
            gate_result=gate_result,
            resource_result=resource_result,
            rule_results=rule_results,
            decision_context=decision_context,
            decision_recommendations=decision_recommendations,
            validation_warnings=identity_warnings,
        )

    finally:
        connection.close()


@router.get("/{workflow_id}")
def get_workflow(
    workflow_id: str,
    current_user: dict = Depends(get_current_user),
):
    connection = get_db_connection()

    try:
        row = connection.execute(
            """
            SELECT *
            FROM workflows
            WHERE workflow_id = ?
              AND requested_by = ?
            """,
            (
                workflow_id,
                current_user["user_id"],
            ),
        ).fetchone()

        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Workflow not found",
            )

        workflow = dict(row)

        workflow["input_data"] = json.loads(
            workflow["input_data"]
        )

        # Deserialize Research Agent result
        if workflow.get("research_result"):
            workflow["research_result"] = json.loads(
                workflow["research_result"]
            )
        else:
            workflow["research_result"] = None

        if workflow.get("planning_result"):
            workflow["planning_result"] = json.loads(
                workflow["planning_result"]
            )
        else:
            workflow["planning_result"] = None

        if workflow.get("analysis_result"):
            workflow["analysis_result"] = json.loads(
                workflow["analysis_result"]
            )
        else:
            workflow["analysis_result"] = None

        for field, fallback in (
            ("rule_results", []),
            ("gate_result", None),
            ("resource_result", None),
            ("decision_context", None),
            ("decision_recommendations", []),
        ):
            value = workflow.get(field)
            workflow[field] = json.loads(value) if value else fallback

        return workflow

    finally:
        connection.close()


@router.get("/{workflow_id}/status")
def get_workflow_status(
    workflow_id: str,
    current_user: dict = Depends(get_current_user),
):
    connection = get_db_connection()

    try:
        row = connection.execute(
            """
            SELECT workflow_id, status, decision
            FROM workflows
            WHERE workflow_id = ?
              AND requested_by = ?
            """,
            (
                workflow_id,
                current_user["user_id"],
            ),
        ).fetchone()

        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Workflow not found",
            )

        return {
            "workflow_id": row["workflow_id"],
            "status": row["status"],
            "decision": row["decision"],
        }

    finally:
        connection.close()