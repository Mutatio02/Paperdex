import { requestFailureCopy } from "./status-copy.js";

const configuredBaseUrl = import.meta.env?.VITE_API_BASE_URL?.trim() ?? "";
const API_BASE_URL = configuredBaseUrl.replace(/\/$/, "");

async function request(path, options = {}) {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...options.headers,
    },
  });

  if (!response.ok) {
    let message = requestFailureCopy(response.status);
    try {
      const body = await response.json();
      if (response.status < 500 && response.status !== 429) message = body.detail ?? message;
    } catch {
      // Keep the status-based fallback when the server did not return JSON.
    }
    throw new Error(message);
  }
  return response.json();
}

export function resolvePaperTitle(title, { arxivId } = {}) {
  return request("/api/papers/resolve", {
    method: "POST",
    body: JSON.stringify({ title, arxiv_id: arxivId ?? null }),
  });
}

export function getPaperSuggestions(query, { signal } = {}) {
  const params = new URLSearchParams({
    q: query,
    limit: "6",
  });
  return request(`/api/papers/suggestions?${params}`, { signal });
}

export function getIntegrationStatus({ signal } = {}) {
  return request("/api/integrations/status", { signal });
}

export function getSavedIntegrationKeys({ signal } = {}) {
  return request("/api/integrations/keys", { signal });
}

export function saveIntegrationKeys(changes) {
  return request("/api/integrations/keys", {
    method: "PUT",
    body: JSON.stringify(changes),
  });
}

export function getJournalSupport() {
  return request("/api/journals/support");
}

export function createPaperWorkspace(candidate) {
  return request("/api/workspaces", {
    method: "POST",
    body: JSON.stringify({
      title: candidate.title,
      arxiv_id: candidate.arxiv_id ?? null,
      doi: candidate.doi,
      openalex_id: candidate.openalex_id ?? null,
      metadata: {
        authors: candidate.authors,
        abstract: candidate.abstract,
        published_at: candidate.published_at,
        updated_at: candidate.updated_at,
        pdf_url: candidate.pdf_url,
        primary_category: candidate.primary_category,
        categories: candidate.categories,
        arxiv_version: candidate.arxiv_version,
        comment: candidate.comment,
        journal_ref: candidate.journal_ref,
        record_url: candidate.record_url,
        record_source: candidate.record_source,
        openalex_id: candidate.openalex_id,
      },
    }),
  });
}

export function getPaperWorkspace(contextId) {
  return request(`/api/workspaces/${encodeURIComponent(contextId)}`);
}

export function getWorkspacePdfUrl(contextId) {
  return `${API_BASE_URL}/api/workspaces/${encodeURIComponent(contextId)}/pdf`;
}

export function exportWorkspaceToZotero(contextId) {
  return request(`/api/workspaces/${encodeURIComponent(contextId)}/zotero`, {
    method: "POST",
  });
}

export function getWorkspaceRelatedPapers(contextId, { limit = 5, order = "recommended" } = {}) {
  const params = new URLSearchParams({ limit: String(limit), order });
  return request(
    `/api/workspaces/${encodeURIComponent(contextId)}/related?${params}`,
  );
}

export function getConferenceDeadlines() {
  return request("/api/conferences/deadlines");
}

export function getGeminiRecommendations(contextId, kind, { signal } = {}) {
  return request(
    `/api/workspaces/${encodeURIComponent(contextId)}/gemini?kind=${encodeURIComponent(kind)}`,
    { method: "POST", signal },
  );
}

export function getWorkspaceChanges(contextId) {
  return request(`/api/workspaces/${encodeURIComponent(contextId)}/changes`);
}

export function getWorkspaceCitations(contextId, { offset = 0, limit = 20, provider = "" } = {}) {
  const params = new URLSearchParams({
    offset: String(offset),
    limit: String(limit),
  });
  if (provider) params.set("provider", provider);
  return request(
    `/api/workspaces/${encodeURIComponent(contextId)}/citations?${params}`,
  );
}

export function subscribeToWorkspace(contextId, handlers, { includeJournals = false } = {}) {
  return subscribeToEvents(
    `/api/workspaces/${encodeURIComponent(contextId)}/events?include_journals=${includeJournals ? "true" : "false"}`,
    handlers,
  );
}

export function retryWorkspaceSource(contextId, source, handlers) {
  return subscribeToEvents(
    `/api/workspaces/${encodeURIComponent(contextId)}/sources/${encodeURIComponent(source)}/events`,
    handlers,
  );
}

export function refreshWorkspaceSources(contextId, handlers, { includeJournals = false } = {}) {
  return subscribeToEvents(
    `/api/workspaces/${encodeURIComponent(contextId)}/refresh/events?include_journals=${includeJournals ? "true" : "false"}`,
    handlers,
  );
}

export function subscribeToEvents(path, handlers) {
  const eventSource = new EventSource(
    `${API_BASE_URL}${path}`,
  );
  let settled = false;
  let transportFailures = 0;
  const eventTypes = [
    "source.started",
    "source.succeeded",
    "source.empty",
    "source.failed",
    "source.timed_out",
  ];

  eventSource.addEventListener("workspace.plan", (event) => {
    handlers.onPlan?.(JSON.parse(event.data));
  });
  eventSource.addEventListener("workspace.ready", (event) => {
    handlers.onReady?.(JSON.parse(event.data));
  });

  for (const eventType of eventTypes) {
    eventSource.addEventListener(eventType, (event) => {
      handlers.onSource?.(JSON.parse(event.data));
    });
  }
  eventSource.addEventListener("workspace.completed", (event) => {
    if (settled) return;
    settled = true;
    handlers.onComplete?.(JSON.parse(event.data));
    eventSource.close();
  });
  for (const eventType of ["workspace.failed", "workspace.timed_out"]) {
    eventSource.addEventListener(eventType, (event) => {
      if (settled) return;
      settled = true;
      const payload = JSON.parse(event.data);
      eventSource.close();
      handlers.onError?.(new Error(payload.message || "Live source checks stopped"));
    });
  }
  eventSource.onopen = () => {
    if (settled) return;
    if (transportFailures > 0) handlers.onReconnected?.();
    transportFailures = 0;
  };
  eventSource.onerror = () => {
    if (settled) return;
    transportFailures += 1;
    if (eventSource.readyState !== EventSource.CLOSED && transportFailures < 3) {
      handlers.onReconnecting?.({ attempt: transportFailures });
      return;
    }
    settled = true;
    eventSource.close();
    handlers.onError?.(new Error("Live source connection was interrupted"));
  };
  return () => eventSource.close();
}
