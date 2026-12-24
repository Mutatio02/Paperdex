import { readStoredValue } from "./brand-storage.js";

const STORAGE_KEY = "paperdex.performance.v1";
const MAX_SESSION_RUNS = 20;
const TERMINAL_STATUSES = new Set(["succeeded", "empty", "failed", "timed_out"]);
const VISIBLE_SOURCES = new Set([
  "arxiv",
  "hugging_face",
  "semantic_scholar",
  "openreview",
  "github_repository",
]);

function rounded(value) {
  return Math.max(0, Math.round(value));
}

export function beginPerformanceRun(title, now = performance.now()) {
  return {
    schema_version: 1,
    title,
    started_at: new Date().toISOString(),
    candidate_response_ms: null,
    candidate_count: null,
    workspace_create_ms: null,
    first_external_result_ms: null,
    sources_80_percent_ms: null,
    workspace_complete_ms: null,
    source_timings: {},
    _search_started_ms: now,
    _workspace_started_ms: null,
    _planned_sources: [...VISIBLE_SOURCES],
    _visible_finished: { arxiv: true },
  };
}

export function markOrchestrationPlan(run, plan) {
  if (!run) return;
  const enabled = (plan?.sources ?? [])
    .filter((item) => item?.enabled !== false)
    .map((item) => item.source)
    .filter(Boolean);
  run._planned_sources = [...new Set(["arxiv", ...enabled])];
  run._visible_finished = Object.fromEntries(
    Object.keys(run._visible_finished ?? {})
      .filter((source) => run._planned_sources.includes(source))
      .map((source) => [source, true]),
  );
  run._visible_finished.arxiv = true;
}

export function markCandidateResponse(run, candidateCount, now = performance.now()) {
  if (!run) return;
  run.candidate_response_ms = rounded(now - run._search_started_ms);
  run.candidate_count = candidateCount;
}

export function markWorkspaceStarted(run, now = performance.now()) {
  if (!run) return;
  run._workspace_started_ms = now;
}

export function markWorkspaceCreated(run, contextId, now = performance.now()) {
  if (!run || run._workspace_started_ms == null) return;
  run.context_id = contextId;
  run.workspace_create_ms = rounded(now - run._workspace_started_ms);
}

export function markSourceEvent(run, event, now = performance.now()) {
  if (!run || run._workspace_started_ms == null) return;
  const elapsedMs = rounded(now - run._workspace_started_ms);
  const existing = run.source_timings[event.source] ?? {};
  run.source_timings[event.source] = event.status === "started"
    ? { ...existing, started_ms: elapsedMs }
    : {
        ...existing,
        completed_ms: elapsedMs,
        status: event.status,
        from_cache: Boolean(event.from_cache),
      };

  if (!TERMINAL_STATUSES.has(event.status)) return;
  const plannedSources = new Set(run._planned_sources ?? VISIBLE_SOURCES);
  if (plannedSources.has(event.source)) run._visible_finished[event.source] = true;
  if (
    run.first_external_result_ms == null
    && event.status === "succeeded"
    && event.payload?.data
    && Object.keys(event.payload.data).length > 0
  ) {
    run.first_external_result_ms = elapsedMs;
  }
  if (
    run.sources_80_percent_ms == null
    && Object.keys(run._visible_finished).length >= Math.ceil(plannedSources.size * 0.8)
  ) {
    run.sources_80_percent_ms = elapsedMs;
  }
}

export function completePerformanceRun(run, now = performance.now()) {
  if (!run || run._workspace_started_ms == null) return null;
  run.workspace_complete_ms = rounded(now - run._workspace_started_ms);
  return Object.fromEntries(
    Object.entries(run).filter(([key]) => !key.startsWith("_")),
  );
}

export function persistPerformanceRun(run, storage = sessionStorage) {
  if (!run || !storage) return 0;
  try {
    const runs = readPerformanceRuns(storage);
    const next = [...runs, run].slice(-MAX_SESSION_RUNS);
    storage.setItem(
      STORAGE_KEY,
      JSON.stringify(next),
    );
    return next.length;
  } catch {
    // Performance diagnostics must never interrupt the research workflow.
    return 0;
  }
}

export function readPerformanceRuns(storage = sessionStorage) {
  try {
    const parsed = JSON.parse(readStoredValue(storage, STORAGE_KEY, ["paper-context.performance.v1"]) ?? "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

export function createPerformanceExport(storage = sessionStorage) {
  const runs = readPerformanceRuns(storage);
  if (!runs.length) return null;
  const payload = JSON.stringify({
    schema_version: 1,
    product: "Paperdex",
    exported_at: new Date().toISOString(),
    runs,
  }, null, 2);
  return {
    href: `data:application/json;charset=utf-8,${encodeURIComponent(payload)}`,
    filename: `paperdex-evaluation-${new Date().toISOString().slice(0, 10)}.json`,
  };
}

export { STORAGE_KEY };
