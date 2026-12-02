from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class AnalysisFlightInstance(BaseModel):
    airport_code: str
    flight_instance_id: str | None = None
    flight_number: str | None = None
    direction: Literal["arrival", "departure"] | None = None
    operating_date: str | None = None
    snapshot_fingerprint: str | None = None
    airline: str | None = None
    airline_code: str | None = None
    aircraft_registration: str | None = None
    aircraft_type: str | None = None
    origin: str | None = None
    destination: str | None = None
    scheduled_departure: str | None = None
    scheduled_arrival: str | None = None
    estimated_departure: str | None = None
    estimated_arrival: str | None = None
    actual_departure: str | None = None
    actual_arrival: str | None = None
    flight_status: str = "unknown"
    gate: str | None = None
    terminal: str | None = None
    reported_delay_minutes: int | None = None
    reported_departure_delay_minutes: int | None = None
    reported_arrival_delay_minutes: int | None = None
    predicted_delay_minutes: float | None = None
    delay_probability: float | None = None
    ml_risk: str | None = None
    operational_risk: dict[str, Any] = Field(default_factory=dict)
    weather_context: dict[str, Any] = Field(default_factory=dict)
    gate_context: dict[str, Any] = Field(default_factory=dict)
    runway_context: dict[str, Any] = Field(default_factory=dict)
    staff_context: dict[str, Any] = Field(default_factory=dict)
    permission_context: dict[str, Any] = Field(default_factory=dict)
    data_freshness: dict[str, Any] = Field(default_factory=dict)
    source_provenance: dict[str, Any] = Field(default_factory=dict)
    feature_provenance: dict[str, Any] = Field(default_factory=dict)
    missing_information: list[str] = Field(default_factory=list)
    ml_status: str = "not_attempted"
    model_identifier: str | None = None
    model_domain: str | None = None
    model_provenance: dict[str, Any] = Field(default_factory=dict)
    model_limitations: list[str] = Field(default_factory=list)
    explanation_method: str = "unavailable"
    top_factors: list[dict[str, Any]] = Field(default_factory=list)


class AnalysisResourceContext(BaseModel):
    airport_code: str
    analysis_timestamp: str
    snapshot_fingerprint: str | None = None
    data_source: str = "unknown"
    snapshot_status: str = "unknown"
    data_freshness: dict[str, Any] = Field(default_factory=dict)
    source_provenance: list[dict[str, Any]] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    flight_instances: list[AnalysisFlightInstance] = Field(default_factory=list)
