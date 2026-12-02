import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import airport_board
from app.core.dependencies import get_current_user


class AirportBoardRiskAssessmentTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.include_router(airport_board.router)
        self.app.dependency_overrides[get_current_user] = lambda: {
            "user_id": "fixture-user",
            "role": "admin",
        }
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def snapshot(self, delay=20, departure_delay=35):
        return {
            "rows": [
                {
                    "flight_id": "cirium-flight-1",
                    "direction": "arrival",
                    "source_id": "cirium-arrivals",
                    "field_sources": {},
                    "operational_data": {
                        "flight_number": "XY325",
                        "status": "landed",
                        "scheduled_arrival": "2026-06-01T08:00:00Z",
                        "actual_arrival": "2026-06-01T08:05:00Z",
                        "arrival_delay_minutes": delay,
                    },
                },
                {
                    "flight_id": "cirium-flight-1",
                    "direction": "departure",
                    "source_id": "cirium-departures",
                    "field_sources": {},
                    "operational_data": {
                        "flight_number": "XY325",
                        "status": "active",
                        "scheduled_departure": "2999-06-01T08:00:00Z",
                        "departure_delay_minutes": departure_delay,
                    },
                },
            ],
            "sources": [
                {
                    "source_id": "cirium-arrivals",
                    "provider": "cirium",
                    "data_type": "live",
                    "retrieved_at": "2026-06-01T08:00:00Z",
                },
                {
                    "source_id": "cirium-departures",
                    "provider": "cirium",
                    "data_type": "live",
                    "retrieved_at": "2026-06-01T08:00:00Z",
                },
            ],
            "provider_retrieved_at": "2026-06-01T08:00:00+00:00",
            "cache_timestamp": "2026-06-01T08:00:00+00:00",
            "snapshot_age_seconds": 30,
        }

    def assess(self, snapshot, fingerprint=None, direction="arrival"):
        request = {
            "direction": direction,
            "source_id": "cirium-arrivals" if direction == "arrival" else "cirium-departures",
            "flight_id": "cirium-flight-1",
            "snapshot_fingerprint": fingerprint or airport_board._snapshot_fingerprint("DEL", snapshot),
        }
        with (
            patch.object(airport_board.settings, "DATA_MODE", "live"),
            patch.object(airport_board.settings, "CIRIUM_CACHE_TTL_SECONDS", 600),
            patch.object(airport_board, "_read_persistent_snapshot", return_value=(snapshot, None)),
            patch.object(airport_board, "get_airport_board", side_effect=AssertionError("provider must not be called")),
        ):
            return self.client.post("/api/airport-board/DEL/risk-assessment", json=request)

    def test_board_exposes_the_fingerprint_used_by_risk_assessment(self):
        snapshot = self.snapshot()
        with (
            patch.object(airport_board.settings, "DATA_MODE", "live"),
            patch.object(airport_board.settings, "CIRIUM_CACHE_TTL_SECONDS", 600),
            patch.object(airport_board, "_read_persistent_snapshot", return_value=(snapshot, None)),
            patch.object(airport_board, "_quota_state", return_value=("available", None)),
            patch.object(airport_board, "get_airport_board", side_effect=AssertionError("provider must not be called")),
        ):
            response = self.client.get("/api/airport-board/DEL", params={"snapshot_only": "true"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["snapshot_fingerprint"],
            airport_board._snapshot_fingerprint("DEL", snapshot),
        )

    def test_assesses_directional_delay_with_existing_engine_and_provenance(self):
        response = self.assess(self.snapshot())

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "assessed")
        self.assertEqual(result["risk_score"], 15)
        self.assertEqual(result["diagnostics"]["delay"]["label"], "Arrival Delay")
        self.assertEqual(result["diagnostics"]["delay"]["minutes"], 20)
        self.assertEqual(result["diagnostics"]["delay"]["contribution"], 15)
        self.assertEqual(result["diagnostics"]["operational_status"]["status"], "landed")
        self.assertEqual(result["diagnostics"]["assessment_type"], "Retrospective")
        self.assertEqual(result["source"]["provider"], "cirium")
        self.assertEqual(result["flight_identity"]["direction"], "arrival")
        self.assertIn("assessed_at", result)

    def test_uses_departure_delay_for_departure_identity(self):
        response = self.assess(self.snapshot(), direction="departure")

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["diagnostics"]["delay"]["label"], "Departure Delay")
        self.assertEqual(result["diagnostics"]["delay"]["minutes"], 35)
        self.assertEqual(result["diagnostics"]["delay"]["contribution"], 30)
        self.assertEqual(result["risk_score"], 30)
        self.assertEqual(result["flight_identity"]["direction"], "departure")

    def test_missing_directional_delay_returns_insufficient_evidence_not_zero(self):
        snapshot = self.snapshot(delay=None)
        snapshot["rows"][0]["operational_data"]["status"] = "delayed"
        response = self.assess(snapshot)

        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertIsNone(result["risk_score"])
        self.assertIsNone(result["diagnostics"]["delay"]["minutes"])
        self.assertEqual(result["diagnostics"]["operational_status"]["contribution"], 10)

    def test_rejects_snapshot_identity_mismatch(self):
        response = self.assess(self.snapshot(), "0" * 64)

        self.assertEqual(response.status_code, 409)
        self.assertIn("different airport snapshot", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
