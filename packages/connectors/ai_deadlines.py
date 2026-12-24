from __future__ import annotations

from typing import Any

import httpx

from packages.connectors.errors import ConnectorRequestError
from packages.domain import SourceErrorCode


class AIDeadlinesClient:
    """Read the maintained AI Deadlines JSON feed without scraping pages."""

    name = "ai_deadlines"
    feed_url = "https://mlciv.com/ai-deadlines/conferences.json"

    def __init__(self, *, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def fetch(self) -> tuple[dict[str, Any], ...]:
        try:
            if self._client is not None:
                response = await self._client.get(self.feed_url, timeout=8.0)
            else:
                async with httpx.AsyncClient(
                    timeout=8.0,
                    follow_redirects=True,
                    headers={"User-Agent": "Paperdex/0.1"},
                ) as client:
                    response = await client.get(self.feed_url)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise ConnectorRequestError(
                self.name,
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "conference deadline data is temporarily unavailable",
            ) from exc
        if not isinstance(payload, list):
            raise ConnectorRequestError(
                self.name,
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "conference deadline data has an unexpected format",
            )
        return tuple(item for item in payload if isinstance(item, dict))
