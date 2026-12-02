# Resource Agent Integration

## Architecture
The Resource Agent consumes `state["analysis_result"]["resource_context"]` and reads existing
authorized local records. It is inserted after the Analysis Agent and before Planning in
LangGraph. It does not make Cirium, OpenSky, weather, Gemini, or other provider requests.

- `app/agents/resource_schemas.py`: typed Pydantic result schemas.
- `app/agents/resource_tools.py`: read-only gate, staff, shift, allocation, and permission data access.
- `app/agents/resource_forecasting.py`: deterministic UTC time-bucket demand forecasts.
- `app/agents/resource_optimizer.py`: interval filtering and deterministic gate candidate ranking.
- `app/agents/resource_agent.py`: authoritative resource assessment and recommendation generation.
- `app/api/resource.py`: authenticated read-only assessment API.

## Workflow
`START -> Gate Availability -> Research -> Rule Engine -> Analysis -> Resource Agent -> Planning -> Decision -> END`

The Resource Agent stores `resource_result` in LangGraph state and workflow JSON persistence.
Missing or failed resource evidence remains explicit. Saved workflows are backward compatible
and do not rerun providers.

## Assessment rules
- Gate assignment records are occupancy/conflict evidence, not an authoritative inventory.
  No verified gate inventory source is currently integrated, so alternatives remain unknown
  rather than being inferred from historical assignments.
- Gate overlap uses `[start, end)` intervals and timezone-aware flight timestamps where available.
- Potential occupancy uses a documented 60-minute assumption, not an actual turnaround interval.
- Static airport infrastructure is merged with local manual runway records. Each known runway
  identifier is shown individually; a static identifier or dataset `closed` flag is never
  interpreted as current runway availability. Without a manual status, the runway remains
  `UNKNOWN`; manual reports are advisory, unverified, and stale after 30 minutes.
  An unverified manual unavailable report is not promoted to a confirmed conflict or shortage.
- Staff coverage is airport-scoped and qualification requirements are reported only when records exist.
- Permission status is read from existing permission requests; it does not grant permission.
- Forecast horizons support 30, 60, 120, and 240 minutes with 30/60/120/240-minute buckets.
- Forecasts preserve the source snapshot freshness metadata and are labeled retrospective when
  based on stale evidence. Coverage distinguishes received, assessed, excluded, duplicate, and
  unprocessed flight instances; repeated flight numbers do not collapse distinct instances.
- When gate, runway, or staff evidence is missing or stale, the Resource Agent emits a low-risk
  evidence-gap advisory asking for authorized verification. It does not infer a shortage or
  resource availability.
- The deterministic optimizer filters only candidate gates supplied as inventory against
  recorded overlaps; it does not infer aircraft compatibility, shift coverage, or permission
  from missing records. Existing gates may be preferred as a soft objective; no assignment
  is executed.

## API
`POST /api/resources/assessment`

Example request:
```json
{"airport_code":"JFK","flight_numbers":[],"horizon_minutes":240,"bucket_minutes":60}
```

Authentication is required. The response is a `ResourceAgentResult` JSON object.

The Decision Agent reads the persisted airport-board snapshot in snapshot-only mode, so an
airport-wide decision analysis does not refresh Cirium. The default Analysis snapshot limit is
500 flights (`AOCE_ANALYSIS_MAX_AIRPORT_FLIGHTS`, maximum 10,000); Decision diagnostics report
the received, assessed, excluded, duplicate, and unprocessed counts, plus distinct flight-number
coverage. Snapshot fingerprints include all stored rows. Stale or unverifiable evidence blocks
administrator approval at the backend; rejection remains available and proposals are not
automatically executed.

## Safety
The system never reserves gates, reassigns gates or staff, changes runway status, grants
permissions, or issues operational clearances. Unknown, stale, and missing evidence is not
interpreted as availability.

## Testing
Use `backend\venv\Scripts\python.exe` and set `AOCE_DB_PATH` to a disposable SQLite database.
Do not run live provider scripts or operational migration commands.
