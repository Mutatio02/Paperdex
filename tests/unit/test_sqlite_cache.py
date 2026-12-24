from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest

from packages.domain import (
    ArtifactKind,
    CitationSnapshot,
    OrchestrationEvent,
    PaperIdentity,
    PublicationAppearance,
    ResearchArtifact,
    SourcePayload,
    SourceStatus,
)
from packages.storage import CacheCoordinator, CachePolicy, SQLiteWorkspaceRepository
from packages.storage.codec import decode_payload


class SQLiteCacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db_path = Path.cwd() / f".test-cache-{self._testMethodName}.sqlite3"
        self.repository = SQLiteWorkspaceRepository(self.db_path)
        self.paper = PaperIdentity("paper_2504_20438", "PixelHacker", "2504.20438")
        await self.repository.upsert_paper(
            self.paper,
            {"authors": ["Example Author"], "abstract": "Fixture abstract"},
        )

    async def asyncTearDown(self) -> None:
        await self.repository.close()
        for suffix in ("", "-wal", "-shm"):
            path = self.db_path.with_name(self.db_path.name + suffix)
            path.unlink(missing_ok=True)

    async def test_round_trips_typed_provider_payloads(self) -> None:
        now = datetime(2026, 7, 25, tzinfo=timezone.utc)
        artifact = ResearchArtifact(
            ArtifactKind.REPOSITORY,
            "hustvl/PixelHacker",
            "https://github.com/hustvl/PixelHacker",
            {"stars": 582},
        )
        payload = SourcePayload(
            "hugging_face",
            {
                "resources": (artifact,),
                "citation": CitationSnapshot("s2-id", 6, 40, 2, "https://example.test"),
            },
            "https://huggingface.co/papers/2504.20438",
            fetched_at=now,
        )

        await self.repository.put_source(self.paper.context_id, payload, now + timedelta(hours=1))
        cached = await self.repository.get_source(self.paper.context_id, "hugging_face")

        self.assertIsNotNone(cached)
        self.assertEqual(cached.payload.data["resources"][0], artifact)
        self.assertEqual(cached.payload.data["citation"].citation_count, 6)

    async def test_empty_workspace_upsert_does_not_erase_arxiv_metadata(self) -> None:
        await self.repository.upsert_paper(self.paper, {})
        restored = await self.repository.get_paper(self.paper.context_id)

        self.assertIsNotNone(restored)
        self.assertEqual(restored.metadata["authors"], ["Example Author"])
        self.assertEqual(restored.metadata["abstract"], "Fixture abstract")

    async def test_partial_workspace_upsert_merges_only_meaningful_values(self) -> None:
        await self.repository.upsert_paper(
            self.paper,
            {"abstract": "", "pdf_url": "https://arxiv.org/pdf/2504.20438"},
        )
        restored = await self.repository.get_paper(self.paper.context_id)

        self.assertEqual(restored.metadata["abstract"], "Fixture abstract")
        self.assertEqual(restored.metadata["pdf_url"], "https://arxiv.org/pdf/2504.20438")

    async def test_round_trips_provider_neutral_appearance(self) -> None:
        appearance = PublicationAppearance(
            provider="papers_with_code",
            provider_id="755",
            venue="NeurIPS 2017",
            venue_id="neurips-2017",
            presentation_type=None,
            track=None,
            decision=None,
            url="https://paperswithcode.co/paper/1706.03762",
            venue_scope="Main conference",
        )
        payload = SourcePayload(
            "papers_with_code",
            {"appearances": (appearance,), "cache_revision": 1},
            appearance.url,
        )
        now = datetime(2026, 7, 26, tzinfo=timezone.utc)

        await self.repository.put_source(self.paper.context_id, payload, now + timedelta(hours=1))
        cached = await self.repository.get_source(self.paper.context_id, "papers_with_code")

        self.assertEqual(cached.payload.data["appearances"][0], appearance)
        self.assertEqual(cached.payload.data["appearances"][0].conference_year, 2017)

    async def test_decodes_legacy_openreview_appearance(self) -> None:
        decoded = decode_payload(
            {
                "source": "openreview",
                "data": {
                    "appearances": {
                        "__type__": "tuple",
                        "items": [
                            {
                                "__type__": "PublicationAppearance",
                                "openreview_id": "legacy-note",
                                "venue": "NeurIPS 2025 Poster",
                                "venue_id": "NeurIPS.cc/2025/Conference",
                                "presentation_type": "Poster",
                                "track": None,
                                "decision": None,
                                "url": "https://openreview.net/forum?id=legacy-note",
                            }
                        ],
                    }
                },
                "provenance_url": "https://api2.openreview.net/notes/search",
                "fetched_at": "2026-07-25T00:00:00+00:00",
            }
        )

        appearance = decoded.data["appearances"][0]
        self.assertEqual(appearance.provider, "openreview")
        self.assertEqual(appearance.provider_id, "legacy-note")

    async def test_decodes_legacy_dblp_conference_year_without_using_arxiv_year(self) -> None:
        decoded = decode_payload(
            {
                "source": "dblp",
                "data": {
                    "appearances": {
                        "__type__": "tuple",
                        "items": [
                            {
                                "__type__": "PublicationAppearance",
                                "provider": "dblp",
                                "provider_id": "conf/iccv/example21",
                                "venue": "ICCV 2021",
                                "venue_id": "ICCV",
                                "presentation_type": None,
                                "track": None,
                                "decision": None,
                                "url": "https://dblp.org/rec/conf/iccv/example21",
                            }
                        ],
                    }
                },
                "provenance_url": "https://dblp.org/rec/conf/iccv/example21",
                "fetched_at": "2026-07-25T00:00:00+00:00",
            }
        )

        appearance = decoded.data["appearances"][0]
        self.assertEqual(appearance.conference_year, 2021)

    async def test_cache_plan_returns_stale_data_and_refreshes_only_needed_sources(self) -> None:
        now = datetime(2026, 7, 25, tzinfo=timezone.utc)
        fresh = SourcePayload(
            "hugging_face",
            {"resources": ["one"], "cache_revision": 5},
            "https://hf.test",
        )
        stale = SourcePayload("semantic_scholar", {"citation": 6}, "https://s2.test")
        await self.repository.put_source(self.paper.context_id, fresh, now + timedelta(hours=1))
        await self.repository.put_source(self.paper.context_id, stale, now - timedelta(seconds=1))

        plan = await CacheCoordinator(self.repository).plan(
            self.paper,
            ("hugging_face", "semantic_scholar", "openreview"),
            now=now,
        )

        self.assertEqual(len(plan.cached), 2)
        self.assertEqual(plan.sources_to_refresh, ("semantic_scholar", "openreview"))

    async def test_cache_plan_refreshes_an_incompatible_hf_payload(self) -> None:
        now = datetime(2026, 7, 25, tzinfo=timezone.utc)
        old_payload = SourcePayload(
            "hugging_face", {"resources": ["old-unverified-shape"]}, "https://hf.test"
        )
        await self.repository.put_source(
            self.paper.context_id, old_payload, now + timedelta(hours=1)
        )

        plan = await CacheCoordinator(self.repository).plan(
            self.paper, ("hugging_face",), now=now
        )

        self.assertEqual(plan.cached, ())
        self.assertEqual(plan.sources_to_refresh, ("hugging_face",))

    async def test_current_connector_cache_revisions_are_reused(self) -> None:
        now = datetime(2026, 7, 25, tzinfo=timezone.utc)
        pwc = SourcePayload(
            "papers_with_code",
            {"resources": ["official"], "cache_revision": 7},
            "https://paperswithcode.test",
        )
        crossref = SourcePayload(
            "crossref",
            {"appearances": ["venue"], "cache_revision": 3},
            "https://crossref.test",
        )
        github = SourcePayload(
            "github_repository",
            {"resources": ["repository"], "cache_revision": 21},
            "https://github.test",
        )
        for payload in (pwc, crossref, github):
            await self.repository.put_source(
                self.paper.context_id,
                payload,
                now + timedelta(hours=1),
            )

        plan = await CacheCoordinator(self.repository).plan(
            self.paper,
            ("papers_with_code", "crossref", "github_repository"),
            now=now,
        )

        self.assertEqual(
            tuple(item.payload.source for item in plan.cached),
            ("papers_with_code", "crossref", "github_repository"),
        )
        self.assertEqual(plan.sources_to_refresh, ())

    async def test_empty_results_receive_shorter_ttl(self) -> None:
        policy = CachePolicy.mvp()
        empty = SourcePayload("hugging_face", {}, "https://hf.test")
        populated = SourcePayload("hugging_face", {"models": ["one"]}, "https://hf.test")

        self.assertEqual(policy.ttl_for(empty), timedelta(hours=1))
        self.assertEqual(policy.ttl_for(populated), timedelta(hours=6))

    async def test_response_cache_is_isolated_from_workspace_sources(self) -> None:
        now = datetime.now(timezone.utc)
        cached = await self.repository.put_response_cache(
            "related_papers_v2",
            self.paper.context_id,
            {"provider": "combined", "related_papers": [{"title": "One"}]},
            now + timedelta(hours=6),
        )

        restored = await self.repository.get_response_cache(
            "related_papers_v2",
            self.paper.context_id,
        )

        self.assertEqual(restored, cached)
        self.assertFalse(restored.is_expired(now))
        self.assertEqual(await self.repository.list_sources(self.paper.context_id), ())

    async def test_persists_orchestration_run_and_event_metrics(self) -> None:
        plan = ({"source": "hugging_face", "enabled": True, "mode": "scheduled"},)
        await self.repository.start_orchestration_run(
            "run-one", self.paper.context_id, "workspace", plan
        )
        await self.repository.record_orchestration_event(
            "run-one",
            OrchestrationEvent(
                paper_context_id=self.paper.context_id,
                source="hugging_face",
                status=SourceStatus.SUCCEEDED,
                from_cache=True,
            ),
        )
        await self.repository.mark_orchestration_ready("run-one")
        await self.repository.finish_orchestration_run("run-one", "completed")

        runs = await self.repository.list_orchestration_runs()

        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], "completed")
        self.assertEqual(runs[0]["mode"], "workspace")
        self.assertEqual(runs[0]["finished_sources"], 1)
        self.assertEqual(runs[0]["result_sources"], 1)
        self.assertEqual(runs[0]["error_sources"], 0)
        self.assertIsNotNone(runs[0]["ready_at"])


if __name__ == "__main__":
    unittest.main()
