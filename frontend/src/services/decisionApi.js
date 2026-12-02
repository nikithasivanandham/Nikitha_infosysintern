import api from "../api";

export async function getDecisionAnalyses() {
  const { data } = await api.get("/api/decisions");
  if (!data || !Array.isArray(data.analyses) || !data.overview) {
    throw new Error("Invalid decision analysis response.");
  }
  return data;
}

export async function getDecisionQueue(options = {}) {
  const { data } = await api.get("/api/decisions/queue", {
    params: options,
  });
  if (
    !data ||
    !data.counters ||
    !data.cases ||
    !Array.isArray(data.cases.items) ||
    !data.history_runs ||
    !Array.isArray(data.history_runs.items)
  ) {
    throw new Error("Invalid decision queue response.");
  }
  return data;
}

export async function analyzeAirportOperations(airportCode) {
  const airport = String(airportCode || "").trim().toUpperCase();
  if (!/^[A-Z]{3,4}$/.test(airport)) {
    throw new Error("Enter a valid 3- or 4-letter airport code.");
  }
  const { data } = await api.post("/api/decisions/analyze", {
    airport_code: airport,
  });
  if (!data || !Array.isArray(data.findings) || !Array.isArray(data.recommendations)) {
    throw new Error("Invalid decision analysis response.");
  }
  return data;
}

export async function getDecisionAnalysis(analysisId) {
  const id = String(analysisId || "").trim();
  if (!id) throw new Error("Analysis ID is required.");
  const { data } = await api.get(`/api/decisions/${encodeURIComponent(id)}`);
  return data;
}

export async function getDecisionAudit(analysisId) {
  const id = String(analysisId || "").trim();
  if (!id) throw new Error("Analysis ID is required.");
  const { data } = await api.get(`/api/decisions/${encodeURIComponent(id)}/audit`);
  if (!data || !Array.isArray(data.audit)) {
    throw new Error("Invalid decision audit response.");
  }
  return data.audit;
}

export async function getDecisionAgentRuns() {
  const { data } = await api.get("/api/decisions/runs");
  if (!data || !Array.isArray(data.runs)) {
    throw new Error("Invalid decision-agent monitoring response.");
  }
  return data.runs;
}
