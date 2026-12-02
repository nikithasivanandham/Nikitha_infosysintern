import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from unittest.mock import patch

from app.api import airport_board


class AirportBoardRouteCoordinateTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(airport_board.router)
        app.dependency_overrides[airport_board.get_current_user] = lambda: {"role": "admin"}
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        airport_board._cache.clear()
        airport_board._airport_locks.clear()

    def test_resolves_iata_and_icao_codes_from_local_registry(self):
        response = self.client.get(
            "/api/airport-board/DEL/route-coordinates",
            params=[("codes", "HYD"), ("codes", "VOHS")],
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["airport_code"], "DEL")
        self.assertEqual(payload["airports"]["HYD"]["code"], "HYD")
        self.assertEqual(payload["airports"]["VOHS"]["code"], "HYD")
        self.assertEqual(payload["airports"]["HYD"]["latitude"], payload["airports"]["VOHS"]["latitude"])

    def test_unknown_route_endpoint_is_returned_without_fabricated_coordinates(self):
        response = self.client.get(
            "/api/airport-board/DEL/route-coordinates",
            params=[("codes", "QQQ")],
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["airports"], {})
        self.assertEqual(response.json()["unresolved_codes"], ["QQQ"])

    def test_invalid_route_endpoint_code_is_rejected(self):
        response = self.client.get(
            "/api/airport-board/DEL/route-coordinates",
            params=[("codes", "12!")],
        )

        self.assertEqual(response.status_code, 422)

    def test_refresh_endpoint_uses_existing_protected_board_path(self):
        response_data = {
            "rows": [],
            "sources": [],
            "errors": [],
            "data_mode": "synthetic",
        }
        with patch.object(airport_board.settings, "DATA_MODE", "synthetic"), \
             patch.object(
                 airport_board,
                 "get_airport_board",
                 return_value=response_data,
             ) as provider:
            response = self.client.post(
                "/api/airport-board/DEL/refresh",
                params={"force": "true"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["snapshot_status"], "SYNTHETIC")
        provider.assert_called_once()


if __name__ == "__main__":
    unittest.main()
