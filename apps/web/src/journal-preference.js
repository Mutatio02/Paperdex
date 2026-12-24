import { readStoredValue } from "./brand-storage.js";

export const JOURNAL_PREFERENCE_KEY = "paperdex.journals.enabled";

const JOURNAL_MARKERS = [
  { key: "tmlr", markers: ["tmlr", "transactions on machine learning research"] },
  {
    key: "tpami",
    markers: [
      "tpami",
      "ieee transactions on pattern analysis and machine intelligence",
      "ieee trans pattern anal mach intell",
      "transactions on pattern analysis and machine intelligence",
    ],
  },
];

function normalize(value) {
  return String(value ?? "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
}

export function supportedJournalKey(appearance) {
  const evidence = normalize(`${appearance?.venue ?? ""} ${appearance?.venue_id ?? ""}`);
  return JOURNAL_MARKERS.find(({ markers }) => (
    markers.some((marker) => evidence.includes(normalize(marker)))
  ))?.key ?? null;
}

export function isJournalAppearance(appearance) {
  return String(appearance?.venue_scope ?? "").toLowerCase() === "journal"
    || Boolean(supportedJournalKey(appearance));
}

export function shouldShowAppearance(appearance, journalsEnabled) {
  if (!isJournalAppearance(appearance)) return true;
  return Boolean(journalsEnabled && supportedJournalKey(appearance));
}

export function loadJournalPreference(storage = globalThis.localStorage) {
  try {
    return readStoredValue(storage, JOURNAL_PREFERENCE_KEY, ["papercontext.journals.enabled"]) === "true";
  } catch {
    return false;
  }
}

export function saveJournalPreference(enabled, storage = globalThis.localStorage) {
  try {
    storage?.setItem(JOURNAL_PREFERENCE_KEY, enabled ? "true" : "false");
  } catch {
    // A privacy-restricted browser can still keep the preference in React state.
  }
}
