import { ResourceEntry } from "./ResearchOverview.jsx";
import { useRef, useEffect, useState } from "react";
import { getGeminiRecommendations } from "./api.js";

export default function GeminiRecommendations({ contextId, kind, onOpenPaper, geminiConfigured, sortControl }) {
  const [mode, setMode] = useState("standard");
  const [state, setState] = useState({ loading: false, result: null, error: "" });
  const active = useRef(true);
  const pending = useRef(null);
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; pending.current?.abort(); };
  }, []);
  useEffect(() => {
    if (!state.loading) return undefined;
    setSeconds(0);
    const timer = window.setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [state.loading]);

  async function load() {
    if (state.loading || state.result?.status === "ready") return;
    const controller = new AbortController();
    pending.current = controller;
    const timer = window.setTimeout(() => controller.abort(), 60000);
    setState((current) => ({ loading: true, result: current.result, error: "" }));
    try {
      while (!controller.signal.aborted) {
        const result = await getGeminiRecommendations(contextId, kind, { signal: controller.signal });
        if (!active.current || controller.signal.aborted) return;
        const loading = result.status === "pending";
        setState({ loading, result, error: "" });
        if (!loading) break;
        await new Promise((resolve, reject) => {
          function stop() {
            window.clearTimeout(wait);
            reject(new DOMException("Stopped", "AbortError"));
          }
          const wait = window.setTimeout(() => {
            controller.signal.removeEventListener("abort", stop);
            resolve();
          }, 1500);
          controller.signal.addEventListener("abort", stop, { once: true });
        });
      }
    } catch (error) {
      if (active.current) setState((current) => ({ loading: false, result: current.result,
        error: error.name === "AbortError"
          ? ""
          : error.message }));
    } finally {
      window.clearTimeout(timer);
      if (pending.current === controller) pending.current = null;
    }
  }

  return (
    <div className="citation-browser">
      <div className="paper-controls">
        <div className="paper-control-grid">
          <label className="paper-control">
            <span>Research assistant</span>
            <select value={mode} disabled={geminiConfigured === false} onChange={(event) => {
              setMode(event.target.value);
              if (event.target.value === "standard") pending.current?.abort();
              if (event.target.value === "gemini") void load();
            }}>
              <option value="standard">Standard</option>
              {geminiConfigured !== false && <option value="gemini">Gemini selection</option>}
            </select>
          </label>
          {sortControl}
        </div>
      </div>
      {geminiConfigured === false && (
        <p className="citation-state">To enable Gemini, add a key in API keys and restart the backend.</p>
      )}
      {mode === "gemini" && <div aria-live="polite">
        <p className="citation-state">
          {kind === "citations"
            ? "Gemini selects from the first 30 indexed citing papers."
            : "Gemini selects from up to 10 indexed related papers."}
          {" "}The paper title, abstract, and candidate metadata are sent to Google.
        </p>
        {state.loading && <p className="citation-state">
          Gemini is refining the indexed recommendations… {seconds}s
          {" "}<button type="button" onClick={() => pending.current?.abort()}>Cancel</button>
        </p>}
        {state.error && <div className="citation-error">
          <span>{state.error}</span><button type="button" onClick={load}>Retry</button>
        </div>}
        {state.result?.items?.length > 0 && <p className="citation-state">
          {state.result.provider === "gemini" ? "Gemini selection" : "Indexed recommendations · title and abstract relevance"}
          {state.result.from_cache ? " · Saved result" : ""}
        </p>}
        {state.result?.message && <p className="citation-state">{state.result.message}</p>}
        {state.result?.candidate_count === 0 && <p className="citation-state">No indexed candidates are available yet.</p>}
        {state.result?.items.map((item, index) => (
          <ResourceEntry key={item.arxiv_id || item.paper_id || index} onOpenPaper={onOpenPaper} resource={{
            icon: "paper", name: item.title,
            detail: item.authors?.length ? `${item.authors.slice(0, 2).join(", ")}${item.authors.length > 2 ? " et al." : ""}` : "Authors unavailable",
            status: [item.year, item.venue || (item.arxiv_id || item.external_ids?.ArXiv ? "arXiv" : "")].filter(Boolean).join(" · ") || "Publication unavailable",
            age: Number.isInteger(item.citation_count) ? `${item.citation_count} citations` : "",
            internalPaper: { arxivId: item.arxiv_id ?? item.external_ids?.ArXiv ?? null, title: item.title, doi: item.doi ?? item.external_ids?.DOI ?? null },
          }} />
        ))}
      </div>}
    </div>
  );
}
