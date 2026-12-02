import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.research_agent.schemas import DataMode, FlightLookupStatus
from app.research_agent.tools import cirium_tool
from app.research_agent.tools.airport_lookup import AirportTimezoneError


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        airport_local_now = datetime(
            2025, 1, 1, 0, 30, tzinfo=ZoneInfo("Asia/Kolkata"),
        )
        return airport_local_now if tz is None else airport_local_now.astimezone(tz)


class _Response:
    status_code = 200
    headers = {}

    def raise_for_status(self):
        return None

    @staticmethod
    def json():
        return {"flightStatuses": [], "appendix": {"airlines": []}}


class _Client:
    def __init__(self):
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get(self, url, *, headers, params):
        self.calls.append((url, params))
        return _Response()


class CiriumQueryTimeTests(unittest.TestCase):
    def test_request_uses_utc_date_hour_without_changing_endpoint_parameters(self):
        client = _Client()
        quota = SimpleNamespace(
            reserve=lambda *_args, **_kwargs: SimpleNamespace(
                allowed=True, request_id="mock-request", reason=None,
            ),
            finalize=lambda *_args, **_kwargs: None,
        )
        patches = [
            patch.object(cirium_tool, "is_cirium_configured", return_value=True),
            patch.object(cirium_tool, "get_cirium_headers", return_value={}),
            patch.object(cirium_tool, "airport_timezone", return_value="Asia/Kolkata"),
            patch.object(cirium_tool, "datetime", _FrozenDateTime),
            patch.object(cirium_tool, "ApiQuota", return_value=quota),
            patch.object(cirium_tool.httpx, "Client", return_value=client),
            patch.object(cirium_tool.settings, "CIRIUM_ENABLED", True),
            patch.object(
                cirium_tool.settings,
                "CIRIUM_BASE_URL",
                "https://api.sky.cirium.com/v1",
            ),
            patch.object(cirium_tool.settings, "CIRIUM_REQUEST_BUDGET", 10),
            patch.object(cirium_tool.settings, "CIRIUM_INITIAL_USED", 0),
            patch.object(cirium_tool.settings, "CIRIUM_TIMEOUT_SECONDS", 5),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9], patches[10]:
            result = cirium_tool.get_cirium_flights(
                "DEL",
                ["AI106"],
                ["flight status"],
                mode=DataMode.live,
            )

        self.assertEqual(result.flights[0].status, FlightLookupStatus.not_found)
        self.assertEqual(len(client.calls), 2)
        self.assertIn("/arrival-date/2024-12-31/arrival-hour/17", client.calls[0][0])
        self.assertIn("/departure-date/2024-12-31/departure-hour/17", client.calls[1][0])
        self.assertEqual([params for _, params in client.calls], [{"numHours": 6}] * 2)

    def test_timezone_failure_is_reported_before_any_provider_request(self):
        with patch.object(cirium_tool, "is_cirium_configured", return_value=True), \
             patch.object(
                 cirium_tool,
                 "airport_timezone",
                 side_effect=AirportTimezoneError("Install timezonefinder."),
             ), \
             patch.object(cirium_tool.httpx, "Client") as client:
            result = cirium_tool._get_live_flights(
                "DEL", ["AI106"], timeout_seconds=1,
            )

        self.assertEqual(result.errors[0].code, "AIRPORT_TIMEZONE_UNAVAILABLE")
        self.assertEqual(result.errors[0].message, "Install timezonefinder.")
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
