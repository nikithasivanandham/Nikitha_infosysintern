from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.database.connection import get_db_connection


ResourceCategory = Literal[
    "gate",
    "runway",
    "ground_handling_team",
    "staff",
    "baggage_handling",
    "operational_equipment",
    "other",
]

RESOURCE_EVIDENCE_MAX_AGE = timedelta(minutes=30)


def _normalize_resource_key(value: str) -> str:
    return value.strip().upper()


class ResourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: ResourceCategory
    resource_id: str = Field(min_length=1, max_length=80)
    quantity: int = Field(strict=True, ge=1, le=1_000_000)
    start_at: datetime
    end_at: datetime
    required_compatibility: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("resource_id")
    @classmethod
    def normalize_resource_id(cls, value: str) -> str:
        normalized = _normalize_resource_key(value)
        if not normalized:
            raise ValueError("Resource ID cannot be blank.")
        return normalized

    @field_validator("required_compatibility")
    @classmethod
    def normalize_compatibility(cls, value: list[str]) -> list[str]:
        normalized = sorted({item.strip().casefold() for item in value if item.strip()})
        if any(len(item) > 80 for item in normalized):
            raise ValueError("Compatibility values cannot exceed 80 characters.")
        return normalized

    @model_validator(mode="after")
    def validate_time_window(self) -> "ResourceRequest":
        if self.start_at.utcoffset() is None or self.end_at.utcoffset() is None:
            raise ValueError("Resource request times must include a timezone.")
        if self.end_at <= self.start_at:
            raise ValueError("Resource request end time must be after its start time.")
        return self


