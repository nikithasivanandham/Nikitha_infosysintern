from datetime import datetime, timedelta, timezone

from app.agents.resource_forecasting import forecast_resource_demand
from app.agents.resource_optimizer import optimize_gate_candidates
from app.agents.resource_schemas import ResourceAgentResult


def test_forecast_separates_arrivals_and_departures():
    now = datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)
    flights = [
        {"flight_instance_id": "A1", "direction": "arrival", "scheduled_arrival": "2026-11-26T09:20:00+00:00"},
        {"flight_instance_id": "D1", "direction": "departure", "scheduled_departure": "2026-11-26T09:45:00+00:00"},
    ]
    result = forecast_resource_demand(flights, "JFK", now=now, horizon_minutes=60, bucket_minutes=60)
    assert len(result) == 1
    assert result[0].arrival_count == 1
    assert result[0].departure_count == 1
    assert result[0].gate_demand == 2


def test_forecast_deduplicates_same_instance():
    now = datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)
    flights = [
        {"flight_instance_id": "A1", "direction": "arrival", "scheduled_arrival": "2026-11-26T09:20:00+00:00"},
        {"flight_instance_id": "A1", "direction": "arrival", "scheduled_arrival": "2026-11-26T09:20:00+00:00"},
    ]
    result = forecast_resource_demand(flights, "JFK", now=now, horizon_minutes=60, bucket_minutes=60)
    assert result[0].arrival_count == 1


def test_forecast_preserves_stale_snapshot_provenance():
    now = datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)
    forecast = forecast_resource_demand(
        [{"flight_instance_id": "A1", "direction": "arrival"}],
        "JFK",
        now=now,
        horizon_minutes=60,
        bucket_minutes=60,
        source_freshness={
            "snapshot_status": "STALE_CACHED",
            "stale": True,
            "provider_retrieved_at": "2026-11-25T09:00:00+00:00",
        },
    )

    assert forecast[0].source_freshness["snapshot_status"] == "STALE_CACHED"
    assert forecast[0].source_freshness["stale"] is True


def test_forecast_supports_configured_horizons():
    now = datetime(2026, 11, 26, 9, 0, tzinfo=timezone.utc)
    flights = [
        {"flight_instance_id": "A1", "direction": "arrival", "scheduled_arrival": "2026-11-26T09:20:00+00:00"},
    ]
    for horizon in (30, 60, 120, 240):
        result = forecast_resource_demand(
            flights,
            "JFK",
            now=now,
            horizon_minutes=horizon,
            bucket_minutes=60,
        )
        assert result[-1].bucket_end == (now + timedelta(minutes=horizon)).isoformat()
        assert all(item.horizon_minutes == horizon for item in result)


def test_optimizer_rejects_recorded_gate_overlap():
    records = [{"flight_number": "AA100", "gate_id": "A1", "start_minute": 540, "end_minute": 620}]
    result = optimize_gate_candidates(
        "JFK", "AA200", "A1", ["A1", "A2"], records,
        start_minute=560, end_minute=620,
    )
    assert result.optimization_status == "FEASIBLE"
    assert result.recommended_candidate in {"A1", "A2"}
    assert all(candidate["candidate"] != "A1" for candidate in result.feasible_candidates)


def test_gate_assignment_records_do_not_establish_verified_inventory():
    from app.agents.resource_tools import get_gate_inventory
    from unittest.mock import patch

    records = [{"airport_code": "JFK", "flight_number": "AA101", "gate_id": "G12"}]
    with patch("app.agents.resource_tools.get_gate_records", return_value=records):
        assert get_gate_inventory("JFK") == []


def test_resource_result_json_is_complete():
    result = ResourceAgentResult(
        airport_code="DEL",
        assessment_timestamp="2026-11-26T09:00:00+00:00",
        assessment_status="partial",
    )
    payload = result.model_dump(mode="json")
    assert payload["airport_code"] == "DEL"
    assert payload["assessment_status"] == "partial"


def test_cirium_only_settings_disable_opensky_tracking():
    from app.research_agent.config import settings

    assert settings.FLIGHT_PROVIDER == "cirium"
    assert settings.FLIGHT_OPERATIONAL_PROVIDER == "cirium"
    assert settings.FLIGHT_TRACKING_PROVIDER == "none"


