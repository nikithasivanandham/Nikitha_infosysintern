import unittest
import zoneinfo
from datetime import datetime, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.research_agent.tools import airport_lookup, cirium_tool
from app.research_agent.tools.airport_lookup import AirportTimezoneError


class AirportTimezoneTests(unittest.TestCase):
    def test_del_and_vidp_resolve_to_asia_kolkata(self):
        self.assertEqual(airport_lookup.airport_timezone("DEL"), "Asia/Kolkata")
        self.assertEqual(airport_lookup.airport_timezone("VIDP"), "Asia/Kolkata")

    def test_iata_and_icao_codes_normalize_to_the_same_airport(self):
        iata = airport_lookup.get_airport("DEL")
        icao = airport_lookup.get_airport("VIDP")

        self.assertEqual(iata.iata, "DEL")
        self.assertEqual(icao.iata, "DEL")
        self.assertEqual(iata.icao, "VIDP")
        self.assertEqual(
            airport_lookup.airport_timezone(iata),
            airport_lookup.airport_timezone("vidp"),
        )

    def test_local_query_time_converts_to_utc_across_date_boundary(self):
        airport_local_now = datetime(
            2025, 1, 1, 0, 30, tzinfo=ZoneInfo("Asia/Kolkata"),
        )

        query_start = cirium_tool._cirium_query_start(airport_local_now)

        self.assertEqual(
            query_start,
            datetime(2024, 12, 31, 17, 0, tzinfo=timezone.utc),
        )

    def test_tzdata_fallback_works_without_a_system_timezone_database(self):
        original_path = zoneinfo.TZPATH
        try:
            zoneinfo.reset_tzpath(())
            ZoneInfo.clear_cache()
            self.assertEqual(ZoneInfo("Asia/Kolkata").key, "Asia/Kolkata")
        finally:
            zoneinfo.reset_tzpath(original_path)
            ZoneInfo.clear_cache()

    def test_unknown_airport_code_has_an_actionable_timezone_error(self):
        with self.assertRaisesRegex(
            AirportTimezoneError,
            "supported IATA or ICAO airport code",
        ):
            airport_lookup.airport_timezone("XXX")

    def test_missing_iana_data_reports_tzdata_installation_guidance(self):
        airport_lookup._timezone_for_coordinates.cache_clear()
        try:
            with patch.object(
                airport_lookup,
                "ZoneInfo",
                side_effect=ZoneInfoNotFoundError("Asia/Kolkata"),
            ):
                with self.assertRaisesRegex(AirportTimezoneError, "pip install tzdata"):
                    airport_lookup.airport_timezone("DEL")
        finally:
            airport_lookup._timezone_for_coordinates.cache_clear()


if __name__ == "__main__":
    unittest.main()
