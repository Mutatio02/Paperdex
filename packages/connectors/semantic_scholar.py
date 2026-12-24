from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

import httpx

from packages.connectors.errors import raise_for_provider_status
from packages.domain import CitationSnapshot, PaperIdentity, SourcePayload


class SemanticScholarConnector:
    """Fetch a minimal citation snapshot for one confirmed arXiv paper."""

    name = "semantic_scholar"
    _fields = "title,citationCount,referenceCount,influentialCitationCount,url,externalIds"
    _citation_fields = "title,authors,year,venue,citationCount,url,externalIds"
    _recommendation_fields = "title,authors,year,venue,citationCount,url,externalIds"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.semanticscholar.org/graph/v1",
        timeout_seconds: float = 5.0,
        min_interval_seconds: float = 1.0,
        retry_delay_seconds: float = 1.0,
    ) -> None:
        if min_interval_seconds < 0 or retry_delay_seconds < 0:
            raise ValueError("Semantic Scholar timing values must be non-negative")
        headers = {"User-Agent": "Paperdex/0.1"}
        if api_key:
            headers["x-api-key"] = api_key

        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers=headers,
            timeout=timeout_seconds,
        )
        self._request_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._min_interval_seconds = min_interval_seconds
        self._retry_delay_seconds = retry_delay_seconds

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        external_id = quote(self._external_id(paper), safe="")
        response = await self._get(
            f"/paper/{external_id}",
            params={"fields": self._fields},
        )

        if response.status_code == 404:
            return SourcePayload(
                source=self.name,
                data={},
                provenance_url="https://www.semanticscholar.org/",
            )

        raise_for_provider_status(response, self.name)
        payload = response.json()
        returned_arxiv_id = payload.get("externalIds", {}).get("ArXiv")
        if paper.arxiv_id and returned_arxiv_id and returned_arxiv_id != paper.arxiv_id:
            raise ValueError("Semantic Scholar returned a different arXiv ID")

        semantic_scholar_id = payload.get("paperId")
        if not semantic_scholar_id:
            raise ValueError("Semantic Scholar response is missing paperId")

        public_url = payload.get("url") or (
            f"https://www.semanticscholar.org/paper/{semantic_scholar_id}"
        )
        snapshot = CitationSnapshot(
            semantic_scholar_id=semantic_scholar_id,
            citation_count=self._non_negative_count(payload, "citationCount"),
            reference_count=self._non_negative_count(payload, "referenceCount"),
            influential_citation_count=self._non_negative_count(
                payload,
                "influentialCitationCount",
            ),
            url=public_url,
        )
        return SourcePayload(
            source=self.name,
            data={"citation": snapshot},
            provenance_url=public_url,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def fetch_citations(
        self,
        paper: PaperIdentity,
        *,
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Fetch one citation page without delaying the initial workspace load."""
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")

        external_id = quote(self._external_id(paper), safe="")
        response = await self._get(
            f"/paper/{external_id}/citations",
            params={
                "fields": self._citation_fields,
                "offset": offset,
                "limit": limit,
            },
        )

        if response.status_code == 404:
            return {
                "provider": self.name,
                "offset": offset,
                "total": 0,
                "next": None,
                "citations": (),
            }

        raise_for_provider_status(response, self.name)
        payload = response.json()
        citations = tuple(
            mapped
            for item in payload.get("data", [])
            if (mapped := self._map_citation(item)) is not None
        )
        return {
            "provider": self.name,
            "offset": payload.get("offset", offset),
            "total": payload.get("total"),
            "next": payload.get("next"),
            "citations": citations,
        }

    async def fetch_related(
        self,
        paper: PaperIdentity,
        *,
        limit: int = 5,
        abstract: str | None = None,
    ) -> dict[str, Any]:
        """Return arXiv-navigable recommendations as a lazy fallback.

        The Recommendations API is intentionally kept out of the initial
        workspace orchestration. Paperdex requests a wider ranked pool and
        keeps only papers that can be opened as another arXiv Paper Context.
        """
        del abstract  # The provider uses the confirmed paper identity.
        if not 1 <= limit <= 30:
            raise ValueError("limit must be between 1 and 30")

        external_id = quote(self._external_id(paper), safe="")
        response = await self._get(
            (
                "https://api.semanticscholar.org/recommendations/v1/"
                f"papers/forpaper/{external_id}"
            ),
            params={
                "from": "all-cs",
                "limit": min(50, max(20, limit * 2)),
                "fields": self._recommendation_fields,
            },
        )
        if response.status_code == 404:
            return {"provider": self.name, "related_papers": ()}

        raise_for_provider_status(response, self.name)
        items: list[dict[str, Any]] = []
        seen_arxiv_ids: set[str] = set()
        for item in response.json().get("recommendedPapers", []):
            mapped = self._map_recommendation(item)
            if mapped is None:
                continue
            arxiv_id = mapped["arxiv_id"]
            selected_arxiv_id = paper.arxiv_id.split("v", 1)[0] if paper.arxiv_id else None
            if arxiv_id == selected_arxiv_id or arxiv_id in seen_arxiv_ids:
                continue
            seen_arxiv_ids.add(arxiv_id)
            items.append(mapped)
            if len(items) >= limit:
                break
        return {"provider": self.name, "related_papers": tuple(items)}

    @staticmethod
    def _external_id(paper: PaperIdentity) -> str:
        if paper.arxiv_id:
            return f"ARXIV:{paper.arxiv_id}"
        if paper.doi:
            doi = paper.doi.strip().removeprefix("https://doi.org/")
            if doi.startswith("10."):
                return f"DOI:{doi}"
        raise ValueError("Semantic Scholar requires a confirmed arXiv ID or DOI")

    async def _get(
        self,
        path: str,
        *,
        params: dict[str, object],
    ) -> httpx.Response:
        """Pace one shared connector instance and retry a short 429 once."""
        async with self._request_lock:
            loop = asyncio.get_running_loop()
            delay = self._next_request_at - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)

            response = await self._client.get(path, params=params)
            self._next_request_at = loop.time() + self._min_interval_seconds
            if response.status_code != 429:
                return response

            retry_after = response.headers.get("retry-after")
            retry_delay = (
                float(retry_after)
                if retry_after and retry_after.isdigit() and int(retry_after) <= 2
                else self._retry_delay_seconds
            )
            if retry_delay <= 0:
                return response
            await asyncio.sleep(retry_delay)
            response = await self._client.get(path, params=params)
            self._next_request_at = loop.time() + self._min_interval_seconds
            return response

    @staticmethod
    def _non_negative_count(payload: dict[str, object], field: str) -> int:
        value = payload.get(field)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"Semantic Scholar response has invalid {field}")
        return value

    @staticmethod
    def _map_citation(item: object) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        paper = item.get("citingPaper")
        if not isinstance(paper, dict):
            return None
        paper_id = paper.get("paperId")
        title = paper.get("title")
        if not isinstance(paper_id, str) or not isinstance(title, str) or not title.strip():
            return None

        authors = tuple(
            author["name"]
            for author in paper.get("authors", [])
            if isinstance(author, dict) and isinstance(author.get("name"), str)
        )
        url = paper.get("url") or f"https://www.semanticscholar.org/paper/{paper_id}"
        return {
            "paper_id": paper_id,
            "title": title.strip(),
            "authors": authors,
            "year": paper.get("year"),
            "venue": paper.get("venue") or None,
            "citation_count": paper.get("citationCount") or 0,
            "url": url,
            "external_ids": paper.get("externalIds") or {},
            "is_influential": bool(item.get("isInfluential", False)),
        }

    @staticmethod
    def _map_recommendation(item: object) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        paper_id = item.get("paperId")
        title = item.get("title")
        external_ids = item.get("externalIds")
        if (
            not isinstance(paper_id, str)
            or not isinstance(title, str)
            or not title.strip()
            or not isinstance(external_ids, dict)
        ):
            return None
        arxiv_id = external_ids.get("ArXiv")
        if not isinstance(arxiv_id, str) or not arxiv_id.strip():
            return None
        normalized_arxiv_id = arxiv_id.strip().removeprefix("arXiv:").split("v", 1)[0]
        authors = tuple(
            author["name"]
            for author in item.get("authors", [])
            if isinstance(author, dict) and isinstance(author.get("name"), str)
        )
        return {
            "paper_id": paper_id,
            "title": title.strip(),
            "authors": authors,
            "year": item.get("year"),
            "venue": item.get("venue") or None,
            "citation_count": item.get("citationCount") or 0,
            "url": item.get("url") or f"https://www.semanticscholar.org/paper/{paper_id}",
            "external_ids": external_ids,
            "arxiv_id": normalized_arxiv_id,
            "is_influential": False,
        }
