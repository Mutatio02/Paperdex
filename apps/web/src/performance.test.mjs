import assert from "node:assert/strict";
import test from "node:test";
import {
  beginPerformanceRun,
  completePerformanceRun,
  createPerformanceExport,
  markCandidateResponse,
  markOrchestrationPlan,
  markSourceEvent,
  markWorkspaceCreated,
  markWorkspaceStarted,
  persistPerformanceRun,
  readPerformanceRuns,
  STORAGE_KEY,
} from "./performance.js";

test("records candidate, first result, 80 percent and completion timings", () => {
  const run = beginPerformanceRun("Example Paper", 100);
  markCandidateResponse(run, 5, 900);
  markWorkspaceStarted(run, 1_000);
  markWorkspaceCreated(run, "paper_example", 1_120);
  markSourceEvent(run, { source: "hugging_face", status: "started" }, 1_150);
  markSourceEvent(run, {
    source: "hugging_face",
    status: "succeeded",
    from_cache: false,
    payload: { data: { resources: ["one"] } },
  }, 1_600);
  markSourceEvent(run, { source: "semantic_scholar", status: "failed" }, 2_000);
  markSourceEvent(run, { source: "openreview", status: "empty" }, 2_200);
  const completed = completePerformanceRun(run, 2_500);

  assert.equal(completed.candidate_response_ms, 800);
  assert.equal(completed.workspace_create_ms, 120);
  assert.equal(completed.first_external_result_ms, 600);
  assert.equal(completed.sources_80_percent_ms, 1_200);
  assert.equal(completed.workspace_complete_ms, 1_500);
  assert.equal(completed.source_timings.hugging_face.status, "succeeded");
  assert.equal("_workspace_started_ms" in completed, false);
});

test("uses the enabled orchestration plan for the 80 percent milestone", () => {
  const run = beginPerformanceRun("Dynamic Plan", 0);
  markWorkspaceStarted(run, 100);
  markOrchestrationPlan(run, {
    sources: [
      { source: "hugging_face", enabled: true },
      { source: "semantic_scholar", enabled: true },
      { source: "openreview", enabled: true },
      { source: "papers_with_code", enabled: true },
      { source: "journal_catalog", enabled: false },
    ],
  });
  markSourceEvent(run, { source: "hugging_face", status: "empty" }, 200);
  markSourceEvent(run, { source: "semantic_scholar", status: "empty" }, 300);
  assert.equal(run.sources_80_percent_ms, null);
  markSourceEvent(run, { source: "openreview", status: "empty" }, 400);
  assert.equal(run.sources_80_percent_ms, 300);
});

test("keeps only the latest twenty session measurements", () => {
  const values = new Map();
  const storage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };

  for (let index = 0; index < 22; index += 1) {
    persistPerformanceRun({ context_id: String(index) }, storage);
  }

  const saved = JSON.parse(values.get(STORAGE_KEY));
  assert.equal(saved.length, 20);
  assert.equal(saved[0].context_id, "2");
  assert.equal(saved[19].context_id, "21");
});

test("builds a downloadable JSON export for recorded evaluation runs", () => {
  const values = new Map([[STORAGE_KEY, JSON.stringify([{ context_id: "paper_one" }])]]);
  const storage = { getItem: (key) => values.get(key) ?? null };

  assert.equal(readPerformanceRuns(storage).length, 1);
  const exported = createPerformanceExport(storage);
  assert.match(exported.href, /^data:application\/json;charset=utf-8,/);
  assert.match(exported.filename, /^paperdex-evaluation-\d{4}-\d{2}-\d{2}\.json$/);
  assert.match(decodeURIComponent(exported.href), /"context_id": "paper_one"/);
});
