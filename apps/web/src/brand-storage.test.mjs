import assert from "node:assert/strict";
import test from "node:test";
import { readStoredValue } from "./brand-storage.js";
import { loadJournalPreference } from "./journal-preference.js";
import { loadRecentPapers, loadPaperHistoryMaximum } from "./navigation.js";
import { loadDeadlineTimeZone } from "./deadline-time.js";

function memoryStorage(entries) {
  const values = new Map(entries);
  return { getItem: (key) => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
}

test("renaming preserves journal, recent paper, history and time zone preferences", () => {
  const papers = [{ arxiv_id: "1706.03762", title: "Attention Is All You Need" }];
  const storage = memoryStorage([
    ["papercontext.journals.enabled", "true"],
    ["papercontext.recent-papers.v1", JSON.stringify(papers)],
    ["papercontext.history-maximum.v1", "4"],
    ["bridgeai.deadline-time-zone", "Asia/Seoul"],
  ]);
  assert.equal(loadJournalPreference(storage), true);
  assert.deepEqual(loadRecentPapers(storage), papers);
  assert.equal(loadPaperHistoryMaximum(storage), 4);
  const original = globalThis.localStorage;
  try {
    globalThis.localStorage = storage;
    assert.equal(loadDeadlineTimeZone(), "Asia/Seoul");
  } finally { globalThis.localStorage = original; }
  assert.equal(storage.getItem("paperdex.journals.enabled"), "true");
  assert.equal(storage.getItem("paperdex.deadline-time-zone"), "Asia/Seoul");
  assert.equal(storage.getItem("papercontext.journals.enabled"), "true");
});

test("new preferences win and read-only storage can still recover old data", () => {
  const storage = memoryStorage([["paperdex.journals.enabled", "false"], ["papercontext.journals.enabled", "true"]]);
  assert.equal(loadJournalPreference(storage), false);
  const readOnly = { getItem: (key) => key === "legacy" ? "saved" : null, setItem() { throw Error("blocked"); } };
  assert.equal(readStoredValue(readOnly, "current", ["legacy"]), "saved");
});
