import io
import logging

import holidays
import joblib
import numpy as np
import pandas as pd
import requests

from app.analysis_agent.config import (
    AIRPORT_CATALOG_FILE,
    AIRPORT_CATALOG_URL,
    MODEL_DIR,
    RISK_HIGH_MIN,
    RISK_LOW_MAX,
    WEATHER_VARS,
)

log = logging.getLogger("predictor")

try:
    from app.analysis_agent.weather_forecast import (
        fetch_forecast as _team_fetch_forecast,
    )
except ImportError:
    _team_fetch_forecast = None

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
DISCLAIMER = ("Estimate for decision support only. Based on historical patterns and forecast "
              "weather; a person makes the final decision.")
REQUIRED = ["airline", "origin", "dest", "flight_date", "sched_dep_time",
            "sched_arr_time", "sched_duration_min", "distance_miles"]

LABELS = {
    "airline_delay_rate": "Airline's historical delay rate",
    "origin_delay_rate": "Origin airport's historical delay rate",
    "dest_delay_rate": "Destination airport's historical delay rate",
    "route_delay_rate": "Route's historical delay rate",
    "origin_dep_count": "Departures scheduled at origin that hour",
    "dep_hour": "Scheduled departure hour", "day_of_week": "Day of week",
    "month": "Month", "is_holiday": "Holiday", "distance": "Distance",
    "sched_duration": "Scheduled duration", "airline": "Airline",
    "origin": "Origin airport", "dest": "Destination airport",
}
WX_LABELS = {"temperature_2m": "temperature", "precipitation": "precipitation",
             "cloud_cover": "cloud cover", "wind_speed_10m": "wind speed",
             "wind_gusts_10m": "wind gusts", "weather_code": "weather condition"}

_STATE = {}


def _load():
    """Load the saved model files once."""
    if not _STATE:
        _STATE["clf"] = joblib.load(MODEL_DIR / "clf.joblib")
        _STATE["reg"] = joblib.load(MODEL_DIR / "reg.joblib")
        _STATE["cal"] = joblib.load(MODEL_DIR / "calibrator.joblib")
        _STATE["meta"] = joblib.load(MODEL_DIR / "meta.joblib")
    return _STATE


def _label(feature):
    if feature in LABELS:
        return LABELS[feature]
    side = "Origin" if feature.startswith("o_") else "Destination"
    return f"{side} {WX_LABELS.get(feature[2:], feature[2:])}"


def _fallback_fetch_forecast(lat, lon, when, prefix):
    empty = {f"{prefix}{v}": np.nan for v in WEATHER_VARS}
    try:
        day = when.date().isoformat()
        r = requests.get(FORECAST_URL, params={
            "latitude": lat, "longitude": lon, "hourly": ",".join(WEATHER_VARS),
            "start_date": day, "end_date": day, "timezone": "auto"}, timeout=10)
        r.raise_for_status()
        h = pd.DataFrame(r.json()["hourly"])
        h["time"] = pd.to_datetime(h["time"])
        row = h[h["time"] == when]
        if row.empty:
            return empty, False
        return {f"{prefix}{v}": float(row.iloc[0][v]) for v in WEATHER_VARS}, True
    except Exception:
        return empty, False


def _forecast(lat, lon, when, prefix):
    if _team_fetch_forecast is not None:
        try:
            return _team_fetch_forecast(lat, lon, when, prefix)
        except Exception as e:
            log.warning("Teammate forecast client failed, using fallback: %s", e)
    return _fallback_fetch_forecast(lat, lon, when, prefix)