class ResourceInventoryUpsert(BaseModel):
    model_config = ConfigDict(extra="forbid")

    airport_code: str = Field(min_length=3, max_length=4)
    category: ResourceCategory
    resource_id: str = Field(min_length=1, max_length=80)
    total_capacity: int | None = Field(default=None, strict=True, ge=0, le=1_000_000)
    operational_status: Literal[
        "OPERATIONAL", "RESTRICTED", "UNAVAILABLE", "UNKNOWN"
    ] = "UNKNOWN"
    verification_status: Literal["VERIFIED", "UNVERIFIED", "UNKNOWN"] = "UNKNOWN"
    compatible_with: list[str] = Field(default_factory=list, max_length=50)
    evidence_source: str = Field(min_length=1, max_length=200)
    synthetic: bool = False

    @field_validator("airport_code")
    @classmethod
    def normalize_airport_code(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized.isascii() or not normalized.isalpha():
            raise ValueError("Airport code must contain only letters.")
        return normalized

    @field_validator("resource_id")
    @classmethod
    def normalize_resource_id(cls, value: str) -> str:
        normalized = _normalize_resource_key(value)
        if not normalized:
            raise ValueError("Resource ID cannot be blank.")
        return normalized

    @field_validator("evidence_source")
    @classmethod
    def normalize_evidence_source(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Evidence source cannot be blank.")
        return normalized

    @field_validator("compatible_with")
    @classmethod
    def normalize_compatibility(cls, value: list[str]) -> list[str]:
        normalized = sorted({item.strip().casefold() for item in value if item.strip()})
        if any(len(item) > 80 for item in normalized):
            raise ValueError("Compatibility values cannot exceed 80 characters.")
        return normalized

    @model_validator(mode="after")
    def validate_capacity_verification(self) -> "ResourceInventoryUpsert":
        if self.verification_status == "VERIFIED" and self.total_capacity is None:
            raise ValueError("Verified inventory requires a configured total capacity.")
        return self


def initialize_resource_capacity_tables() -> None:
    connection = get_db_connection()
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS resource_inventory (
                airport_code TEXT NOT NULL,
                category TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                total_capacity INTEGER,
                operational_status TEXT NOT NULL,
                verification_status TEXT NOT NULL,
                compatible_with TEXT NOT NULL DEFAULT '[]',
                evidence_source TEXT NOT NULL,
                synthetic INTEGER NOT NULL DEFAULT 0 CHECK (synthetic IN (0, 1)),
                recorded_at TEXT NOT NULL,
                recorded_by TEXT NOT NULL,
                PRIMARY KEY (airport_code, category, resource_id),
                CHECK (total_capacity IS NULL OR total_capacity >= 0)
            )
            """
        )
        inventory_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(resource_inventory)"
            ).fetchall()
        }
        if "synthetic" not in inventory_columns:
            connection.execute(
                "ALTER TABLE resource_inventory ADD COLUMN synthetic INTEGER NOT NULL DEFAULT 0"
            )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS resource_reservations (
                reservation_id TEXT PRIMARY KEY,
                airport_code TEXT NOT NULL,
                category TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                start_at TEXT NOT NULL,
                end_at TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('OCCUPIED', 'RESERVED')),
                evidence_source TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                FOREIGN KEY (airport_code, category, resource_id)
                    REFERENCES resource_inventory (airport_code, category, resource_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_resource_reservations_resource_time
            ON resource_reservations
                (airport_code, category, resource_id, start_at, end_at, status)
            """
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _decode_inventory_row(row: Any) -> dict[str, Any]:
    result = dict(row)
    result["compatible_with"] = json.loads(result.get("compatible_with") or "[]")
    result["synthetic"] = bool(result.get("synthetic", False))
    return result


def list_resource_inventory(airport_code: str) -> list[dict[str, Any]]:
    connection = get_db_connection()
    try:
        rows = connection.execute(
            """
            SELECT airport_code, category, resource_id, total_capacity,
                   operational_status, verification_status, compatible_with,
                   evidence_source, synthetic, recorded_at, recorded_by
            FROM resource_inventory
            WHERE airport_code = ?
            ORDER BY category, resource_id
            """,
            (airport_code.strip().upper(),),
        ).fetchall()
        return [_decode_inventory_row(row) for row in rows]
    finally:
        connection.close()


def upsert_resource_inventory(
    record: ResourceInventoryUpsert,
    recorded_by: str,
) -> dict[str, Any]:
    recorded_at = datetime.now(timezone.utc).isoformat()
    connection = get_db_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            INSERT INTO resource_inventory (
                airport_code, category, resource_id, total_capacity,
                operational_status, verification_status, compatible_with,
                evidence_source, synthetic, recorded_at, recorded_by
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (airport_code, category, resource_id) DO UPDATE SET
                total_capacity = excluded.total_capacity,
                operational_status = excluded.operational_status,
                verification_status = excluded.verification_status,
                compatible_with = excluded.compatible_with,
                evidence_source = excluded.evidence_source,
                synthetic = excluded.synthetic,
                recorded_at = excluded.recorded_at,
                recorded_by = excluded.recorded_by
            """,
            (
                record.airport_code,
                record.category,
                record.resource_id,
                record.total_capacity,
                record.operational_status,
                record.verification_status,
                json.dumps(record.compatible_with),
                record.evidence_source,
                int(record.synthetic),
                recorded_at,
                recorded_by,
            ),
        )
        connection.execute(
            """
            INSERT INTO audit_logs (
                user_id, action, resource_type, resource_id, details
            )
            VALUES (?, 'RESOURCE_INVENTORY_CONFIGURED', 'resource_inventory', ?, ?)
            """,
            (
                recorded_by,
                f"{record.airport_code}:{record.category}:{record.resource_id}",
                json.dumps({
                    "airport_code": record.airport_code,
                    "category": record.category,
                    "total_capacity": record.total_capacity,
                    "operational_status": record.operational_status,
                    "verification_status": record.verification_status,
                    "evidence_source": record.evidence_source,
                    "synthetic": record.synthetic,
                }),
            ),
        )
        connection.commit()
        row = connection.execute(
            """
            SELECT airport_code, category, resource_id, total_capacity,
                   operational_status, verification_status, compatible_with,
                   evidence_source, synthetic, recorded_at, recorded_by
            FROM resource_inventory
            WHERE airport_code = ? AND category = ? AND resource_id = ?
            """,
            (record.airport_code, record.category, record.resource_id),
        ).fetchone()
        return _decode_inventory_row(row)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


def evaluate_resource_requests(
    airport_code: str,
    requests: list[ResourceRequest],
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    airport = airport_code.strip().upper()
    assessment_time = now or datetime.now(timezone.utc)
    if assessment_time.utcoffset() is None:
        raise ValueError("Assessment time must include a timezone.")
    assessment_time = _as_utc(assessment_time)
    if not requests:
        return []

    connection = get_db_connection()
    try:
        connection.execute("BEGIN")
        output: list[dict[str, Any]] = []
        prior_requests: list[tuple[ResourceRequest, int]] = []

        for request in requests:
            inventory_row = connection.execute(
                """
                SELECT airport_code, category, resource_id, total_capacity,
                       operational_status, verification_status, compatible_with,
                       evidence_source, synthetic, recorded_at, recorded_by
                FROM resource_inventory
                WHERE airport_code = ? AND category = ? AND resource_id = ?
                """,
                (airport, request.category, request.resource_id),
            ).fetchone()

            base = {
                "category": request.category,
                "resource_id": request.resource_id,
                "airport_code": airport,
                "requested_capacity": request.quantity,
                "requested_compatibility": list(request.required_compatibility),
                "occupied_capacity": None,
                "reserved_capacity": None,
                "total_capacity": None,
                "available_capacity": None,
                "remaining_after_requests": None,
                "shortage_capacity": None,
                "operational_status": "UNKNOWN",
                "verification_status": "UNKNOWN",
                "assessment_timestamp": assessment_time.isoformat(),
                "recorded_at": None,
                "freshness": "unknown",
                "evidence": [],
                "reasons": [],
            }

            if inventory_row is None:
                exists_elsewhere = connection.execute(
                    """
                    SELECT airport_code FROM resource_inventory
                    WHERE category = ? AND resource_id = ?
                    ORDER BY airport_code LIMIT 1
                    """,
                    (request.category, request.resource_id),
                ).fetchone()
                if exists_elsewhere is not None:
                    base["status"] = "INFEASIBLE"
                    base["reasons"].append(
                        f"Resource belongs to airport {exists_elsewhere['airport_code']}, not {airport}."
                    )
                else:
                    base["status"] = "INSUFFICIENT_EVIDENCE"
                    base["reasons"].append(
                        "No configured inventory record exists for this resource."
                    )
                base["evidence"].append({
                    "source": "resource_inventory",
                    "source_type": "local_configuration",
                    "fresh": None,
                    "synthetic": False,
                })
                output.append(base)
                continue

            inventory = _decode_inventory_row(inventory_row)
            base.update({
                "total_capacity": inventory["total_capacity"],
                "operational_status": inventory["operational_status"],
                "verification_status": inventory["verification_status"],
                "recorded_at": inventory["recorded_at"],
                "evidence": [{
                    "source": inventory["evidence_source"],
                    "source_type": "explicit_configuration",
                    "fresh": None,
                    "synthetic": inventory["synthetic"],
                    "synthetic": bool(inventory["synthetic"]),
                    "recorded_at": inventory["recorded_at"],
                    "recorded_by": inventory["recorded_by"],
                }],
            })

            recorded_at = None
            try:
                recorded_at = datetime.fromisoformat(inventory["recorded_at"])
                if recorded_at.utcoffset() is None:
                    recorded_at = recorded_at.replace(tzinfo=timezone.utc)
                recorded_at = _as_utc(recorded_at)
            except (TypeError, ValueError):
                pass
            is_fresh = (
                recorded_at is not None
                and timedelta(0) <= assessment_time - recorded_at <= RESOURCE_EVIDENCE_MAX_AGE
            )
            base["freshness"] = "fresh" if is_fresh else "stale"
            base["evidence"][0]["fresh"] = is_fresh

            reservations = connection.execute(
                """
                SELECT quantity, start_at, end_at, status, evidence_source,
                       recorded_at
                FROM resource_reservations
                WHERE airport_code = ? AND category = ? AND resource_id = ?
                  AND status IN ('OCCUPIED', 'RESERVED')
                """,
                (airport, request.category, request.resource_id),
            ).fetchall()
            occupied = 0
            reserved = 0
            stale_reservation_evidence = False
            for reservation in reservations:
                try:
                    starts = datetime.fromisoformat(reservation["start_at"])
                    ends = datetime.fromisoformat(reservation["end_at"])
                    if starts.utcoffset() is None or ends.utcoffset() is None:
                        continue
                    overlaps = (
                        _as_utc(starts) < _as_utc(request.end_at)
                        and _as_utc(request.start_at) < _as_utc(ends)
                    )
                except (TypeError, ValueError):
                    continue
                if overlaps:
                    try:
                        reservation_recorded_at = datetime.fromisoformat(
                            reservation["recorded_at"]
                        )
                        if reservation_recorded_at.utcoffset() is None:
                            reservation_recorded_at = reservation_recorded_at.replace(
                                tzinfo=timezone.utc
                            )
                        reservation_fresh = (
                            timedelta(0)
                            <= assessment_time - _as_utc(reservation_recorded_at)
                            <= RESOURCE_EVIDENCE_MAX_AGE
                        )
                    except (TypeError, ValueError):
                        reservation_fresh = False
                    stale_reservation_evidence = (
                        stale_reservation_evidence or not reservation_fresh
                    )
                    if reservation["status"] == "OCCUPIED":
                        occupied += int(reservation["quantity"])
                    else:
                        reserved += int(reservation["quantity"])
                    base["evidence"].append({
                        "source": reservation["evidence_source"],
                        "source_type": "recorded_reservation",
                        "synthetic": False,
                        "status": reservation["status"],
                        "fresh": reservation_fresh,
                    })

            base["occupied_capacity"] = occupied
            base["reserved_capacity"] = reserved
            capacity = inventory["total_capacity"]
            reasons: list[str] = []
            if inventory["verification_status"] != "VERIFIED":
                reasons.append("Configured capacity is not marked verified.")
            if not is_fresh:
                reasons.append("Resource inventory evidence is stale or has no valid timestamp.")
            if stale_reservation_evidence:
                reasons.append("Overlapping reservation evidence is stale or has no valid timestamp.")
            if capacity is None:
                reasons.append("Total resource capacity is unknown.")
            if inventory["operational_status"] == "UNKNOWN":
                reasons.append("Resource operational status is unknown.")
            if inventory["operational_status"] == "RESTRICTED":
                reasons.append("Resource has an operational restriction.")
            if inventory["operational_status"] == "UNAVAILABLE":
                reasons.append("Resource is recorded as unavailable.")

            required = set(request.required_compatibility)
            compatible = {
                str(item).casefold() for item in inventory["compatible_with"]
            }
            if required and not required.issubset(compatible):
                reasons.append("Configured resource compatibility does not satisfy the request.")

            prior_quantity = sum(
                quantity
                for previous, quantity in prior_requests
                if previous.category == request.category
                and previous.resource_id == request.resource_id
                and _as_utc(previous.start_at) < _as_utc(request.end_at)
                and _as_utc(request.start_at) < _as_utc(previous.end_at)
            )
            base["simultaneous_prior_request_capacity"] = prior_quantity
            if (
                capacity is not None
                and inventory["verification_status"] == "VERIFIED"
                and is_fresh
                and not stale_reservation_evidence
            ):
                if inventory["operational_status"] == "OPERATIONAL":
                    base["available_capacity"] = max(0, capacity - occupied - reserved)
                elif inventory["operational_status"] == "UNAVAILABLE":
                    base["available_capacity"] = 0
                if base["available_capacity"] is not None:
                    base["remaining_after_requests"] = max(
                        0, base["available_capacity"] - prior_quantity
                    )
                    base["shortage_capacity"] = max(
                        0, request.quantity - base["remaining_after_requests"]
                    )

            if reasons:
                base["status"] = "INSUFFICIENT_EVIDENCE" if any(
                    reason.startswith((
                        "Configured capacity is not marked verified.",
                        "Resource inventory evidence is stale",
                        "Overlapping reservation evidence is stale",
                        "Total resource capacity is unknown.",
                        "Resource operational status is unknown.",
                    ))
                    for reason in reasons
                ) else "INFEASIBLE"
                base["reasons"] = reasons
            elif inventory["operational_status"] in {"RESTRICTED", "UNAVAILABLE"}:
                base["status"] = "INFEASIBLE"
                base["reasons"] = reasons or ["Resource is not operationally available."]
            elif base["remaining_after_requests"] >= request.quantity:
                base["status"] = "FEASIBLE"
                base["reasons"] = ["Verified, fresh capacity covers the request and overlapping records."]
            elif base["remaining_after_requests"] > 0:
                base["status"] = "PARTIALLY_FEASIBLE"
                base["reasons"] = [
                    f"Only {base['remaining_after_requests']} units remain after overlapping reservations and requests."
                ]
            else:
                base["status"] = "INFEASIBLE"
                base["reasons"] = [
                    "Requested capacity exceeds available capacity after overlapping reservations and requests."
                ]

            output.append(base)
            prior_requests.append((request, request.quantity))

        connection.commit()
        return output
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
