import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from app.database import database as database_module
from app.database import audit as audit_module
from app.services import memory_service
from app.research_agent.synthesis import build_evidence_bundle
from app.research_agent.schemas import (
    DataMode,
    DisruptionType,
    ResearchRequest,
    ResultStatus,
)
from app.research_agent.graph import synthesize_research_result
from app.research_agent.tools import flight_integration
from app.research_agent.tools.flight_tool import FlightToolOutput
from app.research_agent.schemas import (
    FlightLookupStatus,
    FlightOperationalData,
    FlightResult,
    SourceRecord,
)
from app.api.workflow import _flight_identity_warnings


class MemorySubsystemTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "memory.db"

        def get_connection():
            connection = sqlite3.connect(self.db_path, timeout=10)
            connection.row_factory = sqlite3.Row
            return connection

        self.connection_patch = patch(
            "app.database.connection.get_db_connection",
            side_effect=get_connection,
        )
        self.connection_patch.start()
        self.addCleanup(self.connection_patch.stop)

        self.memory_connection_patch = patch.object(
            memory_service,
            "get_db_connection",
            side_effect=get_connection,
        )
        self.memory_connection_patch.start()
        self.addCleanup(self.memory_connection_patch.stop)

        self.database_connection_patch = patch.object(
            database_module,
            "get_db_connection",
            side_effect=get_connection,
        )
        self.database_connection_patch.start()
        self.addCleanup(self.database_connection_patch.stop)

        self.audit_connection_patch = patch.object(
            audit_module,
            "get_db_connection",
            side_effect=get_connection,
        )
        self.audit_connection_patch.start()
        self.addCleanup(self.audit_connection_patch.stop)

        connection = get_connection()
        connection.execute(
            """
            CREATE TABLE workflows (
                workflow_id TEXT PRIMARY KEY,
                input_data TEXT NOT NULL,
                research_result TEXT,
                analysis_result TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE action_proposals (
                action_id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                airport TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT,
                action TEXT,
                resource_type TEXT,
                resource_id TEXT,
                details TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.commit()
        connection.close()

        database_module.initialize_memory_tables()

    def tearDown(self):
        self.temp.cleanup()

    def test_short_term_context_is_isolated_by_user_and_workflow(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-1", '{"airport":"BLR","affected_flights":["AIC101"]}'),
        )
        connection.commit()
        connection.close()
        context = memory_service.upsert_short_term_memory(
            workflow_id="wf-1",
            user_id="u-1",
            airport="BLR",
            active_disruption="weather",
            affected_flights=["AIC101"],
        )
        self.assertEqual(context["airport"], "BLR")
        self.assertIsNone(
            memory_service.get_short_term_memory("wf-1", "u-2", "BLR")
        )

    def test_automatic_memory_is_deduplicated_and_verified_retrieval_is_bounded(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-2", '{"airport":"BLR","affected_flights":["AIC101"]}'),
        )
        connection.commit()
        connection.close()

        first = memory_service.save_automatic_memory(
            workflow_id="wf-2",
            airport="BLR",
            memory_type="lesson",
            summary="Verify gate compatibility before reassignment.",
            created_by="u-1",
            deduplication_key="lesson:test:gate",
            evidence={"source": "verified_test"},
            source_freshness="human_confirmed",
        )
        second = memory_service.save_automatic_memory(
            workflow_id="wf-2",
            airport="BLR",
            memory_type="lesson",
            summary="Duplicate lesson.",
            created_by="u-1",
            deduplication_key="lesson:test:gate",
            evidence={"source": "duplicate"},
        )
        self.assertEqual(first["memory_id"], second["memory_id"])

        verified = memory_service.verify_memory(
            first["memory_id"],
            "admin-1",
            "verified",
            {"review_note": "Supported by test evidence"},
        )
        self.assertEqual(verified["verification_status"], "verified")
        retrieved = memory_service.get_verified_memories(
            airport="BLR",
            limit=1,
            disruption_terms=["gate"],
        )
        self.assertEqual(len(retrieved), 1)

    def test_outcome_does_not_claim_execution_from_approval(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-3", '{"airport":"BLR"}'),
        )
        connection.execute(
            "INSERT INTO action_proposals (action_id, workflow_id, airport) VALUES (?, ?, ?)",
            ("proposal-1", "wf-3", "BLR"),
        )
        connection.commit()
        connection.close()

        outcome = memory_service.record_outcome(
            memory_id="proposal-1",
            workflow_id="wf-3",
            airport="BLR",
            outcome_status="unknown",
            summary="Outcome unknown pending confirmation.",
            confirmer_id="admin-1",
            evidence={"source": "human_confirmation"},
            proposal_id="proposal-1",
        )
        self.assertEqual(outcome["outcome_status"], "unknown")
        self.assertNotEqual(outcome["evidence"].get("execution_status"), "completed")
        self.assertEqual(outcome["verification_status"], "verified")

    def test_short_term_context_expires_and_is_removed(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-expire", '{"airport":"BLR","affected_flights":[]}'),
        )
        connection.commit()
        connection.close()
        memory_service.upsert_short_term_memory(
            workflow_id="wf-expire",
            user_id="u-expire",
            airport="BLR",
            retention_minutes=1,
        )
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "UPDATE short_term_memories SET expires_at = '2000-01-01 00:00:00' "
            "WHERE workflow_id = 'wf-expire'"
        )
        connection.commit()
        connection.close()

        self.assertIsNone(
            memory_service.get_short_term_memory("wf-expire", "u-expire", "BLR")
        )
        self.assertEqual(memory_service.expire_short_term_memories(), 0)

    def test_five_category_records_persist_and_filter(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-five", '{"airport":"BLR","affected_flights":["AIC101"]}'),
        )
        connection.execute(
            "INSERT INTO action_proposals (action_id, workflow_id, airport) VALUES (?, ?, ?)",
            ("proposal-five", "wf-five", "BLR"),
        )
        connection.commit()
        connection.close()

        records = []
        records.append(memory_service.save_automatic_memory(
            workflow_id="wf-five",
            airport="BLR",
            memory_type="incident",
            summary="Synthetic gate conflict incident.",
            created_by="u-five",
            deduplication_key="incident:five",
            evidence={"source": "synthetic"},
            flight_instance_identity="AIC101",
        ))
        records.append(memory_service.save_automatic_memory(
            workflow_id="wf-five",
            airport="BLR",
            memory_type="action",
            summary="Synthetic gate reassignment proposal.",
            created_by="u-five",
            deduplication_key="action:five",
            evidence={"source": "synthetic"},
            action_id="proposal-five",
            proposal_id="proposal-five",
            flight_instance_identity="AIC101",
        ))
        records.append(memory_service.capture_human_decision(
            workflow_id="wf-five",
            airport="BLR",
            action_id="proposal-five",
            decision="approved",
            reviewer_id="admin-five",
            review_comment="Synthetic approval",
            target_flight="AIC101",
        ))
        records.append(memory_service.record_outcome(
            memory_id="proposal-five",
            workflow_id="wf-five",
            airport="BLR",
            outcome_status="resolved",
            summary="Synthetic gate conflict resolved.",
            confirmer_id="admin-five",
            evidence={"source": "synthetic_human_confirmation"},
            proposal_id="proposal-five",
        ))
        records.append(memory_service.save_automatic_memory(
            workflow_id="wf-five",
            airport="BLR",
            memory_type="lesson",
            summary="Verify gate compatibility before reassignment.",
            created_by="u-five",
            deduplication_key="lesson:five",
            evidence={"source": "synthetic"},
        ))

        for record in records:
            self.assertTrue(record["memory_id"])
            self.assertIn(record["memory_type"], {
                "incident", "decision", "action", "outcome", "lesson"
            })

        incident_items, incident_total = memory_service.get_all_memories(
            memory_type="incident",
            airport="BLR",
            flight_number="AIC101",
        )
        self.assertEqual(incident_total, 1)
        self.assertEqual(incident_items[0]["memory_type"], "incident")

        lesson_items, lesson_total = memory_service.get_all_memories(
            memory_type="lesson",
            airport="BLR",
        )
        self.assertEqual(lesson_total, 1)

        lesson_id = lesson_items[0]["memory_id"]
        verified_lesson = memory_service.verify_lesson(
            lesson_id,
            "admin-five",
            {"review_note": "Synthetic verified lesson"},
        )
        self.assertEqual(verified_lesson["verification_status"], "verified")
        retrieved = memory_service.get_verified_memories(
            airport="BLR",
            limit=20,
            flight_number="AIC101",
            disruption_terms=["gate", "compatibility"],
        )
        retrieved_types = {item["memory_type"] for item in retrieved}
        self.assertIn("lesson", retrieved_types)

    def test_persistence_across_reconnections_and_unverified_exclusion(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-restart", '{"airport":"BLR","affected_flights":["AIC101"]}'),
        )
        connection.commit()
        connection.close()

        pending = memory_service.save_automatic_memory(
            workflow_id="wf-restart",
            airport="BLR",
            memory_type="incident",
            summary="Pending synthetic incident.",
            created_by="u-restart",
            deduplication_key="incident:restart",
            evidence={"source": "synthetic"},
        )

        verified = memory_service.save_automatic_memory(
            workflow_id="wf-restart",
            airport="BLR",
            memory_type="lesson",
            summary="Verified synthetic lesson.",
            created_by="u-restart",
            deduplication_key="lesson:restart",
            evidence={"source": "synthetic"},
        )
        memory_service.verify_memory(
            verified["memory_id"],
            "admin-restart",
            "verified",
            {"review_note": "Synthetic verification"},
        )

        reconnected = memory_service.get_memory_by_id(pending["memory_id"])
        self.assertIsNotNone(reconnected)
        self.assertEqual(reconnected["verification_status"], "pending")

        retrieved = memory_service.get_verified_memories(
            airport="BLR",
            limit=20,
            disruption_terms=["synthetic", "lesson"],
        )
        retrieved_ids = {item["memory_id"] for item in retrieved}
        self.assertIn(verified["memory_id"], retrieved_ids)
        self.assertNotIn(pending["memory_id"], retrieved_ids)

    def test_research_evidence_bundle_has_traceable_verified_memory(self):
        request = ResearchRequest(
            request_id="req-memory",
            workflow_id="wf-memory",
            airport_code="BLR",
            disruption_type=DisruptionType.delay,
            disruption_description="Gate delay",
            affected_flights=["AIC101"],
            research_requirements=["Analyze gate delay"],
            planning_objective="Provide advisory context",
            data_mode=DataMode.synthetic,
        )
        memory = {
            "memory_id": "memory-trace-1",
            "memory_type": "lesson",
            "summary": "Verify gate compatibility before reassignment.",
            "airport": "BLR",
            "verified_at": "2026-11-22 10:00:00",
            "source_freshness": "human_confirmed",
            "freshness_status": "fresh",
            "evidence": {
                "source": "synthetic",
                "reference": "SYNTHETIC-GATE-1",
            },
        }
        bundle = build_evidence_bundle(
            request=request,
            findings=[],
            sources=[],
            missing_information=[],
            errors=[],
            historical_memories=[memory],
        )
        historical = bundle["verified_historical_context"]
        self.assertEqual(historical[0]["memory_id"], "memory-trace-1")
        self.assertEqual(historical[0]["provenance"]["reference"], "SYNTHETIC-GATE-1")

    def test_live_research_treats_verified_memory_as_advisory_only(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-live-memory", '{"airport":"BLR","affected_flights":["AIC101"]}'),
        )
        connection.commit()
        connection.close()

        lesson = memory_service.save_automatic_memory(
            workflow_id="wf-live-memory",
            airport="BLR",
            memory_type="lesson",
            summary="Verify synthetic gate compatibility.",
            created_by="u-live",
            deduplication_key="lesson:live:test",
            evidence={"source": "synthetic"},
        )
        memory_service.verify_memory(
            lesson["memory_id"],
            "admin-live",
            "verified",
            {"review_note": "Synthetic verification"},
        )

        request = ResearchRequest(
            request_id="req-live-memory",
            workflow_id="wf-live-memory",
            airport_code="BLR",
            disruption_type=DisruptionType.delay,
            disruption_description="Gate delay",
            affected_flights=["AIC101"],
            research_requirements=["Analyze gate delay"],
            data_mode=DataMode.live,
        )
        updates = synthesize_research_result({
            "request": request,
            "status": ResultStatus.partial_success,
            "findings": [],
            "sources": [],
            "missing_information": ["live evidence unavailable in test"],
            "errors": [],
            "llm": None,
        })
        diagnostic = " ".join(updates["missing_information"])
        self.assertIn("Live research evidence takes precedence", diagnostic)
        self.assertIn(lesson["memory_id"], diagnostic)

    def test_synthetic_records_are_classified_and_excluded_from_verified_retrieval(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            (
                "wf-safety-synthetic",
                '{"airport":"DEL","disruption":"SYNTHETIC PLANNING TEST - not a verified live incident","affected_flights":["AI102"]}',
            ),
        )
        connection.execute(
            "INSERT INTO action_proposals (action_id, workflow_id, airport) VALUES (?, ?, ?)",
            ("proposal-synthetic", "wf-safety-synthetic", "DEL"),
        )
        connection.commit()
        connection.close()

        incident = memory_service.save_automatic_memory(
            workflow_id="wf-safety-synthetic",
            airport="DEL",
            memory_type="incident",
            summary="Synthetic hypothetical disruption for AI102.",
            created_by="operator-test",
            deduplication_key="incident:safety:ai102",
            evidence={"source": "synthetic_mock", "confirmed_operational_event": False},
            flight_instance_identity="AI102",
        )
        decision = memory_service.capture_human_decision(
            workflow_id="wf-safety-synthetic",
            airport="DEL",
            action_id="proposal-synthetic",
            decision="approved",
            reviewer_id="admin-test",
            review_comment="Approval for synthetic testing only",
            target_flight="AI102",
        )

        classified = memory_service.get_memory_by_id(decision["memory_id"])
        self.assertEqual(classified["record_class"], "synthetic_test")
        self.assertFalse(classified["real_world_eligible"])

        with self.assertRaisesRegex(ValueError, "Synthetic/test"):
            memory_service.verify_memory(
                incident["memory_id"],
                "admin-test",
                "verified",
                {"review_note": "Attempted synthetic verification"},
            )

        synthetic_outcome = memory_service.record_outcome(
            memory_id="proposal-synthetic",
            workflow_id="wf-safety-synthetic",
            airport="DEL",
            outcome_status="resolved",
            summary="Synthetic outcome",
            confirmer_id="admin-test",
            evidence={"source": "synthetic_confirmation"},
            proposal_id="proposal-synthetic",
        )
        self.assertEqual(synthetic_outcome["record_class"], "synthetic_test")
        self.assertFalse(synthetic_outcome["real_world_eligible"])
        self.assertEqual(synthetic_outcome["verification_status"], "pending")

        retrieved = memory_service.get_verified_memories(
            airport="DEL",
            limit=20,
            disruption_terms=["synthetic", "AI102"],
            flight_number="AI102",
        )
        retrieved_ids = {item["memory_id"] for item in retrieved}
        self.assertNotIn(incident["memory_id"], retrieved_ids)
        self.assertNotIn(decision["memory_id"], retrieved_ids)

    def test_synthetic_workflow_data_mode_is_persisted_as_ineligible_memory(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            """
            INSERT INTO workflows (
                workflow_id, input_data, research_result, analysis_result
            ) VALUES (?, ?, ?, ?)
            """,
            (
                "wf-synthetic-data-mode",
                '{"airport":"JFK","disruption":"Delay evidence fixture","affected_flights":["AA101"]}',
                '{"data_mode":"synthetic"}',
                '{"input_data_mode":"synthetic"}',
            ),
        )
        connection.commit()
        connection.close()

        memory = memory_service.save_automatic_memory(
            workflow_id="wf-synthetic-data-mode",
            airport="JFK",
            memory_type="incident",
            summary="Synthetic delay evidence fixture.",
            created_by="operator-test",
            deduplication_key="incident:synthetic:data-mode",
            evidence={
                "source": "workflow_input",
                "confirmed_operational_event": True,
            },
        )

        self.assertEqual(memory["evidence"]["scenario_class"], "synthetic_test")
        self.assertTrue(memory["evidence"]["synthetic"])
        self.assertFalse(memory["evidence"]["confirmed_operational_event"])
        self.assertFalse(memory["evidence"]["real_world_eligible"])
        self.assertEqual(memory["source_freshness"], "synthetic_test")
        self.assertEqual(memory["verification_status"], "pending")
        self.assertFalse(memory["real_world_eligible"])
        self.assertEqual(memory["record_class"], "synthetic_test")
        verified = memory_service.get_verified_memories(
            airport="JFK",
            limit=20,
            disruption_terms=["AA101"],
            flight_number="AA101",
        )
        self.assertNotIn(memory["memory_id"], {item["memory_id"] for item in verified})

    def test_cirium_only_first_to_second_workflow_lifecycle(self):
        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-cirium-first", '{"airport":"DEL","affected_flights":["AI101","6E204"]}'),
        )
        connection.execute(
            "INSERT INTO action_proposals (action_id, workflow_id, airport) VALUES (?, ?, ?)",
            ("proposal-cirium-first", "wf-cirium-first", "DEL"),
        )
        connection.commit()
        connection.close()

        now = datetime.now(timezone.utc)
        source = SourceRecord(
            source_id="cirium-synthetic-del-board",
            provider="cirium",
            data_type="synthetic",
            retrieved_at=now,
            source_url="synthetic://cirium/del",
        )

        def mocked_cirium(*args, **kwargs):
            arrival = {
                "flight_number": "AI101",
                "origin_airport": "BOM",
                "destination_airport": "DEL",
                "status": "delayed",
                "scheduled_arrival": now.isoformat(),
                "estimated_arrival": (now + timedelta(minutes=45)).isoformat(),
                "arrival_delay_minutes": 45,
                "arrival_gate": "D1",
                "arrival_terminal": "1",
            }
            departure = {
                "flight_number": "6E204",
                "origin_airport": "DEL",
                "destination_airport": "BLR",
                "status": "scheduled",
                "scheduled_departure": (now + timedelta(minutes=30)).isoformat(),
                "estimated_departure": (now + timedelta(minutes=30)).isoformat(),
                "departure_gate": "G05",
                "departure_terminal": "1",
            }
            return FlightToolOutput(
                flights=[],
                sources=[source],
                errors=[],
            )

        def no_opensky(*args, **kwargs):
            self.fail("OpenSky must not be invoked for the Cirium memory lifecycle")

        with patch.object(
            flight_integration,
            "get_cirium_flights",
            side_effect=mocked_cirium,
        ), patch.object(
            flight_integration,
            "get_flights",
            side_effect=no_opensky,
        ):
            output = flight_integration.get_integrated_flights(
                "DEL",
                ["AI101", "6E204"],
                ["arrival delay", "departure gate"],
                mode=DataMode.synthetic,
                integration_enabled=False,
            )
            self.assertEqual(output.sources[0].provider, "cirium")
            self.assertEqual(output.errors, [])

        short_context = memory_service.upsert_short_term_memory(
            workflow_id="wf-cirium-first",
            user_id="operator-cirium",
            airport="DEL",
            active_disruption="Cirium synthetic arrival/departure disruption",
            affected_flights=["AI101", "6E204"],
            research_findings={
                "provider": "cirium",
                "arrival": {"flight_number": "AI101", "delay_minutes": 45, "gate": "D1"},
                "departure": {"flight_number": "6E204", "gate": "G05"},
            },
            evidence_references=["cirium-synthetic-del-board"],
        )
        self.assertEqual(short_context["workflow_id"], "wf-cirium-first")
        self.assertEqual(short_context["affected_flights"], ["AI101", "6E204"])

        incident = memory_service.save_automatic_memory(
            workflow_id="wf-cirium-first",
            airport="DEL",
            memory_type="incident",
            summary="Arrival delay and departure gate disruption observed in mocked Cirium board.",
            created_by="operator-cirium",
            deduplication_key="incident:cirium:wf-cirium-first:del",
            evidence={
                "source": "cirium",
                "source_id": "cirium-synthetic-del-board",
                "retrieved_at": now.isoformat(),
                "arrival": {"flight_number": "AI101", "delay_minutes": 45, "gate": "D1"},
                "departure": {"flight_number": "6E204", "gate": "G05"},
                "confirmed_operational_event": False,
                "synthetic": True,
            },
        )
        action = memory_service.save_automatic_memory(
            workflow_id="wf-cirium-first",
            airport="DEL",
            memory_type="action",
            summary="Review gate and arrival-delay evidence.",
            created_by="operator-cirium",
            deduplication_key="action:proposal-cirium-first",
            evidence={
                "source": "cirium_decision_agent",
                "provider": "cirium",
                "approval_status": "pending",
                "execution_status": "not_started",
            },
            action_id="proposal-cirium-first",
            proposal_id="proposal-cirium-first",
            flight_instance_identity="AI101",
        )
        decision = memory_service.capture_human_decision(
            workflow_id="wf-cirium-first",
            airport="DEL",
            action_id="proposal-cirium-first",
            decision="approved",
            reviewer_id="admin-cirium",
            review_comment="Synthetic approval for review only",
            target_flight="AI101",
        )
        self.assertEqual(decision["evidence"]["execution_status"], "not_started")

        outcome = memory_service.record_outcome(
            memory_id="proposal-cirium-first",
            workflow_id="wf-cirium-first",
            airport="DEL",
            outcome_status="resolved",
            summary="Mocked authorized evidence confirmed the gate delay resolved.",
            confirmer_id="admin-cirium",
            evidence={
                "source": "authorized_synthetic_confirmation",
                "source_id": "cirium-synthetic-del-board",
            },
            incident_id=incident["memory_id"],
            proposal_id="proposal-cirium-first",
        )
        self.assertEqual(outcome["outcome_status"], "resolved")
        self.assertEqual(outcome["verification_status"], "pending")

        connection = sqlite3.connect(self.db_path)
        connection.execute(
            "INSERT INTO workflows (workflow_id, input_data) VALUES (?, ?)",
            ("wf-cirium-second", '{"airport":"DEL","affected_flights":["AI101"]}'),
        )
        connection.commit()
        connection.close()

        lesson = memory_service.save_automatic_memory(
            workflow_id="wf-cirium-second",
            airport="DEL",
            memory_type="lesson",
            summary="Verify gate compatibility and Cirium arrival estimates before reassignment.",
            created_by="admin-cirium",
            deduplication_key="lesson:cirium:del:gate-compatibility",
            evidence={
                "source": "verified_cirium_lifecycle",
                "source_id": "cirium-synthetic-del-board",
                "related_incident": incident["memory_id"],
                "related_decision": decision["memory_id"],
                "related_outcome": outcome["memory_id"],
            },
            related_memory_ids=[
                incident["memory_id"],
                decision["memory_id"],
                outcome["memory_id"],
            ],
        )
        verified_lesson = memory_service.verify_lesson(
            lesson["memory_id"],
            "admin-cirium",
            {"review_note": "Synthetic administrator verified lesson"},
        )

        retrieved = memory_service.get_verified_memories(
            airport="DEL",
            limit=5,
            disruption_terms=["gate", "arrival", "compatibility"],
            flight_number="AI101",
        )
        retrieved_ids = {item["memory_id"] for item in retrieved}
        self.assertIn(verified_lesson["memory_id"], retrieved_ids)
        self.assertLessEqual(len(retrieved), 5)

        repeated_lesson = memory_service.save_automatic_memory(
            workflow_id="wf-cirium-second",
            airport="DEL",
            memory_type="lesson",
            summary="Duplicate equivalent lesson.",
            created_by="admin-cirium",
            deduplication_key="lesson:cirium:del:gate-compatibility",
            evidence={"source": "duplicate_synthetic"},
        )
        self.assertEqual(repeated_lesson["memory_id"], verified_lesson["memory_id"])

        reconnected = memory_service.get_memory_by_id(verified_lesson["memory_id"])
        self.assertEqual(reconnected["memory_type"], "lesson")
        self.assertEqual(reconnected["verification_status"], "verified")

    def test_explicit_flight_mismatch_warns_without_replacing_selection(self):
        warnings = _flight_identity_warnings(
            "Flight AA292 (JFK to DEL) is selected for a synthetic disruption.",
            ["AI106"],
        )
        self.assertEqual(len(warnings), 1)
        self.assertIn("AA292", warnings[0])
        self.assertIn("AI106", warnings[0])
        self.assertIn("preserved", warnings[0])

        no_warnings = _flight_identity_warnings(
            "Flight AA292 (JFK to DEL) is selected.",
            ["AA292"],
        )
        self.assertEqual(no_warnings, [])

    def test_tracking_provider_none_never_calls_opensky_or_reports_tracking_gap(self):
        with patch.object(
            flight_integration.settings,
            "FLIGHT_TRACKING_PROVIDER",
            "none",
        ), patch.object(
            flight_integration,
            "get_flights",
            side_effect=AssertionError("OpenSky must not be invoked"),
        ):
            operational = FlightOperationalData(
                flight_number="AI106",
                origin_airport="EWR",
                destination_airport="DEL",
            )
            cirium_output = FlightToolOutput(
                flights=[
                    FlightResult(
                        requested_identifier="AI106",
                        status=FlightLookupStatus.found,
                        provider="cirium",
                        providers=["cirium"],
                        data={"cirium_flight_id": 1420986650},
                        source_id="cirium-live-ai106",
                        operational_data=operational,
                    )
                ],
                sources=[
                    SourceRecord(
                        source_id="cirium-live-ai106",
                        provider="cirium",
                        data_type="live",
                        retrieved_at=datetime.now(timezone.utc),
                        source_url="synthetic://cirium/ai106",
                    )
                ],
                errors=[],
            )
            with patch.object(
                flight_integration,
                "get_cirium_flights",
                return_value=cirium_output,
            ):
                integrated = flight_integration.get_integrated_flights(
                    "DEL",
                    ["AI106"],
                    ["flight status", "arrival delay", "gate"],
                    mode=DataMode.live,
                    integration_enabled=True,
                )
            self.assertEqual(integrated.flights[0].providers, ["cirium"])
            self.assertIn(
                "aircraft_tracking",
                integrated.flights[0].missing_fields,
            )

            operational = FlightResult(
                requested_identifier="AI106",
                status=FlightLookupStatus.found,
                provider="cirium",
                providers=["cirium"],
                data={"cirium_flight_id": 1420986650},
                source_id="cirium-live-ai106",
                operational_data=None,
            )
            output = flight_integration._merge_flight(
                identifier="AI106",
                tracking=None,
                operational=operational,
                required_fields=[],
                mode=DataMode.live,
                tracking_enabled=False,
            )
            self.assertIn("aircraft_tracking", output.missing_fields)


if __name__ == "__main__":
    unittest.main()
