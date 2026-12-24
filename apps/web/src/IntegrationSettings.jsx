import { useRef, useState } from "react";
import { Key, X } from "@phosphor-icons/react";
import { getIntegrationStatus, getSavedIntegrationKeys, saveIntegrationKeys } from "./api.js";

const providers = [
  ["openalex_api_key", "OpenAlex", "Search suggestions and scholarly metadata"],
  ["semantic_scholar_api_key", "Semantic Scholar", "Citations and related papers"],
  ["hf_token", "Hugging Face", "Models and datasets"],
  ["github_token", "GitHub", "Repository search"],
  ["gemini_api_key", "Gemini", "Gemini selection in Papers"],
];

export default function IntegrationSettings() {
  const dialog = useRef(null);
  const form = useRef(null);
  const [configured, setConfigured] = useState({});
  const [saved, setSaved] = useState({});
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");

  async function openSettings() {
    setMessage("");
    setError("");
    dialog.current.showModal();
    setBusy(true);
    try {
      const [status, localKeys] = await Promise.all([
        getIntegrationStatus(),
        getSavedIntegrationKeys(),
      ]);
      setConfigured(status.configured_keys ?? {});
      setSaved(localKeys);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  async function save(changes) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await saveIntegrationKeys(changes);
      setSaved(result.saved_keys);
      form.current.reset();
      setMessage("Saved. Run Restart-Paperdex.cmd on Windows or restart the API process to apply.");
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  }

  function submit(event) {
    event.preventDefault();
    const changes = Object.fromEntries(
      Array.from(new FormData(event.currentTarget), ([name, value]) => [name, value.trim()])
        .filter(([, value]) => value),
    );
    if (Object.keys(changes).length) void save(changes);
    else setMessage("Enter a key to save.");
  }

  return (
    <>
      <button type="button" className="integration-toggle" onClick={openSettings} aria-label="API keys" title="API keys">
        <Key size={18} aria-hidden="true" /><span>API keys</span>
      </button>
      <dialog ref={dialog} className="integration-dialog" aria-labelledby="integration-title"
        onClose={() => form.current.reset()}>
        <header className="integration-header">
          <div>
            <h2 id="integration-title">API keys</h2>
            <p>Basic arXiv search works without a key. Add your own keys for individual providers.</p>
          </div>
          <button type="button" className="icon-button" aria-label="Close API settings" onClick={() => dialog.current.close()}>
            <X size={18} />
          </button>
        </header>
        <form ref={form} onSubmit={submit} autoComplete="off">
          <fieldset disabled={busy}>
            {providers.map(([name, label, description]) => (
              <div className="integration-provider" key={name}>
                <label htmlFor={name}><strong>{label}</strong><small>{description}</small></label>
                <input type="password" name={name} id={name} maxLength={512}
                  autoComplete="new-password" spellCheck={false}
                  placeholder={saved[name] || configured[name] ? "Enter a replacement key" : "Enter your API key"} />
                <div className="integration-field-state">
                  <span>{saved[name] ? "Saved locally" : configured[name] ? "Configured at startup" : "No key configured"}</span>
                  {saved[name] && (
                    <button type="button" onClick={() => save({ [name]: null })} aria-label={`Remove ${label} key`}>Remove saved key</button>
                  )}
                </div>
              </div>
            ))}
          </fieldset>
          <footer className="integration-footer">
            <p>Keys are stored on this computer. Each provider receives its own key when queried.</p>
            {message && <p role="status">{message}</p>}
            {error && <p role="alert">{error}</p>}
            <button type="submit" className="primary-button" disabled={busy}>{busy ? "Working…" : "Save keys"}</button>
          </footer>
        </form>
      </dialog>
    </>
  );
}
