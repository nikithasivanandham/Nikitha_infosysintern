import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from app.agents.action_generator import ActionProposalBatch
from app.agents.action_schemas import ActionProposal
from app.api.action_approval import generate_workflow_action_proposals


class ActionProposalGenerationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "proposals.db"
        connection = sqlite3.connect(self.db_path)
        connection.executescript(
            """
            CREATE TABLE workflows (
                workflow_id TEXT PRIMARY KEY,
                requested_by TEXT NOT NULL,
                status TEXT NOT NULL,
                workflow_type TEXT NOT NULL,
                input_data TEXT NOT NULL,
                planning_result TEXT,
                research_result TEXT,
                rule_results TEXT,
                gate_result TEXT,
                analysis_result TEXT,
                resource_result TEXT,
                decision_context TEXT,
                decision_recommendations TEXT
            );
            CREATE TABLE action_proposals (
                action_id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                airport TEXT NOT NULL,
                action_type TEXT NOT NULL,
                description TEXT NOT NULL,
                target_flight TEXT,
                payload TEXT,
                validation_status TEXT NOT NULL,
                approval_status TEXT NOT NULL,
                execution_status TEXT NOT NULL,
                proposed_by TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        connection.execute(
            """
            INSERT INTO workflows (
                workflow_id, requested_by, status, workflow_type, input_data,
                planning_result, research_result, rule_results, gate_result,
                analysis_result, resource_result, decision_context,
                decision_recommendations
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "wf-planning-1",
                "operator-1",
                "planning_completed_pending_review",
                "airport_disruption",
                json.dumps({
                    "airport": "JFK",
                    "affected_flights": ["AA101"],
                    "disruption": "Reported delay",
                }),
                json.dumps({"research_requirements": ["verify delay"]}),
                json.dumps({"status": "partial_success", "data_mode": "synthetic"}),
                json.dumps([{"flight_number": "AA101", "results": []}]),
                json.dumps({"status": "skipped"}),
                json.dumps({"status": "completed", "assessments": []}),
                json.dumps({"status": "completed", "conflicts": []}),
                json.dumps({"missing_information": ["gate status unknown"]}),
                json.dumps([{"recommendation": "review evidence"}]),
            ),
        )
        connection.commit()
        connection.close()
        self.addCleanup(self.temp.cleanup)
        self.current_user = {"user_id": "operator-1", "role": "operator"}

    def db_connection(self):
        connection = sqlite3.connect(self.db_path, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def generate(self):
        return generate_workflow_action_proposals(
            "wf-planning-1",
            current_user=self.current_user,
        )

    def test_persisted_agent_outputs_are_used_and_retry_reuses_proposals(self):
        action = ActionProposal(
            action_type="recommend_flight_review",
            description="Request human review of flight delay evidence.",
            target_flight="AA101",
            payload={"reason": "Rule result needs review.", "risk_level": "medium"},
        )
        generated = ActionProposalBatch(actions=[action])
        with (
            patch("app.api.action_approval.get_db_connection", side_effect=self.db_connection),
            patch("app.api.action_approval.generate_action_proposals", return_value=generated) as generator,
            patch(
                "app.api.action_approval.validate_action",
                return_value=SimpleNamespace(errors=[], status="validated", is_valid=True),
            ),
            patch("app.api.action_approval._save_action_memory"),
            patch("app.api.action_approval.log_audit_event"),
        ):
            first = self.generate()
            second = self.generate()

        self.assertEqual(first["generated_count"], 1)
        self.assertFalse(first["reused_existing"])
        self.assertEqual(second["generated_count"], 1)
        self.assertTrue(second["reused_existing"])
        self.assertEqual(first["actions"][0]["action_id"], second["actions"][0]["action_id"])
        generator.assert_called_once()
        self.assertEqual(
            generator.call_args.kwargs["analysis_result"],
            {"status": "completed", "assessments": []},
        )
        self.assertEqual(
            generator.call_args.kwargs["resource_result"],
            {"status": "completed", "conflicts": []},
        )
        self.assertEqual(
            generator.call_args.kwargs["decision_context"],
            {"missing_information": ["gate status unknown"]},
        )
        self.assertEqual(
            generator.call_args.kwargs["decision_recommendations"],
            [{"recommendation": "review evidence"}],
        )
        connection = self.db_connection()
        try:
            count = connection.execute(
                "SELECT COUNT(*) AS count FROM action_proposals WHERE workflow_id = ?",
                ("wf-planning-1",),
            ).fetchone()["count"]
        finally:
            connection.close()
        self.assertEqual(count, 1)

    def test_concurrent_retry_cannot_start_a_second_generation(self):
        generation_started = threading.Event()
        release_generation = threading.Event()
        calls = []

        def delayed_generator(**kwargs):
            calls.append(kwargs)
            generation_started.set()
            if not release_generation.wait(timeout=5):
                raise TimeoutError("Test generation was not released.")
            return ActionProposalBatch(actions=[])

        with (
            patch("app.api.action_approval.get_db_connection", side_effect=self.db_connection),
            patch("app.api.action_approval.generate_action_proposals", side_effect=delayed_generator),
            patch("app.api.action_approval._save_action_memory"),
            patch("app.api.action_approval.log_audit_event"),
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            first_request = executor.submit(self.generate)
            self.assertTrue(generation_started.wait(timeout=5))
            with self.assertRaises(HTTPException) as raised:
                self.generate()
            self.assertEqual(raised.exception.status_code, 409)
            release_generation.set()
            first_result = first_request.result(timeout=5)
            retry_result = self.generate()

        self.assertEqual(first_result["generated_count"], 0)
        self.assertEqual(retry_result["generated_count"], 0)
        self.assertTrue(retry_result["reused_existing"])
        self.assertEqual(len(calls), 1)

    def test_action_proposal_schema_initializer_creates_generation_claim_table(self):
        from app.database.database import initialize_action_proposals_table

        with patch(
            "app.database.database.get_db_connection",
            side_effect=self.db_connection,
        ):
            initialize_action_proposals_table()

        connection = self.db_connection()
        try:
            table = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table'
                  AND name = 'action_proposal_generations'
                """
            ).fetchone()
        finally:
            connection.close()
        self.assertIsNotNone(table)

    def test_live_evidence_without_triggered_rule_returns_no_proposal(self):
        from app.agents.action_generator import generate_action_proposals

        with patch("app.agents.action_generator.research_settings.DATA_MODE", "live"):
            result = generate_action_proposals(
                workflow_id="wf-live-no-action",
                airport="JFK",
                planning_result={"planning_objective": "Assess reported status."},
                research_result={"data_mode": "live"},
                rule_results=[{
                    "flight_number": "AA101",
                    "results": [{
                        "rule_id": "RULE-001",
                        "evaluation_status": "EVALUATED",
                        "triggered": False,
                        "severity": "low",
                    }],
                }],
            )
        self.assertEqual(result.actions, [])

    def test_synthetic_no_action_workflow_does_not_call_llm(self):
        from app.agents.action_generator import generate_action_proposals

        with (
            patch("app.agents.action_generator.research_settings.DATA_MODE", "synthetic"),
            patch("app.agents.action_generator.get_llm") as get_llm,
        ):
            result = generate_action_proposals(
                workflow_id="wf-synthetic-no-action",
                airport="JFK",
                planning_result={
                    "status": "fallback_planning_used_pending_review",
                    "proposed_steps": ["Verify operational information."],
                    "triggered_findings": [],
                },
                research_result={
                    "data_mode": "synthetic",
                    "affected_flight_matches": [{
                        "row": {"operational_data": {"status": "delayed"}},
                    }],
                },
                rule_results=[{
                    "flight_number": "AA101",
                    "results": [
                        {
                            "rule_id": "RULE-001",
                            "evaluation_status": "EVALUATED",
                            "triggered": False,
                            "severity": "low",
                        },
                        {
                            "rule_id": "RULE-002",
                            "evaluation_status": "NOT_EVALUATED",
                            "triggered": False,
                            "severity": "unknown",
                        },
                    ],
                }, {"flight_number": "AA102", "results": None}],
                analysis_result={"status": "disabled", "assessments": None},
                resource_result={
                    "conflicts": None,
                    "advisory_recommendations": [{"severity": "low"}],
                },
                decision_recommendations=[],
            )

        self.assertEqual(result.actions, [])
        self.assertEqual(result.validation_results, [])
        get_llm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
