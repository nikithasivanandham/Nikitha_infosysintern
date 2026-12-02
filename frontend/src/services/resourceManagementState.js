const sessions = new Map();

function getSessionState(sessionKey) {
  const key = String(sessionKey || "");
  if (!sessions.has(key)) {
    sessions.set(key, {
      view: null,
      assessments: new Map(),
      inFlight: new Map(),
    });
  }
  return sessions.get(key);
}

function normalizeAirport(airport) {
  return String(airport || "").trim().toUpperCase();
}

function assessmentKey(airport, dataMode) {
  return `${normalizeAirport(airport)}\u0000${String(dataMode || "unknown").toLowerCase()}`;
}

export function getAuthenticatedSessionKey() {
  return typeof window === "undefined"
    ? ""
    : window.sessionStorage.getItem("airport-access-token") || "";
}

export function getResourceManagementView(sessionKey) {
  return getSessionState(sessionKey).view;
}

export function saveResourceManagementView(sessionKey, view) {
  getSessionState(sessionKey).view = view;
}

export function getResourceAssessment(sessionKey, airport, dataMode) {
  const assessments = getSessionState(sessionKey).assessments;
  const code = normalizeAirport(airport);
  if (dataMode && dataMode !== "unknown") {
    return assessments.get(assessmentKey(code, dataMode)) || null;
  }
  const matches = [...assessments.entries()]
    .filter(([key]) => key.startsWith(`${code}\u0000`))
    .map(([, assessment]) => assessment);
  return matches.sort((left, right) => right.savedAt - left.savedAt)[0] || null;
}

export function deriveResourceFreshness(result, now = Date.now()) {
  const freshness = { ...result?.data_freshness };
  const retrievedAt = Date.parse(freshness.provider_retrieved_at || "");
  const ttl = freshness.cache_ttl_seconds;
  if (
    !Number.isFinite(retrievedAt)
    || typeof ttl !== "number"
    || !Number.isFinite(ttl)
  ) return freshness;

  const ageSeconds = Math.max(0, (now - retrievedAt) / 1000);
  const stale = freshness.stale === true
    || freshness.snapshot_status === "STALE_CACHED"
    || ttl <= 0
    || ageSeconds > ttl;
  return {
    ...freshness,
    age_seconds: ageSeconds,
    stale,
    snapshot_status: stale ? "STALE_CACHED" : freshness.snapshot_status,
  };
}

export function saveResourceAssessment(sessionKey, airport, dataMode, result) {
  const entry = { result, savedAt: Date.now() };
  getSessionState(sessionKey).assessments.set(
    assessmentKey(airport, dataMode),
    entry,
  );
  return entry;
}

export function runResourceAssessmentOnce(sessionKey, airport, dataMode, request) {
  const requests = getSessionState(sessionKey).inFlight;
  const key = assessmentKey(airport, dataMode);
  const existing = requests.get(key);
  if (existing) return existing;

  const pending = Promise.resolve().then(request);
  requests.set(key, pending);
  const clear = () => {
    if (requests.get(key) === pending) requests.delete(key);
  };
  pending.then(clear, clear);
  return pending;
}

export function clearResourceManagementState(sessionKey) {
  if (sessionKey === undefined) {
    sessions.clear();
  } else {
    sessions.delete(String(sessionKey || ""));
  }
}

if (typeof window !== "undefined") {
  let observedSessionKey = getAuthenticatedSessionKey();
  window.addEventListener("airport-logout", () => {
    clearResourceManagementState();
    observedSessionKey = "";
  });
  window.addEventListener("airport-login", () => {
    clearResourceManagementState();
    observedSessionKey = getAuthenticatedSessionKey();
  });
  window.addEventListener("storage", () => {
    const currentSessionKey = getAuthenticatedSessionKey();
    if (currentSessionKey !== observedSessionKey) {
      clearResourceManagementState();
      observedSessionKey = currentSessionKey;
    }
  });
}
