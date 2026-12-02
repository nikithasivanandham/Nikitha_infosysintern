from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from pydantic import ValidationError

from app.agents.action_schemas import ActionProposal
from app.agents import resource_capacity
from app.agents.safety_validator import validate_action
from app.api.action_approval import _workflow_capacity_assessments


@pytest.fixture
def capacity_database(tmp_path, monkeypatch):
    database_path = tmp_path / "resource-capacity.sqlite3"

    def connect():
        connection = sqlite3.connect(database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    monkeypatch.setattr(resource_capacity, "get_db_connection", connect)
    connection = connect()
    connection.execute(
        """
        CREATE TABLE audit_logs (
            id INTEGER PRIMARY KEY,
            user_id TEXT NOT NULL,
            action TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            resource_id TEXT,
            details TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    connection.commit()
    connection.close()
    resource_capacity.initialize_resource_capacity_tables()
    return connect


def _request(now, *, quantity=1, resource_id="G12", category="gate", compatibility=None):
    return resource_capacity.ResourceRequest(
        category=category,
        resource_id=resource_id,
        quantity=quantity,
        start_at=now + timedelta(hours=1),
        end_at=now + timedelta(hours=2),
        required_compatibility=compatibility or [],
    )


def _inventory(capacity=4, *, status="OPERATIONAL", verification="VERIFIED", compatibility=None):
    return resource_capacity.ResourceInventoryUpsert(
        airport_code="JFK",
        category="gate",
        resource_id="G12",
        total_capacity=capacity,
        operational_status=status,
        verification_status=verification,
        compatible_with=compatibility or [],
        evidence_source="authorized synthetic test fixture",
        synthetic=True,
    )


def _save_reservation(connect, now, *, quantity, status="RESERVED", overlaps=True):
    starts = now + (timedelta(minutes=90) if overlaps else timedelta(hours=3))
    ends = now + (timedelta(hours=3) if overlaps else timedelta(hours=4))
    connection = connect()
    connection.execute(
        """
        INSERT INTO resource_reservations (
            reservation_id, airport_code, category, resource_id, quantity,
            start_at, end_at, status, evidence_source, recorded_at
        ) VALUES (?, 'JFK', 'gate', 'G12', ?, ?, ?, ?, 'test fixture', ?)
        """,
        (
            f"reservation-{status}-{quantity}-{int(overlaps)}",
            quantity,
            starts.isoformat(),
            ends.isoformat(),
            status,
            now.isoformat(),
        ),
    )
    connection.commit()
    connection.close()


def test_capacity_exact_and_insufficient_requests_are_deterministic(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(4), "admin")
    now = datetime.now(timezone.utc)

    exact = resource_capacity.evaluate_resource_requests(
        "JFK", [_request(now, quantity=4)], now=now
    )[0]
    insufficient = resource_capacity.evaluate_resource_requests(
        "JFK", [_request(now, quantity=5)], now=now
    )[0]

    assert exact["status"] == "FEASIBLE"
    assert exact["total_capacity"] == 4
    assert exact["available_capacity"] == 4
    assert insufficient["status"] == "PARTIALLY_FEASIBLE"
    assert insufficient["available_capacity"] == 4
    assert insufficient["shortage_capacity"] == 1


def test_overlapping_occupied_and_reserved_capacity_reduce_availability(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(4), "admin")
    now = datetime.now(timezone.utc)
    _save_reservation(capacity_database, now, quantity=2, status="OCCUPIED")
    _save_reservation(capacity_database, now, quantity=1, status="RESERVED")

    result = resource_capacity.evaluate_resource_requests(
        "JFK", [_request(now, quantity=2)], now=now
    )[0]

    assert result["occupied_capacity"] == 2
    assert result["reserved_capacity"] == 1
    assert result["available_capacity"] == 1
    assert result["status"] == "PARTIALLY_FEASIBLE"


def test_fully_occupied_resource_is_infeasible(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(2), "admin")
    now = datetime.now(timezone.utc)
    _save_reservation(capacity_database, now, quantity=2, status="OCCUPIED")

    result = resource_capacity.evaluate_resource_requests(
        "JFK", [_request(now)], now=now
    )[0]

    assert result["occupied_capacity"] == 2
    assert result["available_capacity"] == 0
    assert result["status"] == "INFEASIBLE"


def test_non_overlapping_reservation_does_not_reduce_capacity(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(2), "admin")
    now = datetime.now(timezone.utc)
    _save_reservation(capacity_database, now, quantity=2, overlaps=False)

    result = resource_capacity.evaluate_resource_requests(
        "JFK", [_request(now, quantity=2)], now=now
    )[0]

    assert result["reserved_capacity"] == 0
    assert result["available_capacity"] == 2
    assert result["status"] == "FEASIBLE"


@pytest.mark.parametrize(
    ("capacity", "operational_status", "verification_status", "expected"),
    [
        (None, "OPERATIONAL", "UNKNOWN", "INSUFFICIENT_EVIDENCE"),
        (3, "UNKNOWN", "VERIFIED", "INSUFFICIENT_EVIDENCE"),
        (3, "UNAVAILABLE", "VERIFIED", "INFEASIBLE"),
    ],
)
def test_unknown_or_unavailable_inventory_fails_closed(
    capacity_database,
    capacity,
    operational_status,
    verification_status,
    expected,
):
    resource_capacity.upsert_resource_inventory(
        _inventory(capacity, status=operational_status, verification=verification_status),
        "admin",
    )
    now = datetime.now(timezone.utc)

    result = resource_capacity.evaluate_resource_requests(
        "JFK", [_request(now)], now=now
    )[0]

    assert result["status"] == expected
    if expected == "INSUFFICIENT_EVIDENCE" and capacity is None:
        assert result["available_capacity"] is None
    if expected == "INFEASIBLE":
        assert result["available_capacity"] == 0


def test_stale_evidence_and_airport_mismatch_are_not_feasible(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(3), "admin")
    now = datetime.now(timezone.utc)
    connection = capacity_database()
    connection.execute(
        "UPDATE resource_inventory SET recorded_at = ? WHERE airport_code = 'JFK'",
        ((now - timedelta(hours=2)).isoformat(),),
    )
    connection.commit()
    connection.close()

    stale = resource_capacity.evaluate_resource_requests(
        "JFK", [_request(now)], now=now
    )[0]
    mismatch = resource_capacity.evaluate_resource_requests(
        "LAX", [_request(now)], now=now
    )[0]

    assert stale["status"] == "INSUFFICIENT_EVIDENCE"
    assert stale["freshness"] == "stale"
    assert mismatch["status"] == "INFEASIBLE"
    assert "belongs to airport JFK" in mismatch["reasons"][0]


def test_simultaneous_requests_share_capacity_without_reserving(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(3), "admin")
    now = datetime.now(timezone.utc)
    requests = [_request(now, quantity=2), _request(now, quantity=2)]

    results = resource_capacity.evaluate_resource_requests("JFK", requests, now=now)

    assert [item["status"] for item in results] == ["FEASIBLE", "PARTIALLY_FEASIBLE"]
    assert results[1]["simultaneous_prior_request_capacity"] == 2
    assert results[1]["available_capacity"] == 3

    repeated = resource_capacity.evaluate_resource_requests("JFK", requests, now=now)
    assert repeated == results


def test_request_validation_and_compatibility_are_enforced(capacity_database):
    with pytest.raises(ValidationError):
        now = datetime.now(timezone.utc)
        _request(now, quantity=0)
    with pytest.raises(ValidationError):
        resource_capacity.ResourceRequest(
            category="gate",
            resource_id="G12",
            quantity=1,
            start_at=now.replace(tzinfo=None),
            end_at=now + timedelta(hours=1),
        )

    resource_capacity.upsert_resource_inventory(
        _inventory(2, compatibility=["wide-body"]), "admin"
    )
    now = datetime.now(timezone.utc)
    result = resource_capacity.evaluate_resource_requests(
        "JFK",
        [_request(now, compatibility=["narrow-body"])],
        now=now,
    )[0]
    assert result["status"] == "INFEASIBLE"
    assert any("compatibility" in reason for reason in result["reasons"])


def test_concurrent_feasibility_checks_are_read_only(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(2), "admin")
    now = datetime.now(timezone.utc)
    request = _request(now, quantity=2)

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(
            lambda _: resource_capacity.evaluate_resource_requests(
                "JFK", [request], now=now
            )[0],
            range(16),
        ))

    assert all(result["status"] == "FEASIBLE" for result in results)
    assert all(result["available_capacity"] == 2 for result in results)
    connection = capacity_database()
    assert connection.execute(
        "SELECT COUNT(*) FROM resource_reservations"
    ).fetchone()[0] == 0
    connection.close()


def test_inventory_upsert_is_audited(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(2), "admin")
    connection = capacity_database()
    row = connection.execute(
        "SELECT action, resource_type FROM audit_logs"
    ).fetchone()
    connection.close()

    assert tuple(row) == ("RESOURCE_INVENTORY_CONFIGURED", "resource_inventory")


def test_resource_actions_require_matching_feasible_capacity():
    from app.agents.action_generator import validate_generated_actions
    from app.agents.action_schemas import ActionProposal
    from app.agents.safety_validator import validate_action

    gate_action = ActionProposal(
        action_type="request_gate_reallocation",
        description="Request review of the proposed gate change.",
        target_flight="AA101",
        payload={
            "current_gate": "G10",
            "requested_gate": "G12",
            "reason": "The assessment found a conflicting recorded assignment.",
        },
    )
    feasible = [{
        "category": "gate",
        "resource_id": "G12",
        "status": "FEASIBLE",
    }]
    unsupported = [{
        "category": "gate",
        "resource_id": "G13",
        "status": "FEASIBLE",
    }]

    assert validate_action(gate_action, feasible).is_valid
    missing = validate_action(gate_action)
    assert not missing.is_valid
    assert any("resource-capacity assessment is required" in error for error in missing.errors)
    empty = validate_action(gate_action, [])
    assert not empty.is_valid
    generated = validate_generated_actions(
        [gate_action],
        {"capacity_assessments": []},
    )
    assert generated[0]["validation_status"] == "failed"
    result = validate_action(gate_action, unsupported)
    assert not result.is_valid
    assert any("fresh, feasible resource-capacity" in error for error in result.errors)


def test_changed_capacity_invalidates_gate_proposal_before_approval(capacity_database):
    resource_capacity.upsert_resource_inventory(_inventory(1), "admin")
    now = datetime.now(timezone.utc)
    request = _request(now)
    workflow_input = {
        "airport": "JFK",
        "resource_requests": [request.model_dump(mode="json")],
    }
    proposal = ActionProposal(
        action_type="request_gate_reallocation",
        description="Request human review to move a flight to gate G12.",
        target_flight="AA101",
        payload={
            "current_gate": "G10",
            "requested_gate": "G12",
            "reason": "A verified gate capacity assessment supports this request.",
        },
    )

    initially_feasible = _workflow_capacity_assessments(workflow_input)
    assert validate_action(proposal, initially_feasible).is_valid

    resource_capacity.upsert_resource_inventory(
        _inventory(1, status="UNAVAILABLE"),
        "admin",
    )
    refreshed_assessment = _workflow_capacity_assessments(workflow_input)

    assert refreshed_assessment[0]["status"] == "INFEASIBLE"
    result = validate_action(proposal, refreshed_assessment)
    assert not result.is_valid
    assert any("fresh, feasible resource-capacity" in error for error in result.errors)


def test_gate_conflict_alternative_is_rejected_without_verified_capacity(
    capacity_database,
    monkeypatch,
):
    from app.agents.safety_validator import validate_action
    from app.tools import gate_availability_tool
    from app.tools.gate_availability_tool import GateAvailabilityRequest

    monkeypatch.setattr(
        gate_availability_tool,
        "get_db_connection",
        capacity_database,
    )
    connection = capacity_database()
    connection.execute(
        """
        CREATE TABLE gate_assignments (
            airport_code TEXT NOT NULL,
            flight_number TEXT NOT NULL,
            gate_id TEXT NOT NULL,
            start_minute INTEGER NOT NULL,
            end_minute INTEGER NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO gate_assignments
            (airport_code, flight_number, gate_id, start_minute, end_minute)
        VALUES ('JFK', 'AA202', 'G1', 540, 620)
        """
    )
    connection.commit()
    connection.close()

    gate_request = GateAvailabilityRequest(
        airport_code="JFK",
        flight_number="AA101",
        gate_id="G1",
        start_minute=540,
        end_minute=620,
    )
    conflict = gate_availability_tool.check_gate_availability(gate_request)
    alternatives = gate_availability_tool.find_alternative_gates(
        gate_request,
        ["G2", "G3"],
    )
    assert not conflict.available
    assert "AA202" in conflict.conflicting_flights
    assert "G2" in alternatives

    request = _request(datetime.now(timezone.utc), resource_id="G2")
    capacity = resource_capacity.evaluate_resource_requests(
        "JFK",
        [request],
    )
    proposal = ActionProposal(
        action_type="request_gate_reallocation",
        description="Request human review to move a flight to gate G2.",
        target_flight="AA101",
        payload={
            "current_gate": "G1",
            "requested_gate": "G2",
            "reason": "A gate conflict was reported.",
        },
    )

    assert capacity[0]["status"] == "INSUFFICIENT_EVIDENCE"
    result = validate_action(proposal, capacity)
    assert not result.is_valid
    assert any("fresh, feasible resource-capacity" in error for error in result.errors)
