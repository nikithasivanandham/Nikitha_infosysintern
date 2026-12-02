import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import flights
from app.core.dependencies import get_current_user
from app.database import flight_database
from app.research_agent.config import settings as research_settings
from app.config import settings as app_settings


class FlightAuthAndDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "operations.db"

        def get_connection():
            connection = sqlite3.connect(self.db_path, timeout=10)
            connection.row_factory = sqlite3.Row
            return connection

        self.connection_patch = patch.object(
            flight_database,
            "get_db_connection",
            side_effect=get_connection,
        )
        self.connection_patch.start()
        self.addCleanup(self.connection_patch.stop)
        self.addCleanup(self.temp.cleanup)

        flight_database.initialize_flight_database()

    def test_flight_database_tables_are_initialized_additively(self):
        connection = sqlite3.connect(self.db_path)
        try:
            names = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn("flights", names)
            self.assertIn("flight_risk_factors", names)
            self.assertIn("flight_dependencies", names)
        finally:
            connection.close()

    def test_unprotected_flights_route_is_not_authenticated_in_unit_app(self):
        unauthenticated_app = FastAPI()
        unauthenticated_app.include_router(flights.router)
        unauthenticated_client = TestClient(unauthenticated_app)
        self.addCleanup(unauthenticated_client.close)
        unauthenticated_response = unauthenticated_client.get("/api/flights/")
        self.assertEqual(unauthenticated_response.status_code, 401)

        app = FastAPI()
        app.include_router(flights.router)
        app.dependency_overrides[get_current_user] = lambda: {
            "user_id": "fixture-user",
            "role": "admin",
        }
        client = TestClient(app)
        self.addCleanup(client.close)

        connection = sqlite3.connect(self.db_path)
        connection.execute(
            """
            INSERT INTO flights (
                flight_number, airline, origin_code, destination_code,
                scheduled_departure, scheduled_arrival, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("AI101", "Air India", "DEL", "BOM", "2026-11-22T10:00:00Z",
             "2026-11-22T12:30:00Z", "SCHEDULED"),
        )
        connection.commit()
        connection.close()

        with patch.object(
            flights,
            "get_all_flights",
            return_value=[{
                "id": 1,
                "flight_number": "AI101",
                "airline": "Air India",
                "origin_code": "DEL",
                "destination_code": "BOM",
                "scheduled_departure": "2026-11-22T10:00:00Z",
                "scheduled_arrival": "2026-11-22T12:30:00Z",
                "status": "SCHEDULED",
            }],
        ):
            response = client.get("/api/flights/")
        self.assertEqual(response.status_code, 200)

    def test_cirium_only_provider_config_is_effective(self):
        self.assertEqual(research_settings.FLIGHT_PROVIDER, "cirium")
        self.assertEqual(research_settings.FLIGHT_TRACKING_PROVIDER, "none")
        self.assertEqual(research_settings.FLIGHT_OPERATIONAL_PROVIDER, "cirium")
        self.assertTrue(bool(app_settings.jwt_secret_key))


if __name__ == "__main__":
    unittest.main()
