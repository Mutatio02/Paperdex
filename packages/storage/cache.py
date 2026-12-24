from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from packages.domain import PaperIdentity, SourcePayload, utc_now
from packages.storage.models import CachedSource


class SourceCacheRepository(Protocol):
    async def get_source(self, context_id: str, source: str) -> CachedSource | None: ...

    async def put_source(
        self,
        paper_context_id: str,
        payload: SourcePayload,
        expires_at: datetime,
    ) -> CachedSource: ...


@dataclass(frozen=True, slots=True)
class CachePolicy:
    source_ttl: dict[str, timedelta]
    empty_ttl: timedelta = timedelta(hours=1)
    default_ttl: timedelta = timedelta(hours=6)

    @classmethod
    def mvp(cls) -> "CachePolicy":
        return cls(
            source_ttl={
                "hugging_face": timedelta(hours=6),
                "conference_catalog": timedelta(hours=6),
                "journal_catalog": timedelta(hours=24),
                "github_repository": timedelta(hours=6),
                "semantic_scholar": timedelta(hours=6),
                "openreview": timedelta(hours=6),
                "papers_with_code": timedelta(hours=6),
                "openalex": timedelta(hours=6),
                "dblp": timedelta(hours=6),
                "crossref": timedelta(hours=6),
                "conference_program": timedelta(hours=6),
            }
        )

    def ttl_for(self, payload: SourcePayload) -> timedelta:
        ttl = self.source_ttl.get(payload.source, self.default_ttl)
        return min(ttl, self.empty_ttl) if payload.is_empty else ttl


@dataclass(frozen=True, slots=True)
class CachePlan:
    cached: tuple[CachedSource, ...]
    sources_to_refresh: tuple[str, ...]


class CacheCoordinator:
    """Returns cached values immediately and identifies only expired/missing sources."""

    _source_revisions = {
        "hugging_face": 5,
        "conference_catalog": 2,
    "journal_catalog": 4,
        "github_repository": 21,
        "openreview": 8,
        "papers_with_code": 7,
        "openalex": 7,
        "dblp": 5,
        "crossref": 3,
        "conference_program": 16,
    }

    def __init__(
        self,
        repository: SourceCacheRepository,
        policy: CachePolicy | None = None,
    ) -> None:
        self._repository = repository
        self._policy = policy or CachePolicy.mvp()

    async def plan(
        self,
        paper: PaperIdentity,
        sources: tuple[str, ...],
        *,
        now: datetime | None = None,
    ) -> CachePlan:
        checked_at = now or utc_now()
        cached: list[CachedSource] = []
        refresh: list[str] = []
        for source in sources:
            item = await self._repository.get_source(paper.context_id, source)
            if item is None:
                refresh.append(source)
                continue
            required_revision = self._source_revisions.get(source)
            if (
                required_revision is not None
                and not item.payload.is_empty
                and item.payload.data.get("cache_revision") != required_revision
            ):
                refresh.append(source)
                continue
            cached.append(item)
            if item.is_expired(checked_at):
                refresh.append(source)
        return CachePlan(tuple(cached), tuple(refresh))

    async def store(
        self,
        paper: PaperIdentity,
        payload: SourcePayload,
        *,
        now: datetime | None = None,
    ) -> CachedSource:
        stored_at = now or utc_now()
        return await self._repository.put_source(
            paper.context_id,
            payload,
            stored_at + self._policy.ttl_for(payload),
        )
