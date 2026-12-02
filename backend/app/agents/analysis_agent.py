import logging
from datetime import datetime, timezone

from app.agents.analysis_schemas import (
    AnalysisFlightInstance,
    AnalysisResourceContext,
)
from app.agents.analysis_tools import model_available, run_delay_tool
from app.agents.flight_mapper import map_flight_row
from app.database.connection import get_db_connection
from app.delay_model.predictor import MODEL_DOMAIN, MODEL_IDENTIFIER

log = logging.getLogger("analysis_agent")
MAX_FLIGHTS = 10
LIMITATIONS_TEXT = (
    "The model is decision support only and was trained on 2023 US domestic "
    "flights. Airport, route, and airline accuracy outside the training data "
    "is not validated. The classifier target definition is not recorded in "
    "the available artifact metadata, so its calibrated probability is not "
    "a verified probability for a specific delay threshold."
)


def _normalized_flight_number(value: object) -> str:
    return "".join(
        character
        for character in str(value or "").upper()
        if character.isalnum()
    )


def _snapshot_operating_date(row: dict) -> str | None:
    operational = row.get("operational_data")
    if not isinstance(operational, dict):
        return None
    direction = row.get("direction")
    if direction not in {"arrival", "departure"}:
        return None
    for prefix in ("scheduled", "estimated", "actual"):
        value = operational.get(f"{prefix}_{direction}")
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            continue
    return None


def snapshot_identity_key(airport: str, row: dict) -> str:
    operational = row.get("operational_data")
    operational = operational if isinstance(operational, dict) else {}
    return "|".join((
        airport.strip().upper(),
        _normalized_flight_number(operational.get("flight_number")),
        str(row.get("direction") or "").lower(),
        _snapshot_operating_date(row) or "",
        str(row.get("flight_id") or ""),
        str(operational.get("origin_airport") or "").upper(),
        str(operational.get("destination_airport") or "").upper(),
    ))


def resolve_snapshot_flight_selections(
    airport: str,
    snapshot: dict,
    flight_numbers: list[str],
    selectors: list[dict] | None = None,
) -> tuple[list[dict], list[dict]]:
    airport = airport.strip().upper()
    snapshot_airport = str(
        snapshot.get("airport_code")
        or (snapshot.get("airport") or {}).get("iata")
        or ""
    ).strip().upper()
    snapshot_sources = snapshot.get("sources")
    snapshot_sources = snapshot_sources if isinstance(snapshot_sources, list) else []
    source_map = {
        str(source.get("source_id")): source
        for source in snapshot_sources
        if isinstance(source, dict) and source.get("source_id")
    }
    data_mode = str(snapshot.get("data_mode") or "").strip().lower()
    expected_source = (
        ("cirium", "live") if data_mode in {"live", "stale_cached"}
        else ("cirium-synthetic", "synthetic") if data_mode == "synthetic"
        else None
    )
    selector_map: dict[str, dict] = {}
    for selector in selectors or []:
        if not isinstance(selector, dict):
            continue
        key = _normalized_flight_number(selector.get("flight_number"))
        if key:
            selector_map[key] = selector

    selected = []
    gaps = []
    rows = snapshot.get("rows")
    rows = rows if isinstance(rows, list) else []
    for requested in flight_numbers:
        number_key = _normalized_flight_number(requested)
        selector = selector_map.get(number_key, {})
        candidates = []
        identity_incomplete = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            operational = row.get("operational_data")
            operational = operational if isinstance(operational, dict) else {}
            direction = row.get("direction")
            if _normalized_flight_number(operational.get("flight_number")) != number_key:
                continue
            endpoint = (
                operational.get("destination_airport")
                if direction == "arrival"
                else operational.get("origin_airport")
                if direction == "departure"
                else None
            )
            source = source_map.get(str(row.get("source_id") or ""))
            if (
                snapshot_airport != airport
                or expected_source is None
                or str(endpoint or "").strip().upper() != airport
                or source is None
                or (
                    str(source.get("provider") or "").lower(),
                    str(source.get("data_type") or "").lower(),
                ) != expected_source
            ):
                continue
            operating_date = _snapshot_operating_date(row)
            if direction not in {"arrival", "departure"} or operating_date is None:
                identity_incomplete = True
                continue
            if selector.get("direction") and selector["direction"] != direction:
                continue
            if selector.get("operating_date") and selector["operating_date"] != operating_date:
                continue
            if (
                selector.get("flight_instance_id")
                and str(selector["flight_instance_id"]) != str(row.get("flight_id") or "")
            ):
                continue
            candidates.append({
                "row": row,
                "airport_code": airport,
                "flight_number": str(operational.get("flight_number") or requested).strip().upper(),
                "flight_instance_id": (
                    str(row["flight_id"]) if row.get("flight_id") is not None else None
                ),
                "direction": direction,
                "operating_date": operating_date,
                "identity_key": snapshot_identity_key(airport, row),
            })

        unique_candidates = []
        for candidate in candidates:
            duplicate = next(
                (
                    existing for existing in unique_candidates
                    if existing["identity_key"] == candidate["identity_key"]
                ),
                None,
            )
            if duplicate is None or duplicate["row"] != candidate["row"]:
                unique_candidates.append(candidate)

        if len(unique_candidates) == 1:
            selected.append(unique_candidates[0])
        elif len(unique_candidates) > 1:
            gaps.append({
                "flight_number": str(requested).strip().upper(),
                "status": "ambiguous",
                "message": "Multiple validated snapshot instances match; supply direction and operating date.",
                "candidates": [
                    {
                        "flight_instance_id": item["flight_instance_id"],
                        "direction": item["direction"],
                        "operating_date": item["operating_date"],
                    }
                    for item in unique_candidates
                ],
            })
        else:
            message = (
                "Matching snapshot rows are missing direction or operating-date identity."
                if identity_incomplete
                else "No validated flight instance for this airport was found in the cached snapshot."
            )
            gaps.append({
                "flight_number": str(requested).strip().upper(),
                "status": "insufficient_evidence",
                "message": message,
                "candidates": [],
            })
    return selected, gaps


