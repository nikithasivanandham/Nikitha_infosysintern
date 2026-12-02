import json
import sqlite3
import unittest
from unittest.mock import patch

from app.api.workflow import start_workflow
from app.schemas.workflow import WorkflowCreate


class WorkflowMemoryOrderTests(unittest.TestCase):
    def test_initial_short_term_memory_follows_workflow_insert(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute(
            """
            CREATE TABLE workflows (
                workflow_id TEXT PRIMARY KEY,
                workflow_type TEXT,
                status TEXT,
                requested_by TEXT,
                input_data TEXT,
                decision TEXT,
                planning_result TEXT,
                analysis_result TEXT,
                research_result TEXT,
                rule_results TEXT,
                gate_result TEXT,
                decision_context TEXT,
                decision_recommendations TEXT,
                updated_at TEXT
            )
            """
        )
        connection.commit()

        memory_calls = []
        persisted_results = []
        automatic_memories = []

        def capture_memory_upsert(**kwargs):
            row = connection.execute(
                "SELECT workflow_id FROM workflows WHERE workflow_id = ?",
                (kwargs["workflow_id"],),
            ).fetchone()
            if row is None:
                raise AssertionError("Workflow must exist before memory is created")
            memory_calls.append(kwargs)
            if kwargs["agent_execution_state"]["status"] == "completed":
                stored = connection.execute(
                    "SELECT gate_result, decision_context FROM workflows WHERE workflow_id = ?",
                    (kwargs["workflow_id"],),
                ).fetchone()
                persisted_results.append(dict(stored))
            return {"workflow_id": kwargs["workflow_id"]}

        class FakeWorkflow:
            @staticmethod
            def invoke(initial_state):
                return {
                    **initial_state,
                    "status": "planning_completed_pending_review",
                    "research_result": {
                        "status": "partial_success",
                        "data_mode": "synthetic",
                        "sources": [],
                    },
                    "planning_result": {
                        "status": "fallback_planning_used_pending_review",
                    },
                    "analysis_result": {"status": "disabled"},
                    "rule_results": [{
                        "flight_number": "AA101",
                        "decision_support": {
                            "decision": "HOLD",
                            "advisory_only": True,
                        },
                        "results": [],
                    }],
                    "gate_result": {
                        "airport_code": "JFK",
                        "flight_number": "AA101",
                        "gate_id": "G12",
                        "available": False,
                        "conflicting_flights": ["AA202"],
                    },
                    "decision_context": {
                        "gate_status": "conflict_recorded",
                        "permission_status": "not_evaluated",
                        "operational_resources": {
                            "gate_request": {
                                "airport_code": "JFK",
                                "flight_number": "AA101",
                                "gate_id": "G12",
                            },
                        },
                    },
                    "decision_recommendations": [],
                }

        with (
            patch("app.api.workflow.get_db_connection", return_value=connection),
            patch("app.api.workflow.build_airport_workflow", return_value=FakeWorkflow()),
            patch("app.api.airport_board.board", return_value={
                "airport": {"iata": "JFK"},
                "rows": [{
                    "flight_id": "jfk-aa101",
                    "direction": "departure",
                    "source_id": "source-jfk",
                    "operational_data": {
                        "flight_number": "AA101",
                        "origin_airport": "JFK",
                        "destination_airport": "LAX",
                        "scheduled_departure": "2026-07-14T09:00:00Z",
                    },
                }],
                "sources": [{
                    "source_id": "source-jfk",
                    "provider": "cirium-synthetic",
                    "data_type": "synthetic",
                    "retrieved_at": "2026-07-14T08:00:00Z",
                }],
                "errors": [],
                "data_mode": "synthetic",
                "snapshot_status": "FRESH_CACHED",
                "cache_status": "hit",
                "stale": False,
                "provider_retrieved_at": "2026-07-14T08:00:00Z",
                "cache_timestamp": "2026-07-14T08:00:00Z",
                "provider_age_seconds": 60,
                "snapshot_age_seconds": 60,
                "snapshot_fingerprint": "a" * 64,
            }) as cached_board,
            patch(
                "app.services.memory_service.upsert_short_term_memory",
                side_effect=capture_memory_upsert,
            ),
            patch(
                "app.services.memory_service.save_automatic_memory",
                side_effect=lambda **kwargs: automatic_memories.append(kwargs),
            ),
        ):
            result = start_workflow(
                WorkflowCreate(
                    workflow_type="airport_disruption_planning",
                    input_data={
                        "airport": "JFK",
                        "disruption": "Synthetic workflow test scenario.",
                        "affected_flights": ["AA101"],
                        "gate_request": {
                            "airport_code": "JFK",
                            "flight_number": "AA101",
                            "gate_id": "G12",
                            "start_minute": 540,
                            "end_minute": 600,
                        },
                        "runway_code": "09L",
                        "staff_availability_checks": [{
                            "staff_id": "STAFF-1",
                            "requested_date": "2026-07-14",
                            "start_time": "09:00",
                            "end_time": "10:00",
                        }],
                        "permission_request_id": "permission-1",
                    },
                ),
                current_user={"user_id": "USR-test"},
            )

        self.assertEqual(result.status, "planning_completed_pending_review")
        self.assertEqual(result.decision, "HOLD")
        cached_board.assert_called_once_with("JFK", snapshot_only=True)
        self.assertEqual(result.gate_result["available"], False)
        self.assertEqual(
            result.decision_context["gate_status"],
            "conflict_recorded",
        )
        self.assertEqual(
            result.input_data["staff_availability_checks"][0]["staff_id"],
            "STAFF-1",
        )
        self.assertEqual(len(memory_calls), 2)
        self.assertEqual(
            memory_calls[0]["agent_execution_state"],
            {"status": "started", "stage": "langgraph"},
        )
        self.assertEqual(
            memory_calls[1]["agent_execution_state"],
            {"status": "completed", "stage": "decision_agent"},
        )
        self.assertEqual(
            memory_calls[1]["planning_context"]["gate_result"]["available"],
            False,
        )
        self.assertEqual(
            json.loads(persisted_results[0]["gate_result"])["available"],
            False,
        )
        self.assertEqual(
            json.loads(persisted_results[0]["decision_context"])["gate_status"],
            "conflict_recorded",
        )
        workflow_input_memory = automatic_memories[-1]
        self.assertEqual(
            workflow_input_memory["evidence"]["operational_resources"][
                "gate_request"
            ]["gate_id"],
            "G12",
        )
