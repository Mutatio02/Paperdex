import assert from "node:assert/strict";
import test from "node:test";

class FakeEventSource {
  static CLOSED = 2;

  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = 1;
    this.listeners = new Map();
    FakeEventSource.instances.push(this);
  }

  addEventListener(type, listener) {
    this.listeners.set(type, listener);
  }

  close() {
    this.readyState = FakeEventSource.CLOSED;
  }

  emit(type, data = {}) {
    this.listeners.get(type)?.({ data: JSON.stringify(data) });
  }
}

globalThis.EventSource = FakeEventSource;

const {
  getPaperSuggestions,
  getJournalSupport,
  getWorkspaceCitations,
  getWorkspacePdfUrl,
  resolvePaperTitle,
  subscribeToEvents,
} = await import("./api.js");

test("builds a same-origin PDF reader URL for a confirmed workspace", () => {
  assert.equal(
    getWorkspacePdfUrl("paper_2510_01642"),
    "/api/workspaces/paper_2510_01642/pdf",
  );
});

test("requests bounded paper title suggestions", async () => {
  const previousFetch = globalThis.fetch;
  let requestedUrl = "";
  globalThis.fetch = async (url) => {
    requestedUrl = String(url);
    return {
      ok: true,
      json: async () => ({ suggestions: [{ title: "Qwen2.5-VL Technical Report" }] }),
    };
  };
  try {
    const result = await getPaperSuggestions("Qwen 2.5 VL");
    assert.equal(result.suggestions[0].title, "Qwen2.5-VL Technical Report");
    assert.match(requestedUrl, /\/api\/papers\/suggestions\?/);
    assert.match(requestedUrl, /limit=6/);
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test("loads journal submission policies only from the journal support endpoint", async () => {
  const previousFetch = globalThis.fetch;
  let requestedUrl = "";
  globalThis.fetch = async (url) => {
    requestedUrl = String(url);
    return { ok: true, json: async () => ({ journals: [{ name: "TMLR" }] }) };
  };
  try {
    const result = await getJournalSupport();
    assert.equal(result.journals[0].name, "TMLR");
    assert.equal(requestedUrl, "/api/journals/support");
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test("passes a trusted autocomplete arXiv id to the resolver", async () => {
  const previousFetch = globalThis.fetch;
  let requestBody = null;
  globalThis.fetch = async (_url, options) => {
    requestBody = JSON.parse(options.body);
    return { ok: true, json: async () => ({ candidates: [] }) };
  };
  try {
    await resolvePaperTitle("LLaVA-OneVision", { arxivId: "2408.03326" });
    assert.deepEqual(requestBody, {
      title: "LLaVA-OneVision",
      arxiv_id: "2408.03326",
    });
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test("keeps citation pagination on the selected provider", async () => {
  const previousFetch = globalThis.fetch;
  let requestedUrl = "";
  globalThis.fetch = async (url) => {
    requestedUrl = String(url);
    return { ok: true, json: async () => ({ citations: [] }) };
  };
  try {
    await getWorkspaceCitations("paper-context", {
      offset: 15,
      limit: 15,
      provider: "semantic_scholar",
    });
    assert.match(requestedUrl, /offset=15/);
    assert.match(requestedUrl, /limit=15/);
    assert.match(requestedUrl, /provider=semantic_scholar/);
  } finally {
    globalThis.fetch = previousFetch;
  }
});

test("keeps an interrupted event stream open while the browser reconnects", () => {
  let receivedError = null;
  let reconnectAttempt = 0;
  subscribeToEvents("/events", {
    onReconnecting: ({ attempt }) => {
      reconnectAttempt = attempt;
    },
    onError: (error) => {
      receivedError = error;
    },
  });
  const source = FakeEventSource.instances.at(-1);

  source.onerror();

  assert.equal(source.readyState, 1);
  assert.equal(reconnectAttempt, 1);
  assert.equal(receivedError, null);
});

test("reports an interrupted event stream after three failed reconnects", () => {
  let receivedError = null;
  subscribeToEvents("/events", {
    onError: (error) => {
      receivedError = error;
    },
  });
  const source = FakeEventSource.instances.at(-1);

  source.onerror();
  source.onerror();
  source.onerror();

  assert.equal(source.readyState, FakeEventSource.CLOSED);
  assert.equal(receivedError?.message, "Live source connection was interrupted");
});

test("reports an error even when the browser already marked the stream closed", () => {
  let errorCount = 0;
  subscribeToEvents("/missing-events", {
    onError: () => {
      errorCount += 1;
    },
  });
  const source = FakeEventSource.instances.at(-1);
  source.readyState = FakeEventSource.CLOSED;

  source.onerror();
  source.onerror();

  assert.equal(errorCount, 1);
});

test("closes a completed event stream after notifying the workspace", () => {
  let completed = null;
  subscribeToEvents("/events", {
    onComplete: (payload) => {
      completed = payload;
    },
  });
  const source = FakeEventSource.instances.at(-1);

  source.emit("workspace.completed", { context_id: "paper_one" });

  assert.deepEqual(completed, { context_id: "paper_one" });
  assert.equal(source.readyState, FakeEventSource.CLOSED);
});

test("delivers orchestration plans and ready states before completion", () => {
  let plan = null;
  let ready = null;
  subscribeToEvents("/events", {
    onPlan: (payload) => { plan = payload; },
    onReady: (payload) => { ready = payload; },
  });
  const source = FakeEventSource.instances.at(-1);

  source.emit("workspace.plan", { run_id: "run-1", sources: [{ source: "openalex" }] });
  source.emit("workspace.ready", { run_id: "run-1" });

  assert.equal(plan.sources[0].source, "openalex");
  assert.equal(ready.run_id, "run-1");
});
