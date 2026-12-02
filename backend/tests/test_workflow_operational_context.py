import asyncio
import json
import sqlite3
import unittest
from unittest.mock import DEFAULT, patch

from fastapi import HTTPException

from app.agents import workflow as workflow_module
from app.api.workflow import get_workflow, start_workflow
from app.schemas.workflow import WorkflowCreate


class WorkflowOperationalContextTests(unittest.TestCase):
    def test_application_startup_initializes_gate_and_staff_tables(self):
        from app import main as app_module

        async def run_lifespan():
            async with app_module.lifespan(None):
                pass

        with patch.multiple(
            app_module,
            initialize_database=DEFAULT,
            initialize_workflow_table=DEFAULT,
            initialize_permission_requests_table=DEFAULT,
            initialize_audit_logs_table=DEFAULT,
            initialize_action_proposals_table=DEFAULT,
            initialize_memory_tables=DEFAULT,
            initialize_cirium_snapshot_table=DEFAULT,
            initialize_flight_database=DEFAULT,
            initialize_runway_database=DEFAULT,
            initialize_gate_assignments_table=DEFAULT,
            initialize_staff_tables=DEFAULT,
        ) as initializers:
            asyncio.run(run_lifespan())

        initializers["initialize_gate_assignments_table"].assert_called_once_with()
        initializers["initialize_staff_tables"].assert_called_once_with()

    def test_staff_initializer_creates_airport_assignment_schema(self):
        from app.database.connection import get_db_connection
        from app.database.staff_database import initialize_staff_tables

        initialize_staff_tables()
        connection = get_db_connection()
        try:
            table = connection.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'staff_airport_assignments'
                """
            ).fetchone()
            index = connection.execute(
                """
                SELECT 1
                FROM sqlite_master
                WHERE type = 'index'
                  AND name = 'idx_staff_one_active_airport'
                """
            ).fetchone()
        finally:
            connection.close()

        self.assertIsNotNone(table)
        self.assertIsNotNone(index)

    def test_analysis_and_decision_context_preserve_resource_outcomes(self):
        state = {
            "workflow_id": "workflow-test",
            "airport": "JFK",
            "affected_flights": ["AA101"],
            "gate_result": {"status": "skipped"},
            "gate_request": None,
            "staff_availability_checks": [{
                "staff_id": "STAFF-1",
                "requested_date": "2026-07-14",
                "start_time": "09:00",
                "end_time": "10:00",
            }],
            "permission_request_id": None,
            "rule_results": [{
                "flight_number": "AA101",
                "results": [
                    {
                        "rule_id": "RULE-003",
                        "evaluation_status": "NOT_EVALUATED",
                        "triggered": False,
                        "message": "Runway check unavailable.",
                    },
                    {
                        "rule_id": "RULE-004",
                        "evaluation_status": "NOT_EVALUATED",
                        "triggered": False,
                        "message": "Gate check was not evaluated.",
                    },
                    {
                        "rule_id": "RULE-007",
                        "evaluation_status": "EVALUATED",
                        "triggered": True,
                        "message": "Selected staff member is unavailable.",
                    },
                    {
                        "rule_id": "RULE-008",
                        "evaluation_status": "NOT_EVALUATED",
                        "triggered": False,
                        "message": "No permission request was supplied.",
                    },
                ],
                "runway_metadata": {
                    "status": "UNKNOWN",
                    "source": "STALE_MANUAL_REPORT",
                    "verified": False,
                },
            }],
        }

        with (
            patch.object(workflow_module.app_settings, "analysis_agent_enabled", False),
            patch.object(workflow_module, "model_available", return_value=False),
        ):
            analysis = workflow_module.analysis_agent_node(state)["analysis_result"]

        self.assertEqual(
            analysis["operational_context"]["runway_status"],
            "stale_unverified",
        )
        self.assertEqual(
            analysis["operational_context"]["staff_availability_status"],
            "evaluated_triggered",
        )
        self.assertEqual(
            analysis["operational_context"]["permission_status"],
            "not_evaluated",
        )

        decision_state = {
            **state,
            "research_result": {
                "status": "partial_success",
                "sources": [],
                "missing_information": [],
            },
            "analysis_result": analysis,
            "planning_result": {"status": "fallback_planning_used_pending_review"},
        }
        with patch.object(
            workflow_module,
            "generate_decision_recommendations",
            return_value=([], "deterministic_fallback", None),
        ):
            decision = workflow_module.decision_agent_node(decision_state)

        context = decision["decision_context"]
        self.assertEqual(context["gate_status"], "not_evaluated")
        self.assertEqual(context["runway_status"], "stale_unverified")
        self.assertEqual(
            context["staff_availability_status"],
            "evaluated_triggered",
        )
        self.assertEqual(context["permission_status"], "not_evaluated")
        self.assertEqual(
            context["operational_resources"]["staff_availability_checks"][0][
                "staff_id"
            ],
            "STAFF-1",
        )
        self.assertIn("RULE-007", context["rule_ids"])
        self.assertTrue(any(
            "Runway check unavailable" in item
            for item in context["missing_information"]
        ))

    def test_invalid_optional_resource_input_is_rejected_before_database_access(self):
        request = WorkflowCreate(
            workflow_type="airport_disruption",
            input_data={
                "airport": "JFK",
                "disruption": "Synthetic resource validation test.",
                "affected_flights": ["AA101"],
                "staff_availability_checks": [{
                    "staff_id": "STAFF-1",
                    "requested_date": "2026-07-14",
                    "start_time": "nine",
                    "end_time": "10:00",
                }],
            },
        )
        with patch("app.api.workflow.get_db_connection") as get_connection:
            with self.assertRaises(HTTPException) as raised:
                start_workflow(request, current_user={"user_id": "USR-test"})
        self.assertEqual(raised.exception.status_code, 422)
        get_connection.assert_not_called()

    def test_existing_workflow_retrieval_deserializes_resource_context(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        connection.execute(
            """
            CREATE TABLE workflows (
                workflow_id TEXT,
                workflow_type TEXT,
                status TEXT,
                requested_by TEXT,
                input_data TEXT,
                gate_result TEXT,
                decision_context TEXT,
                decision_recommendations TEXT,
                research_result TEXT,
                planning_result TEXT,
                analysis_result TEXT,
                rule_results TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO workflows (
                workflow_id, workflow_type, status, requested_by, input_data,
                gate_result, decision_context, decision_recommendations,
                research_result, planning_result, analysis_result, rule_results
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "workflow-existing",
                "airport_disruption",
                "completed",
                "USR-test",
                json.dumps({"airport": "JFK", "affected_flights": ["AA101"]}),
                json.dumps({"available": False}),
                json.dumps({"gate_status": "conflict_recorded"}),
                json.dumps([]),
                None,
                None,
                None,
                json.dumps([]),
            ),
        )
        connection.commit()

        with patch("app.api.workflow.get_db_connection", return_value=connection):
            result = get_workflow(
                "workflow-existing",
                current_user={"user_id": "USR-test"},
            )

        self.assertEqual(result["gate_result"]["available"], False)
        self.assertEqual(
            result["decision_context"]["gate_status"],
            "conflict_recorded",
        )
        self.assertEqual(result["decision_recommendations"], [])


if __name__ == "__main__":
    unittest.main()
