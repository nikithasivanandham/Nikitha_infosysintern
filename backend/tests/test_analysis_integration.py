import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agents import analysis_tools
from app.agents.analysis_agent import (
    resolve_snapshot_flight_selections,
    run_analysis,
)
from app.agents.flight_mapper import map_flight_row
from app.api import analysis as analysis_api
from app.analysis_agent import predictor as source_predictor
from app.core.dependencies import get_current_user
from app.agents.workflow import (
    analysis_agent_node,
    decision_agent_node,
    planning_node,
    research_agent_node,
)
from app.delay_model.explain import top_factors_with_method
from app.delay_model.predictor import ModelUnavailableError, predict_flight
from app.research_agent.tools.cirium_tool import (
    _normalize_cirium_flight,
    get_cirium_flights,
)


class AnalysisIntegrationTests(unittest.TestCase):
    @staticmethod
    def airport_snapshot(rows, *, stale=False):
        retrieved_at = datetime.now(timezone.utc).isoformat()
        return {
            "airport_code": "DEL",
            "data_mode": "live",
            "snapshot_status": "STALE_CACHED" if stale else "FRESH_CACHED",
            "cache_status": "hit",
            "stale": stale,
            "provider_retrieved_at": retrieved_at,
            "cache_timestamp": retrieved_at,
            "provider_age_seconds": 30,
            "snapshot_age_seconds": 30,
            "fingerprint": "a" * 64,
            "rows": rows,
            "sources": [{
                "source_id": "cirium-del",
                "provider": "cirium",
                "data_type": "live",
                "retrieved_at": retrieved_at,
            }],
            "errors": [],
        }

    @staticmethod
    def snapshot_row(
        flight_number,
        direction,
        origin,
        destination,
        *,
        status="scheduled",
        delay=None,
        flight_id=None,
        actual=None,
    ):
        operational = {
            "flight_number": flight_number,
            "origin_airport": origin,
            "destination_airport": destination,
            "status": status,
            "scheduled_departure": "2027-03-14T07:30:00Z",
            "scheduled_arrival": "2027-03-14T09:30:00Z",
        }
        if direction == "arrival":
            operational["arrival_delay_minutes"] = delay
            if actual:
                operational["actual_arrival"] = actual
        else:
            operational["departure_delay_minutes"] = delay
            if actual:
                operational["actual_departure"] = actual
        return {
            "flight_id": flight_id or f"{flight_number}-{direction}",
            "direction": direction,
            "source_id": "cirium-del",
            "field_sources": {},
            "operational_data": operational,
        }

    def test_disabled_analysis_node_preserves_workflow_shape(self):
        with (
            patch("app.agents.workflow.app_settings.analysis_agent_enabled", False),
            patch("app.agents.workflow.model_available", return_value=True),
        ):
            result = analysis_agent_node({
                "workflow_id": "wf-test",
                "airport": "DEL",
                "disruption": "test",
                "affected_flights": ["AI101"],
            })

        analysis = result["analysis_result"]
        self.assertEqual(analysis["status"], "disabled")
        self.assertEqual(analysis["model_loading_status"], "disabled")
        self.assertTrue(analysis["model_available"])
        self.assertEqual(analysis["flights_analysed"], 0)
        self.assertIn("continues unchanged", analysis["notes"][0])

    def test_disabled_ml_still_normalizes_full_saved_snapshot_for_resources(self):
        rows = [
            self.snapshot_row(
                "SG9613", "arrival", "BOM", "DEL",
                status="landed", delay=575,
                actual="2027-03-14T10:00:00Z",
            ),
            self.snapshot_row("AI101", "departure", "DEL", "BOM"),
            self.snapshot_row("6E202", "arrival", "HYD", "DEL"),
        ]
        snapshot = self.airport_snapshot(rows)
        matches, gaps = resolve_snapshot_flight_selections(
            "DEL", snapshot, ["SG9613"]
        )
        self.assertEqual(gaps, [])

        with (
            patch("app.agents.workflow.app_settings.analysis_agent_enabled", False),
            patch("app.agents.workflow.model_available", return_value=True),
        ):
            result = analysis_agent_node({
                "workflow_id": "wf-snapshot",
                "airport": "DEL",
                "affected_flights": ["SG9613"],
                "decision_snapshot": snapshot,
                "snapshot_flight_matches": matches,
                "research_result": {
                    "data_mode": "live",
                    "airport_snapshot": {
                        **snapshot,
                        "airport_code": "DEL",
                    },
                },
            })["analysis_result"]

        self.assertEqual(result["status"], "disabled")
        context = result["resource_context"]
        self.assertEqual(len(context["flight_instances"]), 3)
        self.assertEqual(context["flight_instances"][0]["reported_delay_minutes"], 575)
        self.assertEqual(context["flight_instances"][0]["snapshot_fingerprint"], "a" * 64)
        self.assertEqual(context["flight_instances"][0]["operating_date"], "2027-03-14")

    def test_snapshot_identity_rejects_ambiguous_flight_number_matches(self):
        snapshot = self.airport_snapshot([
            self.snapshot_row(
                "SG9613", "arrival", "BOM", "DEL",
                flight_id="instance-one",
            ),
            self.snapshot_row(
                "SG9613", "arrival", "BOM", "DEL",
                flight_id="instance-two",
            ),
        ])

        matches, gaps = resolve_snapshot_flight_selections(
            "DEL", snapshot, ["SG9613"]
        )

        self.assertEqual(matches, [])
        self.assertEqual(gaps[0]["status"], "ambiguous")
        self.assertEqual(len(gaps[0]["candidates"]), 2)

    def test_cached_research_is_complete_only_with_fresh_unique_flight_evidence(self):
        from app.agents.workflow import research_agent_node

        snapshot = self.airport_snapshot([
            self.snapshot_row(
                "SG9613", "arrival", "BOM", "DEL",
                status="landed", delay=575,
            ),
        ])
        matches, gaps = resolve_snapshot_flight_selections(
            "DEL", snapshot, ["SG9613"]
        )
        research = research_agent_node({
            "airport": "DEL",
            "affected_flights": ["SG9613"],
            "decision_snapshot": snapshot,
            "snapshot_flight_matches": matches,
            "snapshot_flight_gaps": gaps,
        })["research_result"]

        self.assertEqual(research["status"], "success")
        self.assertEqual(research["airport_snapshot"]["fingerprint"], "a" * 64)
        self.assertEqual(research["affected_flight_matches"][0]["flight_number"], "SG9613")

        stale = {**snapshot, "stale": True, "snapshot_status": "STALE_CACHED"}
        stale_research = research_agent_node({
            "airport": "DEL",
            "affected_flights": ["SG9613"],
            "decision_snapshot": stale,
            "snapshot_flight_matches": matches,
            "snapshot_flight_gaps": [],
        })["research_result"]
        self.assertEqual(stale_research["status"], "partial_success")
        self.assertTrue(any("user-initiated refresh" in item for item in stale_research["missing_information"]))

    def test_snapshot_rules_preserve_hold_and_only_triggered_rules_become_findings(self):
        from app.agents.workflow import (
            _snapshot_legacy_rule_results,
            decision_agent_node,
            rule_engine_node,
        )

        snapshot = self.airport_snapshot([
            self.snapshot_row(
                "SG9613", "arrival", "BOM", "DEL",
                status="landed", delay=575,
                actual="2027-03-14T10:00:00Z",
            ),
        ])
        matches, gaps = resolve_snapshot_flight_selections(
            "DEL", snapshot, ["SG9613"]
        )
        state = {
            "workflow_id": "wf-rules",
            "airport": "DEL",
            "affected_flights": ["SG9613"],
            "decision_snapshot": snapshot,
            "snapshot_flight_matches": matches,
            "snapshot_flight_gaps": gaps,
            "staff_availability_checks": None,
            "permission_request_id": None,
        }

        with (
            patch("app.agents.workflow.get_weather_data", side_effect=AssertionError("external weather call")),
            patch("app.agents.workflow.get_all_flights", side_effect=AssertionError("database flight fallback")),
        ):
            result = rule_engine_node(state)
        rule_results = result["rule_results"]
        rules = {item["rule_id"]: item for item in rule_results[0]["results"]}

        self.assertTrue(rules["RULE-001"]["triggered"])
        self.assertEqual(rule_results[0]["decision_support"]["decision"], "HOLD")
        self.assertEqual(rules["RULE-002"]["evaluation_status"], "NOT_EVALUATED")

        state.update({
            **result,
            "research_result": {
                "status": "partial_success",
                "data_mode": "live",
                "affected_flight_matches": [{
                    **matches[0],
                }],
            },
            "analysis_result": {"status": "disabled"},
            "planning_result": {"status": "fallback_planning_used_pending_review"},
        })
        captured_findings = []

        def capture_findings(findings, **_kwargs):
            captured_findings.extend(findings)
            return [], "deterministic_fallback", None

        with patch(
            "app.agents.workflow.generate_decision_recommendations",
            side_effect=capture_findings,
        ):
            decision = decision_agent_node(state)

        converted = decision["decision_context"]["rule_ids"]
        self.assertEqual(
            decision["decision_context"]["workflow_outcome_type"],
            "retrospective_review",
        )
        self.assertIn("RULE-001", converted)
        self.assertTrue(any(
            item.get("rule_id") == "RULE-001"
            for item in captured_findings
        ))
        self.assertFalse(any(
            item.get("rule_id") == "RULE-002"
            for item in captured_findings
        ))
        delay_finding = next(
            item for item in captured_findings if item.get("rule_id") == "RULE-001"
        )
        self.assertEqual(delay_finding["evidence"][0]["source_id"], "cirium-del")
        self.assertEqual(
            delay_finding["evidence"][0]["facts"]["flight_identity"]["direction"],
            "arrival",
        )

    def test_decision_agent_scopes_airport_findings_and_keeps_related_conflicts(self):
        state = {
            "workflow_id": "wf-scope-findings",
            "airport": "DEL",
            "affected_flights": ["SG9613"],
            "decision_snapshot": {"data_mode": "live"},
            "airport_wide_decision_findings": [
                {
                    "finding_id": "target-delay",
                    "rule_id": "DELAY_ESCALATION",
                    "related_flights": ["SG9613"],
                    "missing_data": [],
                },
                {
                    "finding_id": "related-dependency",
                    "rule_id": "FLIGHT_DEPENDENCY",
                    "related_flights": ["SG9613", "AI1001"],
                    "missing_data": [],
                },
                *[
                    {
                        "finding_id": f"unrelated-{index}",
                        "rule_id": "DELAY_ESCALATION",
                        "related_flights": [f"AI{index:04d}"],
                        "missing_data": [f"Unrelated AI{index:04d} delay is not reported."],
                    }
                    for index in range(454)
                ],
            ],
            "rule_results": [{
                "flight_number": "SG9613",
                "flight_identity": {
                    "flight_number": "SG9613",
                    "flight_instance_id": "SG9613-arrival-1",
                    "source_id": "cirium-del",
                    "source_retrieved_at": "2026-11-26T09:00:00+00:00",
                },
                "results": [
                    {
                        "rule_id": "RULE-001",
                        "severity": "MEDIUM",
                        "triggered": True,
                        "evaluation_status": "EVALUATED",
                        "message": "Reported arrival delay of 575 minutes.",
                    },
                    {
                        "rule_id": "RULE-003",
                        "severity": "UNKNOWN",
                        "triggered": False,
                        "evaluation_status": "NOT_EVALUATED",
                        "message": "Runway operational status is unverified.",
                    },
                ],
            }],
            "resource_result": {
                "conflicts": [
                    {
                        "status": "CONFIRMED",
                        "resource_type": "gate",
                        "resource_id": "A1",
                        "affected_flights": ["SG9613", "AI1001"],
                        "description": "Recorded overlap involving SG9613.",
                    },
                    {
                        "status": "CONFIRMED",
                        "resource_type": "gate",
                        "resource_id": "B2",
                        "affected_flights": ["AI2002"],
                        "description": "Unrelated overlap.",
                    },
                ],
            },
            "research_result": {
                "status": "partial_success",
                "data_mode": "live",
                "sources": [],
                "airport_snapshot": {"stale": True},
                "affected_flight_matches": [{
                    "flight_number": "SG9613",
                    "direction": "arrival",
                    "row": {
                        "operational_data": {
                            "status": "landed",
                            "actual_arrival": "2026-11-26T10:00:00+00:00",
                        },
                    },
                }],
                "affected_flight_gaps": [],
                "missing_information": [
                    "Unrelated airport-wide analysis gap."
                ],
            },
            "analysis_result": {"status": "disabled"},
            "planning_result": {"status": "fallback_planning_used_pending_review"},
        }
        captured_findings = []

        def capture_findings(findings, **_kwargs):
            captured_findings.extend(findings)
            return [], "not_invoked", None

        with patch(
            "app.agents.workflow.generate_decision_recommendations",
            side_effect=capture_findings,
        ):
            result = decision_agent_node(state)

        assert result["decision_context"]["workflow_outcome_type"] == "retrospective_review"
        assert result["decision_context"]["finding_counts"] == {
            "airport_wide": 456,
            "affected_flight": 4,
            "related_cross_flight": 2,
            "airport_wide_resource_conflicts": 2,
            "related_resource_conflicts": 1,
        }
        assert any(item["finding_id"] == "target-delay" for item in captured_findings)
        assert any(item["finding_id"] == "related-dependency" for item in captured_findings)
        assert any(item.get("rule_id") == "RULE-001" for item in captured_findings)
        related_conflict = next(
            item for item in captured_findings
            if item.get("rule_id") == "RESOURCE-CONFLICT"
        )
        assert related_conflict["related_flights"] == ["SG9613", "AI1001"]
        assert all(
            "unrelated" not in str(item).lower()
            for item in captured_findings
        )
        assert not any(
            "Unrelated airport-wide analysis gap." == item
            for item in result["decision_context"]["missing_information"]
        )

    def test_fallback_plan_distinguishes_retrospective_and_evidence_supported_active_flights(self):
        from app.agents.planning_agent import generate_fallback_plan

        completed_match = {
            "flight_number": "SG9613",
            "direction": "arrival",
            "row": {
                "operational_data": {
                    "flight_number": "SG9613",
                    "origin_airport": "BOM",
                    "destination_airport": "DEL",
                    "status": "landed",
                    "arrival_delay_minutes": 575,
                    "actual_arrival": "2027-03-14T10:00:00Z",
                },
            },
        }
        completed = generate_fallback_plan(
            workflow_id="wf-completed",
            airport="DEL",
            disruption="Reported arrival delay.",
            affected_flights=["SG9613"],
            gate_information={},
            operational_information={
                "research_result": {
                    "status": "partial_success",
                    "affected_flight_matches": [completed_match],
                    "affected_flight_gaps": [],
                    "missing_information": ["Gate assignment is missing."],
                    "airport_snapshot": {"stale": False},
                },
                "rule_results": [{
                    "flight_number": "SG9613",
                    "results": [{
                        "rule_id": "RULE-001",
                        "severity": "MEDIUM",
                        "triggered": True,
                        "evaluation_status": "EVALUATED",
                        "message": "Reported arrival delay of 575 minutes.",
                    }],
                }],
                "resource_result": {"missing_information": ["Runway is unverified."]},
            },
        )
        completed_text = " ".join(
            completed.observed_facts + completed.proposed_steps
        )
        self.assertIn("SG9613: BOM-DEL", completed_text)
        self.assertIn("575 minutes", completed_text)
        self.assertIn("Review SG9613's recorded landed status", completed_text)
        self.assertIn("RULE-009 HOLD as an advisory review state", completed_text)
        self.assertIn("not an instruction to physically hold", completed.proposed_steps[1])

        active = generate_fallback_plan(
            workflow_id="wf-active",
            airport="JFK",
            disruption="Reported departure delay.",
            affected_flights=["AA101"],
            gate_information={},
            operational_information={
                "research_result": {
                    "affected_flight_matches": [{
                        "flight_number": "AA101",
                        "direction": "departure",
                        "row": {
                            "operational_data": {
                                "flight_number": "AA101",
                                "origin_airport": "JFK",
                                "destination_airport": "LAX",
                                "status": "delayed",
                                "departure_delay_minutes": 45,
                            },
                        },
                    }],
                    "airport_snapshot": {"stale": False},
                },
                "rule_results": [],
                "resource_result": {"missing_information": ["Gate availability unknown."]},
            },
        )
        active_text = " ".join(active.proposed_steps)
        self.assertIn("Verify current status and relevant resource evidence for AA101", active_text)
        self.assertIn(
            "only when supported by current evidence",
            active_text.lower(),
        )
        self.assertIn("human approval", active_text.lower())

    def test_fallback_plan_bounds_repeated_resource_evidence_to_affected_flight(self):
        from app.agents.planning_agent import generate_fallback_plan

        gates = [
            {
                "flight_number": "SG9613" if index == 0 else f"AI{index:04d}",
                "assigned_gate": None,
                "status": "UNKNOWN",
            }
            for index in range(456)
        ]
        permissions = [
            {
                "flight_number": "SG9613" if index == 0 else f"AI{index:04d}",
                "status": "missing",
            }
            for index in range(456)
        ]
        result = generate_fallback_plan(
            workflow_id="wf-scoped",
            airport="DEL",
            disruption="Reported arrival delay.",
            affected_flights=["SG9613"],
            gate_information={},
            operational_information={
                "research_result": {
                    "affected_flight_matches": [{
                        "flight_number": "SG9613",
                        "direction": "arrival",
                        "row": {
                            "operational_data": {
                                "origin_airport": "BOM",
                                "destination_airport": "DEL",
                                "status": "landed",
                                "arrival_delay_minutes": 575,
                            },
                        },
                    }],
                    "affected_flight_gaps": [],
                    "missing_information": [
                        f"Unrelated AI{index:04d} delay is not reported."
                        for index in range(455)
                    ],
                    "airport_snapshot": {"stale": True},
                },
                "rule_results": [{
                    "flight_number": "SG9613",
                    "results": [
                        {
                            "rule_id": "RULE-001",
                            "severity": "MEDIUM",
                            "triggered": True,
                            "evaluation_status": "EVALUATED",
                            "message": "Reported arrival delay of 575 minutes.",
                        },
                        {
                            "rule_id": "RULE-003",
                            "triggered": False,
                            "evaluation_status": "NOT_EVALUATED",
                            "message": "Runway operational status is unverified.",
                        },
                    ],
                }],
                "resource_result": {
                    "gate_assessments": gates,
                    "permission_assessments": permissions,
                    "missing_information": [
                        "No gate inventory is established.",
                        "No airport-assigned staff records are available.",
                    ],
                    "conflicts": [
                        {
                            "resource_type": "gate",
                            "status": "CONFIRMED",
                            "affected_flights": ["SG9613", "AI1001"],
                            "description": "Recorded gate assignment overlap.",
                        },
                        {
                            "resource_type": "gate",
                            "status": "CONFIRMED",
                            "affected_flights": ["AI2002"],
                            "description": "Unrelated overlap.",
                        },
                    ],
                },
                "decision_findings": [
                    {
                        "rule_id": "FLIGHT_DEPENDENCY",
                        "severity": "medium",
                        "related_flights": ["SG9613", "AI1001"],
                        "explanation": "A stored dependency links the affected flight.",
                    },
                    {
                        "rule_id": "UNRELATED_DELAY",
                        "severity": "low",
                        "related_flights": ["AI2002"],
                        "explanation": "Unrelated airport finding.",
                    },
                ],
            },
        )

        self.assertEqual(len(result.observed_facts), 1)
        self.assertEqual(len(result.proposed_steps), 3)
        self.assertIn("RULE-001", result.triggered_findings[0])
        self.assertTrue(any("Related gate conflict" in item for item in result.triggered_findings))
        self.assertTrue(any("FLIGHT_DEPENDENCY" in item for item in result.triggered_findings))
        self.assertFalse(any("Unrelated overlap" in item for item in result.triggered_findings))
        self.assertFalse(any("UNRELATED_DELAY" in item for item in result.triggered_findings))
        self.assertTrue(any("SG9613: gate assignment is missing" in item for item in result.relevant_evidence_gaps))
        self.assertTrue(any("SG9613: no applicable permission request" in item for item in result.relevant_evidence_gaps))
        self.assertFalse(any("AI0001" in item for item in result.relevant_evidence_gaps))
        self.assertNotIn("UNKNOWN", " ".join(result.proposed_steps))
        self.assertIn("SG9613 (BOM-DEL)", result.planning_objective)
        self.assertIn("landed", result.planning_objective)

    def test_planning_node_uses_retrospective_fallback_for_completed_synthetic_flight(self):
        state = {
            "workflow_id": "wf-retrospective-synthetic",
            "airport": "DEL",
            "disruption": "Reported arrival delay.",
            "affected_flights": ["SG9613"],
            "research_result": {
                "status": "success",
                "data_mode": "synthetic",
                "affected_flight_matches": [{
                    "flight_number": "SG9613",
                    "direction": "arrival",
                    "row": {
                        "operational_data": {
                            "origin_airport": "BOM",
                            "destination_airport": "DEL",
                            "status": "landed",
                            "arrival_delay_minutes": 575,
                            "actual_arrival": "2026-11-26T10:00:00+00:00",
                        },
                    },
                }],
                "affected_flight_gaps": [],
                "airport_snapshot": {"stale": False},
            },
            "rule_results": [],
            "analysis_result": {"status": "disabled"},
            "resource_result": {},
            "airport_wide_decision_findings": [
                {
                    "finding_id": "relevant-dependency",
                    "rule_id": "FLIGHT_DEPENDENCY",
                    "related_flights": ["SG9613", "AI1001"],
                    "explanation": "A stored dependency affects SG9613.",
                },
                {
                    "finding_id": "unrelated-delay",
                    "rule_id": "DELAY_ESCALATION",
                    "related_flights": ["AI2002"],
                    "explanation": "Unrelated delay.",
                },
            ],
        }
        captured = {}
        from app.agents.planning_agent import generate_fallback_plan

        def capture_fallback(**kwargs):
            captured.update(kwargs["operational_information"])
            return generate_fallback_plan(**kwargs)

        with (
            patch("app.agents.workflow.research_settings.DATA_MODE", "synthetic"),
            patch(
                "app.agents.workflow.generate_fallback_plan",
                side_effect=capture_fallback,
            ),
            patch(
                "app.agents.workflow.run_planning_agent",
                side_effect=AssertionError("completed flights must not receive mitigation plans"),
            ) as llm_planner,
        ):
            result = planning_node(state)

        llm_planner.assert_not_called()
        self.assertIn("SG9613 (BOM-DEL)", result["planning_result"]["planning_objective"])
        self.assertEqual(
            result["planning_result"]["status"],
            "fallback_planning_used_pending_review",
        )
        self.assertEqual(
            [item["finding_id"] for item in captured["decision_findings"]],
            ["relevant-dependency"],
        )
        self.assertTrue(result["planning_result"]["proposed_steps"])

    def test_missing_model_returns_explicit_unavailable_result(self):
        with (
            patch("app.agents.analysis_agent.lookup_flight_by_number", return_value={
                "flight_number": "AI101",
                "airline": "AI",
                "origin_code": "JFK",
                "destination_code": "LAX",
                "scheduled_departure": "2026-12-01T10:00:00",
                "scheduled_arrival": "2026-12-01T20:00:00",
            }),
            patch(
                "app.agents.analysis_tools.missing_model_files",
                return_value=["clf.joblib"],
            ),
        ):
            result = run_analysis(["AI101"])
        self.assertIn(result["status"], {"failed", "unavailable"})
        self.assertEqual(result["flights_analysed"], 1)
        self.assertIn(
            result["assessments"][0]["error_type"],
            {"model_unavailable", "invalid_input"},
        )

    def test_invalid_mapper_input_returns_safe_failure(self):
        result = map_flight_row({
            "flight_number": "AI101",
            "airline": "AI",
            "origin_code": "",
            "destination_code": "DEL",
            "scheduled_departure": "invalid",
            "scheduled_arrival": "invalid",
        })
        self.assertFalse(result["ok"])
        self.assertIsNone(result["model_input"])
        self.assertIsInstance(result["error"], str)

    def test_global_airport_route_is_mapped_for_generalized_analysis(self):
        result = map_flight_row({
            "flight_number": "AI101",
            "airline": "AI",
            "origin_code": "JFK",
            "destination_code": "DEL",
            "scheduled_departure": "2026-12-01T10:00:00",
            "scheduled_arrival": "2026-12-02T01:00:00",
        })
        self.assertTrue(result["ok"])
        self.assertEqual(result["model_input"]["origin"], "JFK")
        self.assertEqual(result["model_input"]["dest"], "DEL")

    def test_supported_route_is_mapped_without_loading_model(self):
        result = map_flight_row({
            "flight_number": "AA101",
            "airline": "AA",
            "origin_code": "JFK",
            "destination_code": "LAX",
            "scheduled_departure": "2026-12-01T10:00:00",
            "scheduled_arrival": "2026-12-01T20:00:00",
        })
        self.assertTrue(result["ok"])
        self.assertEqual(result["model_input"]["origin"], "JFK")
        self.assertEqual(result["model_input"]["dest"], "LAX")

    def test_jfk_lax_synthetic_flight_is_retrievable_only_in_synthetic_mode(self):
        synthetic = get_cirium_flights(
            "JFK",
            ["AA101"],
            [],
            mode="synthetic",
        )
        self.assertEqual(len(synthetic.flights), 1)
        self.assertEqual(synthetic.flights[0].status.value, "found")
        self.assertEqual(synthetic.flights[0].operational_data.origin_airport, "JFK")
        self.assertEqual(synthetic.flights[0].operational_data.destination_airport, "LAX")

        with patch("app.research_agent.tools.cirium_tool.settings.CIRIUM_ENABLED", False):
            live = get_cirium_flights("JFK", ["AA101"], [], mode="live")

        self.assertTrue(live.errors)
        self.assertEqual(live.errors[0].code, "CIRIUM_DISABLED")

    def test_cirium_normalization_preserves_operational_airline_and_aircraft_fields(self):
        flight = _normalize_cirium_flight({
            "carrierFsCode": "AI",
            "flightNumber": "101",
            "departureAirportFsCode": "DEL",
            "arrivalAirportFsCode": "BOM",
            "status": "S",
            "operationalTimes": {
                "scheduledGateDeparture": {"dateUtc": "2027-03-14T07:30:00Z"},
                "scheduledGateArrival": {"dateUtc": "2027-03-14T09:30:00Z"},
            },
            "delays": {"departureGateDelayMinutes": 12},
            "airportResources": {
                "departureGate": "G12",
                "departureTerminal": "3",
            },
            "flightEquipment": {
                "tailNumber": "VT-ABC",
                "scheduledEquipmentIataCode": "32A",
            },
        }, {
            "airlines": [{
                "fs": "AI",
                "iata": "AI",
                "icao": "AIC",
                "name": "Air India",
            }],
        })

        self.assertEqual(flight.flight_number, "AI101")
        self.assertEqual(flight.airline, "Air India")
        self.assertEqual(flight.airline_iata, "AI")
        self.assertEqual(flight.aircraft_registration, "VT-ABC")
        self.assertEqual(flight.aircraft_type, "32A")
        self.assertEqual(flight.departure_gate, "G12")
        self.assertEqual(flight.departure_delay_minutes, 12)

    def test_synthetic_analysis_uses_verified_research_record_not_flight_database(self):
        output = get_cirium_flights("JFK", ["AA101"], [], mode="synthetic")
        research_result = {
            "workflow_id": "wf-synthetic",
            "airport_code": "JFK",
            "data_mode": "synthetic",
            "status": "success",
            "flights": [
                output.flights[0].model_dump(mode="json"),
            ],
            "sources": [
                source.model_dump(mode="json")
                for source in output.sources
            ],
        }
        prediction = {
            "status": "ok",
            "delay_probability": 0.077,
            "expected_delay_minutes": 6.7,
            "risk_level": "Low",
            "top_factors": [{"factor": "departure hour", "impact": -0.261}],
            "explanation_method": "shap",
            "prediction_timestamp": "2026-11-24T00:00:00+00:00",
            "warnings": [],
            "weather_source": "forecast",
        }
        with (
            patch("app.agents.analysis_agent.lookup_flight_by_number") as database_lookup,
            patch("app.agents.analysis_agent.run_delay_tool", return_value=prediction) as model,
        ):
            result = run_analysis(
                ["AA101"],
                input_data_mode="synthetic",
                research_result=research_result,
                workflow_id="wf-synthetic",
                airport="JFK",
            )

        database_lookup.assert_not_called()
        model_input = model.call_args.args[0]
        self.assertEqual(model_input["airline"], "AA")
        self.assertEqual(model_input["origin"], "JFK")
        self.assertEqual(model_input["dest"], "LAX")
        self.assertEqual(model_input["sched_duration_min"], 360)
        self.assertAlmostEqual(model_input["distance_miles"], 2469.5, places=1)
        assessment = result["assessments"][0]
        self.assertEqual(assessment["status"], "ok")
        self.assertEqual(assessment["origin"], "JFK")
        self.assertEqual(assessment["destination"], "LAX")

    def test_synthetic_analysis_rejects_research_from_another_workflow(self):
        with patch("app.agents.analysis_agent.lookup_flight_by_number") as database_lookup:
            result = run_analysis(
                ["AA101"],
                input_data_mode="synthetic",
                research_result={
                    "workflow_id": "different-workflow",
                    "airport_code": "JFK",
                    "data_mode": "synthetic",
                    "status": "success",
                    "flights": [],
                    "sources": [],
                },
                workflow_id="wf-synthetic",
                airport="JFK",
            )

        database_lookup.assert_not_called()
        self.assertEqual(result["assessments"][0]["error_type"], "not_found")

    def test_global_airport_assessment_uses_analysis_model(self):
        with patch("app.agents.analysis_agent.lookup_flight_by_number", return_value={
            "flight_number": "AI101",
            "airline": "AI",
            "origin_code": "JFK",
            "destination_code": "DEL",
            "scheduled_departure": "2026-12-01T10:00:00",
            "scheduled_arrival": "2026-12-02T01:00:00",
        }), patch("app.agents.analysis_agent.run_delay_tool", return_value={
            "status": "ok",
            "delay_probability": 0.42,
            "expected_delay_minutes": 37.5,
            "risk_level": "High",
            "top_factors": [],
            "warnings": ["Airport-specific accuracy is not validated."],
            "weather_source": "partly or fully unavailable",
        }) as tool:
            result = run_analysis(["AI101"])

        assessment = result["assessments"][0]
        self.assertEqual(assessment["status"], "ok")
        self.assertEqual(assessment["delay_probability"], 0.42)
        self.assertIn("not validated", assessment["warnings"][0])
        tool.assert_called_once()

    def test_delay_tool_delegates_to_user_analysis_agent(self):
        prediction = {
            "delay_probability": 0.42,
            "expected_delay_minutes": 37.5,
            "risk_level": "High",
            "top_factors": [],
            "weather_source": "partly or fully unavailable",
            "warnings": [],
            "estimate": True,
            "disclaimer": "Estimate for decision support only.",
        }
        with (
            patch.object(analysis_tools, "missing_model_files", return_value=[]),
            patch.object(
                analysis_tools,
                "run_analysis_agent",
                return_value={
                    "status": "success",
                    "advisory_only": True,
                    "predictions": [prediction],
                },
            ) as source_agent,
        ):
            result = analysis_tools.run_delay_tool({
                "airline": "DL",
                "origin": "ATL",
                "dest": "ORD",
                "flight_date": "2026-12-25",
                "sched_dep_time": 1430,
                "sched_arr_time": 1530,
                "sched_duration_min": 120,
                "distance_miles": 606,
                "feature_provenance": {"origin": "snapshot"},
            }, "DL123")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["delay_probability"], 0.42)
        model_input = source_agent.call_args.args[0][0]
        self.assertEqual(model_input["flight_number"], "DL123")
        self.assertNotIn("feature_provenance", model_input)

    def test_direct_prediction_endpoint_uses_user_analysis_agent(self):
        app = FastAPI()
        app.include_router(analysis_api.router)
        app.dependency_overrides[get_current_user] = lambda: {"user_id": "test"}
        prediction = {
            "delay_probability": 0.42,
            "expected_delay_minutes": 37.5,
            "risk_level": "High",
            "top_factors": [],
            "weather_source": "partly or fully unavailable",
            "warnings": [],
            "estimate": True,
            "disclaimer": "Estimate for decision support only.",
        }
        with (
            patch.object(analysis_api, "model_available", return_value=True),
            patch.object(
                analysis_api,
                "run_analysis_agent",
                return_value={
                    "status": "success",
                    "advisory_only": True,
                    "predictions": [{"flight_number": "DL123", **prediction}],
                },
            ),
            TestClient(app) as client,
        ):
            response = client.post(
                "/api/analysis/predict",
                json={
                    "flight_number": "DL123",
                    "airline": "DL",
                    "origin": "ATL",
                    "dest": "ORD",
                    "flight_date": "2026-12-25",
                    "sched_dep_time": 1430,
                    "sched_arr_time": 1530,
                    "sched_duration_min": 120,
                    "distance_miles": 606,
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["predictions"][0]["delay_probability"],
            0.42,
        )

    def test_source_predictor_uses_shared_artifacts_and_global_airport_catalog(self):
        source_predictor._STATE.clear()
        with patch.object(
            source_predictor,
            "_forecast",
            side_effect=lambda lat, lon, when, prefix: (
                {
                    f"{prefix}{variable}": 0.0
                    for variable in source_predictor.WEATHER_VARS
                },
                True,
            ),
        ):
            result = source_predictor.predict_flight({
                "airline": "AI",
                "origin": "JFK",
                "dest": "DEL",
                "flight_date": "2026-12-01",
                "sched_dep_time": 1000,
                "sched_arr_time": 100,
                "sched_duration_min": 570,
                "distance_miles": 7300,
            })

        self.assertGreaterEqual(result["delay_probability"], 0)
        self.assertLessEqual(result["delay_probability"], 1)
        self.assertTrue(any("DEL" in warning for warning in result["warnings"]))

    def test_missing_scheduled_times_are_rejected(self):
        result = map_flight_row({
            "flight_number": "AA101",
            "airline": "AA",
            "origin_code": "JFK",
            "destination_code": "LAX",
            "scheduled_departure": "",
            "scheduled_arrival": "",
        })
        self.assertFalse(result["ok"])
        self.assertIsNotNone(result["error"])

    def test_timezone_aware_mapping_uses_local_airports_and_absolute_duration(self):
        result = map_flight_row({
            "flight_number": "AA101",
            "airline_iata": "AA",
            "origin_code": "LAX",
            "destination_code": "JFK",
            "scheduled_departure": "2027-03-14T07:30:00Z",
            "scheduled_arrival": "2027-03-14T16:30:00Z",
        })

        self.assertTrue(result["ok"], result.get("error"))
        mapped = result["model_input"]
        self.assertEqual(mapped["flight_date"], "2027-03-13")
        self.assertEqual(mapped["sched_dep_time"], 2330)
        self.assertEqual(mapped["sched_arr_time"], 1230)
        self.assertEqual(mapped["sched_duration_min"], 540)
        self.assertIn(
            "verified airport coordinates",
            result["feature_provenance"]["distance_miles"]["source"],
        )

    def test_airport_snapshot_analysis_deduplicates_and_reports_partial_coverage(self):
        flight = {
            "flight_id": "instance-aa101",
            "direction": "departure",
            "source_id": "cirium-source",
            "operational_data": {
                "flight_number": "AA101",
                "airline": "American Airlines",
                "airline_iata": "AA",
                "origin_airport": "JFK",
                "destination_airport": "LAX",
                "status": "scheduled",
                "scheduled_departure": "2027-03-14T07:30:00Z",
                "scheduled_arrival": "2027-03-14T16:30:00Z",
            },
        }
        snapshot = {
            "airport_code": "JFK",
            "rows": [
                flight,
                dict(flight),
                {
                    "flight_id": "instance-ai101",
                    "direction": "arrival",
                    "source_id": "cirium-source",
                    "operational_data": {
                        "flight_number": "AI101",
                        "airline": "Air India",
                        "origin_airport": "DEL",
                        "destination_airport": "JFK",
                        "status": "delayed",
                        "arrival_delay_minutes": 30,
                        "scheduled_departure": "2027-03-14T07:30:00Z",
                        "scheduled_arrival": "2027-03-14T16:30:00Z",
                    },
                },
                {
                    "flight_id": "instance-aa102",
                    "direction": "departure",
                    "source_id": "cirium-source",
                    "operational_data": {
                        "flight_number": "AA102",
                        "airline": "American Airlines",
                        "airline_iata": "AA",
                        "origin_airport": "JFK",
                        "destination_airport": "LAX",
                        "status": "scheduled",
                        "scheduled_departure": "2027-03-14T07:30:00Z",
                    },
                },
            ],
            "sources": [{
                "source_id": "cirium-source",
                "provider": "cirium",
                "data_type": "live",
                "retrieved_at": "2026-11-25T10:00:00Z",
            }],
            "snapshot_status": "FRESH_CACHED",
            "cache_status": "hit",
            "stale": False,
            "provider_retrieved_at": "2026-11-25T10:00:00Z",
            "cache_timestamp": "2026-11-25T10:01:00Z",
            "provider_age_seconds": 60,
            "data_mode": "live",
            "errors": [],
        }
        prediction = {
            "status": "ok",
            "delay_probability": 0.22,
            "expected_delay_minutes": 18.0,
            "risk_level": "Medium",
            "top_factors": [],
            "explanation_method": "shap",
            "prediction_timestamp": "2026-11-25T10:00:00Z",
            "weather_source": "forecast",
        }
        def mapped_snapshot_flight(row):
            number = row["flight_number"]
            if number == "AA101":
                return {"ok": True, "notes": [], "model_input": {}}
            error_type = (
                "unsupported_route" if number == "AI101"
                else "missing_features"
            )
            return {
                "ok": False,
                "notes": [],
                "error": f"Fixture {error_type}.",
                "error_type": error_type,
            }

        with patch(
            "app.agents.analysis_agent.run_delay_tool",
            return_value=prediction,
        ) as inference, patch(
            "app.agents.analysis_agent.map_flight_row",
            side_effect=mapped_snapshot_flight,
        ):
            result = run_analysis(
                ["AA101", "AI101", "AA102"],
                input_data_mode="live",
                research_result={
                    "data_mode": "live",
                    "airport_snapshot": snapshot,
                },
                airport="JFK",
            )

        self.assertEqual(inference.call_count, 1)
        summary = result["airport_summary"]
        self.assertEqual(summary["total_flight_instances_received"], 4)
        self.assertEqual(summary["flights_assessed"], 3)
        self.assertEqual(summary["successful_predictions"], 1)
        self.assertEqual(summary["unsupported_flights"], 1)
        self.assertEqual(summary["missing_feature_flights"], 1)
        self.assertEqual(summary["duplicates_removed"], 1)
        unsupported = next(
            item for item in result["assessments"]
            if item["error_type"] == "unsupported_route"
        )
        self.assertIsNone(unsupported["delay_probability"])
        self.assertIsNone(unsupported["risk_level"])
        self.assertEqual(
            result["resource_context"]["flight_instances"][1]["ml_status"],
            "unsupported",
        )
        self.assertEqual(result["source_provenance"], "cirium")

    def test_resource_snapshot_analysis_covers_all_flights_without_delay_inference(self):
        source_id = "cirium-del-source"
        timestamp = "2026-11-25T10:00:00Z"
        rows = [{
            "flight_id": f"del-instance-{index}",
            "direction": "arrival",
            "source_id": source_id,
            "operational_data": {
                "flight_number": f"AI{1000 + index}",
                "origin_airport": "BOM",
                "destination_airport": "DEL",
                "status": "scheduled",
                "scheduled_departure": timestamp,
                "scheduled_arrival": timestamp,
            },
        } for index in range(600)]
        snapshot = {
            "airport_code": "DEL",
            "rows": rows,
            "sources": [{
                "source_id": source_id,
                "provider": "cirium",
                "data_type": "live",
                "retrieved_at": timestamp,
            }],
            "snapshot_status": "FRESH_CACHED",
            "cache_status": "hit",
            "stale": False,
            "provider_retrieved_at": timestamp,
            "cache_timestamp": timestamp,
            "provider_age_seconds": 60,
            "data_mode": "live",
            "errors": [],
        }

        with (
            patch("app.agents.analysis_agent.map_flight_row") as mapper,
            patch("app.agents.analysis_agent.run_delay_tool") as inference,
        ):
            result = run_analysis(
                [],
                input_data_mode="live",
                research_result={"data_mode": "live", "airport_snapshot": snapshot},
                airport="DEL",
                include_snapshot_predictions=False,
            )

        self.assertEqual(result["airport_summary"]["total_flight_instances_received"], 600)
        self.assertEqual(result["airport_summary"]["flights_assessed"], 600)
        self.assertEqual(result["airport_summary"]["not_processed"], 0)
        self.assertEqual(len(result["resource_context"]["flight_instances"]), 600)
        mapper.assert_not_called()
        inference.assert_not_called()

    def test_airport_snapshot_provider_failure_is_reported_without_predictions(self):
        result = run_analysis(
            [],
            input_data_mode="live",
            airport="DEL",
            research_result={
                "data_mode": "live",
                "airport_snapshot": {
                    "airport_code": "DEL",
                    "rows": [],
                    "sources": [],
                    "errors": [{"code": "CIRIUM_DISABLED"}],
                    "snapshot_status": "UNAVAILABLE",
                    "cache_status": "miss",
                },
            },
        )

        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(
            result["airport_summary"]["total_flight_instances_received"], 0
        )
        self.assertEqual(result["airport_summary"]["failed_predictions"], 0)
        self.assertEqual(
            result["resource_context"]["missing_information"],
            ["CIRIUM_DISABLED"],
        )

    def test_malformed_snapshot_metadata_keeps_analysis_renderable(self):
        result = run_analysis(
            [],
            input_data_mode="unknown",
            research_result={
                "sources": {"provider": "cirium-synthetic"},
                "airport_snapshot": {
                    "airport_code": "JFK",
                    "rows": [],
                    "sources": None,
                    "errors": None,
                    "missing_information": None,
                },
            },
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["source_provenance"], "unconfirmed")
        self.assertEqual(result["resource_context"]["source_provenance"], [])
        self.assertEqual(result["resource_context"]["missing_information"], [])

    def test_single_flight_analysis_uses_verified_live_research_result(self):
        source_id = "cirium-live-aa101"
        operational = {
            "flight_number": "AA101",
            "airline_iata": "AA",
            "airline": "American Airlines",
            "origin_airport": "JFK",
            "destination_airport": "LAX",
            "scheduled_departure": "2027-03-14T07:30:00Z",
            "scheduled_arrival": "2027-03-14T11:00:00Z",
            "status": "scheduled",
            "departure_delay_minutes": None,
            "arrival_delay_minutes": None,
        }
        field_sources = {
            f"operational_data.{field}": {
                "provider": "cirium",
                "source_id": source_id,
            }
            for field in (
                "flight_number",
                "origin_airport",
                "destination_airport",
                "scheduled_departure",
                "scheduled_arrival",
            )
        }
        research_result = {
            "status": "success",
            "data_mode": "live",
            "airport_code": "JFK",
            "sources": [{
                "source_id": source_id,
                "provider": "cirium",
                "data_type": "live",
            }],
            "flights": [{
                "requested_identifier": "AA101",
                "status": "found",
                "provider": "cirium",
                "source_id": source_id,
                "operational_data": operational,
                "field_sources": field_sources,
                "conflicts": [],
            }],
        }
        prediction = {
            "status": "ok",
            "delay_probability": 0.22,
            "expected_delay_minutes": 18.0,
            "risk_level": "Medium",
            "top_factors": [],
            "explanation_method": "shap",
            "prediction_timestamp": "2026-11-25T10:00:00Z",
            "weather_source": "unavailable",
        }

        with (
            patch(
                "app.agents.analysis_agent.lookup_flight_by_number",
                side_effect=AssertionError("live Research Agent evidence must be used"),
            ),
            patch(
                "app.agents.analysis_agent.run_delay_tool",
                return_value=prediction,
            ) as inference,
        ):
            result = run_analysis(
                ["AA101"],
                input_data_mode="live",
                research_result=research_result,
                airport="JFK",
            )

        self.assertEqual(result["assessments"][0]["status"], "ok")
        self.assertEqual(result["assessments"][0]["route"], "JFK-LAX")
        self.assertEqual(result["source_provenance"], "cirium")
        self.assertEqual(inference.call_count, 1)

    def test_single_flight_rejects_live_research_data_without_cirium_provenance(self):
        research_result = {
            "status": "success",
            "data_mode": "live",
            "airport_code": "JFK",
            "sources": [],
            "flights": [{
                "requested_identifier": "AA101",
                "status": "found",
                "source_id": "unverified-source",
                "operational_data": {"flight_number": "AA101"},
            }],
        }

        with patch(
            "app.agents.analysis_agent.lookup_flight_by_number",
            side_effect=AssertionError("unverified live evidence must not use local fallback"),
        ), patch("app.agents.analysis_agent.run_delay_tool") as inference:
            result = run_analysis(
                ["AA101"],
                input_data_mode="live",
                research_result=research_result,
                airport="JFK",
            )

        self.assertEqual(result["assessments"][0]["status"], "failed")
        self.assertEqual(result["assessments"][0]["error_type"], "not_found")
        inference.assert_not_called()

    def test_cached_airport_snapshot_flows_through_research_into_analysis(self):
        snapshot = {
            "airport_code": "JFK",
            "fingerprint": "b" * 64,
            "data_mode": "live",
            "snapshot_status": "FRESH_CACHED",
            "cache_status": "hit",
            "rows": [{
                "flight_id": "jfk-aa-instance",
                "direction": "departure",
                "source_id": "cirium-source",
                "operational_data": {
                    "flight_number": "AA101",
                    "airline": "American Airlines",
                    "airline_iata": "AA",
                    "origin_airport": "JFK",
                    "destination_airport": "LAX",
                    "status": "scheduled",
                    "scheduled_departure": "2027-03-14T07:30:00Z",
                    "scheduled_arrival": "2027-03-14T16:30:00Z",
                },
            }],
            "sources": [{
                "source_id": "cirium-source",
                "provider": "cirium",
                "data_type": "live",
                "retrieved_at": "2026-11-25T10:00:00Z",
            }],
            "errors": [],
        }
        research = research_agent_node({
            "airport": "JFK",
            "affected_flights": ["AA101"],
            "decision_snapshot": snapshot,
        })["research_result"]
        with (
            patch("app.agents.workflow.app_settings.analysis_agent_enabled", True),
            patch("app.agents.analysis_agent.run_delay_tool", return_value={
                "status": "ok",
                "delay_probability": 0.22,
                "expected_delay_minutes": 18.0,
                "risk_level": "Medium",
                "top_factors": [],
                "explanation_method": "shap",
                "prediction_timestamp": "2026-11-25T10:00:00Z",
                "weather_source": "unavailable",
            }),
        ):
            analysis = analysis_agent_node({
                "workflow_id": "workflow-snapshot",
                "airport": "JFK",
                "affected_flights": ["AA101"],
                "snapshot_flight_matches": research["affected_flight_matches"],
                "research_result": research,
            })["analysis_result"]

        self.assertEqual(
            analysis["airport_summary"]["total_flight_instances_received"], 1
        )
        self.assertEqual(
            analysis["assessments"][0]["flight_instance_id"],
            "jfk-aa-instance",
        )
        self.assertEqual(
            analysis["resource_context"]["flight_instances"][0]["airport_code"],
            "JFK",
        )

    def test_stale_scheduled_departure_is_rejected(self):
        result = map_flight_row({
            "flight_number": "AA101",
            "airline": "AA",
            "origin_code": "JFK",
            "destination_code": "LAX",
            "scheduled_departure": "2020-01-01T10:00:00",
            "scheduled_arrival": "2020-01-01T20:00:00",
        })
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_type"], "stale_input")

    def test_enabled_supported_assessment_uses_advisory_result(self):
        with patch("app.agents.analysis_agent.lookup_flight_by_number", return_value={
            "flight_number": "AA101",
            "airline": "AA",
            "origin_code": "JFK",
            "destination_code": "LAX",
            "scheduled_departure": "2026-12-01T10:00:00",
            "scheduled_arrival": "2026-12-01T20:00:00",
        }), patch("app.agents.analysis_agent.run_delay_tool", return_value={
            "status": "ok",
            "delay_probability": 0.22,
            "expected_delay_minutes": 18.0,
            "risk_level": "Medium",
            "top_factors": [{"factor": "departure hour", "impact": 0.1}],
            "explanation_method": "shap",
            "prediction_timestamp": "2026-11-24T10:00:00+00:00",
            "warnings": [],
            "weather_source": "forecast",
        }):
            result = run_analysis(["AA101"])

        self.assertEqual(result["status"], "completed")
        assessment = result["assessments"][0]
        self.assertEqual(assessment["status"], "ok")
        self.assertEqual(assessment["risk_level"], "Medium")
        self.assertEqual(assessment["explanation_method"], "shap")
        self.assertEqual(
            assessment["prediction_timestamp"],
            "2026-11-24T10:00:00+00:00",
        )

    def test_inference_exception_is_safe_fallback(self):
        with patch("app.agents.analysis_agent.lookup_flight_by_number", return_value={
            "flight_number": "AA101",
            "airline": "AA",
            "origin_code": "JFK",
            "destination_code": "LAX",
            "scheduled_departure": "2026-12-01T10:00:00",
            "scheduled_arrival": "2026-12-01T20:00:00",
        }), patch("app.agents.analysis_agent.run_delay_tool", return_value={
            "status": "failed",
            "error": "Inference fixture failure",
            "error_type": "prediction_failed",
        }):
            result = run_analysis(["AA101"])

        assessment = result["assessments"][0]
        self.assertEqual(assessment["error_type"], "prediction_failed")
        self.assertIsNone(assessment["delay_probability"])

    def test_explanation_method_distinguishes_shap_from_lightgbm_fallback(self):
        class FakeShapExplainer:
            expected_value = 0.1

            def shap_values(self, _):
                return [[[0.1, -0.1]], [[0.4, -0.2]]]

        class FakeClassifier:
            booster_ = None

            def predict(self, _, raw_score=False):
                return [0.3]

        fake_shap = SimpleNamespace(
            TreeExplainer=lambda *_, **__: FakeShapExplainer()
        )
        features = SimpleNamespace(columns=["distance", "month"])
        values = {"distance": 2475, "month": 12}

        with patch.dict("sys.modules", {"shap": fake_shap}):
            _, shap_method = top_factors_with_method(
                FakeClassifier(), features, values
            )

        class FakeBooster:
            def predict(self, _, pred_contrib):
                self.pred_contrib = pred_contrib
                return [[0.4, -0.2, 0.1]]

        class FallbackClassifier:
            booster_ = FakeBooster()

            def predict(self, _, raw_score=False):
                return [0.3]

        with patch.dict("sys.modules", {"shap": None}):
            _, fallback_method = top_factors_with_method(
                FallbackClassifier(), features, values
            )

        self.assertEqual(shap_method, "shap")
        self.assertEqual(fallback_method, "lightgbm_pred_contrib")

    def test_enabled_workflow_node_preserves_supported_advisory_shape(self):
        advisory = {
            "status": "completed",
            "flights_analysed": 1,
            "assessments": [{
                "flight_id": "AA101",
                "route": "JFK-LAX",
                "status": "ok",
                "delay_probability": 0.22,
                "expected_delay_minutes": 18.0,
                "risk_level": "Medium",
            }],
            "estimate": True,
        }
        with patch("app.agents.workflow.app_settings.analysis_agent_enabled", True), patch(
            "app.agents.workflow.run_analysis",
            return_value=advisory,
        ):
            result = analysis_agent_node({
                "workflow_id": "wf-test",
                "airport": "JFK",
                "disruption": "fixture",
                "affected_flights": ["AA101"],
            })
        self.assertEqual(result["analysis_result"]["status"], "completed")
        self.assertEqual(result["analysis_result"]["assessments"][0]["risk_level"], "Medium")

    def test_analysis_result_does_not_claim_unrecorded_model_version(self):
        with patch("app.agents.analysis_agent.assess_flight", return_value={
            "flight_id": "AA101",
            "route": "JFK-LAX",
            "status": "failed",
            "delay_probability": None,
            "expected_delay_minutes": None,
            "risk_level": None,
            "top_factors": [],
            "warnings": [],
            "error": "Synthetic test fixture",
            "error_type": "not_found",
            "estimate": True,
        }):
            result = run_analysis(["AA101"], input_data_mode="synthetic")

        self.assertIsNone(result["model_version"])
        self.assertEqual(result["source_provenance"], "unconfirmed")

    def test_planning_node_receives_analysis_result(self):
        analysis = {"status": "completed", "input_data_mode": "synthetic"}
        planning_result = SimpleNamespace(
            status="completed",
            model_dump=lambda: {"status": "completed"},
        )
        with (
            patch("app.agents.workflow.research_settings.DATA_MODE", "synthetic"),
            patch(
                "app.agents.workflow.run_planning_agent",
                return_value=planning_result,
            ) as planner,
        ):
            planning_node({
                "workflow_id": "wf-analysis-propagation",
                "airport": "JFK",
                "disruption": "Synthetic test",
                "affected_flights": ["AA101"],
                "research_result": {"status": "success"},
                "analysis_result": analysis,
            })

        operational_information = planner.call_args.kwargs[
            "operational_information"
        ]
        self.assertIs(operational_information["analysis_result"], analysis)

    def test_decision_agent_receives_analysis_result(self):
        analysis = {"status": "completed", "input_data_mode": "synthetic"}
        with patch(
            "app.agents.workflow.generate_decision_recommendations",
            return_value=([], "not_applicable_no_findings", None),
        ) as generator:
            result = decision_agent_node({
                "research_result": {"status": "success", "data_mode": "synthetic"},
                "analysis_result": analysis,
                "planning_result": {"status": "fallback_planning_used_pending_review"},
            })

        self.assertIs(generator.call_args.kwargs["analysis_result"], analysis)
        self.assertEqual(
            result["decision_context"]["analysis_status"],
            "completed",
        )

    def test_enabled_workflow_node_preserves_unsupported_fallback(self):
        fallback = {
            "status": "failed",
            "flights_analysed": 1,
            "assessments": [{
                "flight_id": "AI101",
                "route": "JFK-DEL",
                "status": "unsupported",
                "delay_probability": None,
                "expected_delay_minutes": None,
                "risk_level": None,
                "error_type": "unsupported_route",
            }],
            "estimate": True,
        }
        with patch("app.agents.workflow.app_settings.analysis_agent_enabled", True), patch(
            "app.agents.workflow.run_analysis",
            return_value=fallback,
        ):
            result = analysis_agent_node({
                "workflow_id": "wf-test",
                "airport": "DEL",
                "disruption": "fixture",
                "affected_flights": ["AI101"],
            })
        assessment = result["analysis_result"]["assessments"][0]
        self.assertEqual(assessment["status"], "unsupported")
        self.assertEqual(assessment["error_type"], "unsupported_route")
        self.assertIsNone(assessment["delay_probability"])

    def test_real_predictor_rejects_unsupported_route_before_loading(self):
        with self.assertRaisesRegex(ValueError, "Unsupported model route"):
            predict_flight({
                "airline": "AI",
                "origin": "JFK",
                "dest": "DEL",
                "flight_date": "2026-12-01",
                "sched_dep_time": 1000,
                "sched_arr_time": 2000,
                "sched_duration_min": 600,
                "distance_miles": 7600,
            })

    def test_real_predictor_runs_verified_artifacts_and_additive_explanation(self):
        flight = {
            "airline": "AA",
            "origin": "JFK",
            "dest": "LAX",
            "flight_date": "2023-06-15",
            "sched_dep_time": 1000,
            "sched_arr_time": 1600,
            "sched_duration_min": 360,
            "distance_miles": 2475,
        }
        with (
            patch("app.delay_model.predictor._STATE", None),
            patch(
                "app.delay_model.predictor.fetch_forecast",
                return_value=({
                    "o_temperature_2m": 20.0,
                    "o_precipitation": 0.0,
                    "o_cloud_cover": 20.0,
                    "o_wind_speed_10m": 8.0,
                    "o_wind_gusts_10m": 12.0,
                    "o_weather_code": 1.0,
                    "d_temperature_2m": 22.0,
                    "d_precipitation": 0.0,
                    "d_cloud_cover": 25.0,
                    "d_wind_speed_10m": 10.0,
                    "d_wind_gusts_10m": 15.0,
                    "d_weather_code": 1.0,
                }, True),
            ),
        ):
            result = predict_flight(flight)

        self.assertGreaterEqual(result["delay_probability"], 0)
        self.assertLessEqual(result["delay_probability"], 1)
        self.assertGreaterEqual(result["expected_delay_minutes"], 0)
        self.assertEqual(len(result["top_factors"]), 5)
        self.assertIn(
            result["explanation_method"],
            {"shap", "lightgbm_pred_contrib"},
        )
        self.assertEqual(result["explanation_output"], "classifier_raw_score")
        self.assertEqual(
            result["model_provenance"]["classifier_target_definition"],
            "not present in the available artifact metadata",
        )

    def test_real_predictor_missing_model_is_explicit_unavailable(self):
        with (
            patch("app.delay_model.predictor._STATE", None),
            patch(
                "app.delay_model.predictor.MODEL_DIR",
                Path("missing-analysis-model-directory"),
            ),
        ):
            with self.assertRaises(ModelUnavailableError):
                predict_flight({
                    "airline": "AA",
                    "origin": "JFK",
                    "dest": "LAX",
                    "flight_date": "2026-12-01",
                    "sched_dep_time": 1000,
                    "sched_arr_time": 1600,
                    "sched_duration_min": 360,
                    "distance_miles": 2475,
                })

    def test_real_predictor_rejects_invalid_numeric_inputs_before_loading(self):
        fixture = {
            "airline": "AA",
            "origin": "JFK",
            "dest": "LAX",
            "flight_date": "2023-06-15",
            "sched_dep_time": 1000,
            "sched_arr_time": 1600,
            "sched_duration_min": 360,
            "distance_miles": 2475,
        }
        cases = (
            ("negative distance", {"distance_miles": -10}, "distance_miles"),
            ("NaN distance", {"distance_miles": float("nan")}, "distance_miles"),
            ("infinite distance", {"distance_miles": float("inf")}, "distance_miles"),
            ("NaN duration", {"sched_duration_min": float("nan")}, "sched_duration_min"),
            ("infinite departure", {"sched_dep_time": float("inf")}, "sched_dep_time"),
            ("invalid departure time", {"sched_dep_time": 1260}, "sched_dep_time"),
            ("NaN congestion", {"origin_dep_count": float("nan")}, "origin_dep_count"),
            ("invalid date", {"flight_date": "not-a-date"}, "flight_date"),
        )
        for label, changes, message in cases:
            with self.subTest(case=label):
                flight = {**fixture, **changes}
                with patch("app.delay_model.predictor._load") as load:
                    with self.assertRaisesRegex(ValueError, message):
                        predict_flight(flight)
                load.assert_not_called()

    def test_real_predictor_marks_dates_outside_training_domain(self):
        class FakeClassifier:
            def predict_proba(self, _):
                return np.array([[0.8, 0.2]])

        class FakeCalibrator:
            def predict(self, values):
                return [values[0]]

        class FakeRegressor:
            def predict(self, _):
                return [12.0]

        state = {
            "clf": FakeClassifier(),
            "cal": FakeCalibrator(),
            "reg": FakeRegressor(),
            "meta": {
                "features": [
                    "airline", "origin", "dest", "month", "day_of_week",
                    "dep_hour", "is_holiday", "distance", "sched_duration",
                    "origin_dep_count", "airline_delay_rate",
                    "origin_delay_rate", "dest_delay_rate", "route_delay_rate",
                ],
                "cats": {},
                "history": {
                    "global": 0.1,
                    "airline": {},
                    "origin": {},
                    "dest": {},
                    "route": {},
                },
                "airport_coords": {"JFK": (40.6, -73.8), "LAX": (33.9, -118.4)},
                "congestion_median": {"JFK|10": 10.0},
            },
        }
        fixture = {
            "airline": "AA",
            "origin": "JFK",
            "dest": "LAX",
            "sched_dep_time": 1000,
            "sched_arr_time": 1600,
            "sched_duration_min": 360,
            "distance_miles": 2475,
        }
        with (
            patch("app.delay_model.predictor._load", return_value=state),
            patch("app.delay_model.predictor.fetch_forecast", return_value=({}, False)),
            patch(
                "app.delay_model.explain.top_factors_with_method",
                return_value=([], "unavailable"),
            ),
        ):
            in_domain = predict_flight({**fixture, "flight_date": "2023-06-15"})
            out_of_domain = predict_flight({**fixture, "flight_date": "2026-06-15"})

        self.assertTrue(in_domain["in_training_scope"])
        self.assertFalse(out_of_domain["in_training_scope"])
        self.assertTrue(any("temporal generalization is unvalidated" in warning
                            for warning in out_of_domain["warnings"]))


if __name__ == "__main__":
    unittest.main()
