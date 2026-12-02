from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FlightPredictionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flight_number: str | None = Field(default=None, min_length=2, max_length=20)
    airline: str = Field(pattern=r"^[A-Z0-9]{2,3}$")
    origin: str = Field(pattern=r"^[A-Z]{3}$")
    dest: str = Field(pattern=r"^[A-Z]{3}$")
    flight_date: date
    sched_dep_time: int = Field(ge=0, le=2359)
    sched_arr_time: int = Field(ge=0, le=2359)
    sched_duration_min: float = Field(gt=0, allow_inf_nan=False)
    distance_miles: float = Field(gt=0, allow_inf_nan=False)
    sched_arrival_date: date | None = None
    origin_dep_count: int | None = Field(default=None, ge=0)

    @field_validator("airline", "origin", "dest", mode="before")
    @classmethod
    def normalize_codes(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("flight_number", mode="before")
    @classmethod
    def normalize_flight_number(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("sched_dep_time", "sched_arr_time")
    @classmethod
    def validate_hhmm(cls, value: int) -> int:
        if value % 100 >= 60:
            raise ValueError("Scheduled times must use valid HHMM values.")
        return value


class AnalysisAgentResponse(BaseModel):
    status: str
    advisory_only: bool = True
    predictions: list[dict[str, Any]] = Field(default_factory=list)
