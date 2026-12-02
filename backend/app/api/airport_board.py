from fastapi import APIRouter, Depends, HTTPException, Query
from concurrent.futures import Future
from copy import deepcopy
from threading import Lock
from time import monotonic, time
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from typing import Literal
from pydantic import BaseModel, Field
from app.core.dependencies import get_current_user
from app.research_agent.tools.cirium_tool import get_airport_board
from app.research_agent.tools.airport_lookup import (
    AirportNotFoundError,
    AirportTimezoneError,
    airport_runways,
    airport_timezone,
    get_airport,
    search_airports,
)
from app.research_agent.tools.api_quota import ApiQuota
from app.database.cirium_snapshots import (
    CiriumSnapshotValidationError,
    load_cirium_snapshot,
    save_cirium_snapshot,
)
from app.agents.workflow import resolve_runway_availability
from app.rule_engine.flight_risk import calculate_flight_risk
from app.research_agent.config import settings
from app.logger import logger
# Process-local cache is retained for synthetic demonstration snapshots.
_CACHE_TTL_SECONDS = 300
_FAILURE_TTL_SECONDS = 60
_cache = {}
_cache_lock = Lock()
_airport_locks = {}
_live_refreshes = {}

router = APIRouter(prefix="/api/airport-board", dependencies=[Depends(get_current_user)])


class SnapshotFlightRiskRequest(BaseModel):
    direction: Literal["arrival", "departure"]
    source_id: str = Field(min_length=1, max_length=200)
    flight_id: str = Field(min_length=1, max_length=80)
    snapshot_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


def resolve(code):
    try: return get_airport(code)
    except AirportNotFoundError: raise HTTPException(404,"Airport not found.")

def metadata(a):
    try:
        tz = airport_timezone(a)
        timezone_error = None
    except AirportTimezoneError as exc:
        tz = None
        timezone_error = str(exc)
    return {
        **a.model_dump(),
        "code": a.code,
        "timezone": tz,
        "timezone_error": timezone_error,
        "provider_code_eligible": bool(a.iata and a.type != "closed"),
    }


def _snapshot_fingerprint(airport_code, snapshot):
    material = {
        "airport": airport_code.strip().upper(),
        "data_mode": snapshot.get("data_mode", "live"),
        "provider_retrieved_at": snapshot.get("provider_retrieved_at"),
        "sources": snapshot.get("sources", []),
        "rows": snapshot.get("rows", []),
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _quota_state():
    budget = settings.CIRIUM_REQUEST_BUDGET
    if budget <= 0:
        return "exhausted", None
    try:
        quota = ApiQuota()
        usage = quota.usage("cirium", "flight_status")
        initialized = quota.is_initialized("cirium", "flight_status")
        pending = getattr(quota, "pending", lambda *_args: None)(
            "cirium", "flight_status",
        )
    except (sqlite3.Error, OSError, ValueError):
        logger.exception("Could not inspect local Cirium quota; provider polling is blocked.")
        return "unknown", {
            "code": "CIRIUM_QUOTA_UNAVAILABLE",
            "message": "Local Cirium quota status could not be verified; provider polling is blocked.",
        }
    used = usage.get("used", 0)
    if not initialized:
        used = max(used, settings.CIRIUM_INITIAL_USED)
    if used >= budget:
        return "exhausted", None
    if pending:
        return "pending", {
            "code": "CIRIUM_PENDING_REQUEST",
            "message": "A prior Cirium request has an unresolved outcome; provider polling is blocked.",
        }
    cooldown_until = usage.get("cooldown_until", 0)
    if cooldown_until > time():
        remaining = max(1, int(cooldown_until - time()))
        return "cooldown", {
            "code": "CIRIUM_COOLDOWN",
            "message": f"Cirium is in cooldown for approximately {remaining} more seconds; provider polling is blocked.",
        }
    return "available", None


def _provider_timestamp(sources):
    timestamps = []
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict) or not isinstance(source.get("retrieved_at"), str):
            continue
        try:
            timestamp = datetime.fromisoformat(source["retrieved_at"].replace("Z", "+00:00"))
            if timestamp.tzinfo is not None and timestamp.utcoffset() is not None:
                timestamps.append(timestamp.astimezone(timezone.utc))
        except ValueError:
            continue
    return max(timestamps).isoformat() if timestamps else None


