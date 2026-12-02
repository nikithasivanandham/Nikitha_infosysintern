import hashlib
import importlib.metadata
import logging
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd

from app.delay_model.config import (
    EXPECTED_SHA256,
    MODEL_DIR,
    REQUIRED_MODEL_FILES,
    RISK_HIGH_MIN,
    RISK_LOW_MAX,
)
from app.delay_model.weather_forecast import fetch_forecast

log = logging.getLogger("predictor")

_STATE = None

EXPECTED_VERSIONS = {
    "joblib": "1.6.0",
    "scikit-learn": "1.9.1",
    "lightgbm": "4.7.0",
    "shap": "0.53.0",
    "pandas": "3.0.6",
    "numpy": "2.5.4",
    "holidays": "0.106",
}

SUPPORTED_AIRPORTS = frozenset({
    "ATL", "BOS", "DEN", "DFW", "JFK", "LAX", "MIA", "ORD", "SEA", "SFO",
})
MODEL_TRAINING_YEAR = 2023
MODEL_IDENTIFIER = "us-domestic-delay-2023-v1"
MODEL_DOMAIN = (
    "2023 US domestic flights using ATL, ORD, DFW, DEN, JFK, LAX, "
    "SFO, SEA, MIA, and BOS"
)


class ModelUnavailableError(RuntimeError):
    pass


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_versions():
    mismatches = []
    for package, expected in EXPECTED_VERSIONS.items():
        try:
            actual = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            mismatches.append(f"{package}: missing (required {expected})")
            continue
        if actual != expected:
            mismatches.append(f"{package}: {actual} (required {expected})")
    if mismatches:
        raise ModelUnavailableError(
            "Model runtime compatibility failed: " + "; ".join(mismatches)
        )


def _load():
    global _STATE
    if _STATE is not None:
        return _STATE

    _validate_versions()

    missing = [name for name in REQUIRED_MODEL_FILES if not (MODEL_DIR / name).is_file()]
    if missing:
        raise ModelUnavailableError(
            "Delay model is unavailable. Missing files: " + ", ".join(missing)
        )

    verified = {}
    for name in REQUIRED_MODEL_FILES:
        path = MODEL_DIR / name
        actual_hash = _sha256(path)
        if actual_hash != EXPECTED_SHA256[name]:
            raise ModelUnavailableError(
                f"Delay model integrity check failed for {name}"
            )
        verified[name] = path

    try:
        clf = joblib.load(verified["clf.joblib"])
        reg = joblib.load(verified["reg.joblib"])
        cal = joblib.load(verified["calibrator.joblib"])
        meta = joblib.load(verified["meta.joblib"])
    except Exception as exc:
        raise ModelUnavailableError(
            f"Delay model could not be loaded: {type(exc).__name__}: {exc}"
        ) from exc

    if not isinstance(meta, dict):
        raise ModelUnavailableError("Delay model metadata is invalid")
    required_meta = {"features", "cats", "history", "airport_coords", "congestion_median"}
    if not required_meta.issubset(meta):
        raise ModelUnavailableError("Delay model metadata is missing required fields")

    _STATE = {"clf": clf, "reg": reg, "cal": cal, "meta": meta}
    return _STATE


def _risk_level(probability):
    if probability < RISK_LOW_MAX:
        return "Low"
    if probability >= RISK_HIGH_MIN:
        return "High"
    return "Medium"


