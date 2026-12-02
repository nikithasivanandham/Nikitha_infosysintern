function isRecord(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isTime(value) {
  return typeof value === "string" && /^([01]\d|2[0-3]):[0-5]\d$/.test(value);
}

function toMinutes(value) {
  const [hours, minutes] = value.split(":").map(Number);
  return hours * 60 + minutes;
}

export function buildOperationalWorkflowInputs(value, airportCode) {
  const context = isRecord(value) ? value : {};
  const input = {};
  const gateValues = [
    context.gateFlight,
    context.gateId,
    context.gateStart,
    context.gateEnd,
  ];

  if (gateValues.some((item) => typeof item === "string" && item.trim())) {
    if (!/^[A-Z]{3}$/.test(airportCode)) {
      throw new Error("Gate checks require a three-letter airport code.");
    }
    if (
      typeof context.gateFlight !== "string" ||
      !context.gateFlight.trim() ||
      typeof context.gateId !== "string" ||
      !context.gateId.trim() ||
      !isTime(context.gateStart) ||
      !isTime(context.gateEnd)
    ) {
      throw new Error(
        "Complete the gate flight, gate ID, and time window, or clear all gate fields.",
      );
    }

    const startMinute = toMinutes(context.gateStart);
    const endMinute = toMinutes(context.gateEnd);
    if (endMinute <= startMinute) {
      throw new Error(
        "Gate checks require an end time later than the start time on the same day.",
      );
    }
    input.gate_request = {
      airport_code: airportCode,
      flight_number: context.gateFlight.trim().toUpperCase(),
      gate_id: context.gateId.trim().toUpperCase(),
      start_minute: startMinute,
      end_minute: endMinute,
    };
  }

  if (typeof context.runwayCode === "string" && context.runwayCode.trim()) {
    input.runway_code = context.runwayCode.trim().toUpperCase();
  }

  const staffIds = Array.isArray(context.staffIds)
    ? context.staffIds.filter(
        (staffId) => typeof staffId === "string" && staffId.trim(),
      )
    : [];
  const staffDetailsPresent = [
    context.staffDate,
    context.staffStart,
    context.staffEnd,
  ].some((item) => typeof item === "string" && item.trim());
  if (staffIds.length > 0 || staffDetailsPresent) {
    if (
      staffIds.length === 0 ||
      typeof context.staffDate !== "string" ||
      !/^\d{4}-\d{2}-\d{2}$/.test(context.staffDate) ||
      !isTime(context.staffStart) ||
      !isTime(context.staffEnd) ||
      context.staffStart === context.staffEnd
    ) {
      throw new Error(
        "Select staff and provide a date and distinct start/end times, or clear the staff fields.",
      );
    }
    if (!/^[A-Z]{3}$/.test(airportCode)) {
      throw new Error("Staff checks require a three-letter airport code.");
    }
    input.staff_availability_checks = staffIds.map((staffId) => ({
      staff_id: staffId.trim(),
      requested_date: context.staffDate,
      start_time: context.staffStart,
      end_time: context.staffEnd,
    }));
  }

  if (
    typeof context.permissionRequestId === "string" &&
    context.permissionRequestId.trim()
  ) {
    input.permission_request_id = context.permissionRequestId.trim();
  }

  return input;
}

export function getAirportRunwayOptions(value) {
  if (!isRecord(value) || !Array.isArray(value.runways)) {
    return [];
  }
  return value.runways.filter(
    (runway) =>
      isRecord(runway) &&
      typeof runway.code === "string" &&
      runway.code.trim(),
  );
}
