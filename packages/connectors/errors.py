from __future__ import annotations

import httpx

from packages.domain import SourceErrorCode


class ConnectorRequestError(RuntimeError):
    """Safe provider error that can be shown without leaking credentials."""

    def __init__(
        self,
        source: str,
        code: SourceErrorCode,
        message: str,
        *,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.source = source
        self.code = code
        self.retry_after_seconds = retry_after_seconds


def raise_for_provider_status(response: httpx.Response, source: str) -> None:
    """Translate HTTP failures into the small product-facing error taxonomy."""
    if response.status_code < 400:
        return

    retry_after = _retry_after_seconds(response)
    exhausted_github_limit = (
        response.status_code == 403
        and response.headers.get("x-ratelimit-remaining") == "0"
    )
    if response.status_code == 429 or exhausted_github_limit:
        raise ConnectorRequestError(
            source,
            SourceErrorCode.RATE_LIMITED,
            f"{source} rate limit reached",
            retry_after_seconds=retry_after,
        )
    if response.status_code in {401, 403}:
        raise ConnectorRequestError(
            source,
            SourceErrorCode.AUTHENTICATION_FAILED,
            f"{source} authentication failed",
        )
    if response.status_code >= 500:
        raise ConnectorRequestError(
            source,
            SourceErrorCode.PROVIDER_UNAVAILABLE,
            f"{source} is temporarily unavailable",
            retry_after_seconds=retry_after,
        )
    raise ConnectorRequestError(
        source,
        SourceErrorCode.REQUEST_REJECTED,
        f"{source} rejected the request",
    )


def _retry_after_seconds(response: httpx.Response) -> int | None:
    value = response.headers.get("retry-after")
    if value and value.isdigit():
        return int(value)
    return None
