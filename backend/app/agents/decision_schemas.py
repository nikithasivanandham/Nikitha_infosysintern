from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


Severity = Literal["low", "medium", "high", "critical"]
Confidence = Literal["low", "medium", "high"]

SAFETY_NOTICE = (
    "AI-generated operational decision support. Human review required. "
    "Not an ATC clearance or operational authorization."
)


class DecisionEvidence(BaseModel):
    evidence_id: str
    provider: str
    source_id: str | None = None
    retrieved_at: str | None = None
    observed_at: str | None = None
    cached: bool | None = None
    stale: bool = False
    facts: dict[str, Any] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)


class DecisionFinding(BaseModel):
    finding_id: str
    rule_id: str
    rule_version: str
    airport: str
    category: str
    severity: Severity
    related_flights: list[str] = Field(default_factory=list, max_length=20)
    evidence: list[DecisionEvidence] = Field(default_factory=list, max_length=20)
    missing_data: list[str] = Field(default_factory=list, max_length=20)
    explanation: str = Field(max_length=500)
    evaluated_at: str


class RecommendationDraft(BaseModel):
    finding_id: str
    title: str = Field(min_length=8, max_length=120)
    problem_description: str = Field(min_length=10, max_length=500)
    proposed_action: str = Field(min_length=10, max_length=500)
    alternatives: list[str] = Field(min_length=1, max_length=3)
    expected_benefit: str = Field(min_length=5, max_length=300)
    potential_consequences: list[str] = Field(min_length=1, max_length=5)
    assumptions: list[str] = Field(default_factory=list, max_length=5)
    missing_information: list[str] = Field(default_factory=list, max_length=10)
    confidence: Confidence
    explanation: str = Field(min_length=10, max_length=500)
    evidence_refs: list[str] = Field(min_length=1, max_length=20)


class RecommendationBatch(BaseModel):
    recommendations: list[RecommendationDraft] = Field(max_length=20)


class DecisionModelPrediction(BaseModel):
    flight_id: str
    route: str | None = None
    delay_probability: float = Field(ge=0, le=1, allow_inf_nan=False)
    expected_delay_minutes: float = Field(ge=0, le=300, allow_inf_nan=False)
    risk_level: Literal["Low", "Medium", "High"]
    prediction_timestamp: str | None = None
    model_version: str | None = None
    source_provenance: str = "unconfirmed"
    input_data_mode: Literal["live", "synthetic", "unknown"] = "unknown"
    explanation_method: Literal[
        "shap", "lightgbm_pred_contrib", "unavailable"
    ] = "unavailable"
    top_factors: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DecisionMemoryReference(BaseModel):
    memory_id: str
    memory_type: str
    summary: str
    verification_status: Literal["verified"] = "verified"
    verified_at: str | None = None
    source_freshness: str = "unknown"
    flight_instance_identity: str | None = None
    advisory_only: Literal[True] = True


class DecisionContext(BaseModel):
    research_status: str = "unavailable"
    workflow_outcome_type: Literal[
        "retrospective_review",
        "active_operational_advisory",
        "insufficient_evidence",
    ] = "insufficient_evidence"
    research_sources: list[dict[str, Any]] = Field(default_factory=list)
    analysis_status: str = "not_run"
    analysis_data_mode: Literal["live", "synthetic", "unknown"] = "unknown"
    model_provenance: str = "unconfirmed"
    analysis_limitations: str | None = None
    rule_ids: list[str] = Field(default_factory=list)
    finding_counts: dict[str, int] = Field(default_factory=dict)
    planning_status: str = "not_run"
    gate_status: str = "unknown"
    runway_status: str = "unknown"
    staff_availability_status: str = "not_checked"
    permission_status: str = "not_checked"
    operational_resources: dict[str, Any] = Field(default_factory=dict)
    short_term_memory_status: str = "not_found"
    short_term_memory_summary: dict[str, Any] = Field(default_factory=dict)
    historical_memory_status: str = "not_found"
    historical_memories: list[DecisionMemoryReference] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    airport_wide_evidence_gaps: list[str] = Field(default_factory=list)
    advisory_only: Literal[True] = True