def test_synthetic_airport_board_flights_reach_resource_without_analysis_findings(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    from app.api import resource as resource_api
    from app.agents import analysis_agent
    from app.agents import resource_agent
    from app.core.dependencies import get_current_user
    from app.research_agent.config import settings

    monkeypatch.setattr(settings, "DATA_MODE", "synthetic")
    app = FastAPI()
    app.include_router(resource_api.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "test-operator",
        "role": "operator",
    }

    with (
        patch.object(
            analysis_agent,
            "map_flight_row",
            return_value={
                "ok": False,
                "notes": [],
                "error": "Unsupported model route.",
                "error_type": "unsupported_route",
            },
        ) as mapper,
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent, "get_airport_runways", return_value=[]),
        TestClient(app) as client,
    ):
        response = client.post(
            "/api/resources/assessment",
            json={
                "airport_code": "JFK",
                "horizon_minutes": 240,
                "flight_numbers": ["AA101"],
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["data_mode"] == "synthetic"
    assert payload["flight_coverage"]["available"] == 1
    assert payload["flight_coverage"]["records_received"] == 1
    assert payload["flight_coverage"]["assessed"] == 1
    assert payload["data_freshness"]["snapshot_status"] in {"SYNTHETIC", "SYNTHETIC_CACHED"}
    assert payload["gate_assessments"][0]["flight_number"] == "AA101"
    assert payload["gate_assessments"][0]["assigned_gate"] == "G12"
    assert payload["gate_assessments"][0]["status"] == "UNKNOWN"
    assert payload["gate_assessments"][0]["alternative_candidates"] == []
    assert payload["runway_assessments"][0]["status"] == "UNKNOWN"
    assert payload["staff_assessments"][0]["status"] == "UNKNOWN"
    assert any(
        item["recommendation_id"].startswith("evidence-gap-")
        for item in payload["advisory_recommendations"]
    )
    mapper.assert_not_called()


def test_live_resource_assessment_uses_only_live_persisted_snapshot(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import resource as resource_api
    from app.agents import analysis_agent
    from app.agents import resource_agent
    from app.core.dependencies import get_current_user
    from app.research_agent.config import settings
    from datetime import datetime, timezone
    from unittest.mock import patch

    source_id = "live-cirium-source"
    retrieved = datetime.now(timezone.utc).isoformat()
    source = {
        "source_id": source_id,
        "provider": "cirium",
        "data_type": "live",
        "retrieved_at": retrieved,
        "source_url": "https://api.sky.cirium.com/v2/flight-status/arrival-airport/JFK",
    }
    row = {
        "flight_id": "cirium-123",
        "direction": "arrival",
        "source_id": source_id,
        "field_sources": {
            "operational_data.flight_number": {
                "provider": "cirium",
                "source_id": source_id,
            },
            "operational_data.scheduled_arrival": {
                "provider": "cirium",
                "source_id": source_id,
            },
            "operational_data.status": {
                "provider": "cirium",
                "source_id": source_id,
            },
        },
        "operational_data": {
            "flight_number": "AA101",
            "origin_airport": "LAX",
            "destination_airport": "JFK",
            "scheduled_arrival": "2026-11-27T09:10:00+00:00",
            "status": "landed",
            "arrival_gate": "G12",
        },
    }
    snapshot = {
        "rows": [row],
        "sources": [source],
        "provider_age_seconds": 1,
        "provider_retrieved_at": retrieved,
        "cache_timestamp": retrieved,
    }
    monkeypatch.setattr(settings, "DATA_MODE", "live")
    app = FastAPI()
    app.include_router(resource_api.router)
    app.dependency_overrides[get_current_user] = lambda: {
        "user_id": "test-operator",
        "role": "operator",
    }
    with (
        patch.object(resource_api, "load_cirium_snapshot", return_value=snapshot),
        patch.object(resource_api, "airport_timezone", return_value="America/New_York"),
        patch.object(resource_api, "get_airport_board_snapshot") as synthetic_board,
        patch.object(
            analysis_agent,
            "map_flight_row",
            return_value={
                "ok": False,
                "notes": [],
                "error": "Unsupported model route.",
                "error_type": "unsupported_route",
            },
        ) as mapper,
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={
                "staff": [{
                    "staff_id": "STAFF_JFK_001",
                    "full_name": "Recorded Staff Name",
                    "role": "Ground Operations",
                    "employment_status": "active",
                    "created_at": "2026-11-01 10:00:00",
                    "airport_code": "JFK",
                }],
                "shifts": [],
                "allocations": [{
                    "staff_id": "STAFF_JFK_001",
                    "airport_code": "JFK",
                    "full_name": "Recorded Staff Name",
                    "task_name": "Ramp coordination",
                    "assignment_date": "2026-11-27",
                    "start_minute": 600,
                    "end_minute": 660,
                }],
            },
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent, "get_airport_runways", return_value=[]),
        TestClient(app) as client,
    ):
        response = client.post(
            "/api/resources/assessment",
            json={"airport_code": "JFK", "horizon_minutes": 240},
        )

    synthetic_board.assert_not_called()
    assert response.status_code == 200
    payload = response.json()
    assert payload["data_mode"] == "live"
    assert payload["flight_coverage"]["available"] == 1
    assert payload["flight_coverage"]["records_received"] == 1
    assert payload["flight_coverage"]["assessed"] == 1
    assert payload["data_freshness"]["snapshot_status"] == "FRESH_CACHED"
    assert payload["data_freshness"]["cache_ttl_seconds"] == settings.CIRIUM_CACHE_TTL_SECONDS
    assert payload["airport_timezone"] == "America/New_York"
    assert payload["airport_timezone_error"] is None
    assert len(payload["snapshot_fingerprint"]) == 64
    assert payload["staff_name_mapping_version"] == 1
    gate_assessment = payload["gate_assessments"][0]
    assert gate_assessment["flight_instance_id"] == "cirium-123"
    assert gate_assessment["flight_number"] == "AA101"
    assert gate_assessment["direction"] == "arrival"
    assert gate_assessment["flight_status"] == "landed"
    assert gate_assessment["scheduled_movement_timestamp"] == "2026-11-27T09:10:00+00:00"
    assert gate_assessment["provenance"]["source_id"] == source_id
    assert gate_assessment["assigned_gate"] == "G12"
    assert gate_assessment["status"] == "UNKNOWN"
    staff_assessment = payload["staff_assessments"][0]
    assert staff_assessment["staff_id"] == "STAFF_JFK_001"
    assert staff_assessment["full_name"] == "Recorded Staff Name"
    assert staff_assessment["airport_code"] == "JFK"
    assert staff_assessment["allocations"][0]["task_name"] == "Ramp coordination"
    assert staff_assessment["allocations"][0]["airport_code"] == "JFK"
    mapper.assert_not_called()


def test_synthetic_assessment_rejects_live_snapshot_provenance(monkeypatch):
    from app.api import resource as resource_api
    from app.research_agent.config import settings
    from fastapi import HTTPException
    from unittest.mock import patch

    monkeypatch.setattr(settings, "DATA_MODE", "synthetic")
    with patch.object(
        resource_api,
        "get_airport_board_snapshot",
        return_value={
            "data_mode": "synthetic",
            "rows": [],
            "sources": [{
                "source_id": "live-id",
                "provider": "cirium",
                "data_type": "live",
            }],
        },
    ):
        try:
            resource_api._snapshot_for_resource_assessment("JFK")
        except HTTPException as error:
            assert error.status_code == 503
        else:
            raise AssertionError("Mismatched provider provenance must be rejected.")


def test_resource_agent_reports_all_307_instances_and_keeps_flight_numbers_distinct(monkeypatch):
    from unittest.mock import patch
    from app.agents import resource_agent

    source_id = "live-jfk-snapshot"
    flights = []
    for index in range(307):
        flights.append({
            "airport_code": "JFK",
            "flight_instance_id": f"INSTANCE{index:04d}",
            "flight_number": "AA101" if index < 2 else f"AA{1000 + index}",
            "direction": "arrival",
            "source_provenance": {
                "source_id": source_id,
                "provider": "cirium",
                "data_type": "live",
            },
        })
    analysis_result = {
        "resource_context": {
            "airport_code": "JFK",
            "analysis_timestamp": "2026-11-26T09:00:00+00:00",
            "data_source": "cirium",
            "snapshot_status": "FRESH_CACHED",
            "data_freshness": {"stale": False},
            "source_provenance": [{
                "source_id": source_id,
                "provider": "cirium",
                "data_type": "live",
            }],
            "flight_instances": flights,
        },
        "airport_summary": {
            "total_flight_instances_received": 307,
            "flights_assessed": 307,
            "duplicates_removed": 0,
            "malformed_rows": 0,
            "not_processed": 0,
        },
    }

    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}) as permissions,
        patch.object(resource_agent, "get_airport_runways", return_value=[]),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(resource_agent.airport_lookup, "airport_runways", return_value=[]),
    ):
        result = resource_agent.run_resource_agent(
            airport="JFK",
            analysis_result=analysis_result,
            research_result={"data_mode": "live"},
        )

    assert result.flight_coverage["records_received"] == 307
    assert result.flight_coverage["assessed"] == 307
    assert result.flight_coverage["excluded"] == 0
    assert result.flight_coverage["unprocessed"] == 0
    assert result.flight_coverage["flight_instances_assessed"] == 307
    assert result.flight_coverage["flight_numbers_assessed"] == 306
    assert len(result.gate_assessments) == 307
    permissions.assert_called_once()


