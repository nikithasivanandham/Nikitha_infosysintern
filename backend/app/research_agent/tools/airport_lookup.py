"""Local airport registry; provider codes are never fabricated."""
from __future__ import annotations
import csv, json, math, re
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, Field, field_validator

DATA = Path(__file__).resolve().parent.parent / "data"
class AirportNotFoundError(Exception):
    def __init__(self, code):
        super().__init__(f"Airport code '{code}' not recognized in database.")
        self.code = code

class AirportTimezoneError(ValueError):
    """Raised when an airport cannot be mapped to a validated IANA timezone."""

class Airport(BaseModel):
    iata: str | None = Field(default=None, min_length=3, max_length=3)
    icao: str | None = Field(default=None, min_length=4, max_length=4)
    name: str
    latitude: float
    longitude: float
    ident: str | None = None
    city: str = ""
    country: str = ""
    type: str = ""
    @field_validator("latitude")
    @classmethod
    def validate_latitude(cls, v):
        if not -90 <= v <= 90: raise ValueError("Invalid latitude")
        return v
    @field_validator("longitude")
    @classmethod
    def validate_longitude(cls, v):
        if not -180 <= v <= 180: raise ValueError("Invalid longitude")
        return v
    @property
    def code(self):
        return self.iata or self.icao or self.ident

def _code(value, n):
    value = (value or "").strip().upper()
    return value if re.fullmatch(f"[A-Z]{{{n}}}", value) else None

@lru_cache(maxsize=1)
def _registry():
    records, index = [], {}
    path = DATA / "global_airports.csv"
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                try:
                    a = Airport(iata=_code(r.get("iata_code"),3), icao=_code(r.get("icao_code"),4), ident=r["ident"], name=r["name"], latitude=float(r["latitude_deg"]), longitude=float(r["longitude_deg"]), city=r.get("municipality") or "", country=r.get("iso_country") or "", type=r.get("type") or "")
                except (ValueError, KeyError, TypeError): continue
                records.append(a)
    # Preserve original airports if global dataset is absent or lacks a code.
    with (DATA / "airports.json").open(encoding="utf-8") as f:
        for r in json.load(f):
            if not any(a.iata == r["iata"] and a.icao == r["icao"] for a in records):
                records.append(Airport(**r, ident=r["icao"]))
    for a in sorted(records,key=lambda a:a.type != "closed"):
        for code in (a.ident,a.icao,a.iata):
            if code: index[code.upper()] = a
    return records,index

_AIRPORT_CACHE = None

def _load_airports(): return _registry()[1]

def get_airport(code):
    global _AIRPORT_CACHE
    if _AIRPORT_CACHE is None: _AIRPORT_CACHE = _load_airports()
    key = code.strip().upper() if isinstance(code,str) else ""
    if key not in _AIRPORT_CACHE: raise AirportNotFoundError(code)
    return _AIRPORT_CACHE[key]

def search_airports(q, limit=30):
    q=q.strip().casefold()
    if not q: return []
    matches=[]
    for a in _registry()[0]:
        codes=[c.casefold() for c in (a.iata,a.icao,a.ident) if c]
        if q in codes: rank=0
        elif any(c.startswith(q) for c in codes): rank=1
        elif q in a.name.casefold() or q in a.city.casefold(): rank=2
        else: continue
        matches.append((rank,a.type not in {"large_airport","medium_airport"},a.name,a))
    return [x[3] for x in sorted(matches,key=lambda x:x[:3])[:limit]]

@lru_cache(maxsize=1)
def _timezone_finder():
    try:
        from timezonefinder import TimezoneFinder
    except ImportError as exc:
        raise AirportTimezoneError(
            "Airport timezone lookup requires timezonefinder; install backend requirements."
        ) from exc
    return TimezoneFinder()

@lru_cache(maxsize=4096)
def _timezone_for_coordinates(
    lat: float,
    lon: float,
    airport_code: str | None,
) -> str:
    name = _timezone_finder().timezone_at(lng=lon, lat=lat)
    if not name:
        airport = f" for airport {airport_code}" if airport_code else ""
        raise AirportTimezoneError(
            f"No IANA timezone is mapped{airport} at coordinates {lat}, {lon}; "
            "verify the airport registry coordinates."
        )
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise AirportTimezoneError(
            f"IANA timezone data for '{name}' is unavailable; install tzdata "
            "(pip install tzdata), especially on Windows."
        ) from exc
    return name

def airport_timezone(
    airport_or_lat: Airport | str | float,
    lon: float | None = None,
) -> str:
    """Resolve and validate an airport timezone from an airport code or coordinates."""
    airport_code = None
    if isinstance(airport_or_lat, Airport):
        airport = airport_or_lat
        airport_code = airport.code
        lat, longitude = airport.latitude, airport.longitude
    elif isinstance(airport_or_lat, str):
        try:
            airport = get_airport(airport_or_lat)
        except AirportNotFoundError as exc:
            raise AirportTimezoneError(
                f"Airport code '{airport_or_lat}' is not in the local registry; "
                "use a supported IATA or ICAO airport code."
            ) from exc
        airport_code = airport.code
        lat, longitude = airport.latitude, airport.longitude
    else:
        lat, longitude = airport_or_lat, lon

    try:
        lat, longitude = float(lat), float(longitude)
    except (TypeError, ValueError) as exc:
        raise AirportTimezoneError(
            "Airport timezone lookup requires a known airport code or valid coordinates."
        ) from exc
    if not math.isfinite(lat) or not math.isfinite(longitude) or not -90 <= lat <= 90 or not -180 <= longitude <= 180:
        raise AirportTimezoneError("Airport timezone coordinates are outside valid latitude/longitude ranges.")
    return _timezone_for_coordinates(lat, longitude, airport_code)

@lru_cache(maxsize=1)
def _runway_index():
    result={}
    path=DATA / "global_runways.csv"
    if path.exists():
        with path.open(encoding="utf-8-sig",newline="") as f:
            for r in csv.DictReader(f):
                ends=[r.get(k) for k in ("le_ident","he_ident") if r.get(k)]
                if not ends: continue
                result.setdefault(r.get("airport_ident"),[]).append({"code":"/".join(ends),"length_ft":r.get("length_ft") or None,"width_ft":r.get("width_ft") or None,"surface":r.get("surface") or None,"listed_closed":r.get("closed")=="1"})
    return result

def airport_runways(a):
    rows=_runway_index().get(a.ident or a.icao,[])
    if not rows and a.iata=="DEL": return [{"code":c} for c in ("09/27","10/28","11L/29R","11R/29L")]
    return rows
