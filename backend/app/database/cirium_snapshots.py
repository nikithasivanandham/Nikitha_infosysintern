from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlparse

from pydantic import ValidationError

from app.database.connection import get_db_connection
from app.research_agent.schemas import (
    FlightFieldSource,
    FlightOperationalData,
    SourceRecord,
)
from app.research_agent.tools.airport_lookup import AirportNotFoundError, get_airport


logger = logging.getLogger(__name__)
_AIRPORT_CODE = re.compile(r"^[A-Z]{3,4}$")
_MAX_SNAPSHOT_ROWS = 10000


class CiriumSnapshotValidationError(ValueError):
    """Raised when persisted or incoming snapshot data fails validation."""


def _airport_code(value: str) -> str:
    if not isinstance(value, str):
        raise CiriumSnapshotValidationError("Airport code must be a string.")
    code = value.strip().upper()
    if not _AIRPORT_CODE.fullmatch(code):
        raise CiriumSnapshotValidationError("Airport code must be a 3- or 4-letter code.")
    return code


def _same_airport(expected: str, actual: str) -> bool:
    expected_code = _airport_code(expected)
    actual_code = _airport_code(actual)
    if expected_code == actual_code:
        return True
    try:
        expected_airport = get_airport(expected_code)
        actual_airport = get_airport(actual_code)
    except AirportNotFoundError:
        return False
    return (
        expected_airport.iata,
        expected_airport.icao,
        expected_airport.ident,
    ) == (
        actual_airport.iata,
        actual_airport.icao,
        actual_airport.ident,
    )