def test_resource_agent_scopes_456_status_counts_and_preserves_stale_snapshot_identity():
    from unittest.mock import patch
    from app.agents import resource_agent

    source_id = "live-del-snapshot"
    flights = [
        {
            "airport_code": "DEL",
            "flight_instance_id": f"DEL-INSTANCE-{index:04d}",
            "flight_number": "SG9613" if index == 0 else f"AI{1000 + index}",
            "direction": "arrival",
            "source_provenance": {
                "source_id": source_id,
                "provider": "cirium",
                "data_type": "live",
            },
        }
        for index in range(456)
    ]
    analysis_result = {
        "resource_context": {
            "airport_code": "DEL",
            "analysis_timestamp": "2026-11-27T09:00:00+00:00",
            "snapshot_fingerprint": "f" * 64,
            "data_source": "cirium",
            "snapshot_status": "STALE_CACHED",
            "data_freshness": {
                "stale": True,
                "snapshot_status": "STALE_CACHED",
                "provider_retrieved_at": "2026-11-26T09:00:00+00:00",
            },
            "source_provenance": [{
                "source_id": source_id,
                "provider": "cirium",
                "data_type": "live",
            }],
            "flight_instances": flights,
        },
        "airport_summary": {
            "total_flight_instances_received": 456,
            "flights_assessed": 456,
            "duplicates_removed": 0,
            "malformed_rows": 0,
            "not_processed": 0,
        },
    }

    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent, "get_airport_runways", return_value=[]),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(resource_agent.airport_lookup, "airport_runways", return_value=[]),
    ):
        result = resource_agent.run_resource_agent(
            airport="DEL",
            analysis_result=analysis_result,
            research_result={
                "data_mode": "live",
                "affected_flight_matches": [{"flight_number": "SG9613"}],
            },
        )

    assert result.flight_coverage["available"] == 456
    assert result.flight_coverage["records_received"] == 456
    assert result.flight_coverage["unprocessed"] == 0
    assert result.snapshot_fingerprint == "f" * 64
    assert result.data_freshness["snapshot_status"] == "STALE_CACHED"
    assert result.data_freshness["stale"] is True
    assert result.resource_summary["airport_wide"]["gate"]["unknown"] == 456
    assert result.resource_summary["airport_wide"]["gate_assignment"]["missing"] == 456
    assert result.resource_summary["airport_wide"]["permission"]["missing"] == 456
    assert result.resource_summary["affected_flights"]["SG9613"]["gate"]["unknown"] == 1
    assert result.resource_summary["affected_flights"]["SG9613"]["gate_assignment"]["missing"] == 1
    assert result.resource_summary["affected_flights"]["SG9613"]["permission"]["missing"] == 1
    assert len(result.gate_assessments) == 456
    assert len(result.permission_assessments) == 456
    assert result.permission_assessments[0].flight_number == "SG9613"


