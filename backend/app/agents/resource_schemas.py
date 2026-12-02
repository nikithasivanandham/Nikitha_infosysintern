from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ResourceEvidence(BaseModel):
    source: str
    source_type: str = "unknown"
    provenance: dict[str, Any] = Field(default_factory=dict)
    retrieved_at: str | None = None
    fresh: bool | None = None
    synthetic: bool = False


class GateAssessment(BaseModel):
    flight_instance_id: str | None = None
    flight_number: str | None = None
    airline_code: str | None = None
    airport_code: str
    direction: Literal["arrival", "departure"] | None = None
    movement_timestamp: str | None = None
    movement_time_type: Literal["actual", "estimated", "scheduled"] | None = None
    scheduled_movement_timestamp: str | None = None
    flight_status: str | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    terminal: str | None = None
    assigned_gate: str | None = None
    status: Literal["AVAILABLE", "UNAVAILABLE", "CONFLICT", "UNKNOWN", "NOT_EVALUATED"] = "NOT_EVALUATED"
    conflicting_flights: list[str] = Field(default_factory=list)
    alternative_candidates: list[str] = Field(default_factory=list)
    evidence: list[ResourceEvidence] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class RunwayAssessment(BaseModel):
    runway_code: str
    airport_code: str
    infrastructure_listed: bool = False
    status: Literal["AVAILABLE", "UNAVAILABLE", "UNKNOWN", "STALE"] = "UNKNOWN"
    reason: str | None = None
    updated_at: str | None = None
    freshness: str = "unknown"
    verified: bool = False
    evidence: list[ResourceEvidence] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


class StaffAssessment(BaseModel):
    staff_id: str | None = None
    full_name: str | None = None
    role: str | None = None
    airport_code: str
    status: Literal["AVAILABLE", "UNAVAILABLE", "INSUFFICIENT", "CONFLICT", "UNKNOWN", "NOT_EVALUATED"] = "NOT_EVALUATED"
    verified: bool = False
    shift_coverage: list[dict[str, Any]] = Field(default_factory=list)
    allocations: list[dict[str, Any]] = Field(default_factory=list)
    overlapping_allocations: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    evidence: list[ResourceEvidence] = Field(default_factory=list)


class PermissionAssessment(BaseModel):
    resource_type: str
    flight_number: str | None = None
    operation: str | None = None
    request_id: str | None = None
    status: Literal["approved", "pending", "rejected", "unavailable", "missing"] = "unavailable"
    stale: bool = False
    requires_human_review: bool = True
    evidence: list[ResourceEvidence] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class ResourceDemandForecast(BaseModel):
    bucket_start: str
    bucket_end: str
    arrival_count: int = 0
    departure_count: int = 0
    gate_demand: int = 0
    runway_movement_demand: int = 0
    staff_workload_indicators: dict[str, int] = Field(default_factory=dict)
    demand_basis: Literal["scheduled", "estimated", "observed", "assumption"] = "scheduled"
    source_coverage: dict[str, int] = Field(default_factory=dict)
    source_freshness: dict[str, Any] = Field(default_factory=dict)
    assumptions: list[str] = Field(default_factory=list)
    demand_status: Literal["available", "partial", "insufficient_evidence", "unavailable"] = "insufficient_evidence"
    forecast_scope: str = "available_subset"
    timezone: str = "UTC"
    generated_at: str | None = None
    horizon_minutes: int = 240


class ResourceConflict(BaseModel):
    conflict_id: str
    airport_code: str
    resource_type: Literal["gate", "runway", "staff", "permission", "forecast", "flight"]
    resource_id: str | None = None
    affected_flights: list[str] = Field(default_factory=list)
    status: Literal["CONFIRMED", "POTENTIAL", "UNAVAILABLE", "UNKNOWN"]
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    description: str
    evidence: list[ResourceEvidence] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)


class ResourceRecommendation(BaseModel):
    recommendation_id: str
    airport_code: str
    affected_flights: list[str] = Field(default_factory=list)
    affected_resource: str | None = None
    issue_description: str
    operational_implication: str | None = None
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    recommended_advisory_action: str
    alternatives: list[str] = Field(default_factory=list)
    evidence: list[ResourceEvidence] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    requires_human_review: bool = True


class ResourceOptimizationResult(BaseModel):
    optimization_status: Literal["FEASIBLE", "INFEASIBLE", "UNKNOWN"]
    optimization_method: str
    recommended_candidate: str | None = None
    feasible_candidates: list[dict[str, Any]] = Field(default_factory=list)
    rejected_candidates: list[dict[str, Any]] = Field(default_factory=list)
    hard_constraints: list[str] = Field(default_factory=list)
    soft_objectives: list[str] = Field(default_factory=list)
    unresolved_constraints: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    requires_human_review: bool = True


class ResourceAgentResult(BaseModel):
    workflow_or_analysis_id: str | None = None
    airport_code: str
    assessment_timestamp: str
    staff_name_mapping_version: int = 1
    snapshot_fingerprint: str | None = None
    airport_timezone: str | None = None
    airport_timezone_error: str | None = None
    assessment_status: Literal["complete", "partial", "unavailable", "failed"] = "partial"
    data_mode: str = "unknown"
    data_sources: list[str] = Field(default_factory=list)
    data_freshness: dict[str, Any] = Field(default_factory=dict)
    flight_coverage: dict[str, Any] = Field(default_factory=dict)
    resource_coverage: dict[str, Any] = Field(default_factory=dict)
    resource_summary: dict[str, Any] = Field(default_factory=dict)
    gate_assessments: list[GateAssessment] = Field(default_factory=list)
    runway_assessments: list[RunwayAssessment] = Field(default_factory=list)
    staff_assessments: list[StaffAssessment] = Field(default_factory=list)
    permission_assessments: list[PermissionAssessment] = Field(default_factory=list)
    demand_forecasts: list[ResourceDemandForecast] = Field(default_factory=list)
    conflicts: list[ResourceConflict] = Field(default_factory=list)
    shortages: list[dict[str, Any]] = Field(default_factory=list)
    confirmed_conflicts: int = 0
    potential_conflicts: int = 0
    confirmed_shortages: int = 0
    unknown_resource_conditions: list[dict[str, Any]] = Field(default_factory=list)
    missing_evidence_count: int = 0
    optimization_results: list[ResourceOptimizationResult] = Field(default_factory=list)
    advisory_recommendations: list[ResourceRecommendation] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    human_review_requirements: list[str] = Field(default_factory=list)
