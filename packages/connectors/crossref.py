from __future__ import annotations

import re
import unicodedata
import asyncio
from urllib.parse import quote

import httpx

from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.domain import PaperIdentity, PublicationAppearance, SourceErrorCode, SourcePayload


class CrossrefPublicationConnector:
    """Verify a final publication from an already discovered non-arXiv DOI."""

    name = "crossref"
    _cache_revision = 3

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.crossref.org",
        timeout_seconds: float = 5.0,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=timeout_seconds,
        )

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        return SourcePayload(self.name, {}, "https://api.crossref.org")

    async def fetch_with_context(
        self,
        paper: PaperIdentity,
        context: dict[str, SourcePayload],
    ) -> SourcePayload:
        direct_doi = (
            paper.doi.casefold().removeprefix("https://doi.org/")
            if isinstance(paper.doi, str)
            else None
        )
        doi = (
            direct_doi
            if direct_doi and direct_doi.startswith("10.") and "10.48550/arxiv" not in direct_doi
            else self._publication_doi(context)
        )
        if doi is None:
            message, doi = await self._search_exact_publication(paper)
            if message is None or doi is None:
                return SourcePayload(self.name, {}, "https://api.crossref.org")
            appearance = self._appearance(message, doi)
            if appearance is None:
                return SourcePayload(self.name, {}, "https://api.crossref.org")
            return SourcePayload(
                self.name,
                {"appearances": (appearance,), "cache_revision": self._cache_revision},
                appearance.url,
            )

        response = await self._get(f"/works/{quote(doi, safe='')}")
        if response.status_code == 404:
            return SourcePayload(self.name, {}, f"https://doi.org/{doi}")
        raise_for_provider_status(response, self.name)
        message = response.json().get("message", {})
        titles = message.get("title") or []
        returned_title = titles[0] if isinstance(titles, list) and titles else None
        if not isinstance(returned_title, str) or not self._same_title(returned_title, paper.title):
            return SourcePayload(self.name, {}, f"https://doi.org/{doi}")
        appearance = self._appearance(message, doi)
        if appearance is None:
            return SourcePayload(self.name, {}, f"https://doi.org/{doi}")
        return SourcePayload(
            self.name,
            {"appearances": (appearance,), "cache_revision": self._cache_revision},
            appearance.url,
        )

    async def _search_exact_publication(
        self,
        paper: PaperIdentity,
    ) -> tuple[dict[str, object] | None, str | None]:
        response = await self._get(
            "/works",
            params={
                "query.title": paper.title,
                "rows": "5",
                "select": "DOI,title,container-title,published,published-print,published-online,issued",
            },
        )
        raise_for_provider_status(response, self.name)
        items = response.json().get("message", {}).get("items", [])
        matches: dict[str, dict[str, object]] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            titles = item.get("title") or []
            title = titles[0] if isinstance(titles, list) and titles else None
            doi = item.get("DOI")
            if (
                isinstance(title, str)
                and isinstance(doi, str)
                and self._same_title(title, paper.title)
                and self._appearance(item, doi.casefold()) is not None
            ):
                matches[doi.casefold()] = item
        if len(matches) != 1:
            return None, None
        doi, message = next(iter(matches.items()))
        return message, doi

    async def _get(self, path: str, *, params: dict[str, str] | None = None) -> httpx.Response:
        """Retry one transient Crossref transport/server failure."""
        last_error: httpx.HTTPError | None = None
        for attempt in range(2):
            try:
                response = await self._client.get(path, params=params)
            except httpx.HTTPError as exc:
                last_error = exc
                response = None
            if response is not None and response.status_code != 429 and response.status_code < 500:
                return response
            if attempt == 0:
                await asyncio.sleep(0.5)
        if response is not None:
            return response
        raise ConnectorRequestError(
            self.name,
            SourceErrorCode.PROVIDER_UNAVAILABLE,
            "crossref is temporarily unavailable",
        ) from last_error

    @staticmethod
    def _publication_doi(context: dict[str, SourcePayload]) -> str | None:
        for source in ("openalex", "dblp"):
            payload = context.get(source)
            doi = payload.data.get("doi") if payload else None
            if not isinstance(doi, str):
                continue
            normalized = doi.casefold().removeprefix("https://doi.org/")
            if not normalized.startswith("10.") or "10.48550/arxiv" in normalized:
                continue
            return normalized
        return None

    @classmethod
    def _appearance(
        cls,
        message: dict[str, object],
        doi: str,
    ) -> PublicationAppearance | None:
        containers = message.get("container-title") or []
        if not isinstance(containers, list):
            return None
        container_text = " ".join(str(value) for value in containers).casefold()
        year = cls._published_year(message)
        if year is None:
            return None
        normalized_doi = doi.casefold()
        ieee_match = re.search(
            rf"10\.1109/(?P<venue>cvpr|iccv|wacv|icra|iros)(?:\d+)?\.{year}\.",
            normalized_doi,
        )
        venue_labels = {
            "cvpr": "CVPR",
            "iccv": "ICCV",
            "wacv": "WACV",
            "icra": "ICRA",
            "iros": "IROS",
        }
        if ieee_match:
            venue_key = ieee_match.group("venue")
            venue_label = venue_labels[venue_key]
        elif "10.1609/aaai." in normalized_doi and "aaai" in container_text:
            venue_key = "aaai"
            venue_label = "AAAI"
        elif (
            re.search(rf"\beccv\s*{year}\b", container_text)
            or "european conference on computer vision" in container_text
        ):
            venue_key = "eccv"
            venue_label = "ECCV"
        elif (
            normalized_doi.startswith("10.1145/")
            and "multimedia retrieval" not in container_text
            and "multimedia in asia" not in container_text
            and "multimedia asia" not in container_text
            and re.search(
                r"\b(?:acm\s+multimedia|acm\s+international\s+conference\s+on\s+multimedia)\b",
                container_text,
            )
        ):
            venue_key = "acmmm"
            venue_label = "ACM Multimedia"
        else:
            return None
        url = f"https://doi.org/{doi}"
        evidence = {
            "provider": cls.name,
            "url": url,
            "provider_record_id": doi,
            "verification_state": "index_linked",
        }
        return PublicationAppearance(
            provider=cls.name,
            provider_id=doi,
            venue=f"{venue_label} {year}",
            venue_id=f"{venue_key}-{year}",
            presentation_type=None,
            track=None,
            decision=None,
            url=url,
            venue_scope=("Workshop" if "workshop" in container_text else "Main conference"),
            publication_status="published",
            field_evidence={"venue": (evidence,), "scope": (evidence,)},
        )

    @staticmethod
    def _published_year(message: dict[str, object]) -> int | None:
        for field in ("published", "published-print", "published-online", "issued"):
            value = message.get(field)
            parts = value.get("date-parts") if isinstance(value, dict) else None
            if (
                isinstance(parts, list)
                and parts
                and isinstance(parts[0], list)
                and parts[0]
                and isinstance(parts[0][0], int)
            ):
                return parts[0][0]
        return None

    @classmethod
    def _same_title(cls, left: str, right: str) -> bool:
        return cls._normalize(left) == cls._normalize(right)

    @staticmethod
    def _normalize(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value)
        return " ".join(re.findall(r"[a-z0-9]+", normalized.casefold()))

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
