const API_BASE = (import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000/api/v1").replace(/\/$/, "");

async function parseJson(response) {
  const text = await response.text();
  if (!text) {
    return {};
  }
  try {
    return JSON.parse(text);
  } catch (error) {
    throw new Error(`Backend returned invalid JSON (${response.status})`);
  }
}

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const payload = await parseJson(response);
  if (!response.ok || payload.ok === false) {
    const message = payload?.error?.message || `Request failed (${response.status})`;
    throw new Error(message);
  }
  return payload.data;
}

export function getSystemStatus() {
  return request("/system/status");
}

export function listRuns() {
  return request("/runs");
}

export function listLaunchSlates() {
  return request("/launch/slates");
}

export function createLaunchRun(payload) {
  return request("/launch/runs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function getLaunchRun(runId) {
  return request(`/launch/runs/${encodeURIComponent(runId)}`);
}

export function getRun(runId) {
  return request(`/runs/${encodeURIComponent(runId)}`);
}

export function getRunArtifact(runId, name) {
  const query = new URLSearchParams({ name });
  return request(`/runs/${encodeURIComponent(runId)}/artifact?${query.toString()}`);
}

export function listSessions() {
  return request("/sessions");
}

export function getSession(sessionId) {
  return request(`/sessions/${encodeURIComponent(sessionId)}`);
}

export function createSession(payload) {
  return request("/sessions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function forkSession(sessionId, payload = {}) {
  return request(`/sessions/${encodeURIComponent(sessionId)}/fork`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function attachRun(sessionId, runId) {
  return request(`/sessions/${encodeURIComponent(sessionId)}/attach-run`, {
    method: "POST",
    body: JSON.stringify({ runId }),
  });
}

export function sendSessionMessage(sessionId, payload) {
  return request(`/sessions/${encodeURIComponent(sessionId)}/message`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listLearningRecommendations() {
  return request("/learning/recommendations");
}

export function getLearningRecommendation(learningId) {
  return request(`/learning/recommendations/${encodeURIComponent(learningId)}`);
}

export function listLearningInbox() {
  return request("/learning/inbox");
}

export function getLearningInboxItem(learningId) {
  return request(`/learning/inbox/${encodeURIComponent(learningId)}`);
}

export function getLearningOperationsSummary() {
  return request("/learning/operations/summary");
}

export function getLearningOperationsEscalations() {
  return request("/learning/operations/escalations");
}

export function getLearningOperationsFollowUps() {
  return request("/learning/operations/followups");
}

export function getLearningOperationsHealth() {
  return request("/learning/operations/health");
}

export function refreshLearningOperationsSweep() {
  return request("/learning/operations/refresh-stale", {
    method: "POST",
  });
}

export function previewDecision(payload) {
  return request("/learning/preview-decision", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function refreshReview(payload) {
  return request("/learning/refresh-review", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function applyDecision(payload) {
  return request("/learning/apply-decision", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