def _snapshot_response(
    airport,
    snapshot,
    *,
    snapshot_status,
    quota_status,
    errors=None,
    cache_status="hit",
    data_mode="live",
    refresh_attempted=False,
    refresh_outcome="not_attempted",
):
    now = datetime.now(timezone.utc)
    provider_at = snapshot.get("provider_retrieved_at")
    cache_at = snapshot.get("cache_timestamp")
    try:
        provider_age = max(0.0, (now - datetime.fromisoformat(provider_at.replace("Z", "+00:00"))).total_seconds())
    except (AttributeError, TypeError, ValueError):
        provider_age = snapshot.get("provider_age_seconds")
    try:
        cache_age = max(0.0, (now - datetime.fromisoformat(cache_at.replace("Z", "+00:00"))).total_seconds())
    except (AttributeError, TypeError, ValueError):
        cache_age = snapshot.get("snapshot_age_seconds")
    stale = snapshot_status == "STALE_CACHED"
    return {
        "airport": metadata(airport),
        "rows": snapshot.get("rows", []),
        "sources": snapshot.get("sources", []),
        "errors": errors or [],
        "data_mode": "stale_cached" if stale else data_mode,
        "cache_status": cache_status,
        "snapshot_status": snapshot_status,
        "stale": stale,
        "analysis_mode": "retrospective" if stale else "current",
        "quota_status": quota_status,
        "provider_retrieved_at": provider_at,
        "cache_timestamp": cache_at,
        "age_seconds": provider_age,
        "provider_age_seconds": provider_age,
        "snapshot_age_seconds": cache_age,
        "source_metadata": snapshot.get("source_metadata", {}),
        "snapshot_fingerprint": _snapshot_fingerprint(airport.code, snapshot),
        "refresh_attempted": refresh_attempted,
        "refresh_outcome": refresh_outcome,
    }


def _unavailable_response(
    airport,
    errors,
    *,
    quota_status="unknown",
    refresh_attempted=False,
    refresh_outcome="not_attempted",
):
    return {
        "airport": metadata(airport),
        "rows": [],
        "sources": [],
        "errors": errors,
        "data_mode": "unknown",
        "cache_status": "miss",
        "snapshot_status": "UNAVAILABLE",
        "stale": False,
        "analysis_mode": "current",
        "quota_status": quota_status,
        "provider_retrieved_at": None,
        "cache_timestamp": None,
        "age_seconds": None,
        "provider_age_seconds": None,
        "snapshot_age_seconds": None,
        "source_metadata": {},
        "snapshot_fingerprint": None,
        "refresh_attempted": refresh_attempted,
        "refresh_outcome": refresh_outcome,
    }


def _read_persistent_snapshot(code):
    try:
        return load_cirium_snapshot(code), None
    except CiriumSnapshotValidationError:
        logger.exception("Stored Cirium snapshot for %s failed validation.", code)
        return None, {
            "code": "CIRIUM_SNAPSHOT_INVALID",
            "message": "The stored Cirium snapshot failed validation and was not used.",
        }
    except sqlite3.Error:
        logger.exception("Persistent Cirium snapshot storage is unavailable.")
        return None, {
            "code": "CIRIUM_SNAPSHOT_STORE_UNAVAILABLE",
            "message": "Persistent Cirium snapshot storage is unavailable; provider polling is blocked.",
        }


def _snapshot_only_board(airport):
    if not airport.iata or airport.type == "closed":
        return _unavailable_response(airport, [{
            "code": "AIRPORT_NOT_SUPPORTED",
            "message": "No eligible IATA airport code; no Cirium request was made.",
        }], quota_status="not_applicable")

    snapshot, store_error = _read_persistent_snapshot(airport.code)
    if store_error:
        return _unavailable_response(airport, [store_error])

    quota_status, quota_error = _quota_state()
    if not snapshot:
        return _unavailable_response(
            airport,
            [quota_error] if quota_error else [],
            quota_status=quota_status,
        )

    ttl = max(0, settings.CIRIUM_CACHE_TTL_SECONDS)
    fresh = ttl > 0 and snapshot["snapshot_age_seconds"] < ttl
    errors = [quota_error] if quota_error else []
    if quota_status == "exhausted":
        errors = [{
            "code": "CIRIUM_BUDGET_EXHAUSTED",
            "message": "Local Cirium request budget is exhausted; the saved snapshot is shown without a provider refresh.",
        }]
    return _snapshot_response(
        airport,
        snapshot,
        snapshot_status="FRESH_CACHED" if fresh else "STALE_CACHED",
        quota_status=quota_status,
        errors=errors,
        refresh_outcome="not_attempted",
    )


