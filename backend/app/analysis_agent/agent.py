from typing import Any

from app.analysis_agent.predictor import predict_flight
from app.analysis_agent.schemas import FlightPredictionInput


def run_analysis_agent(
    flights: list[FlightPredictionInput | dict[str, Any]],
) -> dict[str, Any]:
    predictions = []

    for flight_data in flights:
        flight = FlightPredictionInput.model_validate(flight_data)
        prediction = predict_flight(
            flight.model_dump(mode="json", exclude={"flight_number"})
        )
        predictions.append(
            {
                "flight_number": flight.flight_number,
                "origin": flight.origin,
                "dest": flight.dest,
                **prediction,
            }
        )

    return {
        "status": "success",
        "advisory_only": True,
        "predictions": predictions,
    }