def test_latest_permission_records_are_loaded_in_one_ordered_batch():
    from unittest.mock import Mock, patch
    from app.agents import resource_tools

    connection = Mock()
    connection.execute.return_value.fetchall.return_value = [
        {"flight_number": "AA101", "status": "approved", "id": 2},
        {"flight_number": "AA101", "status": "pending", "id": 1},
        {"flight_number": "AA102", "status": "rejected", "id": 3},
    ]
    with patch.object(resource_tools, "get_db_connection", return_value=connection):
        records = resource_tools.get_latest_permission_records(
            ["AA101", "AA101", "AA102"]
        )

    assert records == {
        "AA101": {"flight_number": "AA101", "status": "approved", "id": 2},
        "AA102": {"flight_number": "AA102", "status": "rejected", "id": 3},
    }
    connection.execute.assert_called_once()


def test_static_runway_identifiers_remain_unknown_and_merge_manual_status():
    from datetime import datetime, timezone
    from unittest.mock import patch
    from app.agents import resource_agent

    static_runways = [
        {"code": "04L/22R", "listed_closed": False},
        {"code": "04R/22L", "listed_closed": False},
        {"code": "13L/31R", "listed_closed": False},
        {"code": "13R/31L", "listed_closed": False},
    ]
    manual = {
        "airport_code": "JFK",
        "runway_code": "04L/22R",
        "status": "AVAILABLE",
        "reason": "Manual report",
        "updated_by": "test-operator",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(
            resource_agent.airport_lookup,
            "airport_runways",
            return_value=static_runways,
        ),
        patch.object(resource_agent, "get_airport_runways", return_value=[]),
    ):
        without_manual = resource_agent.run_resource_agent(
            airport="JFK",
            research_result={"data_mode": "live"},
        )

    assert {item.runway_code for item in without_manual.runway_assessments} == {
        "04L/22R", "04R/22L", "13L/31R", "13R/31L"
    }
    assert all(item.status == "UNKNOWN" for item in without_manual.runway_assessments)
    assert all(not item.verified for item in without_manual.runway_assessments)
    assert without_manual.shortages == []

    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(
            resource_agent.airport_lookup,
            "airport_runways",
            return_value=static_runways,
        ),
        patch.object(resource_agent, "get_airport_runways", return_value=[manual]),
    ):
        with_manual = resource_agent.run_resource_agent(
            airport="JFK",
            research_result={"data_mode": "live"},
        )

    by_code = {item.runway_code: item for item in with_manual.runway_assessments}
    assert by_code["04L/22R"].status == "AVAILABLE"
    assert by_code["04L/22R"].verified is False
    assert all(
        by_code[code].status == "UNKNOWN"
        for code in {"04R/22L", "13L/31R", "13R/31L"}
    )
    assert all(item.verified is False for item in by_code.values())

    manual["status"] = "UNAVAILABLE"
    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(
            resource_agent.airport_lookup,
            "airport_runways",
            return_value=static_runways,
        ),
        patch.object(resource_agent, "get_airport_runways", return_value=[manual]),
    ):
        manual_unavailable = resource_agent.run_resource_agent(
            airport="JFK",
            research_result={"data_mode": "live"},
        )

    assert by_code["04L/22R"].status == "AVAILABLE"
    assert by_code["04L/22R"].verified is False
    assert {item.runway_code: item for item in manual_unavailable.runway_assessments}[
        "04L/22R"
    ].status == "UNAVAILABLE"
    assert manual_unavailable.shortages == []
    assert not any(item.resource_type == "runway" for item in manual_unavailable.conflicts)


