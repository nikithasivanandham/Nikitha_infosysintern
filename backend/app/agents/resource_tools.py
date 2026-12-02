from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.database.connection import get_db_connection
from app.database.runway_database import get_airport_runways
from app.database.staff_management import get_all_staff
from app.database.staff_shift_management import get_all_staff_shifts


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    return a_start < b_end and b_start < a_end


def get_gate_records(airport_code: str) -> list[dict[str, Any]]:
    connection = get_db_connection()
    try:
        rows = connection.execute(
            """
            SELECT airport_code, flight_number, gate_id, start_minute, end_minute
            FROM gate_assignments
            WHERE airport_code = ?
            ORDER BY start_minute, gate_id, flight_number
            """,
            (airport_code,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def get_gate_inventory(airport_code: str) -> list[str]:
    # Gate assignments prove historical use, not a complete or verified inventory.
    return []


def get_staff_resource_records(airport_code: str) -> dict[str, list[dict[str, Any]]]:
    staff = get_all_staff(airport_code)
    shifts = get_all_staff_shifts(airport_code)
    connection = get_db_connection()
    try:
        rows = connection.execute(
            """
            SELECT sa.*, sm.role, sm.full_name, sm.employment_status
            FROM staff_assignments sa
            LEFT JOIN staff_members sm ON sm.staff_id = sa.staff_id
            WHERE sa.airport_code = ? OR sa.airport_code IS NULL
            ORDER BY sa.assignment_date, sa.start_minute
            """,
            (airport_code,),
        ).fetchall()
        allocations = [dict(row) for row in rows]
    finally:
        connection.close()
    return {"staff": staff, "shifts": shifts, "allocations": allocations}


def get_permission_records(flight_number: str) -> list[dict[str, Any]]:
    connection = get_db_connection()
    try:
        rows = connection.execute(
            """
            SELECT * FROM permission_requests
            WHERE flight_number = ?
            ORDER BY updated_at DESC, id DESC
            """,
            (flight_number,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def get_latest_permission_records(flight_numbers: list[str]) -> dict[str, dict[str, Any]]:
    numbers = list(dict.fromkeys(
        str(number).strip() for number in flight_numbers if str(number).strip()
    ))
    if not numbers:
        return {}
    latest: dict[str, dict[str, Any]] = {}
    connection = get_db_connection()
    try:
        for offset in range(0, len(numbers), 900):
            batch = numbers[offset:offset + 900]
            placeholders = ",".join("?" for _ in batch)
            rows = connection.execute(
                f"""
                SELECT * FROM permission_requests
                WHERE flight_number IN ({placeholders})
                ORDER BY flight_number, updated_at DESC, id DESC
                """,
                batch,
            ).fetchall()
            for row in rows:
                latest.setdefault(row["flight_number"], dict(row))
    finally:
        connection.close()
    return latest


def get_resource_timestamps(now: datetime | None = None) -> dict[str, str]:
    timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {"assessment_timestamp": timestamp.isoformat()}
