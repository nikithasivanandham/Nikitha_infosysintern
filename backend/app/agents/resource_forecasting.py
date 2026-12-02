from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.agents.resource_schemas import ResourceDemandForecast


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def forecast_resource_demand(
    flight_instances: list[Any],
    airport_code: str,
    *,
    now: datetime | None = None,
    horizon_minutes: int = 240,
    bucket_minutes: int = 60,
    source_freshness: dict[str, Any] | None = None,
) -> list[ResourceDemandForecast]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    horizon = max(30, min(horizon_minutes, 1440))
    bucket = 30 if bucket_minutes not in {30, 60, 120, 240} else bucket_minutes
    forecasts: list[ResourceDemandForecast] = []
    seen: set[str] = set()
    coverage_available = sum(
        1 for item in flight_instances
        if isinstance(item, dict) or hasattr(item, "model_dump")
    )
    demand_status = "available" if coverage_available else "insufficient_evidence"

    for start_index in range(0, horizon, bucket):
        start = now + timedelta(minutes=start_index)
        end = min(start + timedelta(minutes=bucket), now + timedelta(minutes=horizon))
        arrivals = departures = gate_demand = runway_demand = 0
        source_coverage = {"scheduled": 0, "estimated": 0, "observed": 0}

        for instance in flight_instances:
            if hasattr(instance, "model_dump"):
                item = instance.model_dump()
            elif isinstance(instance, dict):
                item = instance
            else:
                continue
            identity = str(item.get("flight_instance_id") or item.get("flight_number") or "")
            if identity and identity in seen:
                continue
            direction = str(item.get("direction") or "").lower()
            scheduled_field = "scheduled_arrival" if direction == "arrival" else "scheduled_departure"
            estimated_field = "estimated_arrival" if direction == "arrival" else "estimated_departure"
            actual_field = "actual_arrival" if direction == "arrival" else "actual_departure"
            actual = _aware(item.get(actual_field))
            estimated = _aware(item.get(estimated_field))
            scheduled = _aware(item.get(scheduled_field))
            movement = actual or estimated or scheduled
            if movement is None or not (start <= movement < end):
                continue
            if identity:
                seen.add(identity)
            basis = "observed" if actual else ("estimated" if estimated else "scheduled")
            source_coverage[basis] = source_coverage.get(basis, 0) + 1
            if direction == "arrival":
                arrivals += 1
            elif direction == "departure":
                departures += 1
            gate_demand += 1
            runway_demand += 1

        forecasts.append(ResourceDemandForecast(
            bucket_start=start.isoformat(),
            bucket_end=end.isoformat(),
            arrival_count=arrivals,
            departure_count=departures,
            gate_demand=gate_demand,
            runway_movement_demand=runway_demand,
            staff_workload_indicators={"flight_movements": arrivals + departures},
            demand_basis="estimated" if source_coverage["estimated"] else ("observed" if source_coverage["observed"] else "scheduled"),
            source_coverage=source_coverage,
            source_freshness=source_freshness or {},
            assumptions=["No resource capacity has been invented.", "Provider estimates are primary when available; ML timing predictions are not added to them."],
            demand_status=demand_status,
            forecast_scope="complete_snapshot" if coverage_available == len(flight_instances) and coverage_available else "available_subset",
            timezone="UTC",
            generated_at=now.isoformat(),
            horizon_minutes=horizon,
        ))
    return forecasts