class DecisionRecommendation(BaseModel):
    decision_id: str
    finding_id: str
    decision_title: str
    problem_description: str
    airport: str
    affected_flights: list[str] = Field(default_factory=list)
    operational_category: str
    severity: Severity
    evidence_refs: list[str] = Field(default_factory=list)
    proposed_action: str
    alternatives: list[str] = Field(default_factory=list)
    expected_benefit: str
    potential_consequences: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    confidence: Confidence
    confidence_basis: str
    explanation: str
    model_predictions: list[DecisionModelPrediction] = Field(default_factory=list)
    decision_context: DecisionContext = Field(default_factory=DecisionContext)
    safety_constraints: list[str] = Field(default_factory=lambda: [SAFETY_NOTICE])
    human_approval_required: Literal[True] = True
    generation_mode: Literal["gemini", "deterministic_fallback"]
    approval_status: str = "pending"
    proposal_reused: bool = False
    reused_from_analysis_id: str | None = None


class DecisionAnalysisDiagnostics(BaseModel):
    outcome: Literal[
        "FINDINGS",
        "NO_FINDINGS",
        "INSUFFICIENT_EVIDENCE",
        "PROVIDER_UNAVAILABLE",
    ] = "INSUFFICIENT_EVIDENCE"
    airport_code: str = ""
    snapshot_source: str = "unknown"
    snapshot_age_seconds: float | None = None
    provider_status: str = "unknown"
    arrivals_received: int = 0
    departures_received: int = 0
    received_rows: int = 0
    assessed_rows: int = 0
    excluded_rows: int = 0
    duplicate_rows: int = 0
    unprocessed_rows: int = 0
    unique_flight_numbers_assessed: int = 0
    flight_instances_assessed: int = 0
    snapshot_rows_received: int = 0
    affected_flight_numbers_received: int = 0
    affected_flight_numbers_included: int = 0
    affected_flight_numbers_unprocessed: int = 0
    arrivals_analyzed: int = 0
    departures_analyzed: int = 0
    gate_records_analyzed: int = 0
    invalid_rows: int = 0
    rejected_rows_by_reason: dict[str, int] = Field(default_factory=dict)
    rule_data_issues: dict[str, int] = Field(default_factory=dict)
    bounded_out_rows: int = 0
    stale_rows: int = 0
    rules_evaluated: int = 0
    findings_count: int = 0
    recommendations_count: int = 0
    insufficient_evidence_reasons: list[str] = Field(default_factory=list)


class DecisionAnalysisReport(BaseModel):
    workflow_id: str
    airport: str
    status: Literal["COMPLETED", "DEGRADED", "INSUFFICIENT_EVIDENCE", "NO_FINDINGS"]
    data_mode: Literal["live", "synthetic", "stale_cached", "unknown"]
    cache_status: str
    snapshot_status: str = "unknown"
    analysis_mode: Literal["current", "mixed", "retrospective"] = "current"
    provider_retrieved_at: str | None = None
    cache_timestamp: str | None = None
    evidence_age_seconds: float | None = None
    evaluated_at: str
    sources: list[dict[str, Any]] = Field(default_factory=list)
    findings: list[DecisionFinding] = Field(default_factory=list)
    rules_evaluated: int = 0
    diagnostics: DecisionAnalysisDiagnostics = Field(
        default_factory=DecisionAnalysisDiagnostics
    )
    recommendations: list[DecisionRecommendation] = Field(default_factory=list)
    analysis_result: dict[str, Any] = Field(default_factory=dict)
    decision_context: DecisionContext = Field(default_factory=DecisionContext)
    missing_information: list[str] = Field(default_factory=list)
    errors: list[dict[str, str]] = Field(default_factory=list)
    model_status: str
    model_identifier: str | None = None
    duration_ms: int = 0
