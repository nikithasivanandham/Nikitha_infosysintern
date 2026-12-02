import os
import unittest
from unittest.mock import patch

from app.delay_model.weather_forecast import MOCK_WEATHER_VALUES, WEATHER_VARS, fetch_forecast


class WeatherForecastMockTests(unittest.TestCase):
    @patch("app.delay_model.weather_forecast.requests.get")
    def test_mock_forecast_is_complete_and_makes_no_provider_request(self, get):
        with patch.dict(os.environ, {"AOCE_MOCK_OPEN_METEO": "true"}):
            values, available = fetch_forecast(40.6, -73.8, "2026-12-01T10:00:00", "o_")

        self.assertTrue(available)
        self.assertEqual(
            values,
            {f"o_{name}": MOCK_WEATHER_VALUES[name] for name in WEATHER_VARS},
        )
        get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
