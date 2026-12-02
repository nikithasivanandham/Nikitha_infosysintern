from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.analysis_agent.agent import run_analysis_agent
from app.analysis_agent.schemas import (
    AnalysisAgentResponse,
    FlightPredictionInput,
)
from app.agents.analysis_agent import LIMITATIONS_TEXT, lookup_flight_by_number, run_analysis
from app.agents.analysis_tools import model_available, run_delay_tool
from app.agents.flight_mapper import map_flight_row
from app.core.dependencies import get_current_user


router = APIRouter(tags=["Delay estimates"])


@router.post("/api/analysis/predict", response_model=AnalysisAgentResponse)
def predict_flight_delay(
    request: FlightPredictionInput,
    current_user: dict = Depends(get_current_user),
):
    if not model_available():
        raise HTTPException(status_code=503, detail="The delay model is unavailable")
    try:
        return run_analysis_agent([request])
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=503,
            detail="Flight-delay model artifacts are unavailable.",
        ) from exc


class DelayEstimatesRequest(BaseModel):
    flight_numbers: list[str] = Field(min_length=1, max_length=10)


@router.get("/api/flights/{flight_id}/delayestimate")
def get_flight_delay_estimate(
    flight_id: str,
    current_user: dict = Depends(get_current_user),
):
    row = lookup_flight_by_number(flight_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Flight not found")
    if not model_available():
        raise HTTPException(status_code=503, detail="The delay model is unavailable")

    mapped = map_flight_row(row)
    if not mapped["ok"]:
        raise HTTPException(status_code=422, detail=mapped["error"])
    tool = run_delay_tool(mapped["model_input"], row["flight_number"])
    if tool["status"] != "ok":
        raise HTTPException(status_code=503 if tool["error_type"] == "model_unavailable" else 500, detail=tool["error"])
    result = {key: value for key, value in tool.items() if key not in ("status", "error", "error_type")}
    result.update({
        "flight_number": row["flight_number"],
        "route": f"{row['origin_code']}-{row['destination_code']}",
        "limitations": LIMITATIONS_TEXT,
    })
    return result


@router.post("/api/analysis/delay-estimates")
def post_delay_estimates(
    request: DelayEstimatesRequest,
    current_user: dict = Depends(get_current_user),
):
    if not model_available():
        raise HTTPException(status_code=503, detail="The delay model is unavailable")
    result = run_analysis(request.flight_numbers)
    result["limitations"] = LIMITATIONS_TEXT
    return result
