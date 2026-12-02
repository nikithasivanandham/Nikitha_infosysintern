import csv
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.research_agent.tools.airport_lookup import (
    AirportTimezoneError,
    airport_timezone,
)

AIRPORTS_CSV = Path(__file__).resolve().parents[1] / "data" / "airports.csv"
EARTH_RADIUS_MILES = 3958.8


def _load_airports():
    airports = {}
    icao_to_iata = {}
    with AIRPORTS_CSV.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            iata = (row.get("iata_code") or "").strip().upper()
            if iata:
                try:
                    airports[iata] = (
                        float(row["latitude_deg"]),
                        float(row["longitude_deg"]),
                    )
                except (KeyError, TypeError, ValueError):
                    pass
            icao = (row.get("icao_code") or "").strip().upper()
            if iata and icao:
                icao_to_iata[icao] = iata
    return airports, icao_to_iata


def _iata(code: str) -> str:
    code = str(code or "").strip().upper()
    if re.fullmatch(r"[A-Z]{3}", code):
        return code
    airports, icao_to_iata = _load_airports()
    mapped = icao_to_iata.get(code)
    if mapped:
        return mapped
    raise ValueError(f"Airport code is not valid IATA/ICAO: {code!r}")


def _airport_local_time(value, airport_code: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    else:
        raise ValueError("Scheduled timestamps must be valid ISO-8601 values")

    zone = ZoneInfo(airport_timezone(airport_code))
    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        return parsed.astimezone(zone)

    local = parsed.replace(tzinfo=zone)
    if local.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != parsed:
        raise ValueError(
            f"Scheduled local time does not exist in the {airport_code} timezone"
        )
    earlier = parsed.replace(tzinfo=zone, fold=0).utcoffset()
    later = parsed.replace(tzinfo=zone, fold=1).utcoffset()
    if earlier != later:
        raise ValueError(
            f"Scheduled local time is ambiguous in the {airport_code} timezone"
        )
    return local


def map_flight_row(row: dict) -> dict:
    try:
        missing = [
            field for field in (
                "flight_number", "origin_code", "destination_code",
                "scheduled_departure", "scheduled_arrival",
            )
            if row.get(field) is None
            or (isinstance(row.get(field), str) and not row[field].strip())
        ]
        if missing:
            return {
                "ok": False,
                "model_input": None,
                "notes": [],
                "error": "Missing required flight features: " + ", ".join(missing),
                "error_type": "missing_features",
            }
        flight_number = str(row.get("flight_number") or "").strip().upper()
        match = re.match(r"^([A-Z0-9]{2})\s*\d", flight_number)
        airline = (
            str(row.get("airline_iata") or row.get("airline_code") or "").strip().upper()
            or (
                match.group(1)
                if match and any(ch.isalpha() for ch in match.group(1))
                else str(row.get("airline") or "").strip().upper()
            )
        )
        if not re.fullmatch(r"[A-Z0-9]{2}", airline):
            raise ValueError("A two-character carrier code is required")

        origin = _iata(row.get("origin_code"))
        destination = _iata(row.get("destination_code"))
        if origin == destination:
            raise ValueError("Origin and destination must be different")

        airports, _ = _load_airports()
        if origin not in airports or destination not in airports:
            raise ValueError("Airport coordinates are unavailable")
        lat1, lon1 = airports[origin]
        lat2, lon2 = airports[destination]
        p1, p2 = math.radians(lat1), math.radians(lat2)
        delta = math.radians(lon2 - lon1)
        a = math.sin((p2-p1)/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(delta/2)**2
        distance = round(2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a)), 1)

        dep = _airport_local_time(row.get("scheduled_departure"), origin)
        arr = _airport_local_time(row.get("scheduled_arrival"), destination)
        dep_utc = dep.astimezone(timezone.utc)
        arr_utc = arr.astimezone(timezone.utc)
        if dep_utc < datetime.now(timezone.utc).replace(microsecond=0):
            return {
                "ok": False,
                "model_input": None,
                "notes": ["Scheduled departure is in the past; forward delay estimation is unavailable."],
                "error": "Stale flight input: scheduled departure is in the past.",
                "error_type": "stale_input",
            }
        duration = (arr_utc - dep_utc).total_seconds() / 60.0
        if not 0 < duration <= 1440:
            raise ValueError(
                "Scheduled arrival must follow departure within 24 hours"
            )

        return {
            "ok": True,
            "model_input": {
                "airline": airline,
                "origin": origin,
                "dest": destination,
                "flight_date": dep.date().isoformat(),
                "sched_dep_time": dep.hour * 100 + dep.minute,
                "sched_arr_time": arr.hour * 100 + arr.minute,
                "sched_duration_min": duration,
                "distance_miles": distance,
                "scheduled_departure_local": dep.isoformat(),
                "scheduled_arrival_local": arr.isoformat(),
            },
            "feature_provenance": {
                "airline": {
                    "source_fields": ["airline_iata", "airline_code", "flight_number"],
                    "field_sources": row.get("field_sources", {}),
                },
                "origin": {
                    "source_fields": ["origin_code"],
                    "field_sources": row.get("field_sources", {}),
                },
                "dest": {
                    "source_fields": ["destination_code"],
                    "field_sources": row.get("field_sources", {}),
                },
                "flight_date": {
                    "source_fields": ["scheduled_departure"],
                    "derivation": "origin airport local date using the airport registry IANA timezone",
                    "field_sources": row.get("field_sources", {}),
                },
                "sched_dep_time": {
                    "source_fields": ["scheduled_departure"],
                    "derivation": "origin airport local scheduled hour and minute",
                    "field_sources": row.get("field_sources", {}),
                },
                "sched_arr_time": {
                    "source_fields": ["scheduled_arrival"],
                    "derivation": "destination airport local scheduled hour and minute",
                    "field_sources": row.get("field_sources", {}),
                },
                "sched_duration_min": {
                    "source_fields": ["scheduled_departure", "scheduled_arrival"],
                    "derivation": "absolute timestamp difference in minutes",
                    "field_sources": row.get("field_sources", {}),
                },
                "distance_miles": {
                    "source": "great-circle distance using verified airport coordinates in app/data/airports.csv",
                },
            },
            "notes": [],
            "error": None,
        }
    except AirportTimezoneError as exc:
        return {
            "ok": False,
            "model_input": None,
            "notes": [str(exc)],
            "error": str(exc),
            "error_type": "missing_features",
        }
    except Exception as exc:
        return {"ok": False, "model_input": None, "notes": [], "error": str(exc)}