def _airport_catalog():
    """Load a cached global airport coordinate catalogue, downloading it on first use."""
    if "airport_catalog" in _STATE:
        return _STATE["airport_catalog"]

    try:
        if AIRPORT_CATALOG_FILE.exists():
            catalog = pd.read_csv(AIRPORT_CATALOG_FILE)
        else:
            response = requests.get(AIRPORT_CATALOG_URL, timeout=15)
            response.raise_for_status()
            catalog = pd.read_csv(io.BytesIO(response.content))
            AIRPORT_CATALOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            catalog.to_csv(AIRPORT_CATALOG_FILE, index=False)
        required = {"iata_code", "latitude_deg", "longitude_deg", "type"}
        if not required.issubset(catalog.columns):
            raise ValueError(f"Airport catalogue is missing columns: {required - set(catalog.columns)}")
        catalog = catalog[catalog["type"].isin(
            ["large_airport", "medium_airport", "small_airport"]
        )]
        catalog["iata_code"] = catalog["iata_code"].astype(str).str.strip().str.upper()
        catalog = catalog[catalog["iata_code"].str.len() == 3]
        catalog = catalog.dropna(subset=list(required))
        catalog = catalog.drop_duplicates("iata_code").set_index("iata_code")
        _STATE["airport_catalog"] = catalog
    except (OSError, ValueError, requests.RequestException) as e:
        log.warning("Could not load global airport coordinates: %s", e)
        _STATE["airport_catalog"] = pd.DataFrame()
    return _STATE["airport_catalog"]


def _coordinates_for(airport, model_coords, catalog):
    if airport in model_coords:
        return model_coords[airport]
    if airport in catalog.index:
        row = catalog.loc[airport]
        return float(row["latitude_deg"]), float(row["longitude_deg"])
    return None


def _origin_country(airport, trained_airports, catalog):
    if airport in catalog.index and "iso_country" in catalog.columns:
        country = catalog.loc[airport, "iso_country"]
        if isinstance(country, str) and country:
            return country
    if airport in trained_airports:
        return "US"
    return None


def risk_level(p):
    if p < RISK_LOW_MAX:
        return "Low"
    return "High" if p >= RISK_HIGH_MIN else "Medium"


def _clean(v):
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if np.isnan(v) else float(v)
    return v


def _factors(clf, X, values, n=5):
    # Fallback: LightGBM's own per-feature contributions (log-odds of the raw score; last column is the bias)
    contrib = clf.booster_.predict(X, pred_contrib=True)[0][:-1]
    names = list(X.columns)
    out = []
    for i in np.argsort(-np.abs(contrib))[:n]:
        out.append({"factor": _label(names[i]), "value": values.get(names[i]),
                    "effect": "increases delay risk" if contrib[i] > 0 else "reduces delay risk",
                    "impact": round(float(contrib[i]), 3)})
    return out