def test_snapshot_resource_normalizer_uses_only_local_direction_gate():
    from app.agents.analysis_agent import _snapshot_resource_instance

    snapshot = {"snapshot_status": "FRESH_CACHED"}
    for direction, expected_gate in (("arrival", "A12"), ("departure", "D24")):
        instance = _snapshot_resource_instance(
            {
                "flight_id": f"flight-{direction}",
                "direction": direction,
                "operational_data": {
                    "arrival_gate": "A12",
                    "departure_gate": "D24",
                },
            },
            airport="XYZ",
            snapshot=snapshot,
            source_map={},
        )
        assert instance.airport_code == "XYZ"
        assert instance.gate == expected_gate

    arrival_without_local_gate = _snapshot_resource_instance(
        {
            "direction": "arrival",
            "operational_data": {"departure_gate": "D24"},
        },
        airport="XYZ",
        snapshot=snapshot,
        source_map={},
    )
    departure_without_local_gate = _snapshot_resource_instance(
        {
            "direction": "departure",
            "operational_data": {"arrival_gate": "A12"},
        },
        airport="XYZ",
        snapshot=snapshot,
        source_map={},
    )
    assert arrival_without_local_gate.gate is None
    assert departure_without_local_gate.gate is None


def test_resource_gate_assessments_include_direction_time_and_provenance():
    from datetime import datetime, timezone
    from unittest.mock import patch
    from app.agents.analysis_schemas import AnalysisFlightInstance, AnalysisResourceContext
    from app.agents import resource_agent

    now = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
    retrieved_at = now.isoformat()
    source = {
        "source_id": "source-xyz",
        "provider": "cirium",
        "data_type": "live",
        "retrieved_at": retrieved_at,
    }
    context = AnalysisResourceContext(
        airport_code="XYZ",
        analysis_timestamp=retrieved_at,
        source_provenance=[source],
        flight_instances=[
            AnalysisFlightInstance(
                airport_code="XYZ",
                flight_instance_id="arrival-1",
                flight_number="101",
                airline_code="XY",
                direction="arrival",
                flight_status="landed",
                scheduled_arrival="2026-11-27T09:10:00+00:00",
                actual_arrival="2026-11-27T09:15:00+00:00",
                gate="A12",
                source_provenance={**source},
            ),
            AnalysisFlightInstance(
                airport_code="XYZ",
                flight_instance_id="departure-1",
                flight_number="XY202",
                direction="departure",
                flight_status="scheduled",
                scheduled_departure="2026-11-27T09:20:00+00:00",
                gate=" ",
                source_provenance={**source},
            ),
        ],
    )
    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent, "get_airport_runways", return_value=[]),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(resource_agent.airport_lookup, "airport_runways", return_value=[]),
    ):
        result = resource_agent.run_resource_agent(
            airport="XYZ",
            analysis_result={
                "resource_context": context,
                "airport_summary": {"total_flight_instances_received": 2},
            },
            research_result={"data_mode": "live"},
            now=now,
        )

    by_id = {gate.flight_instance_id: gate for gate in result.gate_assessments}
    assert by_id["arrival-1"].direction == "arrival"
    assert by_id["arrival-1"].assigned_gate == "A12"
    assert by_id["arrival-1"].flight_number == "101"
    assert by_id["arrival-1"].airline_code == "XY"
    assert by_id["arrival-1"].flight_status == "landed"
    assert by_id["arrival-1"].scheduled_movement_timestamp == "2026-11-27T09:10:00+00:00"
    assert by_id["arrival-1"].movement_time_type == "actual"
    assert by_id["arrival-1"].movement_timestamp == "2026-11-27T09:15:00+00:00"
    assert by_id["arrival-1"].provenance["provider"] == "cirium"
    assert by_id["departure-1"].direction == "departure"
    assert by_id["departure-1"].flight_status == "scheduled"
    assert by_id["departure-1"].scheduled_movement_timestamp == "2026-11-27T09:20:00+00:00"
    assert by_id["departure-1"].assigned_gate is None
    assert by_id["departure-1"].movement_time_type == "scheduled"
    assert by_id["departure-1"].provenance["source_id"] == "source-xyz"
    peak_recommendation = next(
        item for item in result.advisory_recommendations
        if item.recommendation_id.startswith("movement-demand-review-")
    )
    assert "1 arrivals, 1 departures" in peak_recommendation.issue_description
    assert "not establish resource capacity" in peak_recommendation.operational_implication


