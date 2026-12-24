import assert from "node:assert/strict";
import test from "node:test";

import { requestFailureCopy, sourceStatusCopy } from "./status-copy.js";

test("source events use user language instead of internal error codes", () => {
  assert.equal(sourceStatusCopy({ status: "started" }), "Checking now…");
  assert.equal(
    sourceStatusCopy({ status: "failed", error_code: "provider_unavailable" }),
    "Temporarily unavailable · retry available",
  );
  assert.equal(
    sourceStatusCopy({ status: "succeeded", from_cache: true, stale: true }),
    "Saved result shown · checking latest",
  );
});

test("HTTP failures are translated into actionable user messages", () => {
  assert.match(requestFailureCopy(429), /temporarily busy/);
  assert.match(requestFailureCopy(503), /cannot be checked/);
});
