import assert from "node:assert/strict";
import test from "node:test";

import {
  arxivYearFromPublishedAt,
  candidateForExactTitleNavigation,
  candidateForInternalNavigation,
  contextIdForArxiv,
  conferenceVenueLabel,
  conferenceYearForAppearance,
  loadPaperHistoryMaximum,
  loadRecentPapers,
  mergeRecentPapers,
  paperHistoryAvailability,
  paperHistoryPosition,
  paperHistoryState,
  paperIdFromSearch,
  paperWorkspaceUrl,
  publicationYearMonth,
  saveRecentPapers,
  savePaperHistoryMaximum,
  sortPaperRecords,
  workspaceIdFromSearch,
} from "./navigation.js";

test("arXiv and conference years remain separate product facts", () => {
  assert.equal(arxivYearFromPublishedAt("2024-05-24T00:00:00Z"), 2024);
  assert.equal(
    conferenceYearForAppearance({ conference_year: 2025, venue: "ICLR 2025" }),
    2025,
  );
  assert.equal(
    conferenceYearForAppearance({ venue: "ICLR 2024", publication_year: 2024 }),
    null,
  );
  assert.equal(
    conferenceVenueLabel({ venue: "ICLR 2025", conference_year: 2025 }),
    "ICLR",
  );
  assert.equal(
    conferenceVenueLabel({ venue: "ICLR 2025 Workshop", conference_year: 2025 }),
    "ICLR Workshop",
  );
});

test("paper workspace URLs round-trip through browser search params", () => {
  const url = paperWorkspaceUrl("1706.03762");
  assert.equal(url, "/?paper=1706.03762");
  assert.equal(paperIdFromSearch(new URL(url, "http://localhost").search), "1706.03762");
  assert.equal(contextIdForArxiv("1706.03762"), "paper_1706_03762");
  assert.equal(paperWorkspaceUrl(""), "/");
  assert.equal(paperIdFromSearch(new URL(paperWorkspaceUrl(""), "http://localhost").search), "");
  const indexedUrl = paperWorkspaceUrl(null, "paper_openalex_W7214974095");
  assert.equal(indexedUrl, "/?workspace=paper_openalex_W7214974095");
  assert.equal(
    workspaceIdFromSearch(new URL(indexedUrl, "http://localhost").search),
    "paper_openalex_W7214974095",
  );
});

test("publication month is shown only when a valid dated record exists", () => {
  assert.equal(publicationYearMonth("2026-09-17"), "2026.09");
  assert.equal(publicationYearMonth("2026-09-17T00:00:00Z"), "2026.09");
  assert.equal(publicationYearMonth("2026"), null);
  assert.equal(publicationYearMonth("2026-13-01"), null);
});

test("paper history state exposes reliable back and forward availability", () => {
  const state = paperHistoryState({ retained: true }, "2405.19320", 2);
  assert.deepEqual(state, {
    retained: true,
    arxivId: "2405.19320",
    paperContextPosition: 2,
  });
  assert.equal(paperHistoryPosition(state), 2);
  assert.equal(paperHistoryPosition({}, 4), 4);
  assert.deepEqual(paperHistoryAvailability(0, 2), {
    canGoBack: false,
    canGoForward: true,
  });
  assert.deepEqual(paperHistoryAvailability(1, 2), {
    canGoBack: true,
    canGoForward: true,
  });
  assert.deepEqual(paperHistoryAvailability(2, 2), {
    canGoBack: true,
    canGoForward: false,
  });
});

test("paper history maximum survives a reload after navigating backward", () => {
  let stored = "";
  const storage = {
    getItem: () => stored,
    setItem: (_key, value) => { stored = value; },
  };
  savePaperHistoryMaximum(4, storage);
  assert.equal(loadPaperHistoryMaximum(storage, 2), 4);
  assert.deepEqual(paperHistoryAvailability(2, 4), {
    canGoBack: true,
    canGoForward: true,
  });
  assert.equal(loadPaperHistoryMaximum({ getItem: () => "invalid" }, 2), 2);
});

test("invalid paper query parameters fail closed", () => {
  assert.equal(paperIdFromSearch("?paper=not-an-arxiv-id"), "");
  assert.equal(paperIdFromSearch(""), "");
});

test("internal paper navigation selects only the exact arXiv candidate", () => {
  const candidates = [
    { arxiv_id: "1706.03762", title: "Attention Is All You Need" },
    { arxiv_id: "1711.02132", title: "Weighted Transformer Network" },
  ];
  assert.equal(
    candidateForInternalNavigation(candidates, "1711.02132"),
    candidates[1],
  );
  assert.equal(candidateForInternalNavigation(candidates, "9999.00000"), null);
});

test("a chosen suggestion opens only one exact normalized title match", () => {
  const candidates = [
    { arxiv_id: "1706.03762", title: "Attention Is All You Need" },
    { arxiv_id: "2104.04692", title: "Not All Attention Is All You Need" },
  ];
  assert.equal(
    candidateForExactTitleNavigation(candidates, "Attention is all you need!"),
    candidates[0],
  );
  assert.equal(
    candidateForExactTitleNavigation(
      [...candidates, { arxiv_id: "9999.00001", title: "Attention Is All You Need" }],
      "Attention Is All You Need",
    ),
    null,
  );
});

test("recent papers are deduplicated, newest first, and persisted", () => {
  const first = { arxiv_id: "1706.03762", title: "Attention Is All You Need" };
  const second = { arxiv_id: "2408.03326", title: "LLaVA-OneVision" };
  const recents = mergeRecentPapers(mergeRecentPapers([], first), second);
  const reordered = mergeRecentPapers(recents, first);
  assert.deepEqual(reordered.map((item) => item.arxiv_id), ["1706.03762", "2408.03326"]);

  let stored = "";
  const storage = {
    getItem: () => stored,
    setItem: (_key, value) => { stored = value; },
  };
  saveRecentPapers(reordered, storage);
  assert.deepEqual(loadRecentPapers(storage), reordered);

  const indexed = mergeRecentPapers(reordered, {
    context_id: "paper_openalex_W7214974095",
    title: "DuoFlow",
  });
  assert.equal(indexed[0].context_id, "paper_openalex_W7214974095");
});

test("paper records sort by year while keeping unknown years last", () => {
  const records = [
    { title: "Middle", year: 2022 },
    { title: "Unknown", year: null },
    { title: "Newest", year: 2025 },
    { title: "Oldest", year: 2018 },
  ];
  assert.deepEqual(
    sortPaperRecords(records, "year_desc").map((item) => item.title),
    ["Newest", "Middle", "Oldest", "Unknown"],
  );
  assert.deepEqual(
    sortPaperRecords(records, "year_asc").map((item) => item.title),
    ["Oldest", "Middle", "Newest", "Unknown"],
  );
  assert.deepEqual(sortPaperRecords(records), records);
  assert.deepEqual(
    sortPaperRecords(records, "latest").map((item) => item.title),
    ["Newest", "Middle", "Oldest", "Unknown"],
  );
});
