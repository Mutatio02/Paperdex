from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
import hashlib
import math

from packages.connectors.base import ResearchConnector
from packages.connectors.errors import ConnectorRequestError
from packages.domain import (
    OrchestrationEvent,
    PaperIdentity,
    SourceErrorCode,
    SourcePayload,
    SourceStatus,
)


class OrchestrationEngine:
    """Runs independent sources concurrently and yields results as they arrive."""

    def __init__(
        self,
        connectors: Sequence[ResearchConnector],
        *,
        timeout_seconds: float = 5,
        source_timeouts: dict[str, float] | None = None,
        max_concurrency: int = 4,
        rate_limit_cooldown_seconds: float = 30,
        provider_failure_cooldown_seconds: float = 10,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        if max_concurrency <= 0:
            raise ValueError("max_concurrency must be greater than zero")
        if rate_limit_cooldown_seconds <= 0:
            raise ValueError("rate_limit_cooldown_seconds must be greater than zero")
        if provider_failure_cooldown_seconds <= 0:
            raise ValueError("provider_failure_cooldown_seconds must be greater than zero")

        names = [connector.name for connector in connectors]
        if len(names) != len(set(names)):
            raise ValueError("connector names must be unique")

        self._connectors = tuple(connectors)
        self._timeout_seconds = timeout_seconds
        self._source_timeouts = dict(source_timeouts or {})
        if any(value <= 0 for value in self._source_timeouts.values()):
            raise ValueError("source timeouts must be greater than zero")
        self._max_concurrency = max_concurrency
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._inflight: dict[tuple[str, str, str], asyncio.Task[SourcePayload]] = {}
        self._inflight_waiters: dict[tuple[str, str, str], int] = {}
        self._inflight_lock = asyncio.Lock()
        self._rate_limit_cooldown_seconds = rate_limit_cooldown_seconds
        self._provider_failure_cooldown_seconds = provider_failure_cooldown_seconds
        self._blocked_until: dict[str, tuple[float, SourceErrorCode]] = {}
        self._provider_cooldown_lock = asyncio.Lock()

    async def stream(self, paper: PaperIdentity) -> AsyncIterator[OrchestrationEvent]:
        """Emit start and terminal events without one source blocking another."""
        async for event in self._stream(paper, None):
            yield event

    @property
    def source_names(self) -> tuple[str, ...]:
        return tuple(connector.name for connector in self._connectors)

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    async def stream_sources(
        self,
        paper: PaperIdentity,
        sources: Sequence[str],
        *,
        context: dict[str, SourcePayload] | None = None,
    ) -> AsyncIterator[OrchestrationEvent]:
        """Stream a selected subset while preserving shared in-flight requests."""
        selected = tuple(dict.fromkeys(sources))
        unknown = set(selected).difference(self.source_names)
        if unknown:
            raise ValueError(f"unknown connector sources: {', '.join(sorted(unknown))}")
        async for event in self._stream(paper, selected, context=context):
            yield event

    async def _stream(
        self,
        paper: PaperIdentity,
        sources: Sequence[str] | None,
        *,
        context: dict[str, SourcePayload] | None = None,
    ) -> AsyncIterator[OrchestrationEvent]:
        connectors = (
            self._connectors
            if sources is None
            else tuple(
                connector for connector in self._connectors if connector.name in sources
            )
        )
        if not connectors:
            return

        queue: asyncio.Queue[OrchestrationEvent] = asyncio.Queue()
        async def run(connector: ResearchConnector) -> None:
            source_timeout = self._source_timeouts.get(
                connector.name,
                self._timeout_seconds,
            )
            try:
                await self._raise_during_provider_cooldown(connector.name)
                payload = await asyncio.wait_for(
                    self._fetch_coalesced(connector, paper, context=context),
                    timeout=source_timeout,
                )
                status = SourceStatus.EMPTY if payload.is_empty else SourceStatus.SUCCEEDED
                event = OrchestrationEvent(
                    paper_context_id=paper.context_id,
                    source=connector.name,
                    status=status,
                    payload=payload,
                )
            except TimeoutError:
                event = OrchestrationEvent(
                    paper_context_id=paper.context_id,
                    source=connector.name,
                    status=SourceStatus.TIMED_OUT,
                    error=f"source exceeded {source_timeout:g}s timeout",
                    error_code=SourceErrorCode.TIMED_OUT,
                )
            except ConnectorRequestError as exc:
                if exc.code in {
                    SourceErrorCode.RATE_LIMITED,
                    SourceErrorCode.PROVIDER_UNAVAILABLE,
                }:
                    await self._register_provider_cooldown(
                        connector.name,
                        exc.code,
                        exc.retry_after_seconds,
                    )
                event = OrchestrationEvent(
                    paper_context_id=paper.context_id,
                    source=connector.name,
                    status=SourceStatus.FAILED,
                    error=str(exc),
                    error_code=exc.code,
                    retry_after_seconds=exc.retry_after_seconds,
                )
            except Exception as exc:  # A provider failure must stay isolated.
                event = OrchestrationEvent(
                    paper_context_id=paper.context_id,
                    source=connector.name,
                    status=SourceStatus.FAILED,
                    error=str(exc).strip() or f"{connector.name} failed unexpectedly",
                    error_code=SourceErrorCode.UNKNOWN,
                )
            await queue.put(event)

        for connector in connectors:
            yield OrchestrationEvent(
                paper_context_id=paper.context_id,
                source=connector.name,
                status=SourceStatus.STARTED,
            )

        tasks = [asyncio.create_task(run(connector)) for connector in connectors]
        try:
            for _ in tasks:
                yield await queue.get()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _raise_during_provider_cooldown(self, source: str) -> None:
        """Fail fast while a transiently failing provider should not be retried."""
        now = asyncio.get_running_loop().time()
        async with self._provider_cooldown_lock:
            limited_until, code = self._blocked_until.get(
                source,
                (0, SourceErrorCode.RATE_LIMITED),
            )
            if limited_until <= now:
                self._blocked_until.pop(source, None)
                return
        remaining = max(1, math.ceil(limited_until - now))
        raise ConnectorRequestError(
            source,
            code,
            f"{source} provider cooldown active",
            retry_after_seconds=remaining,
        )

    async def _register_provider_cooldown(
        self,
        source: str,
        code: SourceErrorCode,
        retry_after_seconds: int | None,
    ) -> None:
        default_duration = (
            self._rate_limit_cooldown_seconds
            if code is SourceErrorCode.RATE_LIMITED
            else self._provider_failure_cooldown_seconds
        )
        duration = max(
            float(retry_after_seconds or 0),
            default_duration,
        )
        limited_until = asyncio.get_running_loop().time() + duration
        async with self._provider_cooldown_lock:
            previous_until, previous_code = self._blocked_until.get(
                source,
                (0, code),
            )
            self._blocked_until[source] = (
                max(limited_until, previous_until),
                previous_code if previous_until > limited_until else code,
            )

    async def _fetch_coalesced(
        self,
        connector: ResearchConnector,
        paper: PaperIdentity,
        *,
        context: dict[str, SourcePayload] | None = None,
    ) -> SourcePayload:
        context_signature = self._context_signature(context)
        key = (paper.context_id, connector.name, context_signature)
        async with self._inflight_lock:
            task = self._inflight.get(key)
            if task is None:
                task = asyncio.create_task(
                    self._fetch_limited(connector, paper, context=context)
                )
                self._inflight[key] = task
            self._inflight_waiters[key] = self._inflight_waiters.get(key, 0) + 1

        try:
            return await asyncio.shield(task)
        finally:
            async with self._inflight_lock:
                waiters = self._inflight_waiters.get(key, 1) - 1
                if waiters > 0:
                    self._inflight_waiters[key] = waiters
                else:
                    self._inflight_waiters.pop(key, None)
                    if self._inflight.get(key) is task:
                        self._inflight.pop(key, None)
                    if not task.done():
                        task.cancel()

    @staticmethod
    def _context_signature(context: dict[str, SourcePayload] | None) -> str:
        if not context:
            return "base"
        identity = "\n".join(
            f"{source}|{payload.fetched_at.isoformat()}|{payload.provenance_url}"
            for source, payload in sorted(context.items())
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]

    async def _fetch_limited(
        self,
        connector: ResearchConnector,
        paper: PaperIdentity,
        *,
        context: dict[str, SourcePayload] | None = None,
    ) -> SourcePayload:
        async with self._semaphore:
            if context is not None and hasattr(connector, "fetch_with_context"):
                return await connector.fetch_with_context(paper, context)
            return await connector.fetch(paper)