def test_unknown_manual_runway_test_reason_is_not_exposed_as_status():
    from unittest.mock import patch
    from app.agents import resource_agent

    manual = {
        "airport_code": "XYZ",
        "runway_code": "09/27",
        "status": "UNKNOWN",
        "reason": "Integration test - official runway status unavailable.",
        "updated_by": "test-operator",
        "updated_at": "2026-11-27T00:00:00+00:00",
    }
    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [], "shifts": [], "allocations": []},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent, "get_airport_runways", return_value=[manual]),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(
            resource_agent.airport_lookup,
            "airport_runways",
            return_value=[{"code": "09/27"}],
        ),
    ):
        result = resource_agent.run_resource_agent(
            airport="XYZ",
            research_result={"data_mode": "live"},
        )

    runway = next(item for item in result.runway_assessments if item.runway_code == "09/27")
    assert runway.infrastructure_listed is True
    assert runway.status == "UNKNOWN"
    assert runway.verified is False
    assert runway.reason == "Manual report does not verify operational status."
    assert any(item.source_type == "static_infrastructure" for item in runway.evidence)
    assert any(item.source_type == "manual_user_report" for item in runway.evidence)


def test_staff_evidence_includes_airport_scoped_names_and_tasks_without_claiming_availability():
    from unittest.mock import patch
    from app.agents import resource_agent

    staff_record = {
        "staff_id": "STAFF_A",
        "full_name": None,
        "role": "Ground Operations",
        "employment_status": "active",
        "created_at": "2026-11-01 10:00:00",
        "airport_code": "XYZ",
    }
    shift_record = {
        "staff_id": "STAFF_A",
        "shift_date": "2026-11-05",
        "start_minute": 540,
        "end_minute": 1020,
    }
    allocations = [
        {
            "staff_id": "STAFF_A",
            "airport_code": "XYZ",
            "full_name": "Alex Rivera",
            "task_name": "Ramp coordination",
            "assignment_date": "2026-11-05",
            "start_minute": 600,
            "end_minute": 660,
        },
        {
            "staff_id": "STAFF_A",
            "airport_code": "ABC",
            "full_name": "Wrong airport name",
            "task_name": "Other airport task",
            "assignment_date": "2026-11-06",
            "start_minute": 600,
            "end_minute": 660,
        },
    ]
    with (
        patch.object(resource_agent, "get_gate_records", return_value=[]),
        patch.object(resource_agent, "get_gate_inventory", return_value=[]),
        patch.object(
            resource_agent,
            "get_staff_resource_records",
            return_value={"staff": [staff_record], "shifts": [shift_record], "allocations": allocations},
        ),
        patch.object(resource_agent, "get_latest_permission_records", return_value={}),
        patch.object(resource_agent, "get_airport_runways", return_value=[]),
        patch.object(resource_agent.airport_lookup, "get_airport", return_value=object()),
        patch.object(resource_agent.airport_lookup, "airport_runways", return_value=[]),
    ):
        result = resource_agent.run_resource_agent(
            airport="XYZ",
            research_result={"data_mode": "live"},
        )

    member = result.staff_assessments[0]
    assert member.staff_id == "STAFF_A"
    assert member.full_name == "Alex Rivera"
    assert member.role == "Ground Operations"
    assert member.allocations == [{
        "airport_code": "XYZ",
        "task_name": "Ramp coordination",
        "assignment_date": "2026-11-05",
        "start_minute": 600,
        "end_minute": 660,
    }]
    assert member.status == "NOT_EVALUATED"
    assert member.verified is False
    assert member.shift_coverage[0]["shift_date"] == "2026-11-05"
    assert member.evidence[0].source_type == "local_operational_database"
    assert member.evidence[0].fresh is None
    assert member.evidence[0].provenance["record_created_at"] == "2026-11-01 10:00:00"
    assert any(item.recommendation_id.startswith("staff-verification-") for item in result.advisory_recommendations)


