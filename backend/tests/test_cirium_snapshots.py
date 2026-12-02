import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.api import airport_board
from app.database import cirium_snapshots
from app.research_agent.tools.airport_lookup import Airport


def _snapshot_payload(airport="DEL", retrieved_at=None):
    retrieved_at = retrieved_at or datetime.now(timezone.utc)
    timestamp = retrieved_at.isoformat()
    sources = [
        {
            "source_id": f"cirium-{airport}-arrivals",
            "provider": "cirium",
            "data_type": "live",
            "retrieved_at": timestamp,
            "source_url": f"https://api.sky.cirium.com/v1/flights/status/arrival-airport/{airport}/arrival-date/2026-11-21/arrival-hour/12?numHours=6",
        },
        {
            "source_id": f"cirium-{airport}-departures",
            "provider": "cirium",
            "data_type": "live",
            "retrieved_at": timestamp,
            "source_url": f"https://api.sky.cirium.com/v1/flights/status/departure-airport/{airport}/departure-date/2026-11-21/departure-hour/12?numHours=6",
        },
    ]
    return {
        "data_mode": "live",
        "rows": [
            {
                "flight_id": f"{airport}-arrival-1",
                "direction": "arrival",
                "source_id": sources[0]["source_id"],
                "operational_data": {
                    "flight_number": "AI101",
                    "origin_airport": "BOM",
                    "destination_airport": airport,
                    "status": "scheduled",
                    "arrival_gate": "G12",
                    "arrival_terminal": "3",
                    "scheduled_arrival": timestamp,
                },
            },
            {
                "flight_id": f"{airport}-departure-1",
                "direction": "departure",
                "source_id": sources[1]["source_id"],
                "operational_data": {
                    "flight_number": "6E202",
                    "origin_airport": airport,
                    "destination_airport": "BLR",
                    "status": "scheduled",
                    "departure_gate": "G05",
                    "departure_terminal": "1",
                    "scheduled_departure": timestamp,
                },
            },
        ],
        "sources": sources,
        "errors": [],
    }


class CiriumSnapshotPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "operations.db"
        self.connection_patch = patch.object(
            cirium_snapshots,
            "get_db_connection",
            side_effect=self.connection,
        )
        self.connection_patch.start()
        self.addCleanup(self.connection_patch.stop)
        self.addCleanup(self.temp.cleanup)
        cirium_snapshots.initialize_cirium_snapshot_table()

    def connection(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def test_persists_and_reloads_both_directions_across_new_connections(self):
        saved = cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        loaded = cirium_snapshots.load_cirium_snapshot("DEL")

        self.assertEqual(len(saved["arrivals"]), 1)
        self.assertEqual(len(saved["departures"]), 1)
        self.assertEqual(loaded["arrivals"], saved["arrivals"])
        self.assertEqual(loaded["departures"], saved["departures"])
        self.assertEqual(loaded["rows"][0]["operational_data"]["arrival_gate"], "G12")
        self.assertEqual(loaded["rows"][1]["operational_data"]["departure_gate"], "G05")
        self.assertEqual(
            loaded["rows"][0]["field_sources"][
                "operational_data.flight_number"
            ]["source_id"],
            saved["sources"][0]["source_id"],
        )
        self.assertEqual(loaded["provider_retrieved_at"], saved["provider_retrieved_at"])
        self.assertIsNotNone(loaded["cache_timestamp"])
        self.assertEqual(loaded["source_metadata"]["provider"], "cirium")
        connection = self.connection()
        try:
            version = connection.execute(
                "SELECT schema_version FROM cirium_airport_snapshots WHERE airport_code = ?",
                ("DEL",),
            ).fetchone()["schema_version"]
        finally:
            connection.close()
        self.assertEqual(version, 2)
        self.assertIsNone(cirium_snapshots.load_cirium_snapshot("HYD"))

    def test_legacy_rows_are_validated_and_normalized_without_shape_equality(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        connection = self.connection()
        try:
            row = connection.execute(
                "SELECT arrivals_json, departures_json FROM cirium_airport_snapshots WHERE airport_code = ?",
                ("DEL",),
            ).fetchone()
            legacy_directions = []
            for value in (row["arrivals_json"], row["departures_json"]):
                directional_rows = json.loads(value)
                for directional_row in directional_rows:
                    directional_row.pop("field_sources")
                    for field in (
                        "aircraft_registration",
                        "aircraft_type",
                        "airline_iata",
                        "airline_icao",
                    ):
                        directional_row["operational_data"].pop(field)
                legacy_directions.append(
                    json.dumps(directional_rows, separators=(",", ":"))
                )
            connection.execute(
                """
                UPDATE cirium_airport_snapshots
                SET arrivals_json = ?, departures_json = ?, schema_version = 1
                WHERE airport_code = ?
                """,
                (*legacy_directions, "DEL"),
            )
            connection.commit()
        finally:
            connection.close()

        loaded = cirium_snapshots.load_cirium_snapshot("DEL")

        self.assertEqual(len(loaded["arrivals"]), 1)
        self.assertEqual(len(loaded["departures"]), 1)
        for row in loaded["rows"]:
            self.assertTrue(row["field_sources"])
            self.assertIn("aircraft_registration", row["operational_data"])

    def test_error_or_invalid_payload_never_replaces_last_successful_snapshot(self):
        saved = cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        invalid = _snapshot_payload()
        invalid["rows"] = []
        invalid["errors"] = [{"code": "CIRIUM_BUDGET_EXHAUSTED"}]
        with self.assertRaises(cirium_snapshots.CiriumSnapshotValidationError):
            cirium_snapshots.save_cirium_snapshot("DEL", invalid)

        current = cirium_snapshots.load_cirium_snapshot("DEL")
        self.assertEqual(current["cache_timestamp"], saved["cache_timestamp"])
        self.assertEqual(len(current["rows"]), 2)

        connection = self.connection()
        try:
            connection.execute(
                "UPDATE cirium_airport_snapshots SET arrivals_json = ? WHERE airport_code = ?",
                (json.dumps([{"flight_id": "invalid"}]), "DEL"),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaises(cirium_snapshots.CiriumSnapshotValidationError):
            cirium_snapshots.load_cirium_snapshot("DEL")

    def test_rejects_rows_from_a_different_airport_or_direction(self):
        invalid = _snapshot_payload("DEL")
        invalid["rows"][0]["operational_data"]["destination_airport"] = "HYD"
        invalid["rows"][1]["operational_data"]["origin_airport"] = "HYD"
        with self.assertRaisesRegex(
            cirium_snapshots.CiriumSnapshotValidationError,
            "no valid directional flight rows",
        ):
            cirium_snapshots.save_cirium_snapshot("DEL", invalid)

    def test_accepts_selected_airport_on_directional_endpoint_with_iata_icao_aliases(self):
        payload = _snapshot_payload("DEL")
        payload["sources"][0]["source_url"] = payload["sources"][0]["source_url"].replace(
            "/arrival-airport/DEL/", "/arrival-airport/VIDP/",
        )
        payload["sources"][1]["source_url"] = payload["sources"][1]["source_url"].replace(
            "/departure-airport/DEL/", "/departure-airport/VIDP/",
        )
        payload["rows"][0]["operational_data"].update({
            "origin_airport": "DEL",
            "destination_airport": "vidp",
        })
        payload["rows"][1]["operational_data"].update({
            "origin_airport": "VIDP",
            "destination_airport": "DEL",
        })

        saved = cirium_snapshots.save_cirium_snapshot("DEL", payload)
        loaded = cirium_snapshots.load_cirium_snapshot("DEL")

        self.assertEqual(len(saved["arrivals"]), 1)
        self.assertEqual(len(saved["departures"]), 1)
        self.assertEqual(len(loaded["rows"]), 2)

    def test_rejects_malformed_and_mixed_valid_invalid_rows_without_replacing_cache(self):
        saved = cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        invalid = _snapshot_payload()
        invalid["rows"].append({
            "flight_id": "unrelated-airport-instance",
            "direction": "arrival",
            "source_id": invalid["sources"][0]["source_id"],
            "operational_data": {
                "flight_number": "AI303",
                "origin_airport": "BOM",
                "destination_airport": "HYD",
                "status": "scheduled",
            },
        })
        filtered = cirium_snapshots.save_cirium_snapshot("DEL", invalid)
        self.assertEqual(len(filtered["arrivals"]), 1)
        self.assertEqual(len(filtered["departures"]), 1)
        self.assertNotIn(
            "unrelated-airport-instance",
            {row["flight_id"] for row in filtered["rows"]},
        )
        filtered_cache_timestamp = filtered["cache_timestamp"]

        invalid["rows"] = [None]
        with self.assertRaisesRegex(
            cirium_snapshots.CiriumSnapshotValidationError,
            "no valid directional flight rows",
        ):
            cirium_snapshots.save_cirium_snapshot("DEL", invalid)

        current = cirium_snapshots.load_cirium_snapshot("DEL")
        self.assertEqual(current["cache_timestamp"], filtered_cache_timestamp)
        self.assertEqual(len(current["rows"]), 2)


class AirportBoardSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "operations.db"
        self._connection_patch = patch.object(
            cirium_snapshots,
            "get_db_connection",
            side_effect=self.connection,
        )
        self._connection_patch.start()
        self.addCleanup(self._connection_patch.stop)
        cirium_snapshots.initialize_cirium_snapshot_table()

        self.airports = {
            code: Airport(
                iata=code,
                icao={"DEL": "VIDP", "HYD": "VOHS", "JFK": "KJFK"}[code],
                name=f"{code} Airport",
                latitude={"DEL": 28.5, "HYD": 17.2, "JFK": 40.6}[code],
                longitude={"DEL": 77.1, "HYD": 78.4, "JFK": -73.8}[code],
                type="large_airport",
            )
            for code in ("DEL", "HYD", "JFK")
        }
        self.quota = SimpleNamespace(
            used=0,
            initialized=True,
        )
        self.quota.usage = lambda _provider, _category: {
            "used": self.quota.used,
        }
        self.quota.is_initialized = lambda _provider, _category: self.quota.initialized
        self.settings_patch = patch.object(
            airport_board,
            "settings",
            SimpleNamespace(
                DATA_MODE="live",
                CIRIUM_ENABLED=True,
                CIRIUM_CACHE_TTL_SECONDS=300,
                CIRIUM_REQUEST_BUDGET=50,
                CIRIUM_INITIAL_USED=0,
            ),
        )
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.airport_patch = patch.object(
            airport_board,
            "get_airport",
            side_effect=lambda code: self.airports[code.upper()],
        )
        self.airport_patch.start()
        self.addCleanup(self.airport_patch.stop)
        self.timezone_patch = patch.object(airport_board, "airport_timezone", return_value="Asia/Kolkata")
        self.timezone_patch.start()
        self.addCleanup(self.timezone_patch.stop)
        self.quota_patch = patch.object(airport_board, "ApiQuota", return_value=self.quota)
        self.quota_patch.start()
        self.addCleanup(self.quota_patch.stop)
        provider_patch = patch.object(airport_board, "get_airport_board", return_value=_snapshot_payload())
        self.provider = provider_patch.start()
        self.addCleanup(provider_patch.stop)
        airport_board._airport_locks.clear()
        airport_board._live_refreshes.clear()

    def connection(self):
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    def _make_snapshot_stale(self):
        old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        connection = self.connection()
        try:
            row = connection.execute(
                "SELECT sources_json FROM cirium_airport_snapshots WHERE airport_code = 'DEL'"
            ).fetchone()
            sources = json.loads(row["sources_json"])
            for source in sources:
                source["retrieved_at"] = old
            connection.execute(
                """
                UPDATE cirium_airport_snapshots
                SET sources_json = ?, provider_retrieved_at = ?, cache_timestamp = ?
                WHERE airport_code = 'DEL'
                """,
                (json.dumps(sources), old, old),
            )
            connection.commit()
        finally:
            connection.close()

    def _make_snapshot_invalid(self):
        connection = self.connection()
        try:
            row = connection.execute(
                "SELECT arrivals_json, departures_json FROM cirium_airport_snapshots WHERE airport_code = ?",
                ("DEL",),
            ).fetchone()
            arrivals = json.loads(row["arrivals_json"])
            departures = json.loads(row["departures_json"])
            arrivals[0]["source_id"] = departures[0]["source_id"]
            connection.execute(
                "UPDATE cirium_airport_snapshots SET arrivals_json = ? WHERE airport_code = ?",
                (json.dumps(arrivals), "DEL"),
            )
            connection.commit()
        finally:
            connection.close()

    def test_success_is_persisted_and_reused_after_process_cache_is_cleared(self):
        first = airport_board.board("DEL")
        self.assertEqual(first["snapshot_status"], "LIVE")
        self.assertEqual(first["rows"][0]["operational_data"]["arrival_gate"], "G12")

        airport_board._airport_locks.clear()
        second = airport_board.board("DEL")

        self.assertEqual(second["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(second["rows"], first["rows"])
        self.provider.assert_called_once()

    def test_invalid_provider_rows_are_not_returned_or_persisted_as_a_successful_board(self):
        invalid = _snapshot_payload()
        invalid["rows"][0]["operational_data"]["destination_airport"] = "HYD"
        self.provider.return_value = invalid

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "LIVE")
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["rows"][0]["direction"], "departure")
        self.assertNotIn(
            "DEL-arrival-1",
            {row["flight_id"] for row in result["rows"]},
        )
        loaded = cirium_snapshots.load_cirium_snapshot("DEL")
        self.assertEqual(len(loaded["rows"]), 1)
        self.assertEqual(loaded["rows"][0]["direction"], "departure")
        self.provider.assert_called_once()

    def test_partial_provider_failure_returns_existing_stale_snapshot(self):
        saved = cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_stale()
        stale_connection = self.connection()
        try:
            stale_row = stale_connection.execute(
                "SELECT cache_timestamp FROM cirium_airport_snapshots WHERE airport_code = 'DEL'"
            ).fetchone()
            stale_cache_timestamp = stale_row["cache_timestamp"]
        finally:
            stale_connection.close()
        partial = _snapshot_payload()
        partial["errors"] = [{
            "code": "CIRIUM_HTTP_503",
            "message": "Departure lookup failed",
        }]
        partial["rows"] = partial["rows"][:1]
        self.provider.return_value = partial

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "STALE_CACHED")
        self.assertTrue(result["stale"])
        self.assertEqual(len(result["rows"]), 2)
        self.assertTrue(any(error["code"] == "CIRIUM_HTTP_503" for error in result["errors"]))
        loaded = cirium_snapshots.load_cirium_snapshot("DEL")
        self.assertEqual(
            loaded["cache_timestamp"],
            stale_cache_timestamp,
        )
        self.provider.assert_called_once()

    def test_exhausted_budget_returns_stale_snapshot_without_provider_request(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_stale()
        self.quota.used = 50

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "STALE_CACHED")
        self.assertEqual(result["data_mode"], "stale_cached")
        self.assertTrue(result["stale"])
        self.assertGreater(result["age_seconds"], 300)
        self.assertEqual(result["rows"][0]["flight_id"], "DEL-arrival-1")
        self.assertTrue(any(error["code"] == "CIRIUM_BUDGET_EXHAUSTED" for error in result["errors"]))
        self.provider.assert_not_called()

    def test_exhausted_budget_without_snapshot_is_explicitly_unavailable(self):
        self.quota.used = 50

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["sources"], [])
        self.assertEqual(result["quota_status"], "exhausted")
        self.provider.assert_not_called()

    def test_initial_used_budget_blocks_without_creating_or_spending_quota(self):
        self.quota.initialized = False
        airport_board.settings.CIRIUM_INITIAL_USED = 50

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.provider.assert_not_called()

    def test_saved_snapshot_is_isolated_by_airport(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self.quota.used = 50

        result = airport_board.board("HYD")

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["rows"], [])
        self.provider.assert_not_called()

    def test_fresh_cache_is_reused_and_polling_is_reported_exhausted(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self.quota.used = 50

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(result["quota_status"], "exhausted")
        self.assertTrue(any(error["code"] == "CIRIUM_BUDGET_EXHAUSTED" for error in result["errors"]))
        self.provider.assert_not_called()

    def test_snapshot_only_load_returns_saved_data_without_provider_request(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())

        result = airport_board.board("DEL", snapshot_only=True)

        self.assertEqual(result["snapshot_status"], "FRESH_CACHED")
        self.assertFalse(result["refresh_attempted"])
        self.assertEqual(len(result["rows"]), 2)
        self.provider.assert_not_called()

    def test_invalid_legacy_del_snapshot_loads_after_semantic_validation(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        connection = self.connection()
        try:
            row = connection.execute(
                "SELECT arrivals_json, departures_json FROM cirium_airport_snapshots WHERE airport_code = ?",
                ("DEL",),
            ).fetchone()
            arrays = []
            for value in (row["arrivals_json"], row["departures_json"]):
                directional_rows = json.loads(value)
                for directional_row in directional_rows:
                    directional_row.pop("field_sources")
                    for field in (
                        "aircraft_registration",
                        "aircraft_type",
                        "airline_iata",
                        "airline_icao",
                    ):
                        directional_row["operational_data"].pop(field)
                arrays.append(json.dumps(directional_rows, separators=(",", ":")))
            connection.execute(
                """
                UPDATE cirium_airport_snapshots
                SET arrivals_json = ?, departures_json = ?, schema_version = 1
                WHERE airport_code = ?
                """,
                (*arrays, "DEL"),
            )
            connection.commit()
        finally:
            connection.close()

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(len(result["rows"]), 2)
        self.assertTrue(result["rows"][0]["field_sources"])
        self.provider.assert_not_called()

    def test_invalid_snapshot_forces_live_refresh_and_reloads_recovered_snapshot(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_invalid()

        recovered = airport_board.refresh_board("DEL", force=True)
        reloaded = cirium_snapshots.load_cirium_snapshot("DEL")
        cached = airport_board.board("DEL")

        self.assertEqual(recovered["snapshot_status"], "LIVE")
        self.assertTrue(recovered["refresh_attempted"])
        self.assertEqual(recovered["refresh_outcome"], "recovered")
        self.assertTrue(any(
            error["code"] == "CIRIUM_SNAPSHOT_INVALID"
            for error in recovered["errors"]
        ))
        self.assertEqual(len(reloaded["rows"]), 2)
        self.assertEqual(cached["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(cached["rows"], reloaded["rows"])
        self.provider.assert_called_once()

    def test_invalid_snapshot_without_explicit_force_never_requests_provider(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_invalid()

        result = airport_board.board("DEL")

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["refresh_outcome"], "blocked")
        self.assertFalse(result["refresh_attempted"])
        self.provider.assert_not_called()

    def test_invalid_snapshot_snapshot_only_read_never_requests_provider(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_invalid()

        result = airport_board.board("DEL", snapshot_only=True)

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["rows"], [])
        self.assertFalse(result["refresh_attempted"])
        self.provider.assert_not_called()

    def test_invalid_snapshot_with_exhausted_quota_blocks_recovery(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_invalid()
        self.quota.used = 50

        result = airport_board.refresh_board("DEL", force=True)

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["quota_status"], "exhausted")
        self.assertTrue(any(
            error["code"] == "CIRIUM_BUDGET_EXHAUSTED"
            for error in result["errors"]
        ))
        self.assertFalse(result["refresh_attempted"])
        self.provider.assert_not_called()

    def test_invalid_snapshot_with_disabled_provider_blocks_recovery(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_invalid()
        airport_board.settings.CIRIUM_ENABLED = False

        result = airport_board.refresh_board("DEL", force=True)

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["quota_status"], "disabled")
        self.assertTrue(any(
            error["code"] == "CIRIUM_DISABLED"
            for error in result["errors"]
        ))
        self.assertFalse(result["refresh_attempted"])
        self.provider.assert_not_called()

    def test_invalid_snapshot_with_provider_failure_remains_unavailable(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_invalid()
        failed = _snapshot_payload()
        failed["errors"] = [{"code": "CIRIUM_HTTP_503", "message": "Unavailable"}]
        self.provider.return_value = failed

        result = airport_board.refresh_board("DEL", force=True)

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["rows"], [])
        self.assertTrue(result["refresh_attempted"])
        self.assertEqual(result["refresh_outcome"], "failed")
        self.assertTrue(any(error["code"] == "CIRIUM_HTTP_503" for error in result["errors"]))
        self.provider.assert_called_once()

    def test_invalid_provider_response_cannot_replace_invalid_snapshot(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_invalid()
        connection = self.connection()
        try:
            old_arrivals = connection.execute(
                "SELECT arrivals_json FROM cirium_airport_snapshots WHERE airport_code = ?",
                ("DEL",),
            ).fetchone()["arrivals_json"]
        finally:
            connection.close()
        invalid = _snapshot_payload()
        invalid["rows"][0]["operational_data"]["destination_airport"] = "HYD"
        self.provider.return_value = invalid

        result = airport_board.refresh_board("DEL", force=True)

        connection = self.connection()
        try:
            current_arrivals = connection.execute(
                "SELECT arrivals_json FROM cirium_airport_snapshots WHERE airport_code = ?",
                ("DEL",),
            ).fetchone()["arrivals_json"]
        finally:
            connection.close()
        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertEqual(result["refresh_outcome"], "failed")
        self.assertEqual(current_arrivals, old_arrivals)
        self.provider.assert_called_once()

    def test_database_storage_failure_blocks_forced_recovery(self):
        with patch.object(
            airport_board,
            "load_cirium_snapshot",
            side_effect=sqlite3.OperationalError("database unavailable"),
        ), patch.object(airport_board, "_quota_state") as quota_state:
            result = airport_board.refresh_board("DEL", force=True)

        self.assertEqual(result["snapshot_status"], "UNAVAILABLE")
        self.assertTrue(any(
            error["code"] == "CIRIUM_SNAPSHOT_STORE_UNAVAILABLE"
            for error in result["errors"]
        ))
        self.assertFalse(result["refresh_attempted"])
        quota_state.assert_not_called()
        self.provider.assert_not_called()

    def test_valid_jfk_snapshot_still_uses_cached_data_without_provider_request(self):
        cirium_snapshots.save_cirium_snapshot("JFK", _snapshot_payload("JFK"))

        result = airport_board.board("JFK")

        self.assertEqual(result["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(len(result["rows"]), 2)
        self.provider.assert_not_called()

    def test_manual_refresh_bypasses_cache_ttl_but_persists_successful_response(self):
        saved = cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())

        result = airport_board.refresh_board("DEL", force=True)
        loaded = cirium_snapshots.load_cirium_snapshot("DEL")

        self.assertEqual(result["snapshot_status"], "LIVE")
        self.assertTrue(result["refresh_attempted"])
        self.assertEqual(result["refresh_outcome"], "updated")
        self.assertNotEqual(loaded["cache_timestamp"], saved["cache_timestamp"])
        self.provider.assert_called_once()

    def test_manual_refresh_respects_budget_and_keeps_stale_snapshot(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())
        self._make_snapshot_stale()
        self.quota.used = 50

        result = airport_board.refresh_board("DEL", force=True)

        self.assertEqual(result["snapshot_status"], "STALE_CACHED")
        self.assertEqual(result["refresh_outcome"], "blocked")
        self.assertTrue(any(error["code"] == "CIRIUM_BUDGET_EXHAUSTED" for error in result["errors"]))
        self.provider.assert_not_called()

    def test_automatic_refresh_reuses_snapshot_inside_backend_ttl(self):
        cirium_snapshots.save_cirium_snapshot("DEL", _snapshot_payload())

        result = airport_board.refresh_board("DEL", force=False)

        self.assertEqual(result["snapshot_status"], "FRESH_CACHED")
        self.assertEqual(result["refresh_outcome"], "cached_fresh")
        self.provider.assert_not_called()

    def test_concurrent_refresh_requests_share_one_provider_attempt(self):
        entered_provider = threading.Event()
        second_waiting = threading.Event()
        release_provider = threading.Event()
        results = []
        failures = []

        class NotifyingFuture(Future):
            def result(self, *args, **kwargs):
                second_waiting.set()
                return super().result(*args, **kwargs)

        def delayed_provider(*_args, **_kwargs):
            entered_provider.set()
            if not release_provider.wait(timeout=5):
                raise TimeoutError("Mock provider was not released.")
            return _snapshot_payload()

        self.provider.side_effect = delayed_provider

        def refresh():
            try:
                results.append(airport_board.refresh_board("DEL", force=True))
            except Exception as exc:
                failures.append(exc)

        first = threading.Thread(target=refresh)
        second = threading.Thread(target=refresh)
        with patch.object(airport_board, "Future", NotifyingFuture):
            first.start()
            self.assertTrue(entered_provider.wait(timeout=2))
            second.start()
            self.assertTrue(second_waiting.wait(timeout=2))
            release_provider.set()
            first.join(timeout=5)
            second.join(timeout=5)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertFalse(failures)
        self.assertEqual(self.provider.call_count, 1)
        self.assertEqual(len(results), 2)
        self.assertIn("coalesced", {result["refresh_outcome"] for result in results})


if __name__ == "__main__":
    unittest.main()
