import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const styles = await readFile(new URL("./styles.css", import.meta.url), "utf8");

test("keeps the workspace within the mobile viewport", () => {
  assert.doesNotMatch(styles, /width:\s*100vw/);
  assert.match(
    styles,
    /html, body, #root \{[^}]*max-width:\s*100%[^}]*overflow-x:\s*hidden/,
  );
});

test("keeps supporting text at twelve pixels or larger", () => {
  assert.doesNotMatch(styles, /font-size:\s*(?:[0-9]|1[01])px/);
});