def _timestamp(value: str, field: str) -> datetime:
    if not isinstance(value, str):
        raise CiriumSnapshotValidationError(f"{field} must be a timestamp.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CiriumSnapshotValidationError(f"{field} is not a valid timestamp.") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise CiriumSnapshotValidationError(f"{field} must include a timezone.")
    try:
        return parsed.astimezone(timezone.utc)
    except OverflowError as exc:
        raise CiriumSnapshotValidationError(f"{field} is outside the supported range.") from exc


def initialize_cirium_snapshot_table() -> None:
    connection = get_db_connection()
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cirium_airport_snapshots (
                airport_code TEXT PRIMARY KEY,
                arrivals_json TEXT NOT NULL,
                departures_json TEXT NOT NULL,
                sources_json TEXT NOT NULL,
                source_metadata_json TEXT NOT NULL,
                provider_retrieved_at TEXT NOT NULL,
                cache_timestamp TEXT NOT NULL,
                schema_version INTEGER NOT NULL DEFAULT 2
            )
            """
        )
        connection.commit()
    except Exception:
        connection.rollback()
        logger.exception("Failed to initialize persistent Cirium snapshots.")
        raise
    finally:
        connection.close()


def _validated_parts(
    airport: str,
    rows,
    sources,
    *,
    errors=None,
    reject_invalid_rows=False,
) -> dict:
    airport = _airport_code(airport)
    if errors:
        raise CiriumSnapshotValidationError("Provider errors prevent snapshot persistence.")
    if not isinstance(rows, list) or not isinstance(sources, list):
        raise CiriumSnapshotValidationError("Snapshot rows and sources must be lists.")
    if len(rows) > _MAX_SNAPSHOT_ROWS:
        raise CiriumSnapshotValidationError("Snapshot exceeds the row limit.")

    source_models: list[SourceRecord] = []
    source_directions: dict[str, str] = {}
    source_ids: set[str] = set()
    sources_by_id: dict[str, SourceRecord] = {}
    try:
        for raw_source in sources:
            source = SourceRecord.model_validate(raw_source)
            if not source.source_id.strip():
                raise CiriumSnapshotValidationError("Snapshot source IDs cannot be empty.")
            if source.source_id in source_ids:
                raise CiriumSnapshotValidationError("Snapshot contains duplicate source IDs.")
            if source.provider.lower() != "cirium" or source.data_type.lower() != "live":
                raise CiriumSnapshotValidationError("Only live Cirium sources can be persisted.")
            source_url = source.source_url or ""
            parsed_url = urlparse(source_url)
            if parsed_url.scheme != "https" or parsed_url.hostname != "api.sky.cirium.com":
                raise CiriumSnapshotValidationError("Snapshot source URL is not the verified Cirium API.")
            path_segments = [segment for segment in parsed_url.path.split("/") if segment]
            direction = None
            for candidate in ("arrival", "departure"):
                marker = f"{candidate}-airport"
                if marker in path_segments:
                    marker_index = path_segments.index(marker)
                    if marker_index + 1 >= len(path_segments):
                        break
                    source_airport = path_segments[marker_index + 1]
                    if not _same_airport(airport, source_airport):
                        raise CiriumSnapshotValidationError("Source airport does not match the snapshot airport.")
                    direction = candidate
                    break
            if direction is None:
                raise CiriumSnapshotValidationError("Source does not identify a Cirium airport direction.")
            source_models.append(source)
            source_directions[source.source_id] = direction
            source_ids.add(source.source_id)
            sources_by_id[source.source_id] = source
    except ValidationError as exc:
        raise CiriumSnapshotValidationError("Snapshot source metadata is invalid.") from exc

    if set(source_directions.values()) != {"arrival", "departure"}:
        raise CiriumSnapshotValidationError("A successful snapshot must include both provider directions.")

    directional_rows = {"arrival": [], "departure": []}
    invalid_row_count = 0
    try:
        for raw_row in rows:
            if not isinstance(raw_row, dict):
                invalid_row_count += 1
                logger.warning(
                    "Excluded malformed Cirium snapshot row at airport %s.",
                    airport,
                )
                continue
            direction = raw_row.get("direction")
            source_id = raw_row.get("source_id")
            flight_id = raw_row.get("flight_id")
            if (
                not isinstance(direction, str)
                or direction not in directional_rows
                or not isinstance(source_id, str)
                or source_id not in source_directions
            ):
                invalid_row_count += 1
                logger.warning(
                    "Excluded Cirium snapshot row with invalid direction/source for airport %s.",
                    airport,
                )
                continue
            if source_directions[source_id] != direction:
                invalid_row_count += 1
                logger.warning(
                    "Excluded Cirium snapshot row whose direction conflicts with its source at airport %s.",
                    airport,
                )
                continue
            if not isinstance(flight_id, str) or not flight_id.strip() or len(flight_id) > 80:
                invalid_row_count += 1
                logger.warning(
                    "Excluded Cirium snapshot row with an invalid flight ID at airport %s.",
                    airport,
                )
                continue
            try:
                operational = FlightOperationalData.model_validate(raw_row.get("operational_data"))
            except ValidationError:
                invalid_row_count += 1
                logger.warning(
                    "Excluded malformed Cirium operational data at airport %s.",
                    airport,
                )
                continue
            source = sources_by_id[source_id]
            raw_field_sources = raw_row.get("field_sources")
            if not isinstance(raw_field_sources, dict):
                if reject_invalid_rows and raw_field_sources is not None:
                    raise CiriumSnapshotValidationError(
                        "Snapshot field provenance is invalid."
                    )
                raw_field_sources = {}
            elif reject_invalid_rows and any(
                not isinstance(field_name, str)
                or not field_name.startswith("operational_data.")
                or field_name.partition(".")[2] not in FlightOperationalData.model_fields
                for field_name in raw_field_sources
            ):
                raise CiriumSnapshotValidationError(
                    "Snapshot field provenance references an unknown field."
                )
            field_sources = {}
            for field_name in operational.model_dump(exclude_none=True):
                raw_attribution = raw_field_sources.get(
                    f"operational_data.{field_name}"
                )
                if raw_attribution is None:
                    field_sources[f"operational_data.{field_name}"] = (
                        FlightFieldSource(
                            provider=source.provider,
                            source_id=source_id,
                            data_timestamp=source.retrieved_at,
                        ).model_dump(mode="json")
                    )
                    continue
                try:
                    attribution = FlightFieldSource.model_validate(raw_attribution)
                except ValidationError:
                    if reject_invalid_rows:
                        raise CiriumSnapshotValidationError(
                            "Snapshot field provenance is invalid."
                        )
                    continue
                if (
                    attribution.provider == source.provider
                    and attribution.source_id == source_id
                ):
                    field_sources[f"operational_data.{field_name}"] = (
                        attribution.model_dump(mode="json")
                    )
                elif reject_invalid_rows:
                    raise CiriumSnapshotValidationError(
                        "Snapshot field provenance does not match its source."
                    )
            airport_field = "destination_airport" if direction == "arrival" else "origin_airport"
            row_airport = getattr(operational, airport_field)
            if not isinstance(row_airport, str) or not _same_airport(airport, row_airport):
                invalid_row_count += 1
                logger.warning(
                    "Excluded unrelated Cirium %s row %s; expected airport %s, found %s.",
                    direction,
                    flight_id.strip(),
                    airport,
                    row_airport,
                )
                continue
            directional_rows[direction].append({
                "flight_id": flight_id.strip(),
                "direction": direction,
                "source_id": source_id,
                "field_sources": field_sources,
                "operational_data": operational.model_dump(mode="json"),
            })
    except ValidationError as exc:
        raise CiriumSnapshotValidationError("Snapshot flight data is invalid.") from exc

    if reject_invalid_rows and invalid_row_count:
        raise CiriumSnapshotValidationError(
            "Snapshot contains invalid directional flight rows."
        )
    if not directional_rows["arrival"] and not directional_rows["departure"]:
        raise CiriumSnapshotValidationError(
            "Snapshot contains no valid directional flight rows."
        )

    source_data = [source.model_dump(mode="json") for source in source_models]
    retrieved_at = max(
        _timestamp(source["retrieved_at"], "provider_retrieved_at")
        for source in source_data
    )
    metadata = {
        "provider": "cirium",
        "directions": ["arrival", "departure"],
        "source_count": len(source_data),
    }
    return {
        "airport_code": airport,
        "arrivals": directional_rows["arrival"],
        "departures": directional_rows["departure"],
        "sources": source_data,
        "source_metadata": metadata,
        "provider_retrieved_at": retrieved_at.isoformat(),
    }


def save_cirium_snapshot(
    airport: str,
    payload: dict,
    *,
    reject_invalid_rows=False,
) -> dict:
    if not isinstance(payload, dict) or payload.get("data_mode") != "live":
        raise CiriumSnapshotValidationError("Only a live provider response can be persisted.")
    validated = _validated_parts(
        airport,
        payload.get("rows"),
        payload.get("sources"),
        errors=payload.get("errors"),
        reject_invalid_rows=reject_invalid_rows,
    )
    cached_at = datetime.now(timezone.utc).isoformat()
    connection = get_db_connection()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            INSERT INTO cirium_airport_snapshots (
                airport_code, arrivals_json, departures_json, sources_json,
                source_metadata_json, provider_retrieved_at, cache_timestamp,
                schema_version
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 2)
            ON CONFLICT(airport_code) DO UPDATE SET
                arrivals_json = excluded.arrivals_json,
                departures_json = excluded.departures_json,
                sources_json = excluded.sources_json,
                source_metadata_json = excluded.source_metadata_json,
                provider_retrieved_at = excluded.provider_retrieved_at,
                cache_timestamp = excluded.cache_timestamp,
                schema_version = excluded.schema_version
            """,
            (
                validated["airport_code"],
                json.dumps(validated["arrivals"], separators=(",", ":"), allow_nan=False),
                json.dumps(validated["departures"], separators=(",", ":"), allow_nan=False),
                json.dumps(validated["sources"], separators=(",", ":"), allow_nan=False),
                json.dumps(validated["source_metadata"], separators=(",", ":"), allow_nan=False),
                validated["provider_retrieved_at"],
                cached_at,
            ),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        logger.exception("Failed to persist Cirium snapshot for %s.", validated["airport_code"])
        raise
    finally:
        connection.close()
    return {
        **validated,
        "rows": [*validated["arrivals"], *validated["departures"]],
        "cache_timestamp": cached_at,
    }


def _json_load(value, field: str):
    def reject_constant(constant):
        raise ValueError(f"Invalid JSON constant: {constant}")

    try:
        return json.loads(value, parse_constant=reject_constant)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise CiriumSnapshotValidationError(f"Stored {field} JSON is invalid.") from exc


def load_cirium_snapshot(airport: str) -> dict | None:
    airport = _airport_code(airport)
    connection = get_db_connection()
    try:
        row = connection.execute(
            """
            SELECT airport_code, arrivals_json, departures_json, sources_json,
                   source_metadata_json, provider_retrieved_at, cache_timestamp,
                   schema_version
            FROM cirium_airport_snapshots
            WHERE airport_code = ?
            """,
            (airport,),
        ).fetchone()
    except sqlite3.Error:
        logger.exception("Could not read persistent Cirium snapshot for %s.", airport)
        raise
    finally:
        connection.close()
    if row is None:
        return None

    stored_airport = _airport_code(row["airport_code"])
    schema_version = row["schema_version"]
    if stored_airport != airport or schema_version not in (1, 2):
        raise CiriumSnapshotValidationError("Stored snapshot airport or schema version is invalid.")
    arrivals = _json_load(row["arrivals_json"], "arrivals")
    departures = _json_load(row["departures_json"], "departures")
    sources = _json_load(row["sources_json"], "sources")
    source_metadata = _json_load(row["source_metadata_json"], "source metadata")
    if schema_version == 1:
        def legacy_directional_rows(rows, direction):
            if not isinstance(rows, list):
                raise CiriumSnapshotValidationError(
                    f"Stored {direction} rows are invalid."
                )
            normalized = []
            for stored_row in rows:
                if not isinstance(stored_row, dict):
                    raise CiriumSnapshotValidationError(
                        f"Stored {direction} rows are invalid."
                    )
                if set(stored_row) - {
                    "flight_id",
                    "direction",
                    "source_id",
                    "field_sources",
                    "operational_data",
                }:
                    raise CiriumSnapshotValidationError(
                        f"Stored {direction} rows contain unknown fields."
                    )
                operational_data = stored_row.get("operational_data")
                if (
                    not isinstance(operational_data, dict)
                    or set(operational_data) - set(FlightOperationalData.model_fields)
                ):
                    raise CiriumSnapshotValidationError(
                        f"Stored {direction} operational data is invalid."
                    )
                stored_direction = stored_row.get("direction")
                if stored_direction is not None and stored_direction != direction:
                    raise CiriumSnapshotValidationError(
                        "Stored directional flight rows do not match their contents."
                    )
                normalized.append({**stored_row, "direction": direction})
            return normalized

        rows = legacy_directional_rows(arrivals, "arrival") + legacy_directional_rows(
            departures, "departure"
        )
    else:
        if not isinstance(arrivals, list) or not isinstance(departures, list):
            raise CiriumSnapshotValidationError("Stored directional flight rows are invalid.")
        rows = [*arrivals, *departures]
    validated = _validated_parts(
        stored_airport,
        rows,
        sources,
        reject_invalid_rows=True,
    )
    if schema_version == 2 and (
        validated["arrivals"] != arrivals or validated["departures"] != departures
    ):
        raise CiriumSnapshotValidationError(
            "Stored directional flight rows do not match their contents."
        )
    if not isinstance(source_metadata, dict):
        raise CiriumSnapshotValidationError("Stored source metadata is invalid.")
    if schema_version == 2 and source_metadata != validated["source_metadata"]:
        raise CiriumSnapshotValidationError("Stored source metadata does not match its validated sources.")
    if schema_version == 1:
        provider = source_metadata.get("provider")
        directions = source_metadata.get("directions")
        if provider not in (None, "cirium") or (
            directions is not None
            and (
                not isinstance(directions, list)
                or not all(isinstance(direction, str) for direction in directions)
                or set(directions) != {"arrival", "departure"}
            )
        ):
            raise CiriumSnapshotValidationError(
                "Stored source metadata does not match its validated sources."
            )

    provider_at = _timestamp(row["provider_retrieved_at"], "provider_retrieved_at")
    cache_at = _timestamp(row["cache_timestamp"], "cache_timestamp")
    validated_provider_at = _timestamp(
        validated["provider_retrieved_at"], "provider_retrieved_at"
    )
    if provider_at != validated_provider_at:
        raise CiriumSnapshotValidationError("Stored provider timestamp does not match source metadata.")
    now = datetime.now(timezone.utc)
    return {
        **validated,
        "rows": [*validated["arrivals"], *validated["departures"]],
        "cache_timestamp": cache_at.isoformat(),
        "snapshot_age_seconds": max(0.0, (now - cache_at).total_seconds()),
        "provider_age_seconds": max(0.0, (now - provider_at).total_seconds()),
    }
