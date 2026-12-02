function normalizeAirportCode(airportCode) {
  return String(airportCode || "").trim().toUpperCase();
}

export function getAirportStaffAssessments(staff, airportCode) {
  const selectedAirport = normalizeAirportCode(airportCode);
  if (!selectedAirport || !Array.isArray(staff)) return [];

  return staff.filter((member) => (
    member?.staff_id
    && normalizeAirportCode(member.airport_code) === selectedAirport
  ));
}

export function hasLegacyStaffNameSchema(staff, mappingVersion) {
  return Array.isArray(staff) && staff.some((member) => (
    member?.staff_id
    && (
      !Object.prototype.hasOwnProperty.call(member, "full_name")
      || (
        mappingVersion !== 1
        && !String(member.full_name || "").trim()
      )
    )
  ));
}

export function getResourceStaffName(member) {
  if (!Object.prototype.hasOwnProperty.call(member || {}, "full_name")) {
    return "Reassess to load";
  }
  return String(member.full_name || "").trim() || "Not recorded";
}

export function getResourceStaffTask(member, airportCode) {
  const selectedAirport = normalizeAirportCode(airportCode);
  const tasks = Array.from(new Set(
    (Array.isArray(member?.allocations) ? member.allocations : [])
      .filter((allocation) => (
        normalizeAirportCode(allocation?.airport_code) === selectedAirport
      ))
      .map((allocation) => String(allocation?.task_name || "").trim())
      .filter(Boolean),
  ));

  const role = String(member?.role || "").trim();
  return tasks.join(", ") || (
    role
      ? `${role} (recorded role; not a current task assignment)`
      : "Not recorded"
  );
}
