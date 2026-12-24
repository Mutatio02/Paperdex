import assert from "node:assert/strict";
import test from "node:test";

import {
  JOURNAL_PREFERENCE_KEY,
  loadJournalPreference,
  saveJournalPreference,
  shouldShowAppearance,
  supportedJournalKey,
} from "./journal-preference.js";

test("recognizes only the two supported journal families", () => {
  assert.equal(supportedJournalKey({ venue: "TMLR 2025" }), "tmlr");
  assert.equal(supportedJournalKey({ venue: "IEEE Trans. Pattern Anal. Mach. Intell. 2024" }), "tpami");
  assert.equal(supportedJournalKey({ venue: "JMLR 2023", venue_scope: "Journal" }), null);
});

test("journal visibility follows the preference and whitelist", () => {
  const tmlr = { venue: "TMLR 2025", venue_scope: "Journal" };
  const jmlr = { venue: "JMLR 2023", venue_scope: "Journal" };
  const icml = { venue: "ICML 2025", venue_scope: "Main conference" };
  assert.equal(shouldShowAppearance(tmlr, false), false);
  assert.equal(shouldShowAppearance(tmlr, true), true);
  assert.equal(shouldShowAppearance(jmlr, true), false);
  assert.equal(shouldShowAppearance(icml, false), true);
});

test("journal preference defaults off and persists locally", () => {
  const values = new Map();
  const storage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };
  assert.equal(loadJournalPreference(storage), false);
  saveJournalPreference(true, storage);
  assert.equal(values.get(JOURNAL_PREFERENCE_KEY), "true");
  assert.equal(loadJournalPreference(storage), true);
});
