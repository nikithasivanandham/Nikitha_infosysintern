import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.api import action_approval, decisions
from app.core.dependencies import get_current_user


class DecisionAnalysisApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "decisions.db"
        self._create_tables()
        self.current_user = {"user_id": "operator-1", "username": "operator", "role": "operator"}
        self.app = FastAPI()
        self.app.include_router(decisions.router)
        self.app.include_router(action_approval.router)
        self.app.dependency_overrides[get_current_user] = lambda: self.current_user
        self.app.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.addCleanup(self.temp.cleanup)
        now = datetime.now(timezone.utc).isoformat()
        self.now = now
        self.board = {
            "data_mode": "synthetic",
            "cache_status": "hit",
            "sources": [{
                "source_id": "source-AI101",
                "provider": "cirium-synthetic",
                "data_type": "synthetic",
                "retrieved_at": now,
            }],
            "errors": [],
            "rows": [{
                "flight_id": "123456789012345",
                "direction": "arrival",
                "source_id": "source-AI101",
                "operational_data": {
                    "flight_number": "AI101",
                    "status": "delayed",
                    "arrival_delay_minutes": 45,
                    "scheduled_arrival": now,
                    "estimated_arrival": now,
                    "arrival_gate": "D1",
                    "arrival_terminal": "1",
                },
            }],
        }

    def _create_tables(self):
        connection = sqlite3.connect(self.db_path)
        connection.executescript(
            """
            CREATE TABLE workflows (
                workflow_id TEXT PRIMARY KEY,
                workflow_type TEXT NOT NULL,
                status TEXT NOT NULL,
                requested_by TEXT NOT NULL,
                input_data TEXT NOT NULL,
                decision TEXT,
                planning_result TEXT,
                research_result TEXT,
                rule_results TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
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
                reviewed_by TEXT,
                review_comment TEXT,
                execution_result TEXT,
                version INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                action TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT,
                details TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE flights (
                id INTEGER PRIMARY KEY,
                flight_number TEXT,
                origin_code TEXT,
                destination_code TEXT,
                scheduled_departure TEXT,
                estimated_departure TEXT,
                actual_departure TEXT,
                scheduled_arrival TEXT,
                estimated_arrival TEXT,
                actual_arrival TEXT,
                status TEXT,
                delay_minutes INTEGER,
                gate TEXT,
                terminal TEXT,
                risk_score INTEGER,
                updated_at TEXT
            );
            CREATE TABLE flight_dependencies (
                id INTEGER PRIMARY KEY,
                flight_id INTEGER,
                dependent_flight_id INTEGER,
                dependency_type TEXT,
                minimum_turnaround_minutes INTEGER
            );
            """
        )
        connection.commit()
        connection.close()

    def db_connection(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _post_analysis(
        self,
        board=None,
        *,
        airport="DEL",
        duplicate_recommendation=False,
        proposal_id=None,
        weather=None,
    ):
        with ExitStack() as stack:
            stack.enter_context(patch("app.api.decisions.get_db_connection", side_effect=self.db_connection))
            stack.enter_context(patch("app.api.decisions.airport_lookup.get_airport", return_value=SimpleNamespace(code=airport)))
            stack.enter_context(patch("app.api.decisions.airport_lookup.airport_runways", return_value=[]))
            self.last_board_mock = stack.enter_context(patch(
                "app.api.decisions.airport_board.board",
                return_value=json.loads(json.dumps(board or self.board)),
            ))
            stack.enter_context(patch(
                "app.api.decisions.get_weather_data",
                return_value=weather or {
                    "success": False, "airport_code": "DEL", "cached": False, "stale": False,
                    "reason": "Not available in test.",
                },
            ))
            stack.enter_context(patch(
                "app.agents.decision_agent.get_llm",
                side_effect=ValueError("test model unavailable"),
            ))
            if duplicate_recommendation:
                build_workflow = decisions.build_airport_workflow

                def build_with_duplicate():
                    workflow = build_workflow()
                    invoke = workflow.invoke

                    def invoke_with_duplicate(state):
                        result = invoke(state)
                        if result.get("decision_recommendations"):
                            additional = json.loads(json.dumps(result["decision_recommendations"][0]))
                            additional["decision_title"] = "Independent delay evidence review"
                            additional["proposed_action"] = (
                                "Ask an authorized operator to verify the delay using the current carrier notice."
                            )
                            result["decision_recommendations"].append(additional)
                        return result

                    return SimpleNamespace(invoke=invoke_with_duplicate)

                stack.enter_context(patch(
                    "app.api.decisions.build_airport_workflow",
                    side_effect=build_with_duplicate,
                ))
            if proposal_id is not None:
                stack.enter_context(patch(
                    "app.api.decisions._proposal_action_id",
                    side_effect=proposal_id,
                ))
            return self.client.post("/api/decisions/analyze", json={"airport_code": airport})

    def _get_queue(self, params=None):
        with patch("app.api.decisions.get_db_connection", side_effect=self.db_connection):
            return self.client.get("/api/decisions/queue", params=params)

    def test_opt_in_90_minute_scenario_crosses_all_agents_and_persists_pending_advice(self):
        import os

        from app.agents import workflow as workflow_agent
        from app.agents import resource_agent
        from app.research_agent.tools import cirium_tool

        with (
            patch.object(cirium_tool.settings, "DATA_MODE", "synthetic"),
            patch.dict(os.environ, {"AOCE_SYNTHETIC_CIRIUM_SCENARIO": "default"}),
        ):
            default_flight = cirium_tool.get_cirium_flights(
                "JFK", ["AA101"], [], mode="synthetic",
            ).flights[0].operational_data
            self.assertEqual(default_flight.departure_delay_minutes, 15)

        with (
            patch.object(cirium_tool.settings, "DATA_MODE", "synthetic"),
            patch.dict(os.environ, {
                "AOCE_SYNTHETIC_CIRIUM_SCENARIO": "affected_delay_90",
                "AOCE_DECISION_DELAY_MINUTES": "30",
            }),
        ):
            board = cirium_tool.get_airport_board("JFK")
            aa101_rows = [
                row for row in board["rows"]
                if row["operational_data"].get("flight_number") == "AA101"
            ]
            self.assertEqual(len(aa101_rows), 1)
            row = aa101_rows[0]
            operational = row["operational_data"]
            self.assertEqual(row["direction"], "departure")
            self.assertEqual(row["flight_id"], "AA101")
            self.assertEqual(operational["origin_airport"], "JFK")
            self.assertEqual(operational["destination_airport"], "LAX")
            self.assertEqual(operational["departure_delay_minutes"], 90)
            self.assertEqual(operational["arrival_delay_minutes"], 90)
            scheduled = datetime.fromisoformat(operational["scheduled_departure"])
            estimated = datetime.fromisoformat(operational["estimated_departure"])
            scheduled_arrival = datetime.fromisoformat(operational["scheduled_arrival"])
            estimated_arrival = datetime.fromisoformat(operational["estimated_arrival"])
            self.assertEqual(estimated - scheduled, timedelta(minutes=90))
            self.assertEqual(estimated_arrival - scheduled_arrival, timedelta(minutes=90))
            self.assertIsNotNone(scheduled.tzinfo)
            self.assertEqual(board["sources"][0]["provider"], "cirium-synthetic")
            self.assertEqual(
                board["sources"][0]["source_url"],
                "synthetic://flight/cirium/affected_delay_90",
            )

            captured_planning_input = {}
            deterministic_fallback = workflow_agent.generate_fallback_plan

            def capture_fallback(**kwargs):
                captured_planning_input.update(kwargs["operational_information"])
                return deterministic_fallback(**kwargs)

            with (
                patch(
                    "app.agents.workflow.generate_fallback_plan",
                    side_effect=capture_fallback,
                ),
                patch.object(resource_agent, "get_gate_records", return_value=[]),
                patch.object(resource_agent, "get_gate_inventory", return_value=[]),
                patch.object(
                    resource_agent,
                    "get_staff_resource_records",
                    return_value={"staff": [], "shifts": [], "allocations": []},
                ),
                patch.object(resource_agent, "get_latest_permission_records", return_value={}),
                patch.object(resource_agent, "get_airport_runways", return_value=[]),
                patch(
                    "app.services.memory_service.get_verified_memories",
                    return_value=[],
                ),
                patch(
                    "app.services.memory_service.get_short_term_memory",
                    return_value=None,
                ),
                patch(
                    "app.services.memory_service.upsert_short_term_memory",
                    return_value=None,
                ),
                patch(
                    "app.services.memory_service.save_automatic_memory",
                    return_value=None,
                ),
                patch(
                    "app.agents.workflow.app_settings.analysis_agent_enabled",
                    True,
                ),
            ):
                response = self._post_analysis(board=board, airport="JFK")

        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["airport"], "JFK")
        self.assertEqual(
            report["decision_context"]["research_sources"][0]["provider"],
            "cirium-synthetic",
        )
        self.assertEqual(report["decision_context"]["analysis_data_mode"], "synthetic")
        self.assertEqual(report["diagnostics"]["outcome"], "FINDINGS")
        self.assertEqual(report["diagnostics"]["findings_count"], 1)
        finding = report["findings"][0]
        self.assertEqual(finding["rule_id"], "DELAY_ESCALATION")
        self.assertEqual(finding["severity"], "high")
        self.assertEqual(finding["related_flights"], ["AA101"])
        evidence = finding["evidence"][0]
        self.assertEqual(evidence["provider"], "cirium-synthetic")
        self.assertEqual(evidence["facts"]["reported_delay_minutes"], 90)
        self.assertEqual(evidence["facts"]["direction"], "departure")
        self.assertFalse(evidence["stale"])

        analysis = report["analysis_result"]
        resource_context = analysis["resource_context"]
        self.assertEqual(resource_context["airport_code"], "JFK")
        self.assertEqual(len(resource_context["flight_instances"]), 1)
        self.assertEqual(
            resource_context["flight_instances"][0]["flight_instance_id"],
            "AA101",
        )
        self.assertEqual(
            resource_context["flight_instances"][0]["reported_departure_delay_minutes"],
            90,
        )

        resource_result = report["decision_context"]["operational_resources"]["resource_result"]
        self.assertEqual(resource_result["flight_coverage"]["available"], 1)
        self.assertEqual(resource_result["data_mode"], "synthetic")
        self.assertEqual(resource_result["gate_assessments"][0]["assigned_gate"], "G12")
        self.assertEqual(resource_result["gate_assessments"][0]["status"], "UNKNOWN")
        self.assertEqual(resource_result["runway_assessments"][0]["status"], "UNKNOWN")
        self.assertEqual(resource_result["staff_assessments"][0]["status"], "UNKNOWN")
        self.assertTrue(any(
            item["recommendation_id"].startswith("evidence-gap-")
            for item in resource_result["advisory_recommendations"]
        ))
        self.assertTrue(resource_result["missing_information"])
        self.assertEqual(
            captured_planning_input["resource_result"]["flight_coverage"]["available"],
            1,
        )
        self.assertEqual(
            captured_planning_input["resource_result"]["advisory_recommendations"],
            resource_result["advisory_recommendations"],
        )
        self.assertTrue(
            any("No gate inventory" in item for item in report["decision_context"]["airport_wide_evidence_gaps"])
        )
        self.assertTrue(
            any("No airport-assigned staff" in item for item in report["decision_context"]["airport_wide_evidence_gaps"])
        )
        self.assertEqual(
            report["decision_context"]["planning_status"],
            "fallback_planning_used_pending_review",
        )

        self.assertEqual(len(report["recommendations"]), 1)
        recommendation = report["recommendations"][0]
        self.assertTrue(recommendation["human_approval_required"])
        self.assertEqual(recommendation["approval_status"], "pending")
        self.assertEqual(recommendation["generation_mode"], "deterministic_fallback")
        self.assertTrue(recommendation["evidence_refs"])
        self.assertTrue(
            any("Human review required" in item for item in recommendation["safety_constraints"])
        )
        successful_analysis_flights = {
            item["flight_id"]
            for item in analysis["assessments"]
            if item.get("status") == "ok"
        }
        self.assertTrue(all(
            prediction["flight_id"] in successful_analysis_flights
            for prediction in recommendation["model_predictions"]
        ))

        with (
            patch("app.api.decisions.get_db_connection", side_effect=self.db_connection),
            patch("app.api.action_approval.get_db_connection", side_effect=self.db_connection),
        ):
            audit = self.client.get(f"/api/decisions/{report['workflow_id']}/audit")
            self.assertEqual(audit.status_code, 200, audit.text)
            self.assertEqual(
                audit.json()["audit"][0]["action"],
                "AI_DECISION_ANALYSIS_CREATED",
            )
            denied_review = self.client.patch(
                f"/actions/proposals/{recommendation['decision_id']}/review",
                json={
                    "decision": "approved",
                    "review_comment": "Operator role cannot approve.",
                    "expected_version": 1,
                },
            )
            self.assertEqual(denied_review.status_code, 403)

        connection = self.db_connection()
        try:
            proposal = connection.execute(
                """
                SELECT approval_status, execution_status
                FROM action_proposals
                WHERE action_id = ?
                """,
                (recommendation["decision_id"],),
            ).fetchone()
            self.assertEqual(tuple(proposal), ("pending", "not_started"))
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0],
                1,
            )
        finally:
            connection.close()

    def test_snapshot_identity_ignores_provider_refresh_ids_and_times(self):
        first = json.loads(json.dumps(self.board))
        first["data_mode"] = "live"
        first["snapshot_status"] = "LIVE"
        first["sources"][0]["source_url"] = "https://api.sky.cirium.com/v1/arrivals"
        first["weather"] = {
            "airport_code": "DEL",
            "observation_time": self.now,
            "retrieved_at": self.now,
            "visibility_m": 8000,
        }
        refreshed = json.loads(json.dumps(first))
        refreshed["snapshot_status"] = "FRESH_CACHED"
        refreshed["sources"][0]["source_id"] = "new-provider-request-id"
        refreshed["sources"][0]["retrieved_at"] = (
            datetime.now(timezone.utc) + timedelta(minutes=1)
        ).isoformat()
        refreshed["rows"][0]["source_id"] = "new-provider-request-id"
        refreshed["weather"]["retrieved_at"] = (
            datetime.now(timezone.utc) + timedelta(minutes=1)
        ).isoformat()

        self.assertEqual(
            decisions._snapshot_fingerprint("DEL", "operator-1", first),
            decisions._snapshot_fingerprint("DEL", "operator-1", refreshed),
        )

    def test_decision_analysis_reuses_snapshot_without_provider_refresh(self):
        board = json.loads(json.dumps(self.board))
        board.update({
            "data_mode": "live",
            "snapshot_status": "FRESH_CACHED",
            "cache_status": "hit",
            "provider_retrieved_at": self.now,
            "cache_timestamp": self.now,
            "provider_age_seconds": 12,
        })
        board["sources"][0].update({
            "provider": "cirium",
            "data_type": "live",
        })

        response = self._post_analysis(board=board)

        self.assertEqual(response.status_code, 200, response.text)
        self.last_board_mock.assert_called_once_with("DEL", snapshot_only=True)
        report = response.json()
        self.assertEqual(report["data_mode"], "live")
        self.assertEqual(report["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(report["provider_retrieved_at"], self.now)
        self.assertEqual(report["cache_timestamp"], self.now)
        self.assertEqual(report["diagnostics"]["snapshot_age_seconds"], 12)
        self.assertEqual(report["sources"][0]["provider"], "cirium")

    def test_snapshot_fingerprint_includes_rows_after_two_hundred(self):
        first = json.loads(json.dumps(self.board))
        first["rows"] = [
            {
                "flight_id": f"FLIGHT{index:04d}",
                "direction": "arrival",
                "operational_data": {"flight_number": f"AA{index:03d}"},
            }
            for index in range(205)
        ]
        changed = json.loads(json.dumps(first))
        changed["rows"][200]["operational_data"]["flight_number"] = "AA999"

        self.assertNotEqual(
            decisions._snapshot_fingerprint("DEL", "operator-1", first),
            decisions._snapshot_fingerprint("DEL", "operator-1", changed),
        )

    def record_review_audit(self, **kwargs):
        connection = self.db_connection()
        try:
            connection.execute(
                """
                INSERT INTO audit_logs (user_id, action, resource_type, resource_id, details)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    kwargs["user_id"],
                    kwargs["action"],
                    kwargs["resource_type"],
                    kwargs["resource_id"],
                    json.dumps(kwargs.get("details")),
                ),
            )
            connection.commit()
        finally:
            connection.close()

    def test_decision_analysis_preflight_allows_only_configured_frontend_origin(self):
        response = self.client.options(
            "/api/decisions/analyze",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.headers["access-control-allow-origin"],
            "http://localhost:5173",
        )
        self.assertEqual(response.headers["access-control-allow-credentials"], "true")
        self.assertNotEqual(response.headers["access-control-allow-origin"], "*")

    def test_analysis_still_requires_authentication_and_returns_cors_headers(self):
        self.app.dependency_overrides.clear()

        response = self.client.post(
            "/api/decisions/analyze",
            json={"airport_code": "DEL"},
            headers={"Origin": "http://localhost:5173"},
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.headers["access-control-allow-origin"],
            "http://localhost:5173",
        )
        self.assertEqual(response.json()["detail"], "Authentication token is required")

    def test_unexpected_analysis_error_returns_structured_cors_response(self):
        with patch(
            "app.api.decisions.airport_lookup.get_airport",
            side_effect=RuntimeError("mock endpoint failure"),
        ):
            response = self.client.post(
                "/api/decisions/analyze",
                json={"airport_code": "DEL"},
                headers={"Origin": "http://localhost:5173"},
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.headers["access-control-allow-origin"],
            "http://localhost:5173",
        )
        self.assertEqual(response.json()["detail"]["code"], "DECISION_ANALYSIS_FAILED")
        self.assertIn("backend logs", response.json()["detail"]["message"])

    def test_stale_persisted_board_is_retrospective_and_creates_no_action_proposals(self):
        stale = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        board_snapshot = {
            "data_mode": "stale_cached",
            "snapshot_status": "STALE_CACHED",
            "stale": True,
            "analysis_mode": "retrospective",
            "cache_status": "hit",
            "provider_retrieved_at": stale,
            "cache_timestamp": stale,
            "provider_age_seconds": 900,
            "sources": [{
                "source_id": "cirium-stale-AI101",
                "provider": "cirium",
                "data_type": "live",
                "retrieved_at": stale,
            }],
            "errors": [{"code": "CIRIUM_BUDGET_EXHAUSTED", "message": "No provider request was made."}],
            "rows": [{
                "flight_id": "AI101",
                "direction": "arrival",
                "source_id": "cirium-stale-AI101",
                "operational_data": {
                    "flight_number": "AI101",
                    "status": "delayed",
                    "arrival_delay_minutes": 90,
                    "scheduled_arrival": self.now,
                    "estimated_arrival": self.now,
                    "arrival_gate": "D1",
                    "arrival_terminal": "1",
                },
            }],
        }
        patches = [
            patch("app.api.decisions.get_db_connection", side_effect=self.db_connection),
            patch("app.api.decisions.airport_lookup.get_airport", return_value=SimpleNamespace(code="DEL")),
            patch("app.api.decisions.airport_lookup.airport_runways", return_value=[]),
            patch("app.api.decisions.airport_board.board", return_value=board_snapshot),
            patch("app.api.decisions.get_weather_data", return_value={
                "success": False, "airport_code": "DEL", "cached": False, "stale": False,
                "reason": "Not available in test.",
            }),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            response = self.client.post("/api/decisions/analyze", json={"airport_code": "DEL"})

        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["data_mode"], "stale_cached")
        self.assertEqual(report["analysis_mode"], "retrospective")
        self.assertEqual(report["snapshot_status"], "STALE_CACHED")
        self.assertEqual(report["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(report["recommendations"], [])
        self.assertTrue(report["findings"][0]["evidence"][0]["stale"])
        connection = self.db_connection()
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_proposals").fetchone()[0], 0)
        finally:
            connection.close()

    def test_analysis_is_persisted_idempotently_and_reuses_existing_review_and_audit(self):
        patches = [
            patch("app.api.decisions.get_db_connection", side_effect=self.db_connection),
            patch("app.api.action_approval.get_db_connection", side_effect=self.db_connection),
            patch("app.api.decisions.airport_lookup.get_airport", return_value=SimpleNamespace(code="DEL")),
            patch("app.api.decisions.airport_lookup.airport_runways", return_value=[]),
            patch(
                "app.api.decisions.airport_board.board",
                side_effect=lambda _airport, **_kwargs: self.board,
            ),
            patch("app.api.decisions.get_weather_data", return_value={
                "success": False, "airport_code": "DEL", "cached": False, "stale": False,
                "reason": "Not available in test.",
            }),
            patch("app.agents.decision_agent.get_llm", side_effect=ValueError("test model unavailable")),
            patch("app.api.action_approval.log_audit_event", side_effect=self.record_review_audit),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7]:
            first = self.client.post(
                "/api/decisions/analyze",
                json={"airport_code": "del"},
                headers={"Origin": "http://localhost:5173"},
            )
            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(
                first.headers["access-control-allow-origin"],
                "http://localhost:5173",
            )
            report = first.json()
            self.assertEqual(report["airport"], "DEL")
            self.assertIn("analysis_result", report)
            self.assertEqual(report["status"], "DEGRADED")
            self.assertEqual(len(report["findings"]), 1)
            self.assertEqual(report["diagnostics"]["outcome"], "FINDINGS")
            self.assertEqual(report["diagnostics"]["snapshot_source"], "synthetic_airport_board")
            self.assertEqual(report["diagnostics"]["arrivals_analyzed"], 1)
            self.assertEqual(report["diagnostics"]["findings_count"], 1)
            self.assertEqual(report["diagnostics"]["recommendations_count"], 1)
            self.assertEqual(report["recommendations"][0]["generation_mode"], "deterministic_fallback")
            self.assertEqual(report["recommendations"][0]["approval_status"], "pending")
            repeated = self.client.post("/api/decisions/analyze", json={"airport_code": "DEL"})
            self.assertEqual(repeated.status_code, 200, repeated.text)
            self.assertEqual(repeated.json()["workflow_id"], report["workflow_id"])
            self.assertEqual(len(repeated.json()["actions"]), 1)

            connection = self.db_connection()
            try:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM workflows").fetchone()[0], 1)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_proposals").fetchone()[0], 1)
            finally:
                connection.close()

            analysis_id = report["workflow_id"]
            detail = self.client.get(f"/api/decisions/{analysis_id}")
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual(
                detail.json()["analysis_result"],
                report["analysis_result"],
            )
            audit = self.client.get(f"/api/decisions/{analysis_id}/audit")
            self.assertEqual(audit.status_code, 200, audit.text)
            self.assertEqual(audit.json()["audit"][0]["action"], "AI_DECISION_ANALYSIS_CREATED")

            action_id = report["recommendations"][0]["decision_id"]
            unauthorized = self.client.patch(
                f"/actions/proposals/{action_id}/review",
                json={"decision": "approved", "review_comment": "Checked evidence.", "expected_version": 1},
            )
            self.assertEqual(unauthorized.status_code, 403)

            self.current_user.update(user_id="admin-1", username="admin", role="admin")
            approved = self.client.patch(
                f"/actions/proposals/{action_id}/review",
                json={"decision": "approved", "review_comment": "Reviewed evidence.", "expected_version": 1},
            )
            self.assertEqual(approved.status_code, 200, approved.text)
            self.assertEqual(approved.json()["version"], 2)

            listed = self.client.get("/api/decisions")
            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertEqual(listed.json()["overview"]["approved_decisions"], 1)
            self.assertEqual(listed.json()["analyses"][0]["recommendations"][0]["approval_status"], "approved")
            overview = self.client.get("/api/decisions/overview")
            self.assertEqual(overview.status_code, 200, overview.text)
            self.assertEqual(overview.json()["approved_decisions"], 1)
            self.assertEqual(overview.json()["pending_review"], 0)

            connection = self.db_connection()
            try:
                connection.execute(
                    "UPDATE action_proposals SET approval_status = 'pending', version = 3 WHERE action_id = ?",
                    (action_id,),
                )
                connection.commit()
            finally:
                connection.close()
            stale = self.client.patch(
                f"/actions/proposals/{action_id}/review",
                json={"decision": "rejected", "review_comment": "Stale version test.", "expected_version": 2},
            )
            self.assertEqual(stale.status_code, 409)

            rejected = self.client.patch(
                f"/actions/proposals/{action_id}/review",
                json={"decision": "rejected", "review_comment": "Rechecked and rejected.", "expected_version": 3},
            )
            self.assertEqual(rejected.status_code, 200, rejected.text)
            self.assertEqual(rejected.json()["approval_status"], "rejected")

    def test_changed_evidence_creates_a_new_proposal_without_replacing_the_previous_one(self):
        first = self._post_analysis()
        self.assertEqual(first.status_code, 200, first.text)
        old_action_id = first.json()["recommendations"][0]["decision_id"]

        changed_board = json.loads(json.dumps(self.board))
        changed_board["rows"][0]["operational_data"]["arrival_delay_minutes"] = 90
        second = self._post_analysis(changed_board)

        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotEqual(second.json()["workflow_id"], first.json()["workflow_id"])
        new_action_id = second.json()["recommendations"][0]["decision_id"]
        self.assertNotEqual(new_action_id, old_action_id)
        connection = self.db_connection()
        try:
            proposals = connection.execute(
                "SELECT action_id, approval_status FROM action_proposals ORDER BY created_at, action_id"
            ).fetchall()
            self.assertEqual(len(proposals), 2)
            self.assertEqual({row["action_id"] for row in proposals}, {old_action_id, new_action_id})
            self.assertEqual({row["approval_status"] for row in proposals}, {"pending"})
        finally:
            connection.close()

    def test_decision_context_uses_scoped_short_term_and_verified_memory_references(self):
        memory = {
            "memory_id": "verified-memory-1",
            "memory_type": "outcome",
            "summary": "Verified prior disruption outcome.",
            "verification_status": "verified",
            "verified_at": self.now,
            "source_freshness": "human_confirmed",
            "flight_instance_identity": "AI101",
            "record_class": "operational",
        }
        short_term_memory = {
            "context_id": "context-1",
            "workflow_id": "same-workflow",
            "active_disruption": "Prior review",
            "affected_flights": ["AI101"],
            "rule_results": [{"rule_id": "DELAY_ESCALATION"}],
            "generated_proposals": [{"action_id": "proposal-1"}],
            "expires_at": self.now,
        }
        with (
            patch(
                "app.services.memory_service.get_verified_memories",
                return_value=[memory],
            ) as get_verified_memories,
            patch(
                "app.services.memory_service.get_short_term_memory",
                return_value=short_term_memory,
            ) as get_short_term_memory,
        ):
            response = self._post_analysis()

        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        get_verified_memories.assert_called_once_with(
            airport="DEL",
            limit=5,
            disruption_terms=["delay", "disruption"],
            flight_number="AI101",
        )
        get_short_term_memory.assert_called_once_with(
            report["workflow_id"], "operator-1", "DEL"
        )
        context = report["decision_context"]
        self.assertEqual(context["historical_memory_status"], "available")
        self.assertEqual(context["historical_memories"][0]["memory_id"], "verified-memory-1")
        self.assertEqual(context["short_term_memory_status"], "available")
        self.assertEqual(context["short_term_memory_summary"]["rule_result_count"], 1)
        recommendation = report["recommendations"][0]
        self.assertEqual(
            recommendation["decision_context"]["historical_memories"][0]["memory_id"],
            "verified-memory-1",
        )
        self.assertEqual(recommendation["model_predictions"], [])
        connection = self.db_connection()
        try:
            row = connection.execute(
                "SELECT input_data FROM workflows WHERE workflow_id = ?",
                (report["workflow_id"],),
            ).fetchone()
            self.assertIn(
                "synthetic test scenario",
                json.loads(row["input_data"])["disruption"].lower(),
            )
        finally:
            connection.close()

    def test_equivalent_pending_proposal_is_reused_across_analysis_reports(self):
        first = self._post_analysis()
        self.assertEqual(first.status_code, 200, first.text)
        first_report = first.json()
        action_id = first_report["recommendations"][0]["decision_id"]

        updated_board = json.loads(json.dumps(self.board))
        updated_board["data_mode"] = "live"
        second = self._post_analysis(updated_board)

        self.assertEqual(second.status_code, 200, second.text)
        second_report = second.json()
        self.assertNotEqual(second_report["workflow_id"], first_report["workflow_id"])
        recommendation = second_report["recommendations"][0]
        self.assertEqual(recommendation["decision_id"], action_id)
        self.assertTrue(recommendation["proposal_reused"])
        self.assertEqual(
            recommendation["reused_from_analysis_id"],
            first_report["workflow_id"],
        )
        self.assertEqual(recommendation["approval_status"], "pending")
        queue = self._get_queue()
        self.assertEqual(queue.status_code, 200, queue.text)
        queue_data = queue.json()
        self.assertEqual(queue_data["counters"]["pending_action_proposals"], 1)
        self.assertEqual(queue_data["cases"]["total"], 1)
        self.assertEqual(queue_data["cases"]["items"][0]["proposal_count"], 1)
        self.assertEqual(queue_data["cases"]["items"][0]["analysis_count"], 2)
        connection = self.db_connection()
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM workflows").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_proposals").fetchone()[0], 1)
        finally:
            connection.close()

    def test_multiple_recommendations_for_one_finding_get_distinct_ids_and_preserve_reviews(self):
        first = self._post_analysis(duplicate_recommendation=True)
        self.assertEqual(first.status_code, 200, first.text)
        recommendations = first.json()["recommendations"]
        self.assertEqual(len(recommendations), 2)
        action_ids = [item["decision_id"] for item in recommendations]
        self.assertEqual(len(set(action_ids)), 2)

        self.current_user.update(user_id="admin-1", username="admin", role="admin")
        with patch("app.api.action_approval.get_db_connection", side_effect=self.db_connection), patch(
            "app.api.action_approval.log_audit_event", side_effect=self.record_review_audit,
        ):
            approved = self.client.patch(
                f"/actions/proposals/{action_ids[0]}/review",
                json={"decision": "approved", "review_comment": "Reviewed first action.", "expected_version": 1},
            )
            rejected = self.client.patch(
                f"/actions/proposals/{action_ids[1]}/review",
                json={"decision": "rejected", "review_comment": "Rejected second action.", "expected_version": 1},
            )
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(rejected.status_code, 200, rejected.text)

        changed_board = json.loads(json.dumps(self.board))
        changed_board["rows"][0]["operational_data"]["arrival_delay_minutes"] = 75
        next_analysis = self._post_analysis(changed_board)
        self.assertEqual(next_analysis.status_code, 200, next_analysis.text)

        connection = self.db_connection()
        try:
            rows = connection.execute(
                "SELECT action_id, approval_status, review_comment FROM action_proposals"
            ).fetchall()
            stored = {row["action_id"]: dict(row) for row in rows}
            self.assertEqual(len(stored), 3)
            self.assertEqual(stored[action_ids[0]]["approval_status"], "approved")
            self.assertEqual(stored[action_ids[0]]["review_comment"], "Reviewed first action.")
            self.assertEqual(stored[action_ids[1]]["approval_status"], "rejected")
            self.assertEqual(stored[action_ids[1]]["review_comment"], "Rejected second action.")
        finally:
            connection.close()

    def test_separate_generated_proposals_can_be_reviewed_without_execution(self):
        first = self._post_analysis()
        self.assertEqual(first.status_code, 200, first.text)
        first_report = first.json()
        self.assertEqual(first_report["recommendations"][0]["generation_mode"], "deterministic_fallback")

        changed_board = json.loads(json.dumps(self.board))
        changed_board["rows"][0]["operational_data"]["arrival_delay_minutes"] = 75
        second = self._post_analysis(changed_board)
        self.assertEqual(second.status_code, 200, second.text)
        second_report = second.json()
        self.assertEqual(second_report["recommendations"][0]["generation_mode"], "deterministic_fallback")

        proposal_ids = [
            first_report["recommendations"][0]["decision_id"],
            second_report["recommendations"][0]["decision_id"],
        ]
        self.assertEqual(len(set(proposal_ids)), 2)

        self.current_user.update(user_id="admin-1", username="admin", role="admin")
        with patch("app.api.action_approval.get_db_connection", side_effect=self.db_connection), patch(
            "app.api.action_approval.log_audit_event", side_effect=self.record_review_audit,
        ):
            approved = self.client.patch(
                f"/actions/proposals/{proposal_ids[0]}/review",
                json={
                    "decision": "approved",
                    "review_comment": "Approved after synthetic evidence review.",
                    "expected_version": 1,
                },
            )
            rejected = self.client.patch(
                f"/actions/proposals/{proposal_ids[1]}/review",
                json={
                    "decision": "rejected",
                    "review_comment": "Rejected after synthetic evidence review.",
                    "expected_version": 1,
                },
            )

        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        connection = self.db_connection()
        try:
            rows = connection.execute(
                """
                SELECT action_id, approval_status, execution_status, review_comment
                FROM action_proposals
                WHERE action_id IN (?, ?)
                """,
                proposal_ids,
            ).fetchall()
            stored = {row["action_id"]: dict(row) for row in rows}
            self.assertEqual(stored[proposal_ids[0]]["approval_status"], "approved")
            self.assertEqual(stored[proposal_ids[1]]["approval_status"], "rejected")
            self.assertEqual(
                {row["execution_status"] for row in stored.values()},
                {"not_started"},
            )
            self.assertEqual(
                stored[proposal_ids[0]]["review_comment"],
                "Approved after synthetic evidence review.",
            )
            self.assertEqual(
                stored[proposal_ids[1]]["review_comment"],
                "Rejected after synthetic evidence review.",
            )
            audit_rows = connection.execute(
                """
                SELECT action, resource_id FROM audit_logs
                WHERE resource_type = 'action_proposal'
                """
            ).fetchall()
            self.assertEqual(
                {(row["action"], row["resource_id"]) for row in audit_rows},
                {
                    ("AI_ACTION_APPROVED", proposal_ids[0]),
                    ("AI_ACTION_REJECTED", proposal_ids[1]),
                },
            )
        finally:
            connection.close()

    def test_stale_decision_evidence_blocks_approval_but_preserves_rejection(self):
        response = self._post_analysis()
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        action_id = report["recommendations"][0]["decision_id"]

        connection = self.db_connection()
        try:
            row = connection.execute(
                "SELECT planning_result FROM workflows WHERE workflow_id = ?",
                (report["workflow_id"],),
            ).fetchone()
            stored_report = json.loads(row["planning_result"])
            stored_report["analysis_mode"] = "mixed"
            evidence = stored_report["findings"][0]["evidence"][0]
            evidence["stale"] = True
            evidence["retrieved_at"] = (
                datetime.now(timezone.utc) - timedelta(hours=1)
            ).isoformat()
            connection.execute(
                "UPDATE workflows SET planning_result = ? WHERE workflow_id = ?",
                (json.dumps(stored_report), report["workflow_id"]),
            )
            connection.commit()
        finally:
            connection.close()

        self.current_user.update(user_id="admin-1", username="admin", role="admin")
        with patch("app.api.action_approval.get_db_connection", side_effect=self.db_connection), patch(
            "app.api.action_approval.log_audit_event", side_effect=self.record_review_audit,
        ):
            approved = self.client.patch(
                f"/actions/proposals/{action_id}/review",
                json={
                    "decision": "approved",
                    "review_comment": "Evidence needs current verification.",
                    "expected_version": 1,
                },
            )
            rejected = self.client.patch(
                f"/actions/proposals/{action_id}/review",
                json={
                    "decision": "rejected",
                    "review_comment": "Rejected pending current evidence.",
                    "expected_version": 1,
                },
            )

        self.assertEqual(approved.status_code, 409, approved.text)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        connection = self.db_connection()
        try:
            proposal = connection.execute(
                "SELECT approval_status, execution_status FROM action_proposals WHERE action_id = ?",
                (action_id,),
            ).fetchone()
            self.assertEqual(proposal["approval_status"], "rejected")
            self.assertEqual(proposal["execution_status"], "not_started")
        finally:
            connection.close()

    def test_action_id_collision_with_different_proposal_uses_fallback_without_overwrite(self):
        connection = self.db_connection()
        try:
            connection.execute(
                """
                INSERT INTO action_proposals (
                    action_id, workflow_id, airport, action_type, description,
                    target_flight, payload, validation_status, approval_status,
                    execution_status
                )
                VALUES ('forced-collision', 'legacy-workflow', 'DEL', 'recommend_flight_review',
                        'Preserve this legacy proposal.', 'AI999', '{}', 'validated',
                        'rejected', 'not_started')
                """
            )
            connection.commit()
        finally:
            connection.close()

        generate_id = decisions._proposal_action_id

        def colliding_id(fingerprint, collision_index=0):
            return "forced-collision" if collision_index == 0 else generate_id(fingerprint, collision_index)

        response = self._post_analysis(proposal_id=colliding_id)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotEqual(response.json()["recommendations"][0]["decision_id"], "forced-collision")

        connection = self.db_connection()
        try:
            legacy = connection.execute(
                "SELECT workflow_id, description, approval_status FROM action_proposals WHERE action_id = 'forced-collision'"
            ).fetchone()
            self.assertEqual(tuple(legacy), (
                "legacy-workflow", "Preserve this legacy proposal.", "rejected",
            ))
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_proposals").fetchone()[0], 2)
        finally:
            connection.close()

    def test_persistence_failure_rolls_back_analysis_and_all_proposals(self):
        validate_action = decisions.validate_action
        call_count = 0

        def fail_on_second_proposal(action):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise RuntimeError("injected proposal failure")
            return validate_action(action)

        with patch("app.api.decisions.validate_action", side_effect=fail_on_second_proposal):
            response = self._post_analysis(duplicate_recommendation=True)

        self.assertEqual(response.status_code, 500)
        connection = self.db_connection()
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM workflows").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_proposals").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0], 0)
        finally:
            connection.close()

    def test_concurrent_identical_requests_persist_one_analysis_and_proposal(self):
        with ExitStack() as stack:
            stack.enter_context(patch("app.api.decisions.get_db_connection", side_effect=self.db_connection))
            stack.enter_context(patch("app.api.decisions.airport_lookup.get_airport", return_value=SimpleNamespace(code="DEL")))
            stack.enter_context(patch("app.api.decisions.airport_lookup.airport_runways", return_value=[]))
            stack.enter_context(patch("app.api.decisions.airport_board.board", return_value=self.board))
            stack.enter_context(patch("app.api.decisions.get_weather_data", return_value={
                "success": False, "airport_code": "DEL", "cached": False, "stale": False,
                "reason": "Not available in test.",
            }))
            stack.enter_context(patch(
                "app.agents.decision_agent.get_llm",
                side_effect=ValueError("test model unavailable"),
            ))
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(
                    lambda _index: self.client.post(
                        "/api/decisions/analyze", json={"airport_code": "DEL"},
                    ),
                    range(2),
                ))

        self.assertTrue(all(response.status_code == 200 for response in responses), [r.text for r in responses])
        self.assertEqual(responses[0].json()["workflow_id"], responses[1].json()["workflow_id"])
        connection = self.db_connection()
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM workflows").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM action_proposals").fetchone()[0], 1)
        finally:
            connection.close()

    def test_analysis_counts_malformed_snapshot_rows_instead_of_returning_500(self):
        board_snapshot = json.loads(json.dumps(self.board))
        board_snapshot["rows"].append(None)
        patches = [
            patch("app.api.decisions.get_db_connection", side_effect=self.db_connection),
            patch("app.api.decisions.airport_lookup.get_airport", return_value=SimpleNamespace(code="DEL")),
            patch("app.api.decisions.airport_lookup.airport_runways", return_value=[]),
            patch("app.api.decisions.airport_board.board", return_value=board_snapshot),
            patch("app.api.decisions.get_weather_data", return_value={
                "success": False, "airport_code": "DEL", "cached": False, "stale": False,
                "reason": "Not available in test.",
            }),
            patch("app.agents.decision_agent.get_llm", side_effect=ValueError("test model unavailable")),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5]:
            response = self.client.post("/api/decisions/analyze", json={"airport_code": "DEL"})

        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertIsInstance(report["diagnostics"], dict)
        self.assertEqual(report["diagnostics"]["invalid_rows"], 1)
        self.assertEqual(
            report["diagnostics"]["rejected_rows_by_reason"]["unusable_records"],
            1,
        )
        self.assertEqual(report["diagnostics"]["arrivals_analyzed"], 1)
        self.assertEqual(report["diagnostics"]["departures_analyzed"], 0)

    def test_valid_snapshot_with_no_findings_is_not_insufficient_evidence(self):
        board_snapshot = json.loads(json.dumps(self.board))
        board_snapshot["rows"][0]["operational_data"]["arrival_delay_minutes"] = 0
        patches = [
            patch("app.api.decisions.get_db_connection", side_effect=self.db_connection),
            patch("app.api.decisions.airport_lookup.get_airport", return_value=SimpleNamespace(code="DEL")),
            patch("app.api.decisions.airport_lookup.airport_runways", return_value=[]),
            patch("app.api.decisions.airport_board.board", return_value=board_snapshot),
            patch("app.api.decisions.get_weather_data", return_value={
                "success": False, "airport_code": "DEL", "cached": False, "stale": False,
                "reason": "Not available in test.",
            }),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4]:
            response = self.client.post("/api/decisions/analyze", json={"airport_code": "DEL"})

        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        self.assertEqual(report["status"], "NO_FINDINGS")
        self.assertEqual(report["diagnostics"]["outcome"], "NO_FINDINGS")
        self.assertEqual(report["diagnostics"]["arrivals_analyzed"], 1)
        self.assertEqual(report["diagnostics"]["findings_count"], 0)
        self.assertEqual(report["diagnostics"]["recommendations_count"], 0)
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["recommendations"], [])

    def test_queue_groups_equivalent_findings_without_losing_proposals(self):
        response = self._post_analysis(duplicate_recommendation=True)
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()

        queue = self._get_queue()

        self.assertEqual(queue.status_code, 200, queue.text)
        data = queue.json()
        self.assertEqual(data["counters"]["findings_in_latest_analysis"], 1)
        self.assertEqual(data["counters"]["unique_active_review_cases"], 1)
        self.assertEqual(data["counters"]["pending_action_proposals"], 2)
        self.assertEqual(data["cases"]["total"], 1)
        case = data["cases"]["items"][0]
        self.assertEqual(case["airport"], "DEL")
        self.assertEqual(case["affected_flights"], ["AI101"])
        self.assertEqual(case["proposal_count"], 2)
        self.assertEqual(
            {item["proposal_id"] for item in case["proposals"]},
            {item["decision_id"] for item in report["recommendations"]},
        )
        self.assertEqual(len(case["recommendations"]), 2)

    def test_queue_filters_and_pages_without_loading_all_cases(self):
        for number in range(101, 112):
            board = json.loads(json.dumps(self.board))
            board["rows"][0]["operational_data"]["flight_number"] = f"AI{number}"
            board["rows"][0]["flight_id"] = f"provider-flight-{number}"
            response = self._post_analysis(board)
            self.assertEqual(response.status_code, 200, response.text)

        first_page = self._get_queue(
            {"airport": "del", "flight_number": "AI1", "page": 1, "page_size": 10},
        )
        self.assertEqual(first_page.status_code, 200, first_page.text)
        first_data = first_page.json()["cases"]
        self.assertEqual(first_data["total"], 11)
        self.assertEqual(first_data["page_size"], 10)
        self.assertEqual(len(first_data["items"]), 10)

        second_page = self._get_queue(
            {"airport": "DEL", "flight_number": "AI1", "page": 2, "page_size": 10},
        )
        self.assertEqual(second_page.status_code, 200, second_page.text)
        second_data = second_page.json()["cases"]
        self.assertEqual(second_data["total"], 11)
        self.assertEqual(len(second_data["items"]), 1)

        filtered = self._get_queue(
            {"severity": "critical", "issue_type": "flight_delay"},
        )
        self.assertEqual(filtered.status_code, 200, filtered.text)
        self.assertEqual(filtered.json()["cases"]["total"], 0)

    def test_stale_pending_proposal_moves_to_history_without_changing_review_state(self):
        response = self._post_analysis()
        self.assertEqual(response.status_code, 200, response.text)
        report = response.json()
        report["findings"][0]["evidence"][0]["retrieved_at"] = (
            datetime.now(timezone.utc) - timedelta(minutes=10)
        ).isoformat()
        connection = self.db_connection()
        try:
            connection.execute(
                "UPDATE workflows SET planning_result = ? WHERE workflow_id = ?",
                (json.dumps(report), report["workflow_id"]),
            )
            connection.commit()
        finally:
            connection.close()

        queue = self._get_queue()
        history = self._get_queue({"view": "history"})

        self.assertEqual(queue.status_code, 200, queue.text)
        self.assertEqual(queue.json()["cases"]["total"], 0)
        self.assertEqual(queue.json()["counters"]["pending_action_proposals"], 0)
        self.assertEqual(queue.json()["counters"]["historical_proposals"], 1)
        self.assertEqual(history.status_code, 200, history.text)
        archived_case = history.json()["cases"]["items"][0]
        self.assertEqual(archived_case["review_state"], "NEEDS_REVALIDATION")
        self.assertTrue(archived_case["proposals"][0]["stale"])

        connection = self.db_connection()
        try:
            status = connection.execute(
                "SELECT approval_status FROM action_proposals WHERE action_id = ?",
                (report["recommendations"][0]["decision_id"],),
            ).fetchone()["approval_status"]
            self.assertEqual(status, "pending")
        finally:
            connection.close()

    def test_partial_snapshot_absence_does_not_resolve_an_existing_case(self):
        first = self._post_analysis()
        self.assertEqual(first.status_code, 200, first.text)
        partial = {
            "data_mode": "live",
            "snapshot_status": "PARTIAL",
            "cache_status": "partial",
            "sources": [],
            "errors": [{"code": "PARTIAL_RESPONSE", "message": "One direction is unavailable."}],
            "rows": [],
        }
        later = self._post_analysis(partial)
        self.assertEqual(later.status_code, 200, later.text)
        self.assertEqual(later.json()["findings"], [])

        queue = self._get_queue()

        self.assertEqual(queue.status_code, 200, queue.text)
        data = queue.json()
        self.assertEqual(data["counters"]["findings_in_latest_analysis"], 0)
        self.assertEqual(data["cases"]["total"], 1)
        self.assertEqual(data["cases"]["items"][0]["review_state"], "PENDING")
        self.assertEqual(data["cases"]["items"][0]["proposals"][0]["approval_status"], "pending")

    def test_history_runs_are_paginated_and_saved_reports_remain_available(self):
        first = self._post_analysis()
        self.assertEqual(first.status_code, 200, first.text)
        changed = json.loads(json.dumps(self.board))
        changed["rows"][0]["operational_data"]["arrival_delay_minutes"] = 90
        second = self._post_analysis(changed)
        self.assertEqual(second.status_code, 200, second.text)

        response = self._get_queue(
            {"history_page": 1, "history_page_size": 10},
        )

        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["history_runs"]["total"], 2)
        self.assertEqual(len(data["history_runs"]["items"]), 2)
        with patch("app.api.decisions.get_db_connection", side_effect=self.db_connection):
            self.assertEqual(
                self.client.get(f"/api/decisions/{first.json()['workflow_id']}").status_code,
                200,
            )
            self.assertEqual(
                self.client.get(f"/api/decisions/{second.json()['workflow_id']}").status_code,
                200,
            )


if __name__ == "__main__":
    unittest.main()
