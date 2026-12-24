from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from packages.connectors.acl_anthology import appearance_from_acl_doi
from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.domain import (
    PaperIdentity,
    PublicationAppearance,
    SourceErrorCode,
    SourcePayload,
)


class DblpConnector:
    """Use DBLP as a low-frequency CS publication and venue fallback."""

    name = "dblp"
    _cache_revision = 5

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://dblp.org",
        timeout_seconds: float = 10.0,
        min_interval_seconds: float = 0.5,
        retry_delay_seconds: float = 1.0,
    ) -> None:
        if min_interval_seconds < 0 or retry_delay_seconds < 0:
            raise ValueError("DBLP timing values must be non-negative")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=timeout_seconds,
        )
        self._request_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._min_interval_seconds = min_interval_seconds
        self._retry_delay_seconds = retry_delay_seconds

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        response = await self._get(
            params={"q": paper.title, "format": "json", "h": "5", "c": "0"},
        )
        raise_for_provider_status(response, self.name)
        payload = response.json()
        hits = self._hits(payload)
        exact = [item for item in hits if self._same_title(item.get("title"), paper.title)]
        provenance_url = str(response.request.url)
        published = [item for item in exact if self._is_peer_reviewed_record(item)]
        if len(published) == 1:
            item = published[0]
        elif len(published) > 1 or len(exact) != 1:
            return SourcePayload(self.name, {}, provenance_url)
        else:
            item = exact[0]
        venue = item.get("venue")
        year = item.get("year")
        record_key = item.get("key")
        if not all(isinstance(value, str) and value for value in (venue, year, record_key)):
            return SourcePayload(self.name, {}, provenance_url)
        venue_label = venue if year in venue else f"{venue} {year}"
        record_url = f"https://dblp.org/rec/{record_key}"
        work_type = item.get("type")
        common_data = {
            "work_type": work_type,
            "doi": item.get("doi"),
            "cache_revision": self._cache_revision,
        }
        if (
            venue.casefold() in {"corr", "arxiv"}
            or isinstance(work_type, str)
            and "informal" in work_type.casefold()
        ):
            # DBLP also indexes arXiv/CoRR records. They confirm bibliographic
            # identity but are not evidence of a peer-reviewed venue.
            return SourcePayload(self.name, common_data, record_url)
        appearance = appearance_from_acl_doi(item.get("doi")) or PublicationAppearance(
            provider=self.name,
            provider_id=record_key,
            venue=venue_label,
            venue_id=venue,
            presentation_type=None,
            track=None,
            decision=None,
            url=record_url,
            venue_scope=(
                "Workshop"
                if "workshop" in venue.casefold()
                else None
            ),
            publication_status="published",
            conference_year=int(year),
        )
        return SourcePayload(
            self.name,
            {
                "appearances": (appearance,),
                **common_data,
            },
            record_url,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, *, params: dict[str, str]) -> httpx.Response:
        """Pace DBLP fallback calls and retry one transient failure only."""
        async with self._request_lock:
            loop = asyncio.get_running_loop()
            delay = self._next_request_at - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            last_error: httpx.HTTPError | None = None
            for attempt in range(2):
                try:
                    response = await self._client.get("/search/publ/api", params=params)
                except httpx.HTTPError as exc:
                    last_error = exc
                    response = None
                self._next_request_at = loop.time() + self._min_interval_seconds
                retryable = response is None or response.status_code == 429 or response.status_code >= 500
                if not retryable:
                    return response
                if attempt == 0 and self._retry_delay_seconds:
                    await asyncio.sleep(self._retry_delay_seconds)
            if response is not None:
                return response
            raise ConnectorRequestError(
                self.name,
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "dblp is temporarily unavailable",
            ) from last_error

    @staticmethod
    def _hits(payload: dict[str, Any]) -> list[dict[str, Any]]:
        raw = payload.get("result", {}).get("hits", {}).get("hit", [])
        if isinstance(raw, dict):
            raw = [raw]
        if not isinstance(raw, list):
            return []
        return [item.get("info", {}) for item in raw if isinstance(item, dict)]

    @staticmethod
    def _is_peer_reviewed_record(item: dict[str, Any]) -> bool:
        venue = item.get("venue")
        work_type = item.get("type")
        return (
            isinstance(venue, str)
            and venue.casefold() not in {"corr", "arxiv"}
            and not (
                isinstance(work_type, str)
                and "informal" in work_type.casefold()
            )
        )

    @classmethod
    def _same_title(cls, left: object, right: str) -> bool:
        return isinstance(left, str) and bool(cls._title_keys(left) & cls._title_keys(right))

    @staticmethod
    def _normalize(value: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))

    @classmethod
    def _title_keys(cls, value: str) -> set[str]:
        normalized = cls._normalize(value)
        keys = {normalized}
        if normalized.startswith("t re thinking "):
            keys.add(normalized.removeprefix("t "))
        return keys
