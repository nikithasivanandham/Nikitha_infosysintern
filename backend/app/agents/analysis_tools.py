import logging

from app.analysis_agent.agent import run_analysis_agent
from app.analysis_agent.schemas import FlightPredictionInput
from app.delay_model.config import missing_model_files

log = logging.getLogger("analysis_tools")


def model_available() -> bool:
    return not missing_model_files()


def run_delay_tool(flight: dict, label: str = "") -> dict:
    missing = missing_model_files()
    if missing:
        message = "Delay model is unavailable. Missing files: " + ", ".join(missing)
        log.warning("delay tool [%s]: %s", label, message)
        return {"status": "failed", "error": message, "error_type": "model_unavailable"}
    try:
        input_fields = FlightPredictionInput.model_fields
        model_input = {
            key: value for key, value in flight.items() if key in input_fields
        }
        if label:
            model_input["flight_number"] = label
        result = run_analysis_agent([model_input])
        predictions = result.get("predictions")
        if not isinstance(predictions, list) or len(predictions) != 1:
            raise ValueError("Analysis Agent did not return exactly one prediction.")
        return {
            "status": "ok",
            "error": None,
            "error_type": None,
            **predictions[0],
        }
    except FileNotFoundError as exc:
        log.warning("delay tool [%s]: model unavailable: %s", label, exc)
        return {"status": "failed", "error": str(exc), "error_type": "model_unavailable"}
    except Exception as exc:
        log.exception("delay tool [%s]: unexpected inference failure", label)
        return {"status": "failed", "error": f"Prediction failed: {exc}", "error_type": "prediction_failed"}
