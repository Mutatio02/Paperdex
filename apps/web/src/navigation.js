import { readStoredValue } from "./brand-storage.js";

export function paperIdFromSearch(search) {
  const value = new URLSearchParams(search).get("paper")?.trim() ?? "";
  return /^\d{4}\.\d{4,5}$/.test(value) ? value : "";
}

export function workspaceIdFromSearch(search) {
  const value = new URLSearchParams(search).get("workspace")?.trim() ?? "";
  return /^paper_[a-zA-Z0-9_]+$/.test(value) ? value : "";
}

export function paperWorkspaceUrl(arxivId, contextId = "") {
  if (!arxivId && !contextId) return "/";
  const params = new URLSearchParams();
  if (arxivId) params.set("paper", arxivId);
  else params.set("workspace", contextId);
  return `/?${params.toString()}`;
}

export function publicationYearMonth(value) {
  const match = typeof value === "string" && /^(\d{4})-(\d{2})-\d{2}(?:T|$)/.exec(value);
  if (!match) return null;
  const month = Number(match[2]);
  return month >= 1 && month <= 12 ? `${match[1]}.${match[2]}` : null;
}

export function paperHistoryPosition(state, fallback = 0) {
  const value = state?.paperContextPosition;
  return Number.isInteger(value) && value >= 0 ? value : fallback;
}

export function paperHistoryState(currentState, arxivId, position) {
  const base = currentState && typeof currentState === "object" ? currentState : {};
  return {
    ...base,
    arxivId: arxivId || undefined,
    paperContextPosition: position,
  };
}

export function paperHistoryAvailability(position, maximum) {
  return {
    canGoBack: Number.isInteger(position) && position > 0,
    canGoForward: Number.isInteger(maximum) && position < maximum,
  };
}

const PAPER_HISTORY_MAXIMUM_KEY = "paperdex.history-maximum.v1";

export function loadPaperHistoryMaximum(storage = globalThis.sessionStorage, fallback = 0) {
  try {
    const value = Number.parseInt(readStoredValue(storage, PAPER_HISTORY_MAXIMUM_KEY, ["papercontext.history-maximum.v1"]) ?? "", 10);
    return Number.isInteger(value) && value >= fallback ? value : fallback;
  } catch {
    return fallback;
  }
}

export function savePaperHistoryMaximum(maximum, storage = globalThis.sessionStorage) {
  if (!Number.isInteger(maximum) || maximum < 0) return;
  try {
    storage?.setItem(PAPER_HISTORY_MAXIMUM_KEY, String(maximum));
  } catch {
    // History navigation still works through the browser when storage is disabled.
  }
}

export function contextIdForArxiv(arxivId) {
  return `paper_${arxivId.replace(/[^a-zA-Z0-9]/g, "_")}`;
}

export function arxivYearFromPublishedAt(value) {
  if (!value) return null;
  const year = new Date(value).getUTCFullYear();
  return Number.isInteger(year) && year >= 1900 && year <= 2100 ? year : null;
}

export function conferenceYearForAppearance(appearance) {
  const year = appearance?.conference_year;
  return Number.isInteger(year) && year >= 1900 && year <= 2100 ? year : null;
}

export function conferenceVenueLabel(appearance) {
  const venue = appearance?.venue?.trim() ?? "";
  const year = conferenceYearForAppearance(appearance);
  if (!venue || year == null) return venue;
  return venue
    .replace(new RegExp(`\\b${year}\\b`, "g"), " ")
    .replace(/\s+/g, " ")
    .replace(/\s+([,;:])/g, "$1")
    .trim();
}

export function candidateForInternalNavigation(candidates, arxivId) {
  if (!arxivId || !Array.isArray(candidates)) return null;
  return candidates.find((candidate) => candidate?.arxiv_id === arxivId) ?? null;
}

export function candidateForExactTitleNavigation(candidates, title) {
  if (!Array.isArray(candidates) || !title) return null;
  const normalizedTitle = normalizeTitle(title);
  const exactMatches = candidates.filter(
    (candidate) => normalizeTitle(candidate?.title ?? "") === normalizedTitle,
  );
  return exactMatches.length === 1 ? exactMatches[0] : null;
}

export function sortPaperRecords(records, order = "provider") {
  const items = Array.isArray(records) ? [...records] : [];
  if (order === "recommended") return items;
  if (order === "latest") order = "year_desc";
  if (!['year_desc', 'year_asc'].includes(order)) return items;
  const direction = order === 'year_asc' ? 1 : -1;
  return items
    .map((item, index) => ({ item, index }))
    .sort((left, right) => {
      const leftYear = Number.isInteger(left.item?.year) ? left.item.year : null;
      const rightYear = Number.isInteger(right.item?.year) ? right.item.year : null;
      if (leftYear == null && rightYear == null) return left.index - right.index;
      if (leftYear == null) return 1;
      if (rightYear == null) return -1;
      return (leftYear - rightYear) * direction || left.index - right.index;
    })
    .map(({ item }) => item);
}

function normalizeTitle(value) {
  return value
    .normalize("NFKC")
    .toLocaleLowerCase("en")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

const RECENT_PAPERS_KEY = "paperdex.recent-papers.v1";

export function mergeRecentPapers(current, paper, limit = 8) {
  const identity = paper?.arxiv_id || paper?.context_id;
  if (!identity || !paper?.title) return current;
  const entry = paper.arxiv_id
    ? { arxiv_id: paper.arxiv_id, title: paper.title }
    : { context_id: paper.context_id, title: paper.title };
  return [
    entry,
    ...current.filter((item) => (item.arxiv_id || item.context_id) !== identity),
  ].slice(0, limit);
}

export function loadRecentPapers(storage = globalThis.localStorage) {
  try {
    const parsed = JSON.parse(readStoredValue(storage, RECENT_PAPERS_KEY, ["papercontext.recent-papers.v1"]) ?? "[]");
    return Array.isArray(parsed)
      ? parsed.filter((item) => (item?.arxiv_id || item?.context_id) && item?.title).slice(0, 8)
      : [];
  } catch {
    return [];
  }
}

export function saveRecentPapers(papers, storage = globalThis.localStorage) {
  try {
    storage?.setItem(RECENT_PAPERS_KEY, JSON.stringify(papers));
  } catch {
    // Storage may be disabled; workspace navigation must still work.
  }
}
