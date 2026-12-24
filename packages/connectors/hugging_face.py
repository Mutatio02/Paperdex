from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from packages.connectors.errors import raise_for_provider_status
from packages.domain import ArtifactKind, PaperIdentity, ResearchArtifact, SourcePayload


class HuggingFacePapersConnector:
    """Fetch a small, evidence-labelled set of artifacts for one arXiv paper."""

    name = "hugging_face"
    _cache_revision = 5
    _related_limit = 3
    _generic_title_terms = {
        "about", "after", "again", "against", "among", "from", "into",
        "paper", "report", "study", "technical", "that", "their", "these",
        "this", "through", "using", "with", "without",
    }

    def __init__(
        self,
        *,
        token: str | None = None,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://huggingface.co",
        timeout_seconds: float = 5.0,
    ) -> None:
        headers = {"User-Agent": "Paperdex/0.1"}
        if token:
            headers["Authorization"] = f"Bearer {token}"

        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers=headers,
            timeout=timeout_seconds,
        )
        self._endpoint = endpoint.rstrip("/")

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        if not paper.arxiv_id:
            return SourcePayload(self.name, {}, "https://huggingface.co/papers")

        paper_id = quote(paper.arxiv_id, safe="")
        provenance_url = f"{self._endpoint}/papers/{paper_id}"
        response = await self._client.get(f"/api/papers/{paper_id}")

        if response.status_code == 404:
            return SourcePayload(
                source=self.name,
                data={},
                provenance_url=provenance_url,
            )

        raise_for_provider_status(response, self.name)
        payload = response.json()
        if payload.get("id") != paper.arxiv_id:
            raise ValueError("Hugging Face returned a different paper ID")

        resources = [
            *self._map_paper_links(payload),
            *self._map_repositories(
                payload.get("linkedModels", []), ArtifactKind.MODEL, paper
            ),
            *self._map_repositories(
                payload.get("linkedDatasets", []), ArtifactKind.DATASET, paper
            ),
            *self._map_spaces(payload.get("linkedSpaces", []), paper),
        ]

        counts = {
            "models": self._provider_count(payload, "numTotalModels", "linkedModels"),
            "datasets": self._provider_count(payload, "numTotalDatasets", "linkedDatasets"),
            "spaces": self._provider_count(payload, "numTotalSpaces", "linkedSpaces"),
        }
        # A successful HF Papers record is useful evidence even when the
        # provider has not attached a model, dataset, Space, project page, or
        # repository yet. Keep that record distinct from implementation
        # artifacts so an index-only paper is not reported as "not found".
        data: dict[str, Any] = {
            "paper_id": paper.arxiv_id,
            "paper_record": {
                "provider_id": paper.arxiv_id,
                "url": provenance_url,
                "title": payload.get("title") or paper.title,
            },
            "resources": tuple(resources),
            "cache_revision": self._cache_revision,
            "counts": counts,
            "shown_counts": {
                "models": sum(item.kind is ArtifactKind.MODEL for item in resources),
                "datasets": sum(item.kind is ArtifactKind.DATASET for item in resources),
                "spaces": sum(item.kind is ArtifactKind.SPACE for item in resources),
            },
        }

        return SourcePayload(
            source=self.name,
            data=data,
            provenance_url=provenance_url,
        )

    def _map_paper_links(self, payload: dict[str, Any]) -> list[ResearchArtifact]:
        resources: list[ResearchArtifact] = []

        github_url = payload.get("githubRepo")
        if self._is_github_repository_url(github_url):
            path = urlparse(github_url).path.strip("/")
            added_by = payload.get("githubRepoAddedBy")
            is_automatic = added_by == "auto"
            metadata: dict[str, Any] = {
                "source": self.name,
                "relationship": "indexed_repository_candidate",
                "confidence": "low" if is_automatic else "medium",
                "verification_state": "unverified" if is_automatic else "index_linked",
                "reason": (
                    "Automatically linked by the Hugging Face paper index"
                    if is_automatic
                    else "Linked from the Hugging Face paper record"
                ),
            }
            stars = payload.get("githubStars")
            if isinstance(stars, int) and not isinstance(stars, bool) and stars >= 0:
                metadata["stars"] = stars
            if isinstance(added_by, str) and added_by:
                metadata["added_by"] = added_by
            resources.append(
                ResearchArtifact(
                    kind=ArtifactKind.REPOSITORY,
                    provider_id=path,
                    url=github_url,
                    metadata=metadata,
                )
            )

        project_url = payload.get("projectPage")
        if self._is_public_web_url(project_url):
            resources.append(
                ResearchArtifact(
                    kind=ArtifactKind.PROJECT_PAGE,
                    provider_id=project_url,
                    url=project_url,
                    metadata={
                        "source": self.name,
                        "relationship": "indexed_project_page",
                        "confidence": "medium",
                        "verification_state": "index_linked",
                        "reason": "Linked from the Hugging Face paper record",
                    },
                )
            )

        return resources

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _map_repositories(
        self,
        items: list[dict[str, Any]],
        kind: ArtifactKind,
        paper: PaperIdentity,
    ) -> list[ResearchArtifact]:
        prefix = "datasets/" if kind is ArtifactKind.DATASET else ""
        selected = self._select_related(items, paper, kind)
        return [
            ResearchArtifact(
                kind=kind,
                provider_id=item["id"],
                url=f"{self._endpoint}/{prefix}{item['id']}",
                metadata={
                    "source": self.name,
                    "relationship": "cites_paper",
                    "confidence": "related",
                    "verification_state": "community_artifact",
                    "reason": "This Hugging Face artifact cites the paper; it is not an officiality claim",
                    "relevance_score": score,
                    **{
                        key: item.get(key)
                        for key in (
                            "author",
                            "downloads",
                            "gated",
                            "likes",
                            "lastModified",
                            "isBenchmark",
                        )
                        if item.get(key) is not None
                    },
                },
            )
            for score, item in selected
        ]

    def _map_spaces(
        self,
        items: list[dict[str, Any]],
        paper: PaperIdentity,
    ) -> list[ResearchArtifact]:
        running = [
            item for item in items
            if item.get("id")
            and not item.get("private", False)
            and item.get("running") is True
        ]
        selected = self._select_related(running, paper, ArtifactKind.SPACE)
        return [
            ResearchArtifact(
                kind=ArtifactKind.SPACE,
                provider_id=item["id"],
                url=f"{self._endpoint}/spaces/{item['id']}",
                metadata={
                    "source": self.name,
                    "relationship": "cites_paper",
                    "confidence": "related",
                    "verification_state": "community_artifact",
                    "reason": "This running Space cites the paper; runtime health does not prove official ownership",
                    "relevance_score": score,
                    "health": "running",
                    **{
                        key: item.get(key)
                        for key in ("featured", "running", "shortDescription")
                        if item.get(key) is not None
                    },
                },
            )
            for score, item in selected
        ]

    def _select_related(
        self,
        items: list[dict[str, Any]],
        paper: PaperIdentity,
        kind: ArtifactKind,
    ) -> list[tuple[int, dict[str, Any]]]:
        terms = self._title_terms(paper.title)
        ranked: list[tuple[int, int, int, dict[str, Any]]] = []
        for item in items:
            provider_id = item.get("id")
            if not isinstance(provider_id, str) or not provider_id or item.get("private", False):
                continue
            identifier_terms = set(re.findall(r"[a-z0-9]+", provider_id.casefold()))
            overlap = len(terms & identifier_terms)
            prefix_matches = sum(
                1 for term in terms
                if any(self._shared_prefix_length(term, candidate) >= 4 for candidate in identifier_terms)
            )
            benchmark_bonus = 2 if kind is ArtifactKind.DATASET and item.get("isBenchmark") is True else 0
            relevance = overlap * 3 + max(0, prefix_matches - overlap) * 2 + benchmark_bonus
            # Models and datasets in the HF Papers linked collections already
            # carry a direct paper relationship. Their public product name can
            # legitimately differ from the paper title (for example,
            # ViFailback). Keep title relevance as a ranking signal, not a
            # destructive filter. Spaces remain stricter because paper-linked
            # community demos are much noisier and can become stale.
            if relevance == 0 and kind is ArtifactKind.SPACE:
                continue
            popularity = self._safe_int(item.get("downloads")) + self._safe_int(item.get("likes")) * 100
            ranked.append((relevance, popularity, len(provider_id), item))
        ranked.sort(key=lambda entry: (-entry[0], -entry[1], entry[2], entry[3]["id"].casefold()))
        return [(relevance, item) for relevance, _, _, item in ranked[: self._related_limit]]

    @classmethod
    def _title_terms(cls, title: str) -> set[str]:
        return {
            term for term in re.findall(r"[a-z0-9]+", title.casefold())
            if len(term) >= 4 and term not in cls._generic_title_terms
        }

    @staticmethod
    def _safe_int(value: object) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    @staticmethod
    def _shared_prefix_length(left: str, right: str) -> int:
        length = 0
        for left_char, right_char in zip(left, right, strict=False):
            if left_char != right_char:
                break
            length += 1
        return length

    @staticmethod
    def _provider_count(payload: dict[str, Any], total_key: str, items_key: str) -> int:
        total = payload.get(total_key)
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
            return total
        items = payload.get(items_key)
        return len(items) if isinstance(items, list) else 0

    @staticmethod
    def _is_public_web_url(value: object) -> bool:
        if not isinstance(value, str):
            return False
        parsed = urlparse(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)

    @classmethod
    def _is_github_repository_url(cls, value: object) -> bool:
        if not cls._is_public_web_url(value):
            return False
        parsed = urlparse(value)
        path_parts = parsed.path.strip("/").split("/")
        return parsed.hostname in {"github.com", "www.github.com"} and len(path_parts) >= 2
