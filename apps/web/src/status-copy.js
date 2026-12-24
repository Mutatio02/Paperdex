const ERROR_COPY = {
  rate_limited: "Temporarily limited · retry available",
  authentication_failed: "Provider token required",
  provider_unavailable: "Temporarily unavailable · retry available",
  request_rejected: "Request could not be completed",
  timed_out: "Provider response delayed · retry available",
  unknown: "Could not check this source · retry available",
};

export function sourceStatusCopy(event, emptyLabel = "No related record found") {
  if (event.from_cache) {
    if (event.stale) return "Saved result shown · checking latest";
    return event.status === "empty" ? `Saved check · ${emptyLabel}` : "Saved result";
  }
  if (event.status === "started") return "Checking now…";
  if (event.status === "succeeded") return "Checked just now";
  if (event.status === "empty") return emptyLabel;
  return ERROR_COPY[event.error_code] ?? ERROR_COPY.unknown;
}

export function requestFailureCopy(status) {
  if (status === 429) return "This source is temporarily busy. Try again shortly.";
  if (status === 401 || status === 403) return "This source needs a valid token or permission.";
  if (status >= 500) return "This information cannot be checked right now. Saved results remain available.";
  return `The request could not be completed (${status}).`;
}