def _live_board(airport, *, force_refresh=False):
    code = airport.code
    if not airport.iata or airport.type == "closed":
        return _unavailable_response(airport, [{
            "code": "AIRPORT_NOT_SUPPORTED",
            "message": "No eligible IATA airport code; no Cirium request was made.",
        }], quota_status="not_applicable")

    snapshot, store_error = _read_persistent_snapshot(code)
    invalid_snapshot_error = None
    if store_error:
        if store_error["code"] == "CIRIUM_SNAPSHOT_INVALID" and force_refresh:
            invalid_snapshot_error = store_error
        else:
            return _unavailable_response(
                airport,
                [store_error],
                refresh_outcome="blocked" if store_error["code"] == "CIRIUM_SNAPSHOT_INVALID" else "not_attempted",
            )

    quota_status, quota_error = _quota_state()
    ttl = max(0, settings.CIRIUM_CACHE_TTL_SECONDS)
    snapshot_fresh = bool(
        snapshot and ttl > 0 and snapshot["snapshot_age_seconds"] < ttl
    )
    if snapshot_fresh and not force_refresh:
        cache_errors = [quota_error] if quota_error else []
        if quota_status == "exhausted":
            cache_errors = [{
                "code": "CIRIUM_BUDGET_EXHAUSTED",
                "message": "Local Cirium request budget is exhausted. This saved snapshot is still within its freshness window.",
            }]
        return _snapshot_response(
            airport,
            snapshot,
            snapshot_status="FRESH_CACHED",
            quota_status=quota_status,
            errors=cache_errors,
            refresh_outcome="cached_fresh",
        )

    if quota_error:
        if snapshot:
            return _snapshot_response(
                airport,
                snapshot,
                snapshot_status="FRESH_CACHED" if snapshot_fresh else "STALE_CACHED",
                quota_status=quota_status,
                errors=[quota_error],
                refresh_outcome="blocked",
            )
        errors = [invalid_snapshot_error] if invalid_snapshot_error else []
        errors.extend([quota_error])
        return _unavailable_response(
            airport, errors, quota_status=quota_status,
            refresh_outcome="blocked",
        )

    if quota_status == "exhausted":
        exhausted = {
            "code": "CIRIUM_BUDGET_EXHAUSTED",
            "message": "Local Cirium flight-status request budget is exhausted; no provider request was made.",
        }
        if snapshot:
            return _snapshot_response(
                airport,
                snapshot,
                snapshot_status="FRESH_CACHED" if snapshot_fresh else "STALE_CACHED",
                quota_status="exhausted",
                errors=[exhausted],
                refresh_outcome="blocked",
            )
        errors = [invalid_snapshot_error] if invalid_snapshot_error else []
        errors.append(exhausted)
        return _unavailable_response(
            airport, errors, quota_status="exhausted",
            refresh_outcome="blocked",
        )

    if not settings.CIRIUM_ENABLED:
        error = {
            "code": "CIRIUM_DISABLED",
            "message": "Cirium live integration is disabled; no provider request was made.",
        }
        if snapshot:
            return _snapshot_response(
                airport,
                snapshot,
                snapshot_status="FRESH_CACHED" if snapshot_fresh else "STALE_CACHED",
                quota_status="disabled",
                errors=[error],
                refresh_outcome="blocked",
            )
        errors = [invalid_snapshot_error] if invalid_snapshot_error else []
        errors.append(error)
        return _unavailable_response(
            airport, errors, quota_status="disabled",
            refresh_outcome="blocked",
        )

    result = get_airport_board(code)
    errors = result.get("errors") if isinstance(result, dict) else None
    errors = errors if isinstance(errors, list) else []
    error_codes = {item.get("code") for item in errors if isinstance(item, dict)}
    if invalid_snapshot_error:
        if not isinstance(result, dict):
            return _unavailable_response(
                airport,
                [invalid_snapshot_error, {
                    "code": "CIRIUM_INVALID_RESPONSE",
                    "message": "Cirium returned an invalid airport-board response.",
                }],
                quota_status=quota_status,
                refresh_attempted=True,
                refresh_outcome="failed",
            )
        if "CIRIUM_BUDGET_EXHAUSTED" in error_codes:
            return _unavailable_response(
                airport,
                [invalid_snapshot_error, *errors],
                quota_status="exhausted",
                refresh_outcome="blocked",
            )
        if errors:
            return _unavailable_response(
                airport,
                [invalid_snapshot_error, *errors],
                quota_status=quota_status,
                refresh_attempted=True,
                refresh_outcome="failed",
            )
        if result.get("data_mode") != "live":
            return _unavailable_response(
                airport,
                [invalid_snapshot_error, {
                    "code": "CIRIUM_INVALID_RESPONSE",
                    "message": "Cirium did not return a complete live response for snapshot recovery.",
                }],
                quota_status=quota_status,
                refresh_attempted=True,
                refresh_outcome="failed",
            )
    if "CIRIUM_BUDGET_EXHAUSTED" in error_codes:
        if snapshot:
            return _snapshot_response(
                airport,
                snapshot,
                snapshot_status="FRESH_CACHED" if snapshot_fresh else "STALE_CACHED",
                quota_status="exhausted",
                errors=errors,
                refresh_outcome="blocked",
            )
        return _unavailable_response(
            airport, errors, quota_status="exhausted",
            refresh_outcome="blocked",
        )

    if not errors and isinstance(result, dict) and result.get("data_mode") == "live":
        try:
            persisted = save_cirium_snapshot(
                code,
                result,
                reject_invalid_rows=bool(invalid_snapshot_error),
            )
            quota_status, quota_error = _quota_state()
            response_errors = [invalid_snapshot_error] if invalid_snapshot_error else []
            if quota_error:
                response_errors.append(quota_error)
            return _snapshot_response(
                airport,
                persisted,
                snapshot_status="LIVE",
                quota_status=quota_status,
                errors=response_errors,
                cache_status="miss",
                refresh_attempted=True,
                refresh_outcome="recovered" if invalid_snapshot_error else "updated",
            )
        except CiriumSnapshotValidationError as exc:
            logger.exception("Cirium response failed snapshot validation for %s.", code)
            validation_error = {
                "code": "CIRIUM_SNAPSHOT_INVALID",
                "message": f"Provider response failed validation and was not used: {exc}",
            }
            if invalid_snapshot_error:
                return _unavailable_response(
                    airport,
                    [invalid_snapshot_error, validation_error],
                    quota_status=quota_status,
                    refresh_attempted=True,
                    refresh_outcome="failed",
                )
            if snapshot:
                return _snapshot_response(
                    airport,
                    snapshot,
                    snapshot_status="STALE_CACHED",
                    quota_status=quota_status,
                    errors=[validation_error],
                    refresh_attempted=True,
                    refresh_outcome="failed",
                )
            return _unavailable_response(
                airport,
                [validation_error],
                quota_status=quota_status,
                refresh_attempted=True,
                refresh_outcome="failed",
            )
        except (sqlite3.Error, OSError, ValueError):
            logger.exception("Could not persist successful Cirium snapshot for %s.", code)
            persistence_error = {
                "code": "CIRIUM_SNAPSHOT_PERSIST_FAILED",
                "message": "Cirium returned data, but the successful snapshot could not be safely persisted.",
            }
            if invalid_snapshot_error:
                return _unavailable_response(
                    airport,
                    [invalid_snapshot_error, persistence_error],
                    quota_status=quota_status,
                    refresh_attempted=True,
                    refresh_outcome="failed",
                )
            if snapshot:
                return _snapshot_response(
                    airport,
                    snapshot,
                    snapshot_status="STALE_CACHED",
                    quota_status=quota_status,
                    errors=[persistence_error],
                    refresh_attempted=True,
                    refresh_outcome="failed",
                )
            result = {**result, "errors": [persistence_error]}

    if snapshot and errors:
        return _snapshot_response(
            airport,
            snapshot,
            snapshot_status="STALE_CACHED",
            quota_status=quota_status,
            errors=errors,
            refresh_attempted=True,
            refresh_outcome="failed",
        )

    if not isinstance(result, dict):
        return _unavailable_response(airport, [{
            "code": "CIRIUM_INVALID_RESPONSE",
            "message": "Cirium returned an invalid airport-board response.",
        }], quota_status=quota_status, refresh_attempted=True, refresh_outcome="failed")

    sources = result.get("sources") if isinstance(result.get("sources"), list) else []
    fetched = {
        "rows": result.get("rows") if isinstance(result.get("rows"), list) else [],
        "sources": sources,
        "provider_retrieved_at": _provider_timestamp(sources),
        "cache_timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if not fetched["rows"] and errors:
        return _unavailable_response(
            airport, errors, quota_status=quota_status,
            refresh_attempted=True, refresh_outcome="failed",
        )
    return _snapshot_response(
        airport,
        fetched,
        snapshot_status="PARTIAL",
        quota_status=quota_status,
        errors=errors,
        cache_status="miss",
        refresh_attempted=True,
        refresh_outcome="partial",
    )


def _coalesced_live_board(airport, *, force_refresh=False):
    code = airport.code
    with _cache_lock:
        future = _live_refreshes.get(code)
        owner = future is None
        if owner:
            future = _live_refreshes[code] = Future()
    if not owner:
        result = deepcopy(future.result())
        result["refresh_attempted"] = False
        result["refresh_outcome"] = "coalesced"
        return result
    try:
        result = _live_board(airport, force_refresh=force_refresh)
        future.set_result(deepcopy(result))
        return result
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _cache_lock:
            if _live_refreshes.get(code) is future:
                del _live_refreshes[code]


@router.get("/search")
def search(q: str=Query(min_length=1,max_length=100),limit:int=Query(30,ge=1,le=50)):
    return {"airports":[{**a.model_dump(),"code":a.code} for a in search_airports(q,limit)]}

@router.get("/{airport}/metadata")
def info(airport:str): return metadata(resolve(airport))

@router.get("/{airport}/route-coordinates")
def route_coordinates(airport: str, codes: list[str] = Query(..., min_length=1, max_length=2)):
    """Resolve route endpoints from the local airport registry without provider calls."""
    selected_airport = resolve(airport)
    airports = {}
    unresolved = []
    for raw_code in dict.fromkeys(code.strip().upper() for code in codes):
        if len(raw_code) not in (3, 4) or not raw_code.isascii() or not raw_code.isalpha():
            raise HTTPException(status_code=422, detail="Airport codes must be 3-letter IATA or 4-letter ICAO codes.")
        try:
            resolved = get_airport(raw_code)
        except AirportNotFoundError:
            unresolved.append(raw_code)
            continue
        airports[raw_code] = {
            "code": resolved.code,
            "iata": resolved.iata,
            "icao": resolved.icao,
            "name": resolved.name,
            "latitude": resolved.latitude,
            "longitude": resolved.longitude,
        }
    return {
        "airport_code": selected_airport.code,
        "airports": airports,
        "unresolved_codes": unresolved,
    }


def _assessment_snapshot(airport_code):
    if str(settings.DATA_MODE).lower() == "live":
        snapshot, store_error = _read_persistent_snapshot(airport_code)
        if store_error:
            raise HTTPException(status_code=503, detail=store_error["message"])
        if snapshot is None:
            raise HTTPException(
                status_code=409,
                detail="No stored live airport snapshot is available for assessment.",
            )
        return snapshot, "live"

    with _cache_lock:
        cached = _cache.get(airport_code)
    if not cached:
        raise HTTPException(
            status_code=409,
            detail="No matching synthetic airport-board snapshot is available.",
        )
    snapshot = cached[1]
    if snapshot.get("data_mode") != "synthetic":
        raise HTTPException(
            status_code=409,
            detail="The selected airport-board snapshot is not in synthetic mode.",
        )
    return snapshot, "synthetic"


def _assessment_type(status, direction, operational_data, stale):
    actual_time = operational_data.get(f"actual_{direction}")
    scheduled_time = operational_data.get(f"scheduled_{direction}")
    scheduled_in_past = False
    if isinstance(scheduled_time, str):
        try:
            scheduled = datetime.fromisoformat(scheduled_time.replace("Z", "+00:00"))
            scheduled_in_past = (
                scheduled.tzinfo is not None
                and scheduled.astimezone(timezone.utc) <= datetime.now(timezone.utc)
            )
        except ValueError:
            pass
    if stale or status == "landed" or actual_time or scheduled_in_past:
        return "Retrospective"
    if status == "scheduled":
        return "Prospective"
    return "Current"


@router.post("/{airport}/risk-assessment")
def assess_snapshot_flight(airport: str, request: SnapshotFlightRiskRequest):
    selected_airport = resolve(airport)
    code = selected_airport.code
    snapshot, data_mode = _assessment_snapshot(code)
    fingerprint = _snapshot_fingerprint(code, snapshot)
    if request.snapshot_fingerprint != fingerprint:
        raise HTTPException(
            status_code=409,
            detail="The selected flight belongs to a different airport snapshot. Reload the airport board.",
        )

    row = next(
        (
            item
            for item in snapshot.get("rows", [])
            if item.get("direction") == request.direction
            and item.get("source_id") == request.source_id
            and item.get("flight_id") == request.flight_id
        ),
        None,
    )
    if row is None:
        raise HTTPException(
            status_code=404,
            detail="The selected flight is not present in the requested airport snapshot.",
        )

    operational = row.get("operational_data")
    if not isinstance(operational, dict):
        raise HTTPException(status_code=422, detail="Selected flight operational evidence is invalid.")

    raw_status = operational.get("status")
    status = raw_status.value if hasattr(raw_status, "value") else raw_status
    status = str(status).strip().lower() if status is not None else ""
    delay = operational.get(f"{request.direction}_delay_minutes")
    status_supported = status in {
        "scheduled", "active", "delayed", "landed", "cancelled", "diverted",
    }
    delay_supported = isinstance(delay, int) and not isinstance(delay, bool)
    ttl = max(0, settings.CIRIUM_CACHE_TTL_SECONDS)
    stale = data_mode == "live" and (
        ttl == 0 or snapshot.get("snapshot_age_seconds", 0) >= ttl
    )
    snapshot_status = (
        "SYNTHETIC_CACHED" if data_mode == "synthetic" else
        "STALE_CACHED" if stale else
        "FRESH_CACHED"
    )
    assessment_type = _assessment_type(status, request.direction, operational, stale)
    source = next(
        (
            item
            for item in snapshot.get("sources", [])
            if item.get("source_id") == request.source_id
        ),
        None,
    )

    if status_supported and delay_supported:
        result = calculate_flight_risk(delay_minutes=delay, status=status)
        contributions = {
            factor["factor_type"]: factor["score"]
            for factor in result["risk_factors"]
        }
        response_status = "assessed"
        risk_score = result["risk_score"]
        risk_level = result["risk_level"]
        risk_factors = result["risk_factors"]
        delay_contribution = contributions.get("DEPARTURE_DELAY", 0)
        status_contribution = contributions.get("FLIGHT_STATUS", 0)
        reason = None
    else:
        response_status = "insufficient_evidence"
        risk_score = None
        risk_level = None
        risk_factors = []
        delay_contribution = None
        status_contribution = None
        # Isolate supported dimensions without presenting a partial total score.
        if delay_supported:
            isolated_delay = calculate_flight_risk(delay_minutes=delay, status="unknown")
            delay_contribution = next(
                (
                    factor["score"]
                    for factor in isolated_delay["risk_factors"]
                    if factor["factor_type"] == "DEPARTURE_DELAY"
                ),
                0,
            )
        if status_supported:
            isolated_status = calculate_flight_risk(delay_minutes=0, status=status)
            status_contribution = next(
                (
                    factor["score"]
                    for factor in isolated_status["risk_factors"]
                    if factor["factor_type"] == "FLIGHT_STATUS"
                ),
                0,
            )
        reason = "A normalized flight status and directional delay are both required by the existing risk engine."

    return {
        "status": response_status,
        "reason": reason,
        "risk_score": risk_score,
        "risk_level": risk_level,
        "risk_factors": risk_factors,
        "diagnostics": {
            "delay": {
                "label": "Arrival Delay" if request.direction == "arrival" else "Departure Delay",
                "minutes": delay if delay_supported else None,
                "contribution": delay_contribution,
            },
            "operational_status": {
                "status": status or None,
                "contribution": status_contribution,
            },
            "assessment_type": assessment_type,
        },
        "snapshot": {
            "fingerprint": fingerprint,
            "data_mode": data_mode,
            "status": snapshot_status,
            "stale": stale,
            "provider_retrieved_at": snapshot.get("provider_retrieved_at"),
            "cache_timestamp": snapshot.get("cache_timestamp"),
        },
        "assessed_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "field_sources": row.get("field_sources", {}),
        "flight_identity": {
            "airport_code": code,
            "direction": request.direction,
            "source_id": request.source_id,
            "flight_id": request.flight_id,
        },
    }


@router.post("/{airport}/refresh")
def refresh_board(airport: str, force: bool = Query(default=True)):
    """Refresh provider data subject to the existing TTL, quota, and cooldown gates."""
    a = resolve(airport)
    if str(settings.DATA_MODE).lower() != "live":
        return board(airport)
    return _coalesced_live_board(a, force_refresh=force)

@router.get("/{airport}")
def board(airport: str, snapshot_only: bool = False):
    a=resolve(airport)
    code = a.code
    if str(settings.DATA_MODE).lower() == "live":
        if snapshot_only:
            return _snapshot_only_board(a)
        return _coalesced_live_board(a)

    # Protect all concurrent callers for the same airport. The lock is held
    # across the provider call, but never across requests for other airports.
    with _cache_lock:
        airport_lock = _airport_locks.setdefault(code, Lock())
    with airport_lock:
        now = monotonic()
        with _cache_lock:
            cached = _cache.get(code)
        if cached and now < cached[0]:
            return {
                **cached[1],
                "airport": metadata(a),
                "cache_status": "hit",
                "snapshot_status": "SYNTHETIC_CACHED",
                "stale": False,
                "analysis_mode": "current",
                "quota_status": "not_applicable",
                "snapshot_fingerprint": _snapshot_fingerprint(code, cached[1]),
            }
        if str(settings.DATA_MODE).lower().endswith("live") and (not a.iata or a.type == "closed"):
            result = {"rows": [], "sources": [], "data_mode": "live",
                      "errors": [{"code": "AIRPORT_NOT_SUPPORTED",
                                  "message": "No eligible IATA code for Cirium flight status."}]}
        else:
            result = get_airport_board(code)
        errors = result.get("errors") or []
        # Partial results may be useful, but do not poll rapidly when the
        # provider has rejected or failed the request.
        ttl = _FAILURE_TTL_SECONDS if errors else _CACHE_TTL_SECONDS
        with _cache_lock:
            _cache[code] = (monotonic() + ttl, result)
        return {
            **result,
            "airport": metadata(a),
            "cache_status": "miss",
            "snapshot_status": "SYNTHETIC" if result.get("data_mode") == "synthetic" else "UNAVAILABLE",
            "stale": False,
            "analysis_mode": "current",
            "quota_status": "not_applicable",
            "snapshot_fingerprint": _snapshot_fingerprint(code, result),
        }

@router.get("/{airport}/runways")
def runways(airport:str):
    a=resolve(airport)
    rows=[]
    for r in airport_runways(a):
        report=resolve_runway_availability(a.code,r["code"]) if a.iata or a.icao else {"status":"UNKNOWN","reason":"No supported local report identifier."}
        rows.append({**r,**report,"code":r["code"],"verified":False})
    return {"runways":rows,"airport":metadata(a),"note":"Static infrastructure and manual advisory reports only; not official ATC status."}
