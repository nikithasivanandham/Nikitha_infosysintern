import hashlib
import json

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.core.dependencies import get_current_user
from app.core.permissions import require_roles
from app.agents.resource_capacity import (
    ResourceInventoryUpsert,
    ResourceRequest,
    evaluate_resource_requests,
    list_resource_inventory,
    upsert_resource_inventory,
)
from app.agents.resource_agent import run_resource_agent
from app.agents.analysis_schemas import AnalysisResourceContext
from app.database.cirium_snapshots import load_cirium_snapshot
from app.agents.analysis_agent import run_analysis
from app.api.airport_board import board as get_airport_board_snapshot
from app.research_agent.config import settings as research_settings
from app.research_agent.tools.airport_lookup import AirportTimezoneError, airport_timezone
from fastapi import HTTPException


router = APIRouter(prefix="/api/resources", tags=["Resource Agent"])

def _airport_timezone_metadata(airport: str) -> tuple[str | None, str | None]:
    try:
        return airport_timezone(airport), None
    except AirportTimezoneError as exc:
        return None, str(exc)


def _snapshot_fingerprint(airport: str, snapshot: dict) -> str:
    material = {
        "airport": airport,
        "data_mode": snapshot.get("data_mode"),
        "provider_retrieved_at": snapshot.get("provider_retrieved_at"),
        "sources": snapshot.get("sources", []),
        "rows": snapshot.get("rows", []),
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class ResourceAssessmentRequest(BaseModel):
    airport_code: str = Field(min_length=3, max_length=4)
    workflow_id: str | None = None
    flight_numbers: list[str] = Field(default_factory=list, max_length=500)
    runway_code: str | None = None
    resource_requests: list[ResourceRequest] = Field(default_factory=list, max_length=100)
    horizon_minutes: int = Field(default=240, ge=30, le=1440)
    bucket_minutes: int = Field(default=60)


def _snapshot_for_resource_assessment(airport: str) -> tuple[dict | None, str]:
    mode = str(research_settings.DATA_MODE).strip().lower()
    if mode == "synthetic":
        snapshot = get_airport_board_snapshot(airport)
        if snapshot.get("data_mode") != "synthetic":
            raise HTTPException(
                status_code=503,
                detail="Synthetic airport snapshot was unavailable or returned a different data mode.",
            )
        expected_provider, expected_type = "cirium-synthetic", "synthetic"
        snapshot = {
            **snapshot,
            "airport_code": airport,
            "snapshot_status": snapshot.get("snapshot_status", "SYNTHETIC"),
            "stale": False,
            "cache_status": snapshot.get("cache_status", "synthetic"),
            "cache_ttl_seconds": None,
        }
    elif mode == "live":
        snapshot = load_cirium_snapshot(airport)
        if snapshot is None:
            return None, mode
        expected_provider, expected_type = "cirium", "live"
        ttl = max(0, research_settings.CIRIUM_CACHE_TTL_SECONDS)
        age = snapshot.get("provider_age_seconds")
        fresh = isinstance(age, (int, float)) and 0 <= age <= ttl and ttl > 0
        snapshot = {
            **snapshot,
            "airport_code": airport,
            "data_mode": "live",
            "snapshot_status": "FRESH_CACHED" if fresh else "STALE_CACHED",
            "cache_status": "hit",
            "stale": not fresh,
            "cache_ttl_seconds": ttl,
        }
    else:
        raise HTTPException(status_code=503, detail="Configured flight data mode is unsupported.")

    sources = snapshot.get("sources")
    sources = sources if isinstance(sources, list) else []
    if sources and any(
        not isinstance(source, dict)
        or source.get("provider") != expected_provider
        or source.get("data_type") != expected_type
        for source in sources
    ):
        raise HTTPException(
            status_code=503,
            detail="Airport snapshot provenance does not match the configured data mode.",
        )
    for row in snapshot.get("rows", []):
        if not isinstance(row, dict):
            continue
        source_id = row.get("source_id")
        source = next((item for item in sources if item.get("source_id") == source_id), None)
        if source is None and sources:
            raise HTTPException(
                status_code=503,
                detail="Airport snapshot row is missing matching source provenance.",
            )
        if source is not None:
            field_sources = row.get("field_sources")
            if not isinstance(field_sources, dict):
                raise HTTPException(
                    status_code=503,
                    detail="Airport snapshot row is missing field provenance.",
                )
            for key, attribution in field_sources.items():
                if not isinstance(attribution, dict) or attribution.get("provider") != expected_provider or attribution.get("source_id") != source_id:
                    raise HTTPException(
                        status_code=503,
                        detail=f"Airport snapshot field provenance is invalid for {key}.",
                    )
    return snapshot, mode


@router.post("/assessment")
def assess_resources(
    request: ResourceAssessmentRequest,
    current_user: dict = Depends(get_current_user),
):
    airport = request.airport_code.strip().upper()
    analysis_result = None
    snapshot, data_mode = _snapshot_for_resource_assessment(airport)
    if snapshot is not None:
        analysis_result = run_analysis(
            [],
            input_data_mode=data_mode,
            research_result={
                "status": "partial_success",
                "data_mode": data_mode,
                "airport_snapshot": snapshot,
            },
            workflow_id=request.workflow_id,
            airport=airport,
            include_snapshot_predictions=False,
        )
        context = analysis_result.get("resource_context")
        if isinstance(context, AnalysisResourceContext):
            context.data_freshness["cache_ttl_seconds"] = snapshot.get(
                "cache_ttl_seconds"
            )
        elif isinstance(context, dict):
            freshness = context.setdefault("data_freshness", {})
            if isinstance(freshness, dict):
                freshness["cache_ttl_seconds"] = snapshot.get("cache_ttl_seconds")
        if request.flight_numbers:
            requested = {value.strip().upper() for value in request.flight_numbers if value.strip()}
            context = analysis_result["resource_context"]
            if isinstance(context, AnalysisResourceContext):
                context.flight_instances = [
                    flight for flight in context.flight_instances
                    if str(flight.flight_number or "").upper() in requested
                ]
            elif isinstance(context, dict):
                context["flight_instances"] = [
                    flight for flight in context.get("flight_instances", [])
                    if str(flight.get("flight_number") or "").upper() in requested
                ]
    result = run_resource_agent(
        workflow_id=request.workflow_id,
        airport=airport,
        analysis_result=analysis_result,
        research_result={"data_mode": data_mode},
        runway_code=request.runway_code,
        forecast_horizon_minutes=request.horizon_minutes,
        forecast_bucket_minutes=request.bucket_minutes,
    )
    airport_timezone_value, airport_timezone_error = _airport_timezone_metadata(airport)
    result = result.model_copy(update={
        "airport_timezone": airport_timezone_value,
        "airport_timezone_error": airport_timezone_error,
    })
    payload = result.model_dump()
    payload["snapshot_fingerprint"] = (
        _snapshot_fingerprint(airport, snapshot) if snapshot is not None else None
    )
    payload["capacity_assessments"] = evaluate_resource_requests(
        airport,
        request.resource_requests,
    )
    return payload


@router.get("/inventory")
def get_resource_inventory(
    airport_code: str = Query(min_length=3, max_length=4),
    current_user: dict = Depends(get_current_user),
):
    airport = airport_code.strip().upper()
    if not airport.isascii() or not airport.isalpha():
        raise HTTPException(status_code=422, detail="Airport code must contain only letters.")
    return {
        "airport_code": airport,
        "resources": list_resource_inventory(airport),
    }


@router.put("/inventory")
def configure_resource_inventory(
    request: ResourceInventoryUpsert,
    current_user: dict = Depends(require_roles("admin")),
):
    return upsert_resource_inventory(request, current_user["user_id"])
