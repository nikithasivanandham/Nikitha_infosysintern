# Research Agent integration

## What changed
- The standalone Research Agent package is installed under `app/research_agent/`.
- Its internal imports use `app.research_agent.*` to avoid colliding with the main backend's `app` package.
- `POST /api/research/execute` exposes direct Research Agent execution.
- The existing airport LangGraph workflow now runs the Research Agent after operational rule evaluation and before the Planning Agent.
- Research evidence is passed into the Planning Agent as `operational_information.research_result`.

## Run
From the `backend` directory, install the backend requirements and start the existing application:

```bash
python -m pip install -r requirements.txt
uvicorn app.main:app --reload
```

## Direct API test
`POST http://127.0.0.1:8000/api/research/execute`

```json
{
  "airport_code": "DEL",
  "disruption_description": "Weather disruption due to fog and low visibility",
  "affected_flights": ["AIC123"],
  "research_requirements": [
    "current weather conditions, wind and visibility",
    "flight aircraft state and status"
  ],
  "data_mode": "synthetic"
}
```

## Configuration
Copy the variables in `.env.research-agent.example` into `backend/.env` as needed. Keep `DATA_MODE=synthetic` for a no-credential smoke test. Set `GOOGLE_API_KEY` only if Gemini synthesis is desired. OpenSky live mode requires its client credentials. Never commit `.env`.

## Safety
Research output is advisory evidence only. It does not issue ATC clearances, approve takeoff/landing, allocate runway slots, or control aircraft. Existing rule-engine and human-approval behaviour remains authoritative.

## Analysis Agent and Resource Agent contract
Airport-wide Decision Management reads the authorized airport-board result in `app.api.decisions._run_airport_analysis` and places it in workflow state as `decision_snapshot`. `app.agents.workflow.research_agent_node` forwards its normalized rows as `research_result["airport_snapshot"]`; `app.agents.workflow.analysis_agent_node` invokes `app.agents.analysis_agent.run_analysis`, storing the result as workflow state `analysis_result`. In per-flight workflow mode, `run_analysis` consumes a uniquely matched, field-attributed live Cirium record from `research_result["flights"]`; it does not fall back to the local flights table when a live Research Agent result was supplied but could not be verified.

The Resource Agent integration point is immediately after `analysis_agent_node`: consume `state["analysis_result"]["resource_context"]`. The output is serialized from `app.agents.analysis_schemas.AnalysisResourceContext`, whose exact fields are:

- `airport_code`, `analysis_timestamp`, `data_source`, `snapshot_status`
- `data_freshness: dict`, `source_provenance: list[dict]`, `missing_information: list[str]`
- `flight_instances: list[AnalysisFlightInstance]`

Each `AnalysisFlightInstance` has these fields: `airport_code`, `flight_instance_id`, `flight_number`, `direction`, `airline`, `airline_code`, `aircraft_registration`, `aircraft_type`, `origin`, `destination`, `scheduled_departure`, `scheduled_arrival`, `estimated_departure`, `estimated_arrival`, `actual_departure`, `actual_arrival`, `flight_status`, `gate`, `terminal`, `reported_delay_minutes`, `reported_departure_delay_minutes`, `reported_arrival_delay_minutes`, `predicted_delay_minutes`, `delay_probability`, `ml_risk`, `operational_risk`, `weather_context`, `gate_context`, `runway_context`, `staff_context`, `permission_context`, `data_freshness`, `source_provenance`, `feature_provenance`, `missing_information`, `ml_status`, `model_identifier`, `model_domain`, `model_provenance`, `model_limitations`, `explanation_method`, and `top_factors`.

Unsupported, missing-feature, unavailable, or failed predictions leave ML values unset while preserving operational evidence. The `analysis_result` is also persisted in `DecisionAnalysisReport.analysis_result` and is available on ordinary report retrieval; retrieval does not rerun inference. The Resource Agent should use this contract instead of querying Cirium or the flight database again.

## Validation
The integration was statically compiled with Python. Live provider execution and full integration tests require installing dependencies and running the backend in the project's own environment.
