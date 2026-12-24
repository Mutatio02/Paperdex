from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
import re

from packages.domain import (
    ArtifactKind,
    OrchestrationEvent,
    PaperIdentity,
    SourcePayload,
    SourceStatus,
)
from packages.orchestration.engine import OrchestrationEngine
from packages.storage import CacheCoordinator


class WorkspaceOrchestrator:
    """Combines stale-first cache delivery with progressive provider refresh."""

    _github_source = "github_repository"
    _hugging_face_source = "hugging_face"
    _papers_with_code_source = "papers_with_code"
    _dblp_source = "dblp"
    _openalex_source = "openalex"
    _crossref_source = "crossref"
    _conference_program_source = "conference_program"
    _journal_source = "journal_catalog"
    _conditional_sources = frozenset({
        "dblp",
        "openalex",
        "crossref",
        "conference_program",
        "github_repository",
    })

    def __init__(
        self,
        engine: OrchestrationEngine,
        cache: CacheCoordinator,
    ) -> None:
        self._engine = engine
        self._cache = cache

    @property
    def retryable_sources(self) -> tuple[str, ...]:
        """Return connector names that can be refreshed independently."""
        return self._engine.source_names

    def execution_plan(self, *, include_journals: bool = False) -> dict[str, object]:
        """Describe every possible provider before streaming begins."""
        sources = []
        for source in self._engine.source_names:
            enabled = include_journals or source != self._journal_source
            conditional = source in self._conditional_sources
            sources.append({
                "source": source,
                "enabled": enabled,
                "mode": "conditional" if conditional else "scheduled",
                "reason": (
                    "Journals are turned off"
                    if not enabled
                    else "Runs only when earlier evidence needs verification or fallback"
                    if conditional
                    else "Runs with the primary source checks"
                ),
            })
        return {
            "sources": tuple(sources),
            "max_concurrency": self._engine.max_concurrency,
        }

    async def stream(
        self,
        paper: PaperIdentity,
        *,
        include_journals: bool = False,
    ) -> AsyncIterator[OrchestrationEvent]:
        async for event in self._stream_pipeline(
            paper,
            forced=False,
            include_journals=include_journals,
        ):
            yield event

    async def retry_source(
        self,
        paper: PaperIdentity,
        source: str,
    ) -> AsyncIterator[OrchestrationEvent]:
        """Force one provider call and replace its cache only on success/empty."""
        if source not in self.retryable_sources:
            raise ValueError(f"unknown connector source: {source}")

        context = None
        if source in {self._conference_program_source, self._github_source, self._crossref_source}:
            context = await self._cached_context(paper)
        async for event in self._engine.stream_sources(
            paper,
            (source,),
            context=context,
        ):
            if event.payload is not None and event.status in {
                SourceStatus.SUCCEEDED,
                SourceStatus.EMPTY,
            }:
                await self._cache.store(paper, event.payload)
            yield event

    async def refresh(
        self,
        paper: PaperIdentity,
        *,
        include_journals: bool = False,
    ) -> AsyncIterator[OrchestrationEvent]:
        """Force-refresh the visible workspace sources without using fresh cache."""
        async for event in self._stream_pipeline(
            paper,
            forced=True,
            include_journals=include_journals,
        ):
            yield event

    async def _stream_pipeline(
        self,
        paper: PaperIdentity,
        *,
        forced: bool,
        include_journals: bool,
    ) -> AsyncIterator[OrchestrationEvent]:
        """Run publication-dependent checks without blocking unrelated sources."""
        effective: dict[str, SourcePayload] = {}
        primary_sources = tuple(
            source
            for source in self._engine.source_names
            if source not in {
                self._github_source,
                self._dblp_source,
                self._openalex_source,
                self._crossref_source,
                self._conference_program_source,
            }
            and (include_journals or source != self._journal_source)
        )
        seed_sources = tuple(
            source
            for source in ("openreview", self._papers_with_code_source)
            if source in primary_sources
        )
        other_sources = tuple(source for source in primary_sources if source not in seed_sources)
        queue: asyncio.Queue[
            tuple[str, str, OrchestrationEvent | Exception | None]
        ] = asyncio.Queue()
        tasks: list[asyncio.Task[None]] = []
        active = 0
        seed_done = not seed_sources
        other_done = not other_sources
        conference_started = False
        github_started = False
        fallback_started = False

        def source_stream(
            sources: Sequence[str],
            *,
            context: dict[str, SourcePayload] | None = None,
        ) -> AsyncIterator[OrchestrationEvent]:
            if forced:
                return self._stream_forced_sources(
                    paper,
                    sources,
                    effective,
                    context=context,
                )
            return self._stream_sources(
                paper,
                sources,
                effective,
                context=context,
            )

        async def pump(
            label: str,
            stream: AsyncIterator[OrchestrationEvent],
        ) -> None:
            try:
                async for item in stream:
                    await queue.put(("event", label, item))
            except Exception as exc:
                await queue.put(("error", label, exc))
            finally:
                await queue.put(("done", label, None))

        def launch(label: str, stream: AsyncIterator[OrchestrationEvent]) -> None:
            nonlocal active
            active += 1
            tasks.append(asyncio.create_task(pump(label, stream)))

        async def fallback_stream() -> AsyncIterator[OrchestrationEvent]:
            if self._needs_publication_fallback(effective):
                # DBLP and OpenAlex are independent metadata indexes. A paper
                # already confirmed by DOI can skip DBLP and go straight to
                # OpenAlex plus Crossref; arXiv-first records keep both indexes
                # in parallel for recall. Crossref remains the final verifier.
                publication_indexes = (
                    (self._openalex_source,)
                    if paper.doi
                    else (self._dblp_source, self._openalex_source)
                )
                parallel_sources = tuple(
                    source
                    for source in publication_indexes
                    if source in self._engine.source_names
                )
                async for item in source_stream(parallel_sources):
                    yield item
            if self._needs_publication_fallback(effective) and self._crossref_source in self._engine.source_names:
                async for item in source_stream(
                    (self._crossref_source,), context=dict(effective)
                ):
                    yield item

        if seed_sources:
            launch("seed", source_stream(seed_sources))
        if other_sources:
            launch("other", source_stream(other_sources))

        try:
            while active:
                kind, label, event = await queue.get()
                if kind == "event" and event is not None:
                    yield event
                    continue
                if kind == "error" and isinstance(event, Exception):
                    raise RuntimeError(
                        f"orchestration stage {label} failed"
                    ) from event

                active -= 1
                if label == "seed":
                    seed_done = True
                elif label == "other":
                    other_done = True

                if seed_done and not fallback_started:
                    fallback_started = True
                    if self._needs_publication_fallback(effective):
                        launch("fallback", fallback_stream())
                    elif self._conference_program_source in self._engine.source_names:
                        conference_started = True
                        launch(
                            "conference",
                            source_stream((self._conference_program_source,), context=dict(effective)),
                        )

                if label == "fallback" and not conference_started:
                    if self._conference_program_source in self._engine.source_names:
                        conference_started = True
                        launch(
                            "conference",
                            source_stream((self._conference_program_source,), context=dict(effective)),
                        )

                if seed_done and other_done and not github_started:
                    github_started = True
                    if self._should_use_github_fallback(effective):
                        launch(
                            "github",
                            source_stream((self._github_source,), context=dict(effective)),
                        )
                    else:
                        # Avoid a new GitHub/PDF request on the fast PWC path,
                        # while preserving stronger evidence already verified
                        # during an earlier visit.
                        launch(
                            "github_cache",
                            self._stream_cached_sources(
                                paper,
                                (self._github_source,),
                                effective,
                            ),
                        )
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _stream_sources(
        self,
        paper: PaperIdentity,
        sources: Sequence[str],
        effective: dict[str, SourcePayload],
        *,
        context: dict[str, SourcePayload] | None = None,
    ) -> AsyncIterator[OrchestrationEvent]:
        if not sources:
            return

        source_order = tuple(sources)
        plan = await self._cache.plan(paper, source_order)
        cached_by_source = {item.payload.source: item for item in plan.cached}

        for source in source_order:
            cached = cached_by_source.get(source)
            if cached is None:
                continue
            effective[source] = cached.payload
            yield OrchestrationEvent(
                paper_context_id=paper.context_id,
                source=source,
                status=(
                    SourceStatus.EMPTY
                    if cached.payload.is_empty
                    else SourceStatus.SUCCEEDED
                ),
                payload=cached.payload,
                from_cache=True,
                stale=cached.is_expired(),
            )

        if not plan.sources_to_refresh:
            return

        async for event in self._engine.stream_sources(
            paper,
            plan.sources_to_refresh,
            context=context,
        ):
            if event.payload is not None and event.status in {
                SourceStatus.SUCCEEDED,
                SourceStatus.EMPTY,
            }:
                await self._cache.store(paper, event.payload)
                effective[event.source] = event.payload
            yield event

    async def _stream_forced_sources(
        self,
        paper: PaperIdentity,
        sources: Sequence[str],
        effective: dict[str, SourcePayload],
        *,
        context: dict[str, SourcePayload] | None = None,
    ) -> AsyncIterator[OrchestrationEvent]:
        if not sources:
            return

        async for event in self._engine.stream_sources(
            paper,
            sources,
            context=context,
        ):
            if event.payload is not None and event.status in {
                SourceStatus.SUCCEEDED,
                SourceStatus.EMPTY,
            }:
                await self._cache.store(paper, event.payload)
                effective[event.source] = event.payload
            yield event

    async def _stream_cached_sources(
        self,
        paper: PaperIdentity,
        sources: Sequence[str],
        effective: dict[str, SourcePayload],
    ) -> AsyncIterator[OrchestrationEvent]:
        """Emit compatible cache entries without triggering provider refresh."""
        plan = await self._cache.plan(paper, tuple(sources))
        for cached in plan.cached:
            effective[cached.payload.source] = cached.payload
            yield OrchestrationEvent(
                paper_context_id=paper.context_id,
                source=cached.payload.source,
                status=(
                    SourceStatus.EMPTY
                    if cached.payload.is_empty
                    else SourceStatus.SUCCEEDED
                ),
                payload=cached.payload,
                from_cache=True,
                # This branch intentionally reuses prior independent evidence
                # instead of scheduling a provider refresh. Reporting it as
                # stale would make the client promise a refresh that will
                # never arrive ("Cached · refreshing").
                stale=False,
            )

    def _should_use_github_fallback(
        self,
        effective: dict[str, SourcePayload],
    ) -> bool:
        if self._github_source not in self._engine.source_names:
            return False
        hf_repositories = self._repository_urls(
            effective.get(self._hugging_face_source),
            require_manual_hf=True,
        )
        pwc_payload = effective.get(self._papers_with_code_source)
        pwc_repositories = self._repository_urls(pwc_payload)
        trusted_pwc_repositories = self._trusted_pwc_repository_urls(pwc_payload)

        # PWC's official flag is a strong candidate signal, not independent
        # verification. Run the bounded GitHub evidence check in the
        # background even for one trusted candidate; the connector avoids the
        # PDF path when indexed evidence is already available.
        if trusted_pwc_repositories:
            return True
        if not pwc_repositories:
            return not hf_repositories
        return True

    def _needs_publication_fallback(
        self,
        effective: dict[str, SourcePayload],
    ) -> bool:
        if self._openalex_source not in self._engine.source_names:
            return False
        generic_containers = {"lecture notes in computer science", "unknown venue"}
        return not any(
            appearance.venue_scope != "Workshop"
            and appearance.venue.casefold().strip() not in generic_containers
            for source in (
                "openreview",
                self._papers_with_code_source,
                self._dblp_source,
                self._openalex_source,
                self._crossref_source,
            )
            if (payload := effective.get(source)) is not None
            for appearance in payload.data.get("appearances", ())
        )

    async def _cached_context(
        self,
        paper: PaperIdentity,
    ) -> dict[str, SourcePayload]:
        sources = tuple(
            source
            for source in self._engine.source_names
            if source not in {self._github_source, self._conference_program_source}
        )
        plan = await self._cache.plan(paper, sources)
        return {item.payload.source: item.payload for item in plan.cached}

    @staticmethod
    def _repository_urls(
        payload: SourcePayload | None,
        *,
        require_manual_hf: bool = False,
    ) -> set[str]:
        if payload is None:
            return set()
        urls: set[str] = set()
        for resource in payload.data.get("resources", ()):
            if getattr(resource, "kind", None) is not ArtifactKind.REPOSITORY:
                continue
            metadata = getattr(resource, "metadata", {})
            if require_manual_hf and metadata.get("added_by") == "auto":
                continue
            url = getattr(resource, "url", "")
            if isinstance(url, str) and url:
                urls.add(url.casefold().removesuffix("/").removesuffix(".git"))
        return urls

    @staticmethod
    def _trusted_pwc_repository_urls(
        payload: SourcePayload | None,
    ) -> set[str]:
        """Return a single unambiguous PWC official GitHub candidate."""
        if payload is None:
            return set()
        urls: set[str] = set()
        for resource in payload.data.get("resources", ()):
            if getattr(resource, "kind", None) is not ArtifactKind.REPOSITORY:
                continue
            metadata = getattr(resource, "metadata", {})
            if not (
                metadata.get("source") == "papers_with_code"
                and metadata.get("is_official_claim") is True
                and metadata.get("verification_state") == "pwc_official"
            ):
                continue
            url = getattr(resource, "url", "")
            if not isinstance(url, str):
                continue
            normalized = url.casefold().removesuffix("/").removesuffix(".git")
            if re.fullmatch(r"https://github\.com/[^/]+/[^/]+", normalized):
                urls.add(normalized)
        return urls if len(urls) == 1 else set()