def test_staff_readers_accept_supported_four_letter_airport_codes():
    from unittest.mock import Mock, patch
    from app.database import staff_management, staff_shift_management

    connection = Mock()
    connection.execute.return_value.fetchall.return_value = []
    with (
        patch.object(staff_management, "get_db_connection", return_value=connection),
        patch.object(staff_shift_management, "get_db_connection", return_value=connection),
    ):
        assert staff_management.get_all_staff("EGLL") == []
        assert staff_shift_management.get_all_staff_shifts("EGLL") == []


def test_resource_snapshot_fingerprint_tracks_all_snapshot_rows():
    from app.api.resource import _snapshot_fingerprint

    snapshot = {
        "data_mode": "live",
        "provider_retrieved_at": "2026-11-27T00:00:00+00:00",
        "sources": [{"source_id": "s1", "provider": "cirium", "data_type": "live"}],
        "rows": [{
            "flight_id": "f1",
            "direction": "arrival",
            "operational_data": {"arrival_gate": "A1"},
        }],
    }
    original = _snapshot_fingerprint("XYZ", snapshot)
    assert _snapshot_fingerprint("XYZ", snapshot) == original
    snapshot["rows"][0]["operational_data"]["arrival_gate"] = "A2"
    assert _snapshot_fingerprint("XYZ", snapshot) != original
