import assert from "node:assert/strict";
import test from "node:test";
import { deadlineCountdown, formatDeadlineDate, loadDeadlineTimeZone, saveDeadlineTimeZone } from "./deadline-time.js";

test("counts down across day boundaries and stops at the deadline", () => {
  const end = "2027-01-01T00:00:00Z";
  const timestamp = Date.parse(end);
  assert.equal(deadlineCountdown(end, timestamp - 90061000), "1d 01:01:01");
  assert.equal(deadlineCountdown(end, timestamp - 500), "0d 00:00:01");
  assert.equal(deadlineCountdown(end, timestamp), "Deadline passed");
  assert.equal(deadlineCountdown("invalid", timestamp), "Date unavailable");
});

test("converts the same instant across dates and daylight saving changes", () => {
  const value = "2027-01-01T00:00:00Z";
  assert.match(formatDeadlineDate(value, "Asia/Seoul"), /^2027-01-01 09:00 /);
  assert.match(formatDeadlineDate(value, "America/Los_Angeles"), /^2026-12-31 16:00 /);
  assert.match(formatDeadlineDate("2027-03-14T06:59:00Z", "America/New_York"), /01:59 /);
  assert.match(formatDeadlineDate("2027-03-14T07:00:00Z", "America/New_York"), /03:00 /);
});

test("persists a valid zone and falls back safely for invalid or blocked storage", () => {
  const original = globalThis.localStorage;
  let stored = null;
  try {
    globalThis.localStorage = { getItem: () => stored, setItem: (key, value) => { stored = value; } };
    assert.equal(loadDeadlineTimeZone(), "auto");
    saveDeadlineTimeZone("Asia/Seoul");
    assert.equal(loadDeadlineTimeZone(), "Asia/Seoul");
    saveDeadlineTimeZone("auto");
    assert.equal(loadDeadlineTimeZone(), "auto");
    stored = "Not/AZone";
    assert.equal(loadDeadlineTimeZone(), "auto");
    globalThis.localStorage = { getItem() { throw Error(); }, setItem() { throw Error(); } };
    assert.equal(loadDeadlineTimeZone(), "auto");
    assert.doesNotThrow(() => saveDeadlineTimeZone("UTC"));
  } finally {
    globalThis.localStorage = original;
  }
});
