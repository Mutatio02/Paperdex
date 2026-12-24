from __future__ import annotations

import asyncio
from datetime import datetime
import unittest

from packages.connectors import ConnectorRequestError, FakeConnector
from packages.domain import (
    ArtifactKind,
    PaperIdentity,
    PublicationAppearance,
    ResearchArtifact,
    SourceErrorCode,
    SourcePayload,
    SourceStatus,
)
from packages.orchestration import OrchestrationEngine, WorkspaceOrchestrator
from packages.storage import CacheCoordinator
from packages.storage.models import CachedSource


class MemorySourceRepository:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], CachedSource] = {}

    async def get_source(self, context_id: str, source: str) -> CachedSource | None:
        return self.items.get((context_id, source))

    async def put_source(
        self,
        paper_context_id: str,
        payload: SourcePayload,
        expires_at: datetime,
    ) -> CachedSource:
        item = CachedSource(paper_context_id, payload, expires_at)
        self.items[(paper_context_id, payload.source)] = item
        return item


class ContextRecordingConnector:
    name = "conference_program"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.context: dict[str, SourcePayload] | None = None

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        raise AssertionError("conference lookup must receive publication context")

    async def fetch_with_context(
        self,
        paper: PaperIdentity,
        context: dict[str, SourcePayload],
    ) -> SourcePayload:
        self.context = context
        self.started.set()
        return SourcePayload(
            source=self.name,
            data={"appearances": (), "cache_revision": 6},
            provenance_url="https://neurips.cc/virtual/2024",
        )


class DelayedContextConnector:
    name = "conference_program"

    def __init__(self) -> None:
        self.call_count = 0

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        raise AssertionError("context-aware fetch expected")

    async def fetch_with_context(
        self,
        paper: PaperIdentity,
        context: dict[str, SourcePayload],
    ) -> SourcePayload:
        self.call_count += 1
        await asyncio.sleep(0.03)
        return SourcePayload(self.name, {"context_size": len(context)}, "https://program.test")


class PairedFallbackConnector:
    """Test connector that can finish only when its peer starts concurrently."""

    def __init__(
        self,
        name: str,
        started: asyncio.Event,
        peer_started: asyncio.Event,
    ) -> None:
        self.name = name
        self.started = started
        self.peer_started = peer_started

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        self.started.set()
        await asyncio.wait_for(self.peer_started.wait(), timeout=0.1)
        return SourcePayload(self.name, {}, f"https://{self.name}.test")


class OrchestrationEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_journal_source_runs_only_when_enabled(self) -> None:
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine((
                FakeConnector("hugging_face"),
                FakeConnector("journal_catalog", data={"appearances": ("journal",)}),
            )),
            CacheCoordinator(MemorySourceRepository()),
        )
        paper = PaperIdentity("paper", "Example Paper", "2501.00001")

        disabled = [event async for event in orchestrator.stream(paper)]
        enabled = [
            event
            async for event in orchestrator.stream(paper, include_journals=True)
        ]

        self.assertNotIn("journal_catalog", {event.source for event in disabled})
        self.assertIn("journal_catalog", {event.source for event in enabled})

    def test_workshop_appearance_does_not_block_primary_publication_fallback(self) -> None:
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine((FakeConnector("openalex"),)),
            CacheCoordinator(MemorySourceRepository()),
        )
        workshop = PublicationAppearance(
            provider="openreview",
            provider_id="workshop-1",
            venue="NeurIPS 2025 ER Workshop",
            venue_id="NeurIPS.cc/2025/Workshop/ER",
            presentation_type=None,
            track=None,
            decision="Accept",
            url="https://openreview.net/forum?id=workshop-1",
            venue_scope="Workshop",
            publication_status="accepted",
        )
        payload = SourcePayload(
            "openreview", {"appearances": (workshop,)}, workshop.url
        )

        self.assertTrue(orchestrator._needs_publication_fallback({"openreview": payload}))

    def test_main_appearance_still_skips_publication_fallback(self) -> None:
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine((FakeConnector("openalex"),)),
            CacheCoordinator(MemorySourceRepository()),
        )
        main = PublicationAppearance(
            provider="openreview",
            provider_id="main-1",
            venue="ICLR 2025",
            venue_id="ICLR.cc/2025/Conference",
            presentation_type="Poster",
            track=None,
            decision="Accept",
            url="https://openreview.net/forum?id=main-1",
            venue_scope="Main conference",
            publication_status="accepted",
        )
        payload = SourcePayload("openreview", {"appearances": (main,)}, main.url)

        self.assertFalse(orchestrator._needs_publication_fallback({"openreview": payload}))

    def test_pwc_official_repository_runs_bounded_github_verification(self) -> None:
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine((FakeConnector("github_repository"),)),
            CacheCoordinator(MemorySourceRepository()),
        )
        pwc = SourcePayload(
            "papers_with_code",
            {"resources": (self.repository("papers_with_code", "pwc_official", True),)},
            "https://paperswithcode.co/paper/example",
        )

        self.assertTrue(orchestrator._should_use_github_fallback({"papers_with_code": pwc}))

    def test_ambiguous_pwc_repository_uses_github_fallback(self) -> None:
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine((FakeConnector("github_repository"),)),
            CacheCoordinator(MemorySourceRepository()),
        )
        pwc = SourcePayload(
            "papers_with_code",
            {"resources": (self.repository("papers_with_code", "unverified", True),)},
            "https://paperswithcode.co/paper/example",
        )

        self.assertTrue(orchestrator._should_use_github_fallback({"papers_with_code": pwc}))

    def test_conflicting_manual_hf_repository_uses_github_fallback(self) -> None:
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine((FakeConnector("github_repository"),)),
            CacheCoordinator(MemorySourceRepository()),
        )
        pwc = SourcePayload(
            "papers_with_code",
            {"resources": (self.repository("papers_with_code", "pwc_official", True),)},
            "https://paperswithcode.co/paper/example",
        )
        hf = SourcePayload(
            "hugging_face",
            {"resources": (self.repository("hugging_face", "index_linked", False, "other/repo"),)},
            "https://huggingface.co/papers/example",
        )

        self.assertTrue(orchestrator._should_use_github_fallback({
            "papers_with_code": pwc,
            "hugging_face": hf,
        }))

    async def test_streams_fast_result_before_slow_result(self) -> None:
        fast = FakeConnector("hugging_face", delay_seconds=0.01, data={"repo": "url"})
        slow = FakeConnector("semantic_scholar", delay_seconds=0.04, data={"citations": 12})
        engine = OrchestrationEngine([slow, fast], timeout_seconds=0.2)

        events = [event async for event in engine.stream(self.paper())]
        terminal = [event for event in events if event.status is not SourceStatus.STARTED]

        self.assertEqual([event.source for event in terminal], ["hugging_face", "semantic_scholar"])
        self.assertEqual(fast.call_count, 1)
        self.assertEqual(slow.call_count, 1)

    async def test_failure_does_not_cancel_other_sources(self) -> None:
        broken = FakeConnector("openreview", failure=RuntimeError("provider unavailable"))
        healthy = FakeConnector("hugging_face", delay_seconds=0.01, data={"models": ["m1"]})
        engine = OrchestrationEngine([broken, healthy], timeout_seconds=0.2)

        events = [event async for event in engine.stream(self.paper())]
        terminal = {event.source: event for event in events if event.status is not SourceStatus.STARTED}

        self.assertEqual(terminal["openreview"].status, SourceStatus.FAILED)
        self.assertEqual(terminal["hugging_face"].status, SourceStatus.SUCCEEDED)

    async def test_timeout_is_reported_without_blocking_fast_source(self) -> None:
        timed_out = FakeConnector("slow_source", delay_seconds=0.08, data={"late": True})
        fast = FakeConnector("arxiv", delay_seconds=0, data={"title": "Paper"})
        engine = OrchestrationEngine([timed_out, fast], timeout_seconds=0.02)

        events = [event async for event in engine.stream(self.paper())]
        terminal = {event.source: event for event in events if event.status is not SourceStatus.STARTED}

        self.assertEqual(terminal["slow_source"].status, SourceStatus.TIMED_OUT)
        self.assertEqual(terminal["arxiv"].status, SourceStatus.SUCCEEDED)

    async def test_slow_official_source_can_have_a_bounded_source_timeout(self) -> None:
        conference = FakeConnector(
            "conference_program", delay_seconds=0.04, data={"program": True}
        )
        ordinary = FakeConnector("ordinary", delay_seconds=0.04, data={"late": True})
        engine = OrchestrationEngine(
            [conference, ordinary],
            timeout_seconds=0.02,
            source_timeouts={"conference_program": 0.08},
        )

        events = [event async for event in engine.stream(self.paper())]
        terminal = {
            event.source: event
            for event in events
            if event.status is not SourceStatus.STARTED
        }
        self.assertEqual(terminal["conference_program"].status, SourceStatus.SUCCEEDED)
        self.assertEqual(terminal["ordinary"].status, SourceStatus.TIMED_OUT)

    async def test_empty_payload_is_a_valid_terminal_state(self) -> None:
        empty = FakeConnector("openreview")
        engine = OrchestrationEngine([empty])

        events = [event async for event in engine.stream(self.paper())]

        self.assertEqual(events[-1].status, SourceStatus.EMPTY)

    async def test_provider_error_keeps_machine_readable_code(self) -> None:
        limited = FakeConnector(
            "semantic_scholar",
            failure=ConnectorRequestError(
                "semantic_scholar",
                SourceErrorCode.RATE_LIMITED,
                "semantic_scholar rate limit reached",
                retry_after_seconds=10,
            ),
        )
        event = [
            event
            async for event in OrchestrationEngine([limited]).stream(self.paper())
            if event.status is not SourceStatus.STARTED
        ][0]

        self.assertEqual(event.error_code, SourceErrorCode.RATE_LIMITED)
        self.assertEqual(event.retry_after_seconds, 10)

    async def test_rate_limit_cooldown_prevents_repeated_provider_calls(self) -> None:
        limited = FakeConnector(
            "openreview",
            failure=ConnectorRequestError(
                "openreview",
                SourceErrorCode.RATE_LIMITED,
                "openreview rate limit reached",
            ),
        )
        engine = OrchestrationEngine(
            [limited],
            rate_limit_cooldown_seconds=30,
        )

        first = [event async for event in engine.stream(self.paper())][-1]
        second = [event async for event in engine.stream(self.paper())][-1]

        self.assertEqual(limited.call_count, 1)
        self.assertEqual(first.error_code, SourceErrorCode.RATE_LIMITED)
        self.assertEqual(second.error_code, SourceErrorCode.RATE_LIMITED)
        self.assertGreaterEqual(second.retry_after_seconds or 0, 1)

    async def test_provider_failure_cooldown_prevents_repeated_calls(self) -> None:
        unavailable = FakeConnector(
            "dblp",
            failure=ConnectorRequestError(
                "dblp",
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "dblp is temporarily unavailable",
            ),
        )
        engine = OrchestrationEngine(
            [unavailable],
            provider_failure_cooldown_seconds=10,
        )

        first = [event async for event in engine.stream(self.paper())][-1]
        second = [event async for event in engine.stream(self.paper())][-1]

        self.assertEqual(unavailable.call_count, 1)
        self.assertEqual(first.error_code, SourceErrorCode.PROVIDER_UNAVAILABLE)
        self.assertEqual(second.error_code, SourceErrorCode.PROVIDER_UNAVAILABLE)
        self.assertGreaterEqual(second.retry_after_seconds or 0, 1)

    async def test_concurrent_identical_requests_share_one_provider_call(self) -> None:
        connector = FakeConnector(
            "hugging_face",
            delay_seconds=0.03,
            data={"resources": ["one"]},
        )
        engine = OrchestrationEngine([connector], timeout_seconds=0.2)

        async def collect() -> list[object]:
            return [event async for event in engine.stream(self.paper())]

        first, second = await asyncio.gather(collect(), collect())

        self.assertEqual(connector.call_count, 1)
        self.assertEqual(first[-1].status, SourceStatus.SUCCEEDED)
        self.assertEqual(second[-1].status, SourceStatus.SUCCEEDED)
    async def test_concurrent_identical_context_requests_share_one_provider_call(self) -> None:
        connector = DelayedContextConnector()
        engine = OrchestrationEngine([connector], timeout_seconds=0.2)
        context = {
            "openreview": SourcePayload(
                "openreview", {"appearance": "ICLR"}, "https://openreview.test"
            )
        }

        async def collect() -> list[object]:
            return [
                event
                async for event in engine.stream_sources(
                    self.paper(), ("conference_program",), context=context
                )
            ]

        first, second = await asyncio.gather(collect(), collect())

        self.assertEqual(connector.call_count, 1)
        self.assertEqual(first[-1].status, SourceStatus.SUCCEEDED)
        self.assertEqual(second[-1].status, SourceStatus.SUCCEEDED)

    async def test_workspace_starts_conference_before_unrelated_slow_source_finishes(self) -> None:
        appearance = PublicationAppearance(
            provider="openreview",
            provider_id="forum-1",
            venue="NeurIPS 2024",
            venue_id="NeurIPS.cc/2024/Conference",
            presentation_type="Poster",
            track=None,
            decision="Accept",
            url="https://openreview.net/forum?id=forum-1",
        )
        openreview = FakeConnector(
            "openreview",
            delay_seconds=0.01,
            data={"appearances": (appearance,), "cache_revision": 6},
        )
        papers_with_code = FakeConnector("papers_with_code", delay_seconds=0.01)
        slow_other = FakeConnector(
            "semantic_scholar",
            delay_seconds=0.15,
            data={"citation_count": 1},
        )
        conference = ContextRecordingConnector()
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine(
                (openreview, papers_with_code, slow_other, conference),
                timeout_seconds=0.5,
                max_concurrency=4,
            ),
            CacheCoordinator(MemorySourceRepository()),
        )

        events = [event async for event in orchestrator.stream(self.paper())]
        terminal_sources = [
            event.source for event in events if event.status is not SourceStatus.STARTED
        ]

        self.assertTrue(conference.started.is_set())
        self.assertIsNotNone(conference.context)
        self.assertIn("openreview", conference.context or {})
        self.assertLess(
            terminal_sources.index("conference_program"),
            terminal_sources.index("semantic_scholar"),
        )

    async def test_publication_fallback_starts_dblp_and_openalex_together(self) -> None:
        dblp_started = asyncio.Event()
        openalex_started = asyncio.Event()
        dblp = PairedFallbackConnector("dblp", dblp_started, openalex_started)
        openalex = PairedFallbackConnector("openalex", openalex_started, dblp_started)
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine(
                (FakeConnector("papers_with_code"), dblp, openalex),
                timeout_seconds=0.2,
                max_concurrency=4,
            ),
            CacheCoordinator(MemorySourceRepository()),
        )

        events = [event async for event in orchestrator.stream(self.paper())]
        terminal = {
            event.source: event
            for event in events
            if event.status is not SourceStatus.STARTED
        }

        self.assertTrue(dblp_started.is_set())
        self.assertTrue(openalex_started.is_set())
        self.assertEqual(terminal["dblp"].status, SourceStatus.EMPTY)
        self.assertEqual(terminal["openalex"].status, SourceStatus.EMPTY)

    async def test_pwc_fast_path_still_emits_cross_confirmed_github_cache(self) -> None:
        repository = MemorySourceRepository()
        cache = CacheCoordinator(repository)
        paper = self.paper()
        verified = self.repository("github_repository", "cross_confirmed", False)
        await cache.store(
            paper,
            SourcePayload(
                "github_repository",
                {"resources": (verified,), "cache_revision": 21},
                verified.url,
            ),
        )
        pwc = FakeConnector(
            "papers_with_code",
            data={
                "resources": (
                    self.repository("papers_with_code", "pwc_official", True),
                ),
                "cache_revision": 7,
            },
        )
        github = FakeConnector("github_repository", data={"unexpected": True})
        orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine((pwc, github)),
            cache,
        )

        events = [event async for event in orchestrator.stream(paper)]
        github_events = [
            event
            for event in events
            if event.source == "github_repository"
            and event.status is not SourceStatus.STARTED
        ]

        self.assertEqual(github.call_count, 0)
        self.assertEqual(len(github_events), 1)
        self.assertTrue(github_events[0].from_cache)
        self.assertEqual(
            github_events[0].payload.data["resources"][0].metadata["verification_state"],
            "cross_confirmed",
        )

    @staticmethod
    def paper() -> PaperIdentity:
        return PaperIdentity(
            context_id="paper_2602_20951",
            title="Example Paper",
            arxiv_id="2602.20951",
        )

    @staticmethod
    def repository(
        source: str,
        state: str,
        official: bool,
        provider_id: str = "owner/repo",
    ) -> ResearchArtifact:
        return ResearchArtifact(
            ArtifactKind.REPOSITORY,
            provider_id,
            f"https://github.com/{provider_id}",
            {
                "source": source,
                "verification_state": state,
                "is_official_claim": official,
            },
        )


if __name__ == "__main__":
    unittest.main()