def _finite_number(flight: dict, name: str) -> float:
    value = flight[name]
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not np.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def predict_flight(flight: dict) -> dict:
    if not isinstance(flight, dict):
        raise ValueError("Flight input must be a dictionary")

    required = (
        "airline", "origin", "dest", "flight_date", "sched_dep_time",
        "sched_arr_time", "sched_duration_min", "distance_miles",
    )
    missing = [
        name for name in required
        if flight.get(name) is None
        or (isinstance(flight.get(name), str) and not flight[name].strip())
    ]
    if missing:
        raise ValueError("Missing fields: " + ", ".join(missing))

    origin = str(flight.get("origin", "")).strip().upper()
    destination = str(flight.get("dest", "")).strip().upper()
    if origin not in SUPPORTED_AIRPORTS or destination not in SUPPORTED_AIRPORTS:
        raise ValueError(
            f"Unsupported model route: {origin}-{destination}"
        )

    airline = str(flight["airline"]).strip().upper()
    if not airline:
        raise ValueError("airline must be a non-empty carrier code")

    try:
        date = pd.Timestamp(flight["flight_date"]).normalize()
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("flight_date must be a valid date") from exc
    if pd.isna(date):
        raise ValueError("flight_date must be a valid date")

    dep_time = _finite_number(flight, "sched_dep_time")
    arr_time = _finite_number(flight, "sched_arr_time")
    if not dep_time.is_integer() or not 0 <= dep_time <= 2359 or dep_time % 100 > 59:
        raise ValueError("sched_dep_time must be a valid HHMM time")
    if not arr_time.is_integer() or not 0 <= arr_time <= 2359 or arr_time % 100 > 59:
        raise ValueError("sched_arr_time must be a valid HHMM time")

    duration = _finite_number(flight, "sched_duration_min")
    if not 0 < duration <= 1440:
        raise ValueError("sched_duration_min must be greater than 0 and at most 1440")

    distance = _finite_number(flight, "distance_miles")
    if distance <= 0:
        raise ValueError("distance_miles must be greater than 0")

    congestion = flight.get("origin_dep_count")
    congestion_from_metadata = congestion is None
    if congestion is not None:
        congestion = _finite_number(flight, "origin_dep_count")
        if congestion < 0:
            raise ValueError("origin_dep_count must not be negative")

    state = _load()
    clf, reg, cal, meta = state["clf"], state["reg"], state["cal"], state["meta"]

    dep_hour = int(dep_time) // 100
    arr_hour = int(arr_time) // 100
    dep_local = flight.get("scheduled_departure_local")
    arr_local = flight.get("scheduled_arrival_local")
    dep_dt = (
        pd.Timestamp(dep_local).tz_localize(None)
        if dep_local
        else date + pd.Timedelta(hours=dep_hour)
    )
    if arr_local:
        arr_dt = pd.Timestamp(arr_local).tz_localize(None)
    else:
        overnight = 24 if arr_time < dep_time else 0
        arr_dt = date + pd.Timedelta(hours=arr_hour + overnight)

    coordinates = meta["airport_coords"]
    weather = {}
    weather_available = True
    for airport, when, prefix in (
        (origin, dep_dt, "o_"),
        (destination, arr_dt, "d_"),
    ):
        if airport not in coordinates:
            continue
        lat, lon = coordinates[airport]
        values, available = fetch_forecast(lat, lon, when, prefix)
        weather.update(values)
        weather_available = weather_available and available

    history = meta["history"]
    global_history = history["global"]
    if congestion is None:
        congestion = meta["congestion_median"].get(
            f"{origin}|{dep_hour}",
            np.nan,
        )

    history_values = {}
    history_fallbacks = []
    for feature, history_key, category in (
        ("airline_delay_rate", "airline", airline),
        ("origin_delay_rate", "origin", origin),
        ("dest_delay_rate", "dest", destination),
        ("route_delay_rate", "route", f"{origin}_{destination}"),
    ):
        history_group = history[history_key]
        if category in history_group:
            history_values[feature] = history_group[category]
        else:
            history_values[feature] = global_history
            history_fallbacks.append(feature)

    try:
        import holidays
    except ImportError as exc:
        raise ModelUnavailableError(
            "The US holiday feature dependency is unavailable."
        ) from exc
    is_holiday = int(date.date() in holidays.US(years=[date.year]))

    row = {
        "airline": airline,
        "origin": origin,
        "dest": destination,
        "month": int(date.month),
        "day_of_week": int(date.dayofweek) + 1,
        "dep_hour": dep_hour,
        "is_holiday": is_holiday,
        "distance": distance,
        "sched_duration": duration,
        "origin_dep_count": float(congestion),
        **history_values,
        **weather,
    }

    missing_features = [name for name in meta["features"] if name not in row]
    if missing_features:
        raise ValueError(
            "Missing model features: " + ", ".join(missing_features)
        )

    X = pd.DataFrame([row])[meta["features"]]
    feature_warnings = []
    for column, categories in meta["cats"].items():
        if row.get(column) not in categories:
            feature_warnings.append(
                f"{column} value is outside the trained categories; "
                "the model's missing-category handling was used."
            )
        X[column] = pd.Categorical(
            X[column].where(X[column].isin(categories)),
            categories=categories,
        )

    raw_probability = float(clf.predict_proba(X)[0, 1])
    probability = float(np.clip(cal.predict([raw_probability])[0], 0.0, 1.0))
    minutes = float(np.clip(reg.predict(X)[0], 0.0, 300.0))

    if not np.isfinite(probability) or not np.isfinite(minutes):
        raise RuntimeError("Model returned a non-finite result")

    values = {name: (None if isinstance(value, float) and np.isnan(value) else value)
              for name, value in row.items()}

    try:
        from app.delay_model.explain import top_factors_with_method
        factors, explanation_method = top_factors_with_method(clf, X, values, 5)
    except Exception as exc:
        log.warning("Explanation generation failed: %s", exc)
        factors = []
        explanation_method = "unavailable"

    warnings = []
    if congestion_from_metadata and not np.isfinite(congestion):
        warnings.append(
            "Origin departure congestion was absent from training metadata; "
            "the model's missing-value handling was used."
        )
    warnings.extend(feature_warnings)
    if history_fallbacks:
        warnings.append(
            "Historical rate was missing for "
            + ", ".join(history_fallbacks)
            + "; the training-set global rate was used."
        )
    warnings.append(
        "The classifier target definition is not recorded in the verified model metadata; "
        "its calibrated probability is not a verified probability for a specific delay threshold."
    )
    if not weather_available:
        warnings.append(
            "Forecast weather was unavailable; model input used missing weather values."
        )
    if date.year != MODEL_TRAINING_YEAR:
        warnings.append(
            "Flight date is outside the model's 2023 training domain; temporal generalization is unvalidated."
        )

    feature_provenance = dict(flight.get("feature_provenance") or {})
    feature_provenance.update({
        "month": {"source_field": "scheduled_departure", "derivation": "origin local month"},
        "day_of_week": {"source_field": "scheduled_departure", "derivation": "origin local weekday"},
        "is_holiday": {"source": "holidays.US", "derivation": "origin local date"},
        "origin_dep_count": {
            "source": (
                "supplied operational input"
                if flight.get("origin_dep_count") is not None
                else "2023 model metadata median by origin and departure hour"
            )
        },
        "airline_delay_rate": {
            "source": (
                "training-set global history fallback"
                if "airline_delay_rate" in history_fallbacks
                else "2023 model metadata airline history"
            )
        },
        "origin_delay_rate": {
            "source": (
                "training-set global history fallback"
                if "origin_delay_rate" in history_fallbacks
                else "2023 model metadata origin history"
            )
        },
        "dest_delay_rate": {
            "source": (
                "training-set global history fallback"
                if "dest_delay_rate" in history_fallbacks
                else "2023 model metadata destination history"
            )
        },
        "route_delay_rate": {
            "source": (
                "training-set global history fallback"
                if "route_delay_rate" in history_fallbacks
                else "2023 model metadata route history"
            )
        },
    })
    for weather_feature in (
        "o_temperature_2m", "o_precipitation", "o_cloud_cover",
        "o_wind_speed_10m", "o_wind_gusts_10m", "o_weather_code",
        "d_temperature_2m", "d_precipitation", "d_cloud_cover",
        "d_wind_speed_10m", "d_wind_gusts_10m", "d_weather_code",
    ):
        feature_provenance[weather_feature] = {
            "source": "Open-Meteo forecast" if weather_available else "unavailable"
        }

    return {
        "delay_probability": round(probability, 3),
        "expected_delay_minutes": round(minutes, 1),
        "risk_level": _risk_level(probability),
        "top_factors": factors,
        "explanation_method": explanation_method,
        "explanation_output": "classifier_raw_score",
        "prediction_timestamp": datetime.now(timezone.utc).isoformat(),
        "model_identifier": MODEL_IDENTIFIER,
        "model_domain": MODEL_DOMAIN,
        "classifier_target_definition": "unknown_from_available_artifact_metadata",
        "model_provenance": {
            "identifier": MODEL_IDENTIFIER,
            "domain": MODEL_DOMAIN,
            "training_period": "2023; exact date range not present in artifacts",
            "supported_airports": sorted(SUPPORTED_AIRPORTS),
            "feature_contract": list(meta["features"]),
            "artifact_sha256": dict(EXPECTED_SHA256),
            "evaluation_evidence": "not present in the available artifact package",
            "classifier_target_definition": "not present in the available artifact metadata",
        },
        "feature_provenance": feature_provenance,
        "weather_source": "forecast" if weather_available else "unavailable",
        "warnings": warnings,
        "in_training_scope": (
            origin in SUPPORTED_AIRPORTS
            and destination in SUPPORTED_AIRPORTS
            and date.year == MODEL_TRAINING_YEAR
        ),
        "estimate": True,
        "disclaimer": "Estimate for decision support only. A person makes the final decision.",
    }
