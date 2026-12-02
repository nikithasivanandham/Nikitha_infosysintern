import os

import numpy as np
import pandas as pd
import requests

WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
MOCK_WEATHER_VALUES = {
    "temperature_2m": 18.0,
    "precipitation": 0.0,
    "cloud_cover": 30.0,
    "wind_speed_10m": 12.0,
    "wind_gusts_10m": 18.0,
    "weather_code": 1.0,
}
WEATHER_VARS = [
    "temperature_2m",
    "precipitation",
    "cloud_cover",
    "wind_speed_10m",
    "wind_gusts_10m",
    "weather_code",
]


def fetch_forecast(lat, lon, when, prefix, timeout=10):
    if os.getenv("AOCE_MOCK_OPEN_METEO", "").strip().lower() in {"1", "true", "yes"}:
        return {
            f"{prefix}{name}": MOCK_WEATHER_VALUES[name]
            for name in WEATHER_VARS
        }, True

    empty = {f"{prefix}{name}": np.nan for name in WEATHER_VARS}
    try:
        when = pd.Timestamp(when).floor("h")
        day = when.date().isoformat()
        response = requests.get(
            WEATHER_URL,
            params={
                "latitude": float(lat),
                "longitude": float(lon),
                "hourly": ",".join(WEATHER_VARS),
                "start_date": day,
                "end_date": day,
                "timezone": "auto",
            },
            timeout=timeout,
        )
        response.raise_for_status()
        hourly = pd.DataFrame(response.json()["hourly"])
        hourly["time"] = pd.to_datetime(hourly["time"])
        hourly[WEATHER_VARS] = hourly[WEATHER_VARS].apply(
            pd.to_numeric,
            errors="coerce",
        )
        row = hourly[hourly["time"] == when]
        if row.empty:
            return empty, False
        values = {
            f"{prefix}{name}": float(row.iloc[0][name])
            for name in WEATHER_VARS
        }
        if any(np.isnan(value) for value in values.values()):
            return empty, False
        return values, True
    except Exception:
        return empty, False
