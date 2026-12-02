from typing import Any

from pydantic import BaseModel, Field


class WorkflowCreate(BaseModel):
    workflow_type: str = Field(
        min_length=1,
        max_length=100,
    )

    input_data: dict[str, Any] = Field(
        default_factory=dict,
    )


class WorkflowResponse(BaseModel):
    workflow_id: str

    workflow_type: str

    status: str

    requested_by: str

    input_data: dict[str, Any]

    decision: str | None = None

    # AI Agent Results
    research_result: dict[str, Any] | None = None

    planning_result: dict[str, Any] | None = None

    analysis_result: dict[str, Any] | None = None

    gate_result: dict[str, Any] | None = None
    resource_result: dict[str, Any] | None = None

    rule_results: list[dict[str, Any]] = Field(
        default_factory=list
    )

    decision_context: dict[str, Any] | None = None

    decision_recommendations: list[dict[str, Any]] = Field(
        default_factory=list
    )

    validation_warnings: list[str] = Field(default_factory=list)
