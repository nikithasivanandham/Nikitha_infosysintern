from typing import Literal
from pydantic import BaseModel, Field


class MemoryReviewRequest(BaseModel):
    decision: Literal["verified", "rejected"]
    evidence: dict = Field(..., min_length=1)


class ShortTermMemoryUpdate(BaseModel):
    active_disruption: str | None = Field(default=None, max_length=500)
    affected_flights: list[str] = Field(default_factory=list, max_length=100)
    research_findings: dict = Field(default_factory=dict)
    rule_results: list = Field(default_factory=list)
    planning_context: dict = Field(default_factory=dict)
    agent_execution_state: dict = Field(default_factory=dict)
    generated_proposals: list = Field(default_factory=list)
    evidence_references: list = Field(default_factory=list)
    checkpoint_metadata: dict = Field(default_factory=dict)
    retention_minutes: int = Field(default=1440, ge=1, le=10080)


class OutcomeCreate(BaseModel):
    workflow_id: str = Field(..., min_length=1, max_length=100)
    airport: str = Field(..., min_length=3, max_length=4)
    outcome_status: Literal["resolved", "continued", "not_implemented", "unknown", "partially_resolved"]
    summary: str = Field(..., min_length=1, max_length=2000)
    evidence: dict = Field(..., min_length=1)
    incident_id: str | None = None
    proposal_id: str | None = None


class LessonCreate(BaseModel):
    workflow_id: str = Field(..., min_length=1, max_length=100)
    airport: str = Field(..., min_length=3, max_length=4)
    summary: str = Field(..., min_length=1, max_length=2000)
    evidence: dict = Field(..., min_length=1)
    related_memory_ids: list[str] = Field(default_factory=list, max_length=20)