def lookup_flight_by_number(flight_number: str):
    connection = get_db_connection()
    try:
        row = connection.execute(
            "SELECT * FROM flights WHERE flight_number = ? COLLATE NOCASE "
            "ORDER BY scheduled_departure DESC LIMIT 1",
            (flight_number,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        connection.close()


def _synthetic_research_flight(
    flight_number: str,
    research_result: dict | None,
    workflow_id: str | None,
    airport: str | None,
) -> dict | None:
    if (
        not isinstance(research_result, dict)
        or research_result.get("data_mode") != "synthetic"
        or research_result.get("workflow_id") != workflow_id
        or str(research_result.get("airport_code") or "").strip().upper()
        != str(airport or "").strip().upper()
        or research_result.get("status") not in {"success", "partial_success"}
    ):
        return None

    research_flights = research_result.get("flights")
    research_flights = research_flights if isinstance(research_flights, list) else []
    matches = [
        item for item in research_flights
        if isinstance(item, dict)
        and str(item.get("requested_identifier") or "").strip().upper()
        == flight_number
    ]
    if len(matches) != 1:
        return None

    flight = matches[0]
    operational = flight.get("operational_data")
    flight_data = flight.get("data")
    if (
        flight.get("status") != "found"
        or flight.get("provider") != "cirium-synthetic"
        or flight.get("conflicts")
        or not isinstance(operational, dict)
        or not isinstance(flight_data, dict)
        or str(operational.get("flight_number") or "").strip().upper()
        != flight_number
        or str(airport or "").strip().upper()
        not in {
            str(operational.get("origin_airport") or "").strip().upper(),
            str(operational.get("destination_airport") or "").strip().upper(),
        }
        or flight_data.get("synthetic") is not True
        or flight_data.get("data_category") != "operational"
    ):
        return None

    source_id = flight.get("source_id")
    research_sources = research_result.get("sources")
    research_sources = research_sources if isinstance(research_sources, list) else []
    sources = {
        item.get("source_id"): item
        for item in research_sources
        if isinstance(item, dict) and item.get("source_id")
    }
    source = sources.get(source_id)
    if (
        not source
        or source.get("provider") != "cirium-synthetic"
        or source.get("data_type") != "synthetic"
    ):
        return None

    field_sources = flight.get("field_sources") or {}
    for field in (
        "flight_number",
        "origin_airport",
        "destination_airport",
        "scheduled_departure",
        "scheduled_arrival",
    ):
        attribution = field_sources.get(f"operational_data.{field}") or {}
        if (
            attribution.get("provider") != "cirium-synthetic"
            or attribution.get("source_id") != source_id
            or operational.get(field) is None
        ):
            return None

    return {
        "flight_number": operational["flight_number"],
        "airline": operational.get("airline"),
        "origin_code": operational["origin_airport"],
        "destination_code": operational["destination_airport"],
        "scheduled_departure": operational["scheduled_departure"],
        "scheduled_arrival": operational["scheduled_arrival"],
    }


def _live_research_flight(
    flight_number: str,
    research_result: dict | None,
    airport: str | None,
) -> dict | None:
    if (
        not isinstance(research_result, dict)
        or research_result.get("data_mode") != "live"
        or research_result.get("status") not in {"success", "partial_success"}
        or (
            airport
            and str(research_result.get("airport_code") or "").strip().upper()
            != str(airport).strip().upper()
        )
    ):
        return None

    matches = [
        item for item in research_result.get("flights", [])
        if isinstance(item, dict)
        and str(item.get("requested_identifier") or "").strip().upper()
        == flight_number
    ]
    if len(matches) != 1:
        return None

    flight = matches[0]
    operational = flight.get("operational_data")
    providers = flight.get("providers")
    providers = providers if isinstance(providers, list) else []
    if (
        flight.get("status") != "found"
        or (
            flight.get("provider") != "cirium"
            and "cirium" not in providers
        )
        or flight.get("conflicts")
        or not isinstance(operational, dict)
        or str(operational.get("flight_number") or "").strip().upper()
        != flight_number
    ):
        return None

    source_id = flight.get("source_id")
    sources = {
        item.get("source_id"): item
        for item in research_result.get("sources", [])
        if isinstance(item, dict) and item.get("source_id")
    }
    source = sources.get(source_id)
    if (
        not source
        or source.get("provider") != "cirium"
        or source.get("data_type") != "live"
    ):
        return None

    field_sources = flight.get("field_sources")
    if not isinstance(field_sources, dict):
        return None
    for field in (
        "flight_number",
        "origin_airport",
        "destination_airport",
        "scheduled_departure",
        "scheduled_arrival",
    ):
        attribution = field_sources.get(f"operational_data.{field}")
        if (
            not isinstance(attribution, dict)
            or attribution.get("provider") != "cirium"
            or attribution.get("source_id") != source_id
            or operational.get(field) is None
        ):
            return None

    return {
        "flight_number": operational["flight_number"],
        "airline_iata": operational.get("airline_iata"),
        "airline": operational.get("airline"),
        "origin_code": operational["origin_airport"],
        "destination_code": operational["destination_airport"],
        "scheduled_departure": operational["scheduled_departure"],
        "scheduled_arrival": operational["scheduled_arrival"],
        "estimated_departure": operational.get("estimated_departure"),
        "estimated_arrival": operational.get("estimated_arrival"),
        "actual_departure": operational.get("actual_departure"),
        "actual_arrival": operational.get("actual_arrival"),
        "status": operational.get("status"),
        "departure_delay_minutes": operational.get("departure_delay_minutes"),
        "arrival_delay_minutes": operational.get("arrival_delay_minutes"),
        "departure_gate": operational.get("departure_gate"),
        "arrival_gate": operational.get("arrival_gate"),
        "departure_terminal": operational.get("departure_terminal"),
        "arrival_terminal": operational.get("arrival_terminal"),
        "aircraft_registration": operational.get("aircraft_registration"),
        "aircraft_type": operational.get("aircraft_type"),
        "field_sources": field_sources,
    }


def _snapshot_source_map(snapshot: dict) -> dict[str, dict]:
    return {
        item["source_id"]: item
        for item in (
            snapshot.get("sources")
            if isinstance(snapshot.get("sources"), list)
            else []
        )
        if isinstance(item, dict) and isinstance(item.get("source_id"), str)
    }


def _operational_risk(status: str, delay: int | None) -> dict:
    normalized_status = str(status or "unknown").lower()
    findings = []
    if normalized_status in {"cancelled", "diverted", "delayed"}:
        findings.append(f"Cirium reports flight status: {normalized_status}.")
    if isinstance(delay, int) and delay > 0:
        findings.append(f"Cirium reports a delay of {delay} minutes.")
    if findings:
        level = "reported_issue"
    elif normalized_status == "unknown" and delay is None:
        level = "unknown"
    else:
        level = "no_reported_issue"
    return {"status": level, "findings": findings}


def _snapshot_row_has_operational_risk(row: dict) -> bool:
    operational = row.get("operational_data")
    if not isinstance(operational, dict):
        return False
    direction = row.get("direction")
    delay_key = (
        "arrival_delay_minutes" if direction == "arrival"
        else "departure_delay_minutes" if direction == "departure"
        else None
    )
    delay = operational.get(delay_key) if delay_key else None
    if isinstance(delay, bool) or not isinstance(delay, int):
        delay = None
    return bool(_operational_risk(operational.get("status", "unknown"), delay)["findings"])


def _snapshot_resource_instance(
    raw_row: dict,
    *,
    airport: str,
    snapshot: dict,
    source_map: dict[str, dict],
) -> AnalysisFlightInstance:
    operational = raw_row.get("operational_data")
    operational = operational if isinstance(operational, dict) else {}
    direction = raw_row.get("direction")
    direction = direction if direction in {"arrival", "departure"} else None
    status = str(operational.get("status") or "unknown").lower()
    delay_field = (
        "arrival_delay_minutes" if direction == "arrival"
        else "departure_delay_minutes" if direction == "departure"
        else None
    )
    delay = operational.get(delay_field) if delay_field else None
    if isinstance(delay, bool) or not isinstance(delay, int):
        delay = None
    source_id = raw_row.get("source_id")
    source = source_map.get(source_id) if isinstance(source_id, str) else None
    freshness = {
        "snapshot_status": snapshot.get("snapshot_status", "unknown"),
        "cache_status": snapshot.get("cache_status", "unknown"),
        "stale": snapshot.get("stale"),
        "provider_retrieved_at": snapshot.get("provider_retrieved_at"),
        "cache_timestamp": snapshot.get("cache_timestamp"),
        "age_seconds": snapshot.get("provider_age_seconds"),
        "snapshot_fingerprint": snapshot.get("fingerprint"),
    }
    provenance = {
        "provider": source.get("provider", "unknown") if source else "unknown",
        "data_type": source.get("data_type", "unknown") if source else "unknown",
        "source_id": source_id,
        "retrieved_at": source.get("retrieved_at") if source else None,
        "field_sources": (
            raw_row.get("field_sources")
            if isinstance(raw_row.get("field_sources"), dict)
            else {}
        ),
    }
    missing_information = [
        f"Cirium did not provide {field}."
        for field in ("scheduled_departure", "scheduled_arrival", "airline")
        if not operational.get(field)
    ]
    if not source_id:
        missing_information.append("Cirium source identifier is missing.")
    return AnalysisFlightInstance(
        airport_code=airport,
        operating_date=_snapshot_operating_date(raw_row),
        snapshot_fingerprint=snapshot.get("fingerprint"),
        flight_instance_id=(
            str(raw_row["flight_id"]) if raw_row.get("flight_id") is not None else None
        ),
        flight_number=(
            str(operational["flight_number"])
            if operational.get("flight_number") else None
        ),
        direction=direction,
        airline=operational.get("airline"),
        airline_code=operational.get("airline_iata"),
        aircraft_registration=operational.get("aircraft_registration"),
        aircraft_type=operational.get("aircraft_type"),
        origin=operational.get("origin_airport"),
        destination=operational.get("destination_airport"),
        scheduled_departure=operational.get("scheduled_departure"),
        scheduled_arrival=operational.get("scheduled_arrival"),
        estimated_departure=operational.get("estimated_departure"),
        estimated_arrival=operational.get("estimated_arrival"),
        actual_departure=operational.get("actual_departure"),
        actual_arrival=operational.get("actual_arrival"),
        flight_status=status,
        gate=(
            operational.get("arrival_gate") if direction == "arrival"
            else operational.get("departure_gate")
        ),
        terminal=(
            operational.get("arrival_terminal") if direction == "arrival"
            else operational.get("departure_terminal")
        ),
        reported_delay_minutes=delay,
        reported_departure_delay_minutes=operational.get("departure_delay_minutes"),
        reported_arrival_delay_minutes=operational.get("arrival_delay_minutes"),
        operational_risk=_operational_risk(status, delay),
        weather_context=snapshot.get("weather") if isinstance(snapshot.get("weather"), dict) else {},
        data_freshness=freshness,
        source_provenance=provenance,
        missing_information=missing_information,
    )


def _snapshot_assessment(
    raw_row: dict,
    *,
    airport: str,
    snapshot: dict,
    source_map: dict[str, dict],
    operational_context: dict,
) -> tuple[dict, AnalysisFlightInstance]:
    operational = raw_row.get("operational_data")
    operational = operational if isinstance(operational, dict) else {}
    direction = raw_row.get("direction")
    direction = direction if direction in {"arrival", "departure"} else None
    flight_instance_id = raw_row.get("flight_id")
    flight_number = operational.get("flight_number")
    flight_id = str(flight_number or flight_instance_id or "unknown").strip().upper()
    source_id = raw_row.get("source_id")
    source = source_map.get(source_id) if isinstance(source_id, str) else None
    status = str(operational.get("status") or "unknown").lower()
    delay_field = (
        "arrival_delay_minutes" if direction == "arrival"
        else "departure_delay_minutes" if direction == "departure"
        else None
    )
    reported_delay = operational.get(delay_field) if delay_field else None
    if isinstance(reported_delay, bool) or not isinstance(reported_delay, int):
        reported_delay = None

    row = {
        "flight_number": flight_number,
        "airline_iata": operational.get("airline_iata"),
        "airline": operational.get("airline"),
        "origin_code": operational.get("origin_airport"),
        "destination_code": operational.get("destination_airport"),
        "scheduled_departure": operational.get("scheduled_departure"),
        "scheduled_arrival": operational.get("scheduled_arrival"),
        "field_sources": (
            raw_row.get("field_sources")
            if isinstance(raw_row.get("field_sources"), dict)
            else {}
        ),
    }
    outcome_already_observed = any(
        operational.get(field) is not None
        for field in ("actual_departure", "actual_arrival")
    )
    if status in {"cancelled", "diverted", "landed"} or outcome_already_observed:
        mapped = {
            "ok": False,
            "notes": [],
            "error": (
                "Prediction was not attempted because the flight is complete, "
                "cancelled, diverted, or has actual timestamps."
            ),
            "error_type": "not_eligible",
        }
    else:
        mapped = map_flight_row(row)
    assessment = {
        "flight_id": flight_id,
        "flight_instance_id": flight_instance_id,
        "route": (
            f"{operational.get('origin_airport')}-{operational.get('destination_airport')}"
            if operational.get("origin_airport") and operational.get("destination_airport")
            else None
        ),
        "origin": operational.get("origin_airport"),
        "destination": operational.get("destination_airport"),
        "status": "failed",
        "delay_probability": None,
        "expected_delay_minutes": None,
        "risk_level": None,
        "top_factors": [],
        "explanation_method": "unavailable",
        "prediction_timestamp": None,
        "warnings": list(mapped.get("notes") or []),
        "weather_source": None,
        "error": None,
        "error_type": None,
        "estimate": True,
    }
    if not mapped["ok"]:
        error_type = mapped.get("error_type", "invalid_input")
        assessment.update({
            "status": (
                "unsupported" if error_type == "unsupported_route"
                else "missing_features" if error_type == "missing_features"
                else "not_eligible" if error_type == "not_eligible"
                else "failed"
            ),
            "error": mapped["error"],
            "error_type": error_type,
        })
    else:
        mapped["model_input"]["feature_provenance"] = mapped.get(
            "feature_provenance", {}
        )
        tool = run_delay_tool(mapped["model_input"], flight_id)
        if tool["status"] == "ok":
            assessment.update({
                "status": "ok",
                "delay_probability": tool["delay_probability"],
                "expected_delay_minutes": tool["expected_delay_minutes"],
                "risk_level": tool["risk_level"],
                "top_factors": tool.get("top_factors", []),
                "explanation_method": tool.get("explanation_method", "unavailable"),
                "explanation_output": tool.get("explanation_output"),
                "prediction_timestamp": tool.get("prediction_timestamp"),
                "weather_source": tool.get("weather_source"),
                "model_identifier": tool.get("model_identifier", MODEL_IDENTIFIER),
                "model_domain": tool.get("model_domain", MODEL_DOMAIN),
                "classifier_target_definition": tool.get(
                    "classifier_target_definition",
                    "unknown_from_available_artifact_metadata",
                ),
                "model_provenance": tool.get("model_provenance", {}),
                "feature_provenance": tool.get("feature_provenance", {}),
                "warnings": assessment["warnings"] + list(tool.get("warnings", [])),
            })
        else:
            assessment.update({
                "status": (
                    "unavailable"
                    if tool.get("error_type") == "model_unavailable"
                    else "failed"
                ),
                "error": tool.get("error"),
                "error_type": tool.get("error_type"),
            })

    airport_gate = (
        operational.get("arrival_gate") if direction == "arrival"
        else operational.get("departure_gate")
    )
    airport_terminal = (
        operational.get("arrival_terminal") if direction == "arrival"
        else operational.get("departure_terminal")
    )
    missing_information = []
    for field in ("scheduled_departure", "scheduled_arrival", "airline"):
        if not operational.get(field):
            missing_information.append(f"Cirium did not provide {field}.")
    if not source_id:
        missing_information.append("Cirium source identifier is missing.")
    source_freshness = {
        "snapshot_status": snapshot.get("snapshot_status", "unknown"),
        "cache_status": snapshot.get("cache_status", "unknown"),
        "stale": snapshot.get("stale"),
        "provider_retrieved_at": snapshot.get("provider_retrieved_at"),
        "cache_timestamp": snapshot.get("cache_timestamp"),
        "age_seconds": snapshot.get("provider_age_seconds"),
        "snapshot_fingerprint": snapshot.get("fingerprint"),
    }
    provenance = {
        "provider": source.get("provider", "unknown") if source else "unknown",
        "data_type": source.get("data_type", "unknown") if source else "unknown",
        "source_id": source_id,
        "retrieved_at": source.get("retrieved_at") if source else None,
        "field_sources": (
            raw_row.get("field_sources")
            if isinstance(raw_row.get("field_sources"), dict)
            else {}
        ),
    }
    assessment.update({
        "direction": direction,
        "airline": operational.get("airline"),
        "flight_status": status,
        "gate": airport_gate,
        "terminal": airport_terminal,
        "reported_delay_minutes": reported_delay,
        "data_freshness": source_freshness,
        "source_provenance": provenance,
    })
    operational_context = operational_context or {}
    resource_item = AnalysisFlightInstance(
        airport_code=airport,
        operating_date=_snapshot_operating_date(raw_row),
        snapshot_fingerprint=snapshot.get("fingerprint"),
        flight_instance_id=(
            str(flight_instance_id) if flight_instance_id is not None else None
        ),
        flight_number=str(flight_number) if flight_number else None,
        direction=direction,
        airline=operational.get("airline"),
        airline_code=operational.get("airline_iata"),
        aircraft_registration=operational.get("aircraft_registration"),
        aircraft_type=operational.get("aircraft_type"),
        origin=operational.get("origin_airport"),
        destination=operational.get("destination_airport"),
        scheduled_departure=operational.get("scheduled_departure"),
        scheduled_arrival=operational.get("scheduled_arrival"),
        estimated_departure=operational.get("estimated_departure"),
        estimated_arrival=operational.get("estimated_arrival"),
        actual_departure=operational.get("actual_departure"),
        actual_arrival=operational.get("actual_arrival"),
        flight_status=status,
        gate=airport_gate,
        terminal=airport_terminal,
        reported_delay_minutes=reported_delay,
        reported_departure_delay_minutes=operational.get(
            "departure_delay_minutes"
        ),
        reported_arrival_delay_minutes=operational.get(
            "arrival_delay_minutes"
        ),
        predicted_delay_minutes=assessment["expected_delay_minutes"],
        delay_probability=assessment["delay_probability"],
        ml_risk=assessment["risk_level"],
        operational_risk=_operational_risk(status, reported_delay),
        weather_context=(
            snapshot.get("weather")
            if isinstance(snapshot.get("weather"), dict)
            else {}
        ),
        gate_context=operational_context.get("gate_result", {}),
        runway_context={
            "status": operational_context.get("runway_status", "unknown"),
            "metadata": operational_context.get("resources", {}).get(
                "runway_metadata", []
            ),
        },
        staff_context={
            "status": operational_context.get(
                "staff_availability_status", "unknown"
            ),
            "checks": operational_context.get("resources", {}).get(
                "staff_availability_checks", []
            ),
        },
        permission_context={
            "status": operational_context.get("permission_status", "unknown"),
            "request_supplied": operational_context.get("resources", {}).get(
                "permission_request_supplied", False
            ),
        },
        data_freshness=source_freshness,
        source_provenance=provenance,
        feature_provenance=assessment.get("feature_provenance", {}),
        missing_information=missing_information,
        ml_status=assessment["status"],
        model_identifier=assessment.get("model_identifier"),
        model_domain=assessment.get("model_domain", MODEL_DOMAIN),
        model_provenance=assessment.get("model_provenance", {}),
        model_limitations=[LIMITATIONS_TEXT, *assessment["warnings"]],
        explanation_method=assessment["explanation_method"],
        top_factors=assessment["top_factors"],
    )
    return assessment, resource_item


def assess_flight(
    flight_number: str,
    *,
    input_data_mode: str = "unknown",
    research_result: dict | None = None,
    workflow_id: str | None = None,
    airport: str | None = None,
) -> dict:
    if input_data_mode == "synthetic":
        row = _synthetic_research_flight(
            flight_number,
            research_result,
            workflow_id,
            airport,
        )
        if row is None:
            return {
                "flight_id": flight_number,
                "route": None,
                "origin": None,
                "destination": None,
                "status": "failed",
                "delay_probability": None,
                "expected_delay_minutes": None,
                "risk_level": None,
                "top_factors": [],
                "warnings": [],
                "weather_source": None,
                "error": (
                    "Flight not found in this workflow's verified "
                    "synthetic Research Agent evidence"
                ),
                "error_type": "not_found",
                "estimate": True,
            }
    elif input_data_mode == "live" and isinstance(research_result, dict):
        row = _live_research_flight(flight_number, research_result, airport)
        if row is None:
            return {
                "flight_id": flight_number,
                "route": None,
                "origin": None,
                "destination": None,
                "status": "failed",
                "delay_probability": None,
                "expected_delay_minutes": None,
                "risk_level": None,
                "top_factors": [],
                "warnings": [],
                "weather_source": None,
                "error": (
                    "No unique flight with verified live Cirium provenance was "
                    "found in the Research Agent result."
                ),
                "error_type": "not_found",
                "estimate": True,
            }
    else:
        row = lookup_flight_by_number(flight_number)

    if row is None:
        return {
            "flight_id": flight_number,
            "route": None,
            "origin": None,
            "destination": None,
            "status": "failed",
            "delay_probability": None,
            "expected_delay_minutes": None,
            "risk_level": None,
            "top_factors": [],
            "warnings": [],
            "weather_source": None,
            "error": "Flight not found",
            "error_type": "not_found",
            "estimate": True,
        }

    route = f"{row.get('origin_code')}-{row.get('destination_code')}"
    origin = row.get("origin_code")
    destination = row.get("destination_code")
    if (
        str(row.get("status") or "").lower() in {"cancelled", "diverted", "landed"}
        or row.get("actual_departure") is not None
        or row.get("actual_arrival") is not None
    ):
        return {
            "flight_id": flight_number,
            "route": route,
            "origin": origin,
            "destination": destination,
            "status": "not_eligible",
            "delay_probability": None,
            "expected_delay_minutes": None,
            "risk_level": None,
            "top_factors": [],
            "warnings": [],
            "weather_source": None,
            "error": (
                "Prediction was not attempted because the flight is complete, "
                "cancelled, diverted, or has actual timestamps."
            ),
            "error_type": "not_eligible",
            "estimate": True,
        }
    mapped = map_flight_row(row)
    if not mapped["ok"]:
        return {
            "flight_id": flight_number,
            "route": route,
            "origin": origin,
            "destination": destination,
            "status": (
                "unsupported" if mapped.get("error_type") == "unsupported_route"
                else "missing_features"
                if mapped.get("error_type") == "missing_features"
                else "failed"
            ),
            "delay_probability": None,
            "expected_delay_minutes": None,
            "risk_level": None,
            "top_factors": [],
            "warnings": list(mapped["notes"]),
            "weather_source": None,
            "error": mapped["error"],
            "error_type": mapped.get("error_type", "invalid_input"),
            "estimate": True,
        }

    mapped["model_input"]["feature_provenance"] = mapped.get(
        "feature_provenance", {}
    )
    tool = run_delay_tool(mapped["model_input"], flight_number)
    if tool["status"] != "ok":
        return {
            "flight_id": flight_number,
            "route": route,
            "origin": origin,
            "destination": destination,
            "status": "failed",
            "delay_probability": None,
            "expected_delay_minutes": None,
            "risk_level": None,
            "top_factors": [],
            "warnings": [],
            "weather_source": None,
            "error": tool["error"],
            "error_type": tool["error_type"],
            "estimate": True,
        }

    return {
        "flight_id": flight_number,
        "route": route,
        "origin": origin,
        "destination": destination,
        "status": "ok",
        "delay_probability": tool["delay_probability"],
        "expected_delay_minutes": tool["expected_delay_minutes"],
        "risk_level": tool["risk_level"],
        "top_factors": tool["top_factors"],
        "explanation_method": tool.get("explanation_method", "unavailable"),
        "explanation_output": tool.get("explanation_output"),
        "prediction_timestamp": tool.get("prediction_timestamp"),
        "model_identifier": tool.get("model_identifier", MODEL_IDENTIFIER),
        "model_domain": tool.get("model_domain", MODEL_DOMAIN),
        "classifier_target_definition": tool.get(
            "classifier_target_definition",
            "unknown_from_available_artifact_metadata",
        ),
        "model_provenance": tool.get("model_provenance", {}),
        "feature_provenance": tool.get("feature_provenance", {}),
        "warnings": list(tool.get("warnings", [])) + mapped["notes"],
        "weather_source": tool["weather_source"],
        "error": None,
        "estimate": True,
    }


def run_analysis(
    flight_numbers,
    extra_notes=None,
    summary_writer=None,
    input_data_mode="unknown",
    research_result=None,
    workflow_id=None,
    airport=None,
    operational_context=None,
    include_snapshot_predictions=True,
    prediction_identity_keys=None,
):
    notes = list(extra_notes or [])
    research_result = research_result if isinstance(research_result, dict) else {}
    airport_snapshot = research_result.get("airport_snapshot")
    resource_context = None
    snapshot_summary = None

    if isinstance(airport_snapshot, dict):
        airport = str(
            airport_snapshot.get("airport_code") or airport or ""
        ).strip().upper()
        raw_rows = airport_snapshot.get("rows")
        raw_rows = raw_rows if isinstance(raw_rows, list) else []
        errors = (
            airport_snapshot.get("errors")
            if isinstance(airport_snapshot.get("errors"), list)
            else []
        )
        if airport_snapshot.get("stale"):
            notes.append(
                "The airport-board snapshot is stale; operational analysis is retrospective."
            )
        for error in errors:
            if isinstance(error, dict):
                notes.append(
                    "Airport-board provider issue: "
                    + str(error.get("message") or error.get("code") or "unknown error")
                )
        seen_instances = set()
        unique_rows = []
        duplicates = 0
        malformed_rows = 0
        for index, row in enumerate(raw_rows):
            if not isinstance(row, dict):
                malformed_rows += 1
                notes.append(f"Snapshot row {index + 1} was malformed and was not assessed.")
                continue
            operational = row.get("operational_data")
            operational = operational if isinstance(operational, dict) else {}
            identity = snapshot_identity_key(airport, row)
            if not identity:
                identity = "|".join(str(operational.get(key) or "") for key in (
                    "flight_number", "origin_airport", "destination_airport",
                    "scheduled_departure", "scheduled_arrival",
                ))
            if not identity:
                identity = f"unidentified-row-{index}"
            if identity in seen_instances:
                duplicates += 1
                continue
            seen_instances.add(identity)
            unique_rows.append(row)

        selected_rows = unique_rows
        not_processed = 0
        source_map = _snapshot_source_map(airport_snapshot)
        if prediction_identity_keys is None:
            resolved_selections, _ = resolve_snapshot_flight_selections(
                airport,
                airport_snapshot,
                list(flight_numbers or []),
            )
            prediction_identity_keys = {
                item["identity_key"] for item in resolved_selections
            }
        prediction_identity_keys = set(prediction_identity_keys or [])
        assessments = []
        resource_flights = []
        for row in selected_rows:
            should_predict = (
                include_snapshot_predictions
                and snapshot_identity_key(airport, row) in prediction_identity_keys
            )
            if should_predict:
                assessment, resource_item = _snapshot_assessment(
                    row,
                    airport=airport,
                    snapshot=airport_snapshot,
                    source_map=source_map,
                    operational_context=operational_context or {},
                )
                assessments.append(assessment)
            else:
                resource_item = _snapshot_resource_instance(
                    row,
                    airport=airport,
                    snapshot=airport_snapshot,
                    source_map=source_map,
                )
            resource_flights.append(resource_item)

        data_source = (
            "cirium"
            if any(
                source.get("provider") == "cirium"
                and source.get("data_type") == "live"
                for source in source_map.values()
            )
            else "synthetic"
            if any(
                source.get("provider") == "cirium-synthetic"
                for source in source_map.values()
            )
            else "unknown"
        )
        snapshot_summary = {
            "total_flight_instances_received": len(raw_rows),
            "flights_assessed": len(assessments) if include_snapshot_predictions else len(resource_flights),
            "successful_predictions": sum(item["status"] == "ok" for item in assessments),
            "unsupported_flights": sum(item["status"] == "unsupported" for item in assessments),
            "missing_feature_flights": sum(item["status"] == "missing_features" for item in assessments),
            "failed_predictions": sum(item["status"] == "failed" for item in assessments),
            "unavailable_predictions": sum(item["status"] == "unavailable" for item in assessments),
            "not_eligible_flights": sum(item["status"] == "not_eligible" for item in assessments),
            "high_risk_flights": sum(item["risk_level"] == "High" for item in assessments),
            "medium_risk_flights": sum(item["risk_level"] == "Medium" for item in assessments),
            "low_risk_flights": sum(item["risk_level"] == "Low" for item in assessments),
            "operational_risk_findings": sum(
                _snapshot_row_has_operational_risk(row)
                for row in selected_rows
            ),
            "duplicates_removed": duplicates,
            "not_processed": not_processed,
            "malformed_rows": malformed_rows,
            "not_assessed_count": not_processed + malformed_rows,
            "data_source": data_source,
            "snapshot_status": airport_snapshot.get("snapshot_status", "unknown"),
            "snapshot_freshness": {
                "cache_status": airport_snapshot.get("cache_status", "unknown"),
                "stale": airport_snapshot.get("stale"),
                "provider_retrieved_at": airport_snapshot.get("provider_retrieved_at"),
                "cache_timestamp": airport_snapshot.get("cache_timestamp"),
                "age_seconds": airport_snapshot.get("provider_age_seconds"),
            },
            "analysis_timestamp": datetime.now(timezone.utc).isoformat(),
        }
        snapshot_sources = airport_snapshot.get("sources")
        snapshot_sources = snapshot_sources if isinstance(snapshot_sources, list) else []
        source_provenance = [
            source for source in snapshot_sources if isinstance(source, dict)
        ]
        snapshot_missing_information = airport_snapshot.get("missing_information")
        snapshot_missing_information = (
            snapshot_missing_information
            if isinstance(snapshot_missing_information, list)
            else []
        )
        missing_information = [
            str(item) for item in snapshot_missing_information if item
        ]
        for error in errors:
            if isinstance(error, dict):
                missing_information.append(
                    str(error.get("message") or error.get("code") or "Snapshot provider error.")
                )
        resource_context_model = AnalysisResourceContext(
            airport_code=airport,
            analysis_timestamp=snapshot_summary["analysis_timestamp"],
            snapshot_fingerprint=airport_snapshot.get("fingerprint"),
            data_source=snapshot_summary["data_source"],
            snapshot_status=snapshot_summary["snapshot_status"],
            data_freshness=snapshot_summary["snapshot_freshness"],
            source_provenance=source_provenance,
            missing_information=list(dict.fromkeys(missing_information)),
            flight_instances=resource_flights,
        )
        resource_context = (
            resource_context_model.model_dump(mode="json")
        )
        if not include_snapshot_predictions:
            return {
                "status": "unavailable" if not resource_flights and errors else "completed",
                "airport_summary": snapshot_summary,
                "resource_context": resource_context,
            }
    else:
        requested = []
        seen = set()
        for value in flight_numbers or []:
            flight_number = str(value).strip().upper()
            if flight_number and flight_number not in seen:
                seen.add(flight_number)
                requested.append(flight_number)
        if len(requested) > MAX_FLIGHTS:
            dropped = requested[MAX_FLIGHTS:]
            requested = requested[:MAX_FLIGHTS]
            notes.append(
                f"Only the first {MAX_FLIGHTS} flights were analysed. "
                f"Not analysed: {', '.join(dropped)}."
            )
        assessments = [
            assess_flight(
                value,
                input_data_mode=input_data_mode,
                research_result=research_result,
                workflow_id=workflow_id,
                airport=airport,
            )
            for value in requested
        ]

    ok = [item for item in assessments if item["status"] == "ok"]
    if ok:
        model_loading_status = "loaded"
    elif any(item.get("error_type") == "model_unavailable" for item in assessments):
        model_loading_status = "unavailable"
    elif any(item.get("error_type") == "prediction_failed" for item in assessments):
        model_loading_status = "failed"
    else:
        model_loading_status = "not_attempted"
    counts = {
        "High": sum(item["risk_level"] == "High" for item in ok),
        "Medium": sum(item["risk_level"] == "Medium" for item in ok),
        "Low": sum(item["risk_level"] == "Low" for item in ok),
        "failed": sum(item["status"] == "failed" for item in assessments),
        "unsupported": sum(item["status"] == "unsupported" for item in assessments),
        "missing_features": sum(item["status"] == "missing_features" for item in assessments),
        "unavailable": sum(item["status"] == "unavailable" for item in assessments),
        "not_eligible": sum(item["status"] == "not_eligible" for item in assessments),
    }
    ranked = sorted(ok, key=lambda item: item["delay_probability"], reverse=True)
    average = (
        round(sum(item["delay_probability"] for item in ok) / len(ok), 3)
        if ok else None
    )

    if not assessments:
        notes.append(
            "The airport-board snapshot contained no flight records."
            if isinstance(airport_snapshot, dict)
            else "No flights were given to analyse."
        )
    for assessment in assessments:
        if assessment["status"] in {"failed", "unsupported", "missing_features", "unavailable"}:
            notes.append(f"{assessment['flight_id']}: could not be assessed. {assessment['error']}")
        elif assessment.get("warnings"):
            notes.extend(f"{assessment['flight_id']}: {warning}" for warning in assessment["warnings"])

    observed_sources = (
        resource_context.get("source_provenance", [])
        if isinstance(resource_context, dict)
        else (
            research_result.get("sources")
            if isinstance(research_result.get("sources"), list)
            else []
        )
    )
    has_cirium_live_source = any(
        isinstance(source, dict)
        and source.get("provider") == "cirium"
        and source.get("data_type") == "live"
        for source in observed_sources
    )
    normalized_mode = (
        "synthetic" if input_data_mode == "synthetic"
        else "live" if input_data_mode in {"live", "stale_cached"} or has_cirium_live_source
        else "unknown"
    )
    verified_synthetic_source = any(
        isinstance(source, dict)
        and source.get("provider") == "cirium-synthetic"
        and source.get("data_type") == "synthetic"
        for source in (
            research_result.get("sources")
            if isinstance(research_result.get("sources"), list)
            else []
        )
    )
    all_models_unavailable = bool(assessments) and all(
        item.get("error_type") == "model_unavailable" for item in assessments
    )
    result_status = (
        "unavailable"
        if not assessments and isinstance(airport_snapshot, dict) and errors
        else "completed"
        if not assessments and isinstance(airport_snapshot, dict)
        else "unavailable"
        if not ok and all_models_unavailable
        else "completed"
        if assessments
        else "failed"
    )
    summary_text = (
        f"Airport {airport}: received {snapshot_summary['total_flight_instances_received']} "
        f"flight instances, assessed {snapshot_summary['flights_assessed']}; "
        f"{snapshot_summary['successful_predictions']} predictions, "
        f"{snapshot_summary['unsupported_flights']} unsupported, "
        f"{snapshot_summary['missing_feature_flights']} missing features, "
        f"{snapshot_summary['failed_predictions']} failed, and "
        f"{snapshot_summary['operational_risk_findings']} reported operational risk finding(s)."
        if snapshot_summary is not None
        else (
            "No valid delay estimates were produced."
            if not ok
            else f"Estimated delay risk for {len(ok)} flight(s): "
                 f"{counts['High']} high, {counts['Medium']} medium, {counts['Low']} low."
        )
    )
    result = {
        "status": result_status,
        "flights_analysed": len(assessments),
        "assessments": assessments,
        "counts": counts,
        "average_delay_probability": average,
        "highest_risk": [item["flight_id"] for item in ranked[:3]],
        "notes": notes,
        "summary": summary_text,
        "summary_source": "template",
        "estimate": True,
        "model_available": model_available(),
        "model_loading_status": model_loading_status,
        "input_data_mode": normalized_mode,
        "model_version": MODEL_IDENTIFIER if ok else None,
        "model_identifier": MODEL_IDENTIFIER if ok else None,
        "model_domain": MODEL_DOMAIN,
        "model_provenance": (
            ok[0].get("model_provenance", {}) if ok else {}
        ),
        "model_limitations": LIMITATIONS_TEXT,
        "classifier_target_definition": "unknown_from_available_artifact_metadata",
        "source_provenance": (
            "cirium" if has_cirium_live_source
            else "synthetic" if verified_synthetic_source
            else "unconfirmed"
        ),
        "disclaimer": "Estimate for decision support only. A person makes the final decision.",
        "limitations": LIMITATIONS_TEXT,
    }
    if snapshot_summary is not None:
        result["airport_summary"] = snapshot_summary
        result["resource_context"] = resource_context
    return result
