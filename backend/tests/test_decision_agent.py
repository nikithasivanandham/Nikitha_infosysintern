import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.agents.decision_agent import (
    DecisionRuleConfig,
    _validate_drafts,
    analyze_airport_snapshot,
    generate_decision_recommendations,
)
from app.agents.decision_schemas import (
    DecisionContext,
    DecisionFinding,
    DecisionEvidence,
    RecommendationDraft,
)


class DecisionAgentRuleTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)

    def snapshot(self, rows, retrieved_at=None):
        retrieved_at = retrieved_at or self.now.isoformat()
        source_ids = list(dict.fromkeys(
            row["source_id"]
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("source_id"), str)
        ))
        return {
            "data_mode": "synthetic",
            "cache_status": "hit",
            "sources": [
                {
                    "source_id": source_id,
                    "provider": "cirium-synthetic",
                    "data_type": "synthetic",
                    "retrieved_at": retrieved_at,
                }
                for source_id in source_ids
            ],
            "rows": rows,
            "errors": [],
        }

    def row(self, flight, direction, offset_minutes, **operational_overrides):
        event = (self.now + timedelta(minutes=offset_minutes)).isoformat()
        field = "arrival" if direction == "arrival" else "departure"
        operational = {
            "flight_number": flight,
            "status": "delayed",
            f"scheduled_{field}": event,
            f"estimated_{field}": event,
            f"{field}_gate": "D1",
            f"{field}_terminal": "1",
            f"{field}_delay_minutes": 0,
        }
        operational.update(operational_overrides)
        return {
            "flight_id": flight,
            "direction": direction,
            "source_id": f"src-{flight}",
            "operational_data": operational,
        }

    def test_detects_reported_delay_and_only_potential_gate_overlap(self):
        rows = [
            self.row("AI101", "arrival", 60, arrival_delay_minutes=45),
            self.row("6E202", "departure", 80),
        ]
        result = analyze_airport_snapshot(
            "DEL", self.snapshot(rows), now=self.now,
        )
        by_rule = {item["rule_id"]: item for item in result["findings"]}
        self.assertIn("DELAY_ESCALATION", by_rule)
        self.assertIn("GATE_OVERLAP_POTENTIAL", by_rule)
        self.assertNotIn("GATE_OVERLAP_CONFIRMED", by_rule)
        self.assertIn("not a confirmed conflict", by_rule["GATE_OVERLAP_POTENTIAL"]["explanation"])
        self.assertEqual(by_rule["DELAY_ESCALATION"]["severity"], "medium")

    def test_cirium_provider_flight_id_is_not_confused_with_flight_number(self):
        row = self.row("AI101", "arrival", 60, arrival_delay_minutes=45)
        row["flight_id"] = "123456789012345"

        result = analyze_airport_snapshot("DEL", self.snapshot([row]), now=self.now)

        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["diagnostics"]["arrivals_analyzed"], 1)
        self.assertEqual(result["diagnostics"]["invalid_rows"], 0)
        self.assertEqual(result["findings"][0]["related_flights"], ["AI101"])
        self.assertEqual(
            result["findings"][0]["evidence"][0]["facts"]["provider_flight_id"],
            "123456789012345",
        )

    def test_delay_finding_identity_ignores_refresh_metadata_but_tracks_changed_evidence(self):
        first_row = self.row("AI101", "arrival", 60, arrival_delay_minutes=45)
        first_row["flight_id"] = "cirium-instance-987654"
        first = analyze_airport_snapshot(
            "DEL", self.snapshot([first_row], retrieved_at=self.now.isoformat()), now=self.now,
        )

        refreshed_row = dict(first_row)
        refreshed_row["source_id"] = "refreshed-source"
        refreshed = analyze_airport_snapshot(
            "DEL",
            self.snapshot(
                [refreshed_row],
                retrieved_at=(self.now + timedelta(minutes=1)).isoformat(),
            ),
            now=self.now,
        )

        changed_row = dict(first_row)
        changed_row["operational_data"] = {
            **first_row["operational_data"],
            "arrival_delay_minutes": 60,
        }
        changed = analyze_airport_snapshot(
            "DEL", self.snapshot([changed_row]), now=self.now,
        )

        self.assertEqual(first["findings"][0]["finding_id"], refreshed["findings"][0]["finding_id"])
        self.assertNotEqual(first["findings"][0]["finding_id"], changed["findings"][0]["finding_id"])

    def test_departure_delay_rule_uses_airline_number_and_provider_provenance(self):
        row = self.row(
            "6E202",
            "departure",
            60,
            departure_delay_minutes=45,
            origin_airport="DEL",
            destination_airport="HYD",
        )
        row["flight_id"] = "cirium-instance-987654"

        result = analyze_airport_snapshot("DEL", self.snapshot([row]), now=self.now)

        self.assertEqual(result["diagnostics"]["departures_received"], 1)
        self.assertEqual(result["diagnostics"]["departures_analyzed"], 1)
        finding = next(
            item for item in result["findings"]
            if item["rule_id"] == "DELAY_ESCALATION"
        )
        self.assertEqual(finding["related_flights"], ["6E202"])
        self.assertEqual(finding["evidence"][0]["facts"]["direction"], "departure")
        self.assertEqual(
            finding["evidence"][0]["facts"]["provider_flight_id"],
            "cirium-instance-987654",
        )

    def test_full_del_sized_board_analyzes_arrivals_and_departures(self):
        rows = []
        for direction, prefix, count in (
            ("arrival", "AI", 235),
            ("departure", "6E", 186),
        ):
            for index in range(count):
                flight = f"{prefix}{1000 + index}"
                row = self.row(flight, direction, 60 + index % 20)
                row["flight_id"] = f"{direction}-instance-{index}"
                row["operational_data"]["origin_airport"] = (
                    "BOM" if direction == "arrival" else "DEL"
                )
                row["operational_data"]["destination_airport"] = (
                    "DEL" if direction == "arrival" else "HYD"
                )
                row["operational_data"]["arrival_gate"] = f"A{index}"
                row["operational_data"]["departure_gate"] = f"D{index}"
                rows.append(row)

        result = analyze_airport_snapshot("DEL", self.snapshot(rows), now=self.now)
        diagnostics = result["diagnostics"]

        self.assertEqual(diagnostics["arrivals_received"], 235)
        self.assertEqual(diagnostics["departures_received"], 186)
        self.assertEqual(diagnostics["arrivals_analyzed"], 235)
        self.assertEqual(diagnostics["departures_analyzed"], 186)
        self.assertEqual(diagnostics["invalid_rows"], 0)
        self.assertEqual(diagnostics["bounded_out_rows"], 0)

    def test_307_flight_instances_report_duplicate_and_flight_number_coverage(self):
        rows = []
        for index in range(307):
            flight = "AA101" if index < 2 else f"AA{1000 + index}"
            row = self.row(
                flight,
                "arrival",
                60 + index * 1440,
                status="scheduled",
                destination_airport="JFK",
                origin_airport="LAX",
            )
            row["flight_id"] = f"INSTANCE{index:04d}"
            rows.append(row)
        rows.append(dict(rows[0]))

        result = analyze_airport_snapshot(
            "JFK",
            self.snapshot(rows),
            now=self.now,
            config=DecisionRuleConfig(max_flights=500),
        )
        diagnostics = result["diagnostics"]

        self.assertEqual(diagnostics["received_rows"], 308)
        self.assertEqual(diagnostics["assessed_rows"], 307)
        self.assertEqual(diagnostics["excluded_rows"], 1)
        self.assertEqual(diagnostics["duplicate_rows"], 1)
        self.assertEqual(diagnostics["unprocessed_rows"], 0)
        self.assertEqual(diagnostics["flight_instances_assessed"], 307)
        self.assertEqual(diagnostics["unique_flight_numbers_assessed"], 306)

    def test_row_validation_diagnostics_separate_rejections_from_field_issues(self):
        valid = self.row("AI101", "arrival", 60)
        duplicate = dict(valid)
        missing_flight = self.row("AI102", "arrival", 60)
        missing_flight["operational_data"] = {"status": "scheduled"}
        wrong_airport = self.row(
            "AI103", "arrival", 60, destination_airport="HYD",
        )
        bad_fields = self.row(
            "AI104",
            "departure",
            60,
            status="not-a-supported-status",
            scheduled_departure="not-a-timestamp",
        )
        bad_fields["flight_id"] = "bad-fields-instance"
        invalid_direction = self.row("AI105", "departure", 60)
        invalid_direction["direction"] = "departures"
        malformed = self.snapshot([
            valid, duplicate, missing_flight, wrong_airport, bad_fields,
            invalid_direction,
        ])
        malformed["rows"].append(None)

        result = analyze_airport_snapshot("DEL", malformed, now=self.now)
        diagnostics = result["diagnostics"]

        self.assertEqual(diagnostics["rejected_rows_by_reason"]["duplicates"], 1)
        self.assertEqual(diagnostics["rejected_rows_by_reason"]["missing_required_fields"], 1)
        self.assertEqual(diagnostics["rejected_rows_by_reason"]["identifier_mismatches"], 1)
        self.assertEqual(diagnostics["rejected_rows_by_reason"]["invalid_directions"], 1)
        self.assertEqual(diagnostics["rejected_rows_by_reason"]["unusable_records"], 1)
        self.assertEqual(diagnostics["invalid_rows"], 5)
        self.assertEqual(diagnostics["rule_data_issues"]["unsupported_statuses"], 1)
        self.assertEqual(diagnostics["rule_data_issues"]["timestamp_errors"], 1)
        self.assertEqual(diagnostics["rule_data_issues"]["rows_with_timestamp_errors"], 1)
        self.assertEqual(diagnostics["departures_analyzed"], 1)

    def test_full_snapshot_coverage_is_preserved_when_legacy_limit_is_configured(self):
        rows = [
            self.row(f"AI{100 + index}", "arrival", 60)
            for index in range(5)
        ] + [
            self.row(f"6E{100 + index}", "departure", 60)
            for index in range(3)
        ]
        result = analyze_airport_snapshot(
            "DEL",
            self.snapshot(rows),
            now=self.now,
            config=DecisionRuleConfig(max_flights=4),
        )
        diagnostics = result["diagnostics"]

        self.assertEqual(diagnostics["arrivals_analyzed"], 5)
        self.assertEqual(diagnostics["departures_analyzed"], 3)
        self.assertEqual(diagnostics["bounded_out_rows"], 0)
        self.assertEqual(diagnostics["invalid_rows"], 0)

    def test_invalid_estimated_timestamp_falls_back_to_valid_scheduled_time(self):
        rows = []
        for index in range(4):
            row = self.row(
                f"AI{300 + index}",
                "arrival",
                5 + index * 5,
                estimated_arrival="not-a-timestamp",
            )
            row["operational_data"]["arrival_gate"] = f"A{index}"
            rows.append(row)

        result = analyze_airport_snapshot(
            "DEL",
            self.snapshot(rows),
            now=self.now,
            config=DecisionRuleConfig(arrival_concentration_count=4),
        )

        self.assertTrue(any(
            item["rule_id"] == "ARRIVAL_VOLUME"
            for item in result["findings"]
        ))
        self.assertEqual(result["diagnostics"]["rule_data_issues"]["timestamp_errors"], 4)
        self.assertEqual(result["diagnostics"]["gate_records_analyzed"], 4)
        self.assertEqual(result["diagnostics"]["invalid_rows"], 0)

    def test_fresh_valid_snapshot_without_qualifying_rules_is_no_findings(self):
        row = self.row("AI101", "arrival", 60, arrival_delay_minutes=0)

        result = analyze_airport_snapshot("DEL", self.snapshot([row]), now=self.now)

        self.assertEqual(result["status"], "NO_FINDINGS")
        self.assertEqual(result["diagnostics"]["outcome"], "NO_FINDINGS")
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["diagnostics"]["arrivals_analyzed"], 1)
        self.assertEqual(result["diagnostics"]["gate_records_analyzed"], 1)
        self.assertEqual(result["diagnostics"]["insufficient_evidence_reasons"], [])

    def test_flight_for_another_airport_is_rejected(self):
        row = self.row(
            "AI101", "arrival", 60,
            arrival_delay_minutes=45,
            destination_airport="HYD",
        )

        result = analyze_airport_snapshot("DEL", self.snapshot([row]), now=self.now)

        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(result["diagnostics"]["invalid_rows"], 1)
        self.assertEqual(result["findings"], [])
        self.assertTrue(any("different airport" in reason for reason in result["diagnostics"]["insufficient_evidence_reasons"]))

    def test_detects_arrival_volume_using_configured_window_and_count(self):
        rows = [
            self.row("AI101", "arrival", 5),
            self.row("AI102", "arrival", 12),
            self.row("AI103", "arrival", 19),
            self.row("AI104", "arrival", 28),
        ]
        result = analyze_airport_snapshot(
            "DEL",
            self.snapshot(rows),
            now=self.now,
            config=DecisionRuleConfig(arrival_concentration_count=4),
        )
        finding = next(item for item in result["findings"] if item["rule_id"] == "ARRIVAL_VOLUME")
        self.assertEqual(len(finding["related_flights"]), 4)
        self.assertIn("does not establish congestion", finding["explanation"])

    def test_stale_delay_remains_visible_but_cannot_support_a_current_recommendation(self):
        row = self.row("AI101", "arrival", 60, arrival_delay_minutes=90)
        stale = (self.now - timedelta(minutes=10)).isoformat()
        result = analyze_airport_snapshot(
            "DEL", self.snapshot([row], stale), now=self.now,
        )
        self.assertEqual(result["status"], "INSUFFICIENT_EVIDENCE")
        finding = result["findings"][0]
        self.assertTrue(finding["evidence"][0]["stale"])
        recommendations, status, model_id = generate_decision_recommendations(
            result["findings"], data_mode="live",
        )
        self.assertEqual(status, "not_invoked_stale_evidence")
        self.assertIsNone(model_id)
        self.assertEqual(recommendations, [])

    def test_snapshot_stale_label_overrides_a_recent_provider_timestamp(self):
        snapshot = self.snapshot([
            self.row("AI101", "arrival", 60, arrival_delay_minutes=45),
        ])
        snapshot.update(snapshot_status="STALE_CACHED", stale=True)

        result = analyze_airport_snapshot("DEL", snapshot, now=self.now)
        finding = next(item for item in result["findings"] if item["rule_id"] == "DELAY_ESCALATION")
        recommendations, status, _ = generate_decision_recommendations(
            result["findings"], data_mode="stale_cached",
        )

        self.assertTrue(finding["evidence"][0]["stale"])
        self.assertEqual(recommendations, [])
        self.assertEqual(status, "not_invoked_stale_evidence")

    def test_stale_evidence_can_support_a_deterministic_retrospective_review_only(self):
        finding = DecisionFinding(
            finding_id="sg9613-delay",
            rule_id="RULE-001",
            rule_version="legacy",
            airport="DEL",
            category="flight_operations",
            severity="medium",
            related_flights=["SG9613"],
            evidence=[DecisionEvidence(
                evidence_id="sg9613-snapshot",
                provider="cirium",
                source_id="cirium-del",
                retrieved_at="2026-11-26T09:00:00+00:00",
                cached=True,
                stale=True,
                facts={"reported_delay_minutes": 575, "status": "landed"},
            )],
            explanation="Reported arrival delay of 575 minutes for landed flight SG9613.",
            evaluated_at="2026-11-27T09:00:00+00:00",
        )

        recommendations, status, model_id = generate_decision_recommendations(
            [finding.model_dump(mode="json")],
            data_mode="stale_cached",
            decision_context=DecisionContext(
                workflow_outcome_type="retrospective_review",
            ),
        )

        self.assertEqual(status, "deterministic_retrospective_review")
        self.assertIsNone(model_id)
        self.assertEqual(len(recommendations), 1)
        self.assertIn("SG9613", recommendations[0]["proposed_action"])
        self.assertIn("retrospective only", recommendations[0]["proposed_action"])
        self.assertTrue(recommendations[0]["human_approval_required"])
        self.assertTrue(recommendations[0]["evidence_refs"])
        self.assertEqual(recommendations[0]["approval_status"], "pending")
        self.assertNotIn("action_id", recommendations[0])
        self.assertNotIn("execution_status", recommendations[0])

    def test_adverse_weather_requires_fresh_numeric_provider_observation(self):
        row = self.row("AI101", "arrival", 60)
        weather = {
            "success": True,
            "source": "Open-Meteo",
            "airport_code": "DEL",
            "retrieved_at": self.now.isoformat(),
            "observation_time": self.now.isoformat(),
            "wind_gusts_kmh": 52,
            "visibility_m": 800,
            "precipitation_mm": 1,
        }
        fresh = analyze_airport_snapshot(
            "DEL", self.snapshot([row]), weather=weather, now=self.now,
        )
        self.assertEqual(
            sum(item["rule_id"] == "WEATHER_SCREENING" for item in fresh["findings"]),
            2,
        )
        weather["observation_time"] = (self.now - timedelta(hours=2)).isoformat()
        stale = analyze_airport_snapshot(
            "DEL", self.snapshot([row]), weather=weather, now=self.now,
        )
        self.assertFalse(any(item["rule_id"] == "WEATHER_SCREENING" for item in stale["findings"]))
        self.assertTrue(any("Weather data is stale" in item for item in stale["missing_information"]))

    def test_local_dependency_is_identified_as_sqlite_not_provider_evidence(self):
        row = self.row("AI101", "arrival", 60)
        local = {
            "available": True,
            "retrieved_at": self.now.isoformat(),
            "flights": [
                {"id": 1, "flight_number": "AI101", "delay_minutes": 45, "updated_at": self.now.isoformat()},
                {"id": 2, "flight_number": "AI102", "delay_minutes": 0, "updated_at": self.now.isoformat()},
            ],
            "dependencies": [
                {"id": 7, "flight_id": 1, "dependent_flight_id": 2, "dependency_type": "turnaround", "minimum_turnaround_minutes": 45},
            ],
        }
        result = analyze_airport_snapshot(
            "DEL", self.snapshot([row]), local_data=local, now=self.now,
        )
        finding = next(item for item in result["findings"] if item["rule_id"] == "LOCAL_DEPENDENCY_REVIEW")
        self.assertEqual(finding["evidence"][0]["provider"], "local_sqlite")
        self.assertFalse(finding["evidence"][0]["stale"])
        self.assertIn("does not establish a missed connection", finding["evidence"][0]["limitations"][0])

        local["flights"][0]["updated_at"] = (self.now - timedelta(minutes=10)).isoformat()
        stale_result = analyze_airport_snapshot(
            "DEL", self.snapshot([row]), local_data=local, now=self.now,
        )
        stale_finding = next(item for item in stale_result["findings"] if item["rule_id"] == "LOCAL_DEPENDENCY_REVIEW")
        self.assertTrue(stale_finding["evidence"][0]["stale"])

    def test_local_risk_finding_uses_local_provenance_and_marks_old_records_stale(self):
        local = {
            "available": True,
            "retrieved_at": self.now.isoformat(),
            "flights": [{
                "id": 11,
                "flight_number": "AI101",
                "risk_score": 80,
                "status": "delayed",
                "updated_at": (self.now - timedelta(minutes=10)).isoformat(),
            }],
            "dependencies": [],
        }
        result = analyze_airport_snapshot(
            "DEL", self.snapshot([self.row("AI101", "arrival", 60)]),
            local_data=local, now=self.now,
        )
        finding = next(item for item in result["findings"] if item["rule_id"] == "LOCAL_FLIGHT_RISK_REVIEW")
        self.assertEqual(finding["severity"], "high")
        self.assertEqual(finding["evidence"][0]["provider"], "local_sqlite")
        self.assertTrue(finding["evidence"][0]["stale"])

    def test_invalid_gemini_evidence_reference_is_rejected(self):
        finding = DecisionFinding(
            finding_id="f1",
            rule_id="DELAY_ESCALATION",
            rule_version="1.0",
            airport="DEL",
            category="flight_delay",
            severity="medium",
            related_flights=["AI101"],
            evidence=[DecisionEvidence(
                evidence_id="e1",
                provider="cirium-synthetic",
                facts={"reported_delay_minutes": 45},
            )],
            explanation="A provider-reported delay meets the review threshold.",
            evaluated_at=self.now.isoformat(),
        )
        draft = RecommendationDraft(
            finding_id="f1",
            title="Review reported delay",
            problem_description="A reported delay requires operator review.",
            proposed_action="Ask an authorized operator to verify the report.",
            alternatives=["Continue monitoring the report."],
            expected_benefit="Supports timely review.",
            potential_consequences=["May require additional coordination."],
            confidence="medium",
            explanation="This is an advisory review recommendation.",
            evidence_refs=["fabricated-reference"],
        )
        with self.assertRaises(ValueError):
            _validate_drafts([draft], [finding])

    def test_gemini_failure_uses_explicit_deterministic_fallback(self):
        row = self.row("AI101", "arrival", 60, arrival_delay_minutes=45)
        finding = analyze_airport_snapshot(
            "DEL", self.snapshot([row]), now=self.now,
        )["findings"]
        with patch("app.agents.decision_agent.get_llm", side_effect=ValueError("not configured")):
            recommendations, status, model_id = generate_decision_recommendations(
                finding, data_mode="synthetic",
            )
        self.assertTrue(status.startswith("deterministic_fallback_"))
        self.assertIsNone(model_id)
        self.assertEqual(recommendations[0]["generation_mode"], "deterministic_fallback")
        self.assertTrue(recommendations[0]["human_approval_required"])

    def test_related_model_prediction_is_advisory_and_flight_scoped(self):
        finding = DecisionFinding(
            finding_id="finding-aa101",
            rule_id="DELAY_ESCALATION",
            rule_version="1.0",
            airport="JFK",
            category="flight_delay",
            severity="medium",
            related_flights=["AA101"],
            evidence=[
                DecisionEvidence(
                    evidence_id="evidence-aa101",
                    provider="cirium",
                    facts={"reported_delay_minutes": 45},
                )
            ],
            explanation="A provider report shows a delay that needs operator review.",
            evaluated_at=self.now.isoformat(),
        )
        analysis_result = {
            "model_version": "unverified-external-model-v1",
            "source_provenance": "unconfirmed",
            "input_data_mode": "synthetic",
            "assessments": [
                {
                    "flight_id": "aa101",
                    "route": "JFK-LAX",
                    "status": "ok",
                    "delay_probability": 0.42,
                    "expected_delay_minutes": 31.0,
                    "risk_level": "High",
                    "explanation_method": "shap",
                    "top_factors": [{"factor": "departure hour", "impact": 0.2}],
                    "warnings": [],
                },
                {
                    "flight_id": "AA102",
                    "status": "ok",
                    "delay_probability": 0.8,
                    "expected_delay_minutes": 100.0,
                    "risk_level": "High",
                },
                {
                    "flight_id": "AA101",
                    "status": "failed",
                    "delay_probability": 0.9,
                    "expected_delay_minutes": 10.0,
                    "risk_level": "High",
                },
            ],
        }

        baseline, _, _ = generate_decision_recommendations(
            [finding.model_dump(mode="json")],
            data_mode="live",
        )
        recommendations, _, _ = generate_decision_recommendations(
            [finding.model_dump(mode="json")],
            data_mode="live",
            analysis_result=analysis_result,
        )

        self.assertEqual(
            recommendations[0]["proposed_action"],
            baseline[0]["proposed_action"],
        )
        self.assertEqual(len(recommendations[0]["model_predictions"]), 1)
        prediction = recommendations[0]["model_predictions"][0]
        self.assertEqual(prediction["flight_id"], "AA101")
        self.assertEqual(prediction["source_provenance"], "unconfirmed")
        self.assertEqual(prediction["input_data_mode"], "synthetic")


if __name__ == "__main__":
    unittest.main()