def predict_flight(flight: dict) -> dict:
    """Estimate delay probability, expected minutes, risk level and top factors for one flight."""
    missing = [k for k in REQUIRED if k not in flight]
    if missing:
        raise ValueError(f"Missing fields: {missing}")
    s = _load()
    clf, reg, cal, meta = s["clf"], s["reg"], s["cal"], s["meta"]

    airline = str(flight["airline"]).strip().upper()
    origin, dest = str(flight["origin"]).strip().upper(), str(flight["dest"]).strip().upper()
    coords = meta["airport_coords"]
    warnings = []
    trained_airports = set(meta["cats"].get("origin", ())) | set(meta["cats"].get("dest", ()))
    trained_airlines = set(meta["cats"].get("airline", ()))
    unseen_airports = sorted({airport for airport in (origin, dest)
                              if airport not in trained_airports})
    if unseen_airports:
        message = (
            f"Airport code(s) not represented in training data: {', '.join(unseen_airports)}. "
            "The model will use general patterns; airport- and route-specific accuracy "
            "is not validated."
        )
        log.warning(message)
        warnings.append(message)
    if airline not in trained_airlines:
        message = (
            f"Airline code {airline} is not represented in training data. "
            "The model will use general patterns; airline-specific accuracy is not validated."
        )
        log.warning(message)
        warnings.append(message)

    unknown_coords = {airport for airport in (origin, dest) if airport not in coords}
    catalog = _airport_catalog() if unknown_coords else pd.DataFrame()
    airport_coords = {
        airport: _coordinates_for(airport, coords, catalog)
        for airport in (origin, dest)
    }
    missing_coords = sorted(airport for airport, location in airport_coords.items()
                            if location is None)
    if missing_coords:
        message = (
            f"Airport coordinates not found for {', '.join(missing_coords)}. "
            "Weather features will be unavailable for those airports."
        )
        log.warning(message)
        warnings.append(message)

    date = pd.Timestamp(flight["flight_date"]).normalize()
    dep_hour = (int(flight["sched_dep_time"]) // 100) % 24
    arr_hour = (int(flight["sched_arr_time"]) // 100) % 24
    dep_dt = date + pd.Timedelta(hours=dep_hour)
    if flight.get("sched_arrival_date"):
        arrival_date = pd.Timestamp(flight["sched_arrival_date"]).normalize()
    else:
        overnight = 24 if int(flight["sched_arr_time"]) < int(flight["sched_dep_time"]) else 0
        arrival_date = date + pd.Timedelta(hours=overnight)
    arr_dt = arrival_date + pd.Timedelta(hours=arr_hour)

    wx_o, ok_o = (
        _forecast(*airport_coords[origin], dep_dt, "o_")
        if airport_coords[origin] is not None
        else ({f"o_{v}": np.nan for v in WEATHER_VARS}, False)
    )
    wx_d, ok_d = (
        _forecast(*airport_coords[dest], arr_dt, "d_")
        if airport_coords[dest] is not None
        else ({f"d_{v}": np.nan for v in WEATHER_VARS}, False)
    )

    h = meta["history"]
    g = h["global"]
    origin_country = _origin_country(origin, trained_airports, catalog)
    if origin_country:
        try:
            holiday_dates = holidays.country_holidays(origin_country, years=[date.year])
            is_holiday = int(date.date() in holiday_dates)
        except (KeyError, NotImplementedError, ValueError) as e:
            message = (
                f"Holiday calendar is not available for origin country {origin_country}; "
                "using a non-holiday value."
            )
            log.warning("%s %s", message, e)
            warnings.append(message)
            is_holiday = 0
    else:
        message = (
            f"Country is unknown for origin airport {origin}; "
            "using a non-holiday value."
        )
        log.warning(message)
        warnings.append(message)
        is_holiday = 0
    cong = flight.get("origin_dep_count")
    if cong is None:
        cong = meta["congestion_median"].get(f"{origin}|{dep_hour}", np.nan)

    row = {
        "airline": airline, "origin": origin, "dest": dest,
        "month": int(date.month), "day_of_week": int(date.dayofweek) + 1,   # BTS: 1 = Monday
        "dep_hour": dep_hour,
        "is_holiday": is_holiday,
        "distance": float(flight["distance_miles"]),
        "sched_duration": float(flight["sched_duration_min"]),
        "origin_dep_count": cong,
        "airline_delay_rate": h["airline"].get(airline, g),
        "origin_delay_rate": h["origin"].get(origin, g),
        "dest_delay_rate": h["dest"].get(dest, g),
        "route_delay_rate": h["route"].get(f"{origin}_{dest}", g),
        **wx_o, **wx_d,
    }
    X = pd.DataFrame([row])[meta["features"]]
    for c, categories in meta["cats"].items():
        values = X[c]
        X[c] = pd.Categorical(values.where(values.isin(categories)), categories=categories)

    raw = float(clf.predict_proba(X)[0, 1])
    prob = float(np.clip(cal.predict([raw])[0], 0.0, 1.0))       # calibrated probability
    minutes = float(np.clip(reg.predict(X)[0], 0.0, 300.0))
    values = {k: _clean(v) for k, v in row.items()}

    return {
        "delay_probability": round(prob, 3),
        "expected_delay_minutes": round(minutes, 1),
        "risk_level": risk_level(prob),
        "top_factors": _factors(clf, X, values),
        "weather_source": "forecast" if (ok_o and ok_d) else "partly or fully unavailable",
        "warnings": warnings,
        "estimate": True,
        "disclaimer": DISCLAIMER,
    }


if __name__ == "__main__":
    import datetime
    import json

    day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
    example = {"airline": "DL", "origin": "ATL", "dest": "LAX", "flight_date": day,
               "sched_dep_time": 1730, "sched_arr_time": 1910,
               "sched_duration_min": 280, "distance_miles": 1947}
    print(json.dumps(predict_flight(example), indent=2))