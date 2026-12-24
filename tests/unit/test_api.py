from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from fastapi.responses import StreamingResponse

from apps.api.app import (
    CitationProviderChain,
    RelatedPaperProviderChain,
    ZoteroDesktopExporter,
    ZoteroExportError,
    _arxiv_pdf_stream,
    _context_delta,
    _deadline_datetime,
    _normalize_deadlines,
    create_app,
)
from packages.connectors import FakeConnector
from packages.connectors.errors import ConnectorRequestError
from packages.domain import (
    ArtifactKind,
    PaperCandidate,
    PaperIdentity,
    ResearchArtifact,
    SourceErrorCode,
    SourcePayload,
)
from packages.storage import SQLiteWorkspaceRepository


class FakeResolver:
    def __init__(self) -> None:
        self.failure: Exception | None = None
        self.title = "PixelHacker"
        self.empty = False

    async def search(self, query: object) -> tuple[PaperCandidate, ...]:
        if self.failure is not None:
            raise self.failure
        if self.empty:
            return ()
        return (
            PaperCandidate(
                arxiv_id="2504.20438",
                arxiv_version=1,
                title=self.title,
                authors=("Example Author",),
                abstract="Fixture abstract",
                published_at=datetime(2025, 4, 28, tzinfo=timezone.utc),
                updated_at=datetime(2025, 4, 28, tzinfo=timezone.utc),
                pdf_url="https://arxiv.org/pdf/2504.20438",
                primary_category="cs.CV",
                categories=("cs.CV",),
            ),
        )

    async def search_by_id(self, arxiv_id: str) -> tuple[PaperCandidate, ...]:
        del arxiv_id
        return await self.search(object())


class FakeCitationProvider:
    def __init__(self, name: str = "semantic_scholar", total: int | None = 1) -> None:
        self.name = name
        self.total = total
        self.calls: list[tuple[str, int, int]] = []
        self.failure: Exception | None = None

    async def fetch_citations(
        self,
        paper: object,
        *,
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, object]:
        self.calls.append((paper.context_id, offset, limit))
        if self.failure is not None:
            raise self.failure
        return {
            "provider": self.name,
            "offset": offset,
            "next": None,
            "total": self.total,
            "citations": (
                {
                    "paper_id": "follow-up",
                    "title": "Follow-up Paper",
                    "authors": ("Example Author",),
                    "year": 2026,
                    "venue": "CVPR",
                    "citation_count": 3,
                    "url": "https://www.semanticscholar.org/paper/follow-up",
                    "external_ids": {},
                    "is_influential": False,
                },
            ),
        }


class CitationProviderChainTests(unittest.IsolatedAsyncioTestCase):
    async def test_marks_zero_verified_only_when_every_index_was_checked(self) -> None:
        class EmptyCitationProvider(FakeCitationProvider):
            async def fetch_citations(self, paper, *, offset=0, limit=20):
                self.calls.append((paper.context_id, offset, limit))
                if self.failure is not None:
                    raise self.failure
                return {
                    "provider": self.name,
                    "offset": offset,
                    "next": None,
                    "total": 0,
                    "citations": (),
                }

        openalex = EmptyCitationProvider("openalex", total=0)
        semantic_scholar = EmptyCitationProvider("semantic_scholar", total=0)

        result = await CitationProviderChain((openalex, semantic_scholar)).fetch_citations(
            SimpleNamespace(context_id="paper", arxiv_id="2602.12281"),
            limit=15,
        )

        self.assertTrue(result["zero_verified"])
        self.assertEqual(
            result["checked_providers"],
            ["openalex", "semantic_scholar"],
        )
        self.assertEqual(result["unavailable_providers"], [])

    async def test_does_not_claim_verified_zero_when_an_index_failed(self) -> None:
        class EmptyCitationProvider(FakeCitationProvider):
            async def fetch_citations(self, paper, *, offset=0, limit=20):
                self.calls.append((paper.context_id, offset, limit))
                if self.failure is not None:
                    raise self.failure
                return {
                    "provider": self.name,
                    "offset": offset,
                    "next": None,
                    "total": 0,
                    "citations": (),
                }

        openalex = EmptyCitationProvider("openalex", total=0)
        semantic_scholar = EmptyCitationProvider("semantic_scholar", total=0)
        semantic_scholar.failure = ConnectorRequestError(
            "semantic_scholar",
            SourceErrorCode.RATE_LIMITED,
            "rate limited",
        )

        result = await CitationProviderChain((openalex, semantic_scholar)).fetch_citations(
            SimpleNamespace(context_id="paper", arxiv_id="2602.12281"),
            limit=15,
        )

        self.assertFalse(result["zero_verified"])
        self.assertEqual(result["checked_providers"], ["openalex"])
        self.assertEqual(result["unavailable_providers"], ["semantic_scholar"])

    async def test_retries_a_transient_provider_failure_once(self) -> None:
        class FlakyCitationProvider(FakeCitationProvider):
            async def fetch_citations(self, paper, *, offset=0, limit=20):
                if not self.calls:
                    self.calls.append((paper.context_id, offset, limit))
                    raise ConnectorRequestError(
                        self.name,
                        SourceErrorCode.PROVIDER_UNAVAILABLE,
                        "temporary outage",
                    )
                return await super().fetch_citations(
                    paper,
                    offset=offset,
                    limit=limit,
                )

        provider = FlakyCitationProvider("openalex", total=3)
        result = await CitationProviderChain((provider,)).fetch_citations(
            SimpleNamespace(context_id="paper", arxiv_id="1706.03762"),
            limit=15,
        )

        self.assertEqual(result["provider"], "openalex")
        self.assertEqual(len(provider.calls), 2)

    async def test_uses_fallback_when_primary_is_rate_limited(self) -> None:
        primary = FakeCitationProvider()
        primary.failure = ConnectorRequestError(
            "semantic_scholar",
            SourceErrorCode.RATE_LIMITED,
            "rate limited",
        )
        fallback = FakeCitationProvider()
        result = await CitationProviderChain((primary, fallback)).fetch_citations(
            SimpleNamespace(context_id="paper", arxiv_id="1706.03762"),
            limit=15,
        )
        self.assertEqual(result["citations"][0]["title"], "Follow-up Paper")
        self.assertEqual(primary.calls, [("paper", 0, 15)])
        self.assertEqual(fallback.calls, [("paper", 0, 15)])

    async def test_chooses_the_available_index_with_broader_coverage(self) -> None:
        openalex = FakeCitationProvider("openalex", total=290)
        semantic_scholar = FakeCitationProvider("semantic_scholar", total=9968)

        result = await CitationProviderChain((openalex, semantic_scholar)).fetch_citations(
            SimpleNamespace(context_id="paper", arxiv_id="2305.18290"),
            limit=15,
        )

        self.assertEqual(result["provider"], "semantic_scholar")
        self.assertEqual(result["total"], 9968)
        self.assertEqual(
            result["available_totals"],
            {"openalex": 290, "semantic_scholar": 9968},
        )

    async def test_keeps_the_selected_provider_for_later_pages(self) -> None:
        openalex = FakeCitationProvider("openalex", total=290)
        semantic_scholar = FakeCitationProvider("semantic_scholar", total=9968)

        result = await CitationProviderChain((openalex, semantic_scholar)).fetch_citations(
            SimpleNamespace(context_id="paper", arxiv_id="2305.18290"),
            offset=15,
            limit=15,
            preferred_provider="semantic_scholar",
        )

        self.assertEqual(result["provider"], "semantic_scholar")
        self.assertEqual(openalex.calls, [])
        self.assertEqual(semantic_scholar.calls, [("paper", 15, 15)])

    async def test_uses_cached_snapshot_when_provider_omits_total(self) -> None:
        openalex = FakeCitationProvider("openalex", total=290)
        semantic_scholar = FakeCitationProvider("semantic_scholar", total=None)

        result = await CitationProviderChain((openalex, semantic_scholar)).fetch_citations(
            SimpleNamespace(context_id="paper", arxiv_id="2305.18290"),
            limit=15,
            known_totals={"semantic_scholar": 9968},
        )

        self.assertEqual(result["provider"], "semantic_scholar")
        self.assertEqual(result["total"], 9968)


class FakeRelatedProvider:
    def __init__(self, name: str, result: tuple[dict[str, object], ...] = ()) -> None:
        self.name = name
        self.result = result
        self.failure: Exception | None = None
        self.calls = 0

    async def fetch_related(
        self,
        paper: object,
        *,
        limit: int = 5,
        abstract: str | None = None,
    ) -> dict[str, object]:
        del paper, abstract
        self.calls += 1
        if self.failure is not None:
            raise self.failure
        return {"provider": self.name, "related_papers": self.result[:limit]}


class RelatedPaperProviderChainTests(unittest.IsolatedAsyncioTestCase):
    async def test_merges_provider_rankings_and_prioritizes_consensus(self) -> None:
        openalex = FakeRelatedProvider(
            "openalex",
            (
                {"paper_id": "oa-only", "arxiv_id": "2401.00001", "title": "OpenAlex Only", "citation_count": 2},
                {"paper_id": "shared-oa", "arxiv_id": "2401.00002", "title": "Shared Paper", "citation_count": 4},
            ),
        )
        semantic_scholar = FakeRelatedProvider(
            "semantic_scholar",
            (
                {"paper_id": "shared-s2", "arxiv_id": "2401.00002", "title": "Shared Paper", "citation_count": 7},
                {"paper_id": "s2-only", "arxiv_id": "2401.00003", "title": "Semantic Only", "citation_count": 1},
            ),
        )

        result = await RelatedPaperProviderChain((openalex, semantic_scholar)).fetch_related(
            SimpleNamespace(arxiv_id="2602.12281", title="Seed Paper"),
            limit=3,
        )

        self.assertEqual(result["provider"], "combined")
        self.assertEqual(result["related_papers"][0]["arxiv_id"], "2401.00002")
        self.assertEqual(result["related_papers"][0]["consensus_count"], 2)
        self.assertEqual(result["related_papers"][0]["citation_count"], 7)
        self.assertEqual(result["checked_providers"], ["openalex", "semantic_scholar"])

    async def test_consensus_beyond_the_old_eight_item_pool_can_reach_top_five(self) -> None:
        openalex_items = tuple(
            {
                "paper_id": f"oa-{index}",
                "arxiv_id": f"2401.{index:05d}",
                "title": f"OpenAlex Paper {index}",
                "citation_count": index,
            }
            for index in range(1, 10)
        )
        shared = {
            "paper_id": "oa-shared",
            "arxiv_id": "2401.99999",
            "title": "Shared Deep Candidate",
            "citation_count": 3,
        }
        semantic_items = tuple(
            {
                "paper_id": f"s2-{index}",
                "arxiv_id": f"2402.{index:05d}",
                "title": f"Semantic Paper {index}",
                "citation_count": index,
            }
            for index in range(1, 9)
        )
        result = await RelatedPaperProviderChain((
            FakeRelatedProvider("openalex", (*openalex_items, shared)),
            FakeRelatedProvider("semantic_scholar", (*semantic_items, shared)),
        )).fetch_related(
            SimpleNamespace(arxiv_id="2602.12281", title="Seed Paper"),
            limit=5,
        )

        self.assertEqual(result["related_papers"][0]["arxiv_id"], "2401.99999")
        self.assertEqual(result["related_papers"][0]["consensus_count"], 2)
        self.assertEqual(result["candidate_pool_size"], 25)

    async def test_retries_a_short_related_rate_limit_once(self) -> None:
        provider = FakeRelatedProvider(
            "semantic_scholar",
            ({"paper_id": "related", "arxiv_id": "2401.00001", "title": "Related Paper"},),
        )
        original_fetch = provider.fetch_related

        async def rate_limited_once(paper, *, limit=5, abstract=None):
            if provider.calls == 0:
                provider.calls += 1
                raise ConnectorRequestError(
                    "semantic_scholar",
                    SourceErrorCode.RATE_LIMITED,
                    "slow down",
                    retry_after_seconds=1,
                )
            return await original_fetch(paper, limit=limit, abstract=abstract)

        provider.fetch_related = rate_limited_once
        result = await RelatedPaperProviderChain((provider,)).fetch_related(
            SimpleNamespace(arxiv_id="2602.12281", title="Seed Paper"),
            limit=5,
        )

        self.assertEqual(result["related_papers"][0]["title"], "Related Paper")
        self.assertEqual(provider.calls, 2)

    async def test_retries_a_transient_related_provider_failure_once(self) -> None:
        class FlakyRelatedProvider(FakeRelatedProvider):
            async def fetch_related(self, paper, *, limit=5, abstract=None):
                if not self.calls:
                    self.calls += 1
                    raise ConnectorRequestError(
                        self.name,
                        SourceErrorCode.PROVIDER_UNAVAILABLE,
                        "temporary outage",
                    )
                return await super().fetch_related(
                    paper,
                    limit=limit,
                    abstract=abstract,
                )

        provider = FlakyRelatedProvider(
            "openalex",
            ({"paper_id": "related", "title": "Related Paper"},),
        )
        result = await RelatedPaperProviderChain((provider,)).fetch_related(
            SimpleNamespace(arxiv_id="2602.12281", title="Seed Paper"),
            limit=5,
        )

        self.assertEqual(result["provider"], "openalex")
        self.assertEqual(provider.calls, 2)

    async def test_uses_semantic_scholar_when_openalex_fails(self) -> None:
        primary = FakeRelatedProvider("openalex")
        primary.failure = ConnectorRequestError(
            "openalex",
            SourceErrorCode.PROVIDER_UNAVAILABLE,
            "rejected the request",
        )
        fallback = FakeRelatedProvider(
            "semantic_scholar",
            ({"paper_id": "related", "title": "Related Paper"},),
        )

        result = await RelatedPaperProviderChain((primary, fallback)).fetch_related(
            SimpleNamespace(arxiv_id="2602.12281", title="Seed Paper"),
            limit=5,
        )

        self.assertEqual(result["provider"], "semantic_scholar")
        self.assertEqual(result["related_papers"][0]["title"], "Related Paper")
        self.assertEqual(primary.calls, 3)
        self.assertEqual(fallback.calls, 1)

    async def test_uses_fallback_when_primary_is_empty(self) -> None:
        primary = FakeRelatedProvider("openalex")
        fallback = FakeRelatedProvider(
            "semantic_scholar",
            ({"paper_id": "related", "title": "Related Paper"},),
        )

        result = await RelatedPaperProviderChain((primary, fallback)).fetch_related(
            SimpleNamespace(arxiv_id="2602.12281", title="Seed Paper"),
        )

        self.assertEqual(result["provider"], "semantic_scholar")

    async def test_filters_the_seed_paper_even_when_a_provider_returns_a_wrong_title(self) -> None:
        provider = FakeRelatedProvider(
            "openalex",
            (
                {
                    "paper_id": "bad-duplicate",
                    "arxiv_id": "2304.02643",
                    "title": "Incorrect provider title for the seed",
                },
                {
                    "paper_id": "related",
                    "arxiv_id": "2306.01567",
                    "title": "Segment Anything in High Quality",
                },
            ),
        )

        result = await RelatedPaperProviderChain((provider,)).fetch_related(
            SimpleNamespace(arxiv_id="2304.02643", title="Segment Anything"),
            limit=5,
        )

        self.assertEqual(
            [item["arxiv_id"] for item in result["related_papers"]],
            ["2306.01567"],
        )


class FakeSuggestionProvider:
    def __init__(self) -> None:
        self.suggestions: tuple[dict[str, object], ...] = (
            {"title": "PixelHacker", "hint": "Example Author", "citation_count": 4},
        )

    async def autocomplete(
        self,
        query: str,
        *,
        limit: int = 6,
    ) -> tuple[dict[str, object], ...]:
        return self.suggestions[:limit]


class FakeRelatedPaperProvider:
    def __init__(self) -> None:
        self.calls = 0
        self.unavailable_providers: tuple[str, ...] = ()

    async def fetch_related(
        self,
        paper: object,
        *,
        limit: int = 5,
        abstract: str | None = None,
    ) -> dict[str, object]:
        self.calls += 1
        return {
            "provider": "openalex",
            "related_papers": (
                {
                    "paper_id": "W123",
                    "title": "Related Vision Paper",
                    "authors": ("Example Author",),
                    "year": 2024,
                    "venue": "CVPR",
                    "citation_count": 9,
                    "url": "https://openalex.org/W123",
                    "external_ids": {},
                    "is_influential": False,
                },
            )[:limit],
            "checked_providers": ("openalex",),
            "unavailable_providers": self.unavailable_providers,
        }


class FakeDeadlineProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def fetch(self) -> tuple[dict[str, object], ...]:
        self.calls += 1
        soon = datetime.now(timezone.utc) + timedelta(days=30)
        later = datetime.now(timezone.utc) + timedelta(days=500)
        return (
            {"id": "cvpr-soon", "title": "CVPR", "year": soon.year, "deadline": soon.strftime("%Y-%m-%d %H:%M:%S"), "timezone": "UTC", "link": "https://cvpr.thecvf.com/", "sub": ["CV"]},
            {"id": "iros-soon", "title": "IROS", "year": soon.year, "deadline": soon.strftime("%Y-%m-%d %H:%M:%S"), "timezone": "UTC", "link": "https://www.ieee-ras.org/conferences-workshops/financially-co-sponsored/iros", "sub": ["RO"]},
            {"id": "aistats-soon", "title": "AISTATS", "year": soon.year, "deadline": soon.strftime("%Y-%m-%d %H:%M:%S"), "timezone": "UTC"},
            {"id": "miccai-soon", "title": "MICCAI", "year": soon.year, "deadline": soon.strftime("%Y-%m-%d %H:%M:%S"), "timezone": "UTC"},
            {"id": "icml-later", "title": "ICML", "year": later.year, "deadline": later.strftime("%Y-%m-%d %H:%M:%S"), "timezone": "UTC"},
        )


class FakeZoteroExporter:
    def __init__(self) -> None:
        self.calls: list[tuple[object, dict[str, object]]] = []
        self.failure: ZoteroExportError | None = None

    async def export(
        self,
        paper: object,
        metadata: dict[str, object],
    ) -> dict[str, object]:
        self.calls.append((paper, metadata))
        if self.failure is not None:
            raise self.failure
        return {
            "status": "saved",
            "item_key": "ABCD1234",
            "message": "Saved to your Zotero library.",
        }


class _ZoteroMetadataResponse:
    def __init__(self, body: object) -> None:
        self.status_code = 200
        self._body = body

    def json(self) -> object:
        return self._body

    def raise_for_status(self) -> None:
        return None


class _ZoteroMetadataClient:
    async def get(self, path: str, *, params: dict[str, str] | None = None):
        if path == "/api/itemTypes":
            return _ZoteroMetadataResponse([{"itemType": "preprint"}])
        if path == "/api/itemTypeFields" and params == {"itemType": "preprint"}:
            return _ZoteroMetadataResponse([
                {"field": field}
                for field in (
                    "title",
                    "abstractNote",
                    "date",
                    "url",
                    "DOI",
                    "repository",
                    "archive",
                    "archiveID",
                    "libraryCatalog",
                    "extra",
                )
            ])
        raise AssertionError(f"Unexpected Zotero metadata request: {path} {params}")


class ZoteroDesktopExporterTests(unittest.IsolatedAsyncioTestCase):
    async def test_builds_a_local_api_preprint_without_the_unsupported_template_endpoint(self) -> None:
        exporter = ZoteroDesktopExporter()
        item = await exporter._build_item(
            _ZoteroMetadataClient(),
            PaperIdentity(
                context_id="paper_1906_08237",
                arxiv_id="1906.08237v2",
                title="XLNet: Generalized Autoregressive Pretraining for Language Understanding",
                doi=None,
            ),
            {
                "abstract": "Fixture abstract",
                "published_at": "2019-06-19T00:00:00+00:00",
                "authors": ("Yang, Zhilin", "Quoc V. Le"),
                "categories": ("cs.CL",),
            },
        )

        self.assertEqual(item["itemType"], "preprint")
        self.assertEqual(item["archiveID"], "1906.08237")
        self.assertEqual(item["url"], "https://arxiv.org/abs/1906.08237")
        self.assertEqual(
            item["creators"][0],
            {"creatorType": "author", "firstName": "Zhilin", "lastName": "Yang"},
        )
        self.assertEqual(
            item["creators"][1],
            {"creatorType": "author", "name": "Quoc V. Le"},
        )
        self.assertEqual(item["tags"], [{"tag": "cs.CL"}])

    def test_builds_an_imported_pdf_attachment_under_the_paper(self) -> None:
        attachment = ZoteroDesktopExporter._build_attachment_item(
            "ABCD1234",
            "https://arxiv.org/pdf/2510.01642",
            "arXiv_2510.01642.pdf",
        )

        self.assertEqual(attachment["itemType"], "attachment")
        self.assertEqual(attachment["parentItem"], "ABCD1234")
        self.assertEqual(attachment["linkMode"], "imported_url")
        self.assertEqual(attachment["contentType"], "application/pdf")
        self.assertEqual(attachment["filename"], "arXiv_2510.01642.pdf")

    def test_rejects_an_empty_arxiv_id_before_downloading(self) -> None:
        exporter = ZoteroDesktopExporter()

        with self.assertRaisesRegex(ZoteroExportError, "confirmed arXiv ID"):
            asyncio.run(
                exporter._download_pdf(
                    PaperIdentity(
                        context_id="paper_without_arxiv",
                        arxiv_id=None,
                        title="Paper without arXiv",
                        doi=None,
                    )
                )
            )


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db_path = Path.cwd() / f".test-api-{self._testMethodName}.sqlite3"
        self.repository = SQLiteWorkspaceRepository(self.db_path)
        repository_artifact = ResearchArtifact(
            kind=ArtifactKind.REPOSITORY,
            provider_id="example/pixelhacker",
            url="https://github.com/example/pixelhacker",
        )
        self.hugging_face = FakeConnector(
            "hugging_face",
            data={"resources": (repository_artifact,), "cache_revision": 5},
        )
        self.semantic_scholar = FakeConnector(
            "semantic_scholar",
            data={"citation_count": 12},
        )
        self.openreview = FakeConnector("openreview")
        self.papers_with_code = FakeConnector("papers_with_code")
        self.github = FakeConnector(
            "github_repository",
            data={"resources": (repository_artifact,)},
        )
        self.citation_provider = FakeCitationProvider()
        self.suggestion_provider = FakeSuggestionProvider()
        self.related_paper_provider = FakeRelatedPaperProvider()
        self.deadline_provider = FakeDeadlineProvider()
        self.zotero_exporter = FakeZoteroExporter()
        self.resolver = FakeResolver()
        self.client_context = TestClient(
            create_app(
                repository=self.repository,
                resolver=self.resolver,
                connectors=(
                    self.hugging_face,
                    self.semantic_scholar,
                    self.openreview,
                    self.papers_with_code,
                    self.github,
                ),
                citation_provider=self.citation_provider,
                suggestion_provider=self.suggestion_provider,
                related_paper_provider=self.related_paper_provider,
                deadline_provider=self.deadline_provider,
                zotero_exporter=self.zotero_exporter,
            )
        )
        self.client = self.client_context.__enter__()

    def tearDown(self) -> None:
        self.client_context.__exit__(None, None, None)
        asyncio.run(self.repository.close())
        for suffix in ("", "-wal", "-shm"):
            self.db_path.with_name(self.db_path.name + suffix).unlink(missing_ok=True)

    def test_health_and_title_resolve(self) -> None:
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        response = self.client.post("/api/papers/resolve", json={"title": "PixelHacker"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["candidates"][0]["arxiv_id"], "2504.20438")

    def test_gemini_selection_uses_verified_candidates_and_cached_ranking(self) -> None:
        resolved = self.client.post("/api/papers/resolve", json={"title": "PixelHacker"}).json()
        paper = resolved["candidates"][0]
        created = self.client.post("/api/workspaces", json={
            "title": paper["title"], "arxiv_id": paper["arxiv_id"],
            "metadata": {"abstract": paper["abstract"]},
        })
        context_id = created.json()["paper"]["context_id"]
        candidate = {"title": "Verified related paper", "arxiv_id": "2607.08448"}
        self.related_paper_provider.fetch_related = AsyncMock(return_value={
            "provider": "openalex", "related_papers": [candidate],
        })
        with patch("apps.api.app.get_settings", return_value=SimpleNamespace(
            gemini_api_key="fixture-key", gemini_model="fixture-model"
        )), patch("packages.orchestration.recommendations.rank_papers", new_callable=AsyncMock, return_value=[candidate]) as rank:
            first = self.client.post(f"/api/workspaces/{context_id}/gemini")
            self.assertEqual(first.json()["status"], "pending")
            for _ in range(20):
                second = self.client.post(f"/api/workspaces/{context_id}/gemini")
                if second.json()["status"] == "ready":
                    break
                time.sleep(0.01)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["items"], [candidate])
        self.assertEqual(first.json()["candidate_count"], 1)
        self.assertEqual(second.json()["status"], "ready")
        rank.assert_awaited_once()

    def test_resolve_uses_keyword_candidates_only_when_title_is_weak(self) -> None:
        candidates = asyncio.run(self.resolver.search(object()))
        self.resolver.search_keywords = AsyncMock(return_value=candidates)
        exact = self.client.post("/api/papers/resolve", json={"title": "PixelHacker"})
        self.assertEqual(exact.json()["search_mode"], "title")
        self.resolver.search_keywords.assert_not_awaited()

        topical = self.client.post("/api/papers/resolve", json={"title": "inpainting consistency"})
        self.assertEqual(topical.json()["search_mode"], "keywords")
        self.assertEqual(topical.json()["candidates"][0]["arxiv_id"], "2504.20438")
        self.resolver.search_keywords.assert_awaited_once()

    def test_resolve_recovers_indexed_title_prefix_with_arxiv_id(self) -> None:
        self.resolver.empty = True
        self.suggestion_provider.suggestions = (
            {"title": "Harness VLA: Steering Frozen VLAs", "arxiv_id": "2607.08448"},
            {"title": "Artificial Intelligence Research", "arxiv_id": "2607.08449"},
        )
        response = self.client.post("/api/papers/resolve", json={"title": "harness"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["arxiv_id"] for item in response.json()["candidates"]], ["2607.08448"])

    def test_resolves_exact_doi_index_record_when_no_arxiv_record_exists(self) -> None:
        title = "DuoFlow: JVP-Free Finite-Difference Mean Flows for One-Step Image Generation"
        self.resolver.empty = True
        self.suggestion_provider.suggestions = ({
            "title": title,
            "openalex_id": "https://openalex.org/W7214974095",
            "doi": "10.1007/978-3-032-37225-3_12",
            "authors": ("Zeming Li", "Xiangyu Zhang", "Ping Tan"),
            "publication_date": "2026-09-08",
            "record_url": "https://doi.org/10.1007/978-3-032-37225-3_12",
        },)

        resolved = self.client.post("/api/papers/resolve", json={"title": title})
        candidate = resolved.json()["candidates"][0]
        created = self.client.post("/api/workspaces", json={
            "title": candidate["title"],
            "arxiv_id": None,
            "doi": candidate["doi"],
            "openalex_id": candidate["openalex_id"],
            "metadata": {"authors": candidate["authors"]},
        })

        self.assertEqual(resolved.status_code, 200)
        self.assertIsNone(candidate["arxiv_id"])
        self.assertEqual(created.status_code, 201)
        self.assertEqual(
            created.json()["paper"]["context_id"],
            "paper_openalex_W7214974095",
        )

    @patch("apps.api.app._arxiv_pdf_stream", new_callable=AsyncMock)
    def test_workspace_pdf_uses_confirmed_arxiv_identity_and_range(
        self,
        stream_pdf: AsyncMock,
    ) -> None:
        async def body():
            yield b"%PDF-fixture"

        stream_pdf.return_value = StreamingResponse(
            body(),
            media_type="application/pdf",
        )
        response = self.client.post(
            "/api/workspaces",
            json={
                "title": "PixelHacker",
                "arxiv_id": "2504.20438",
                "metadata": {"arxiv_version": 2},
            },
        )
        context_id = response.json()["paper"]["context_id"]

        pdf_response = self.client.get(
            f"/api/workspaces/{context_id}/pdf",
            headers={"Range": "bytes=0-1023"},
        )

        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response.content, b"%PDF-fixture")
        stream_pdf.assert_awaited_once_with(
            "2504.20438",
            version=2,
            range_header="bytes=0-1023",
        )

    def test_pdf_stream_rejects_an_unsupported_multi_range(self) -> None:
        with self.assertRaisesRegex(Exception, "unsupported PDF byte range"):
            asyncio.run(
                _arxiv_pdf_stream(
                    "2504.20438",
                    range_header="bytes=0-10,20-30",
                )
            )

    def test_conference_support_contract_separates_provider_families(self) -> None:
        response = self.client.get("/api/conferences/support")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        openreview = {item["key"] for item in body["openreview"]}
        proceedings = {item["key"] for item in body["proceedings"]}
        programs = {item["key"] for item in body["program_media"]}
        supported = {item["key"] for item in body["conferences"]}
        self.assertEqual(
            supported,
            {"3dv", "aaai", "acl", "colm", "cvpr", "eccv", "emnlp", "iccv", "iclr", "icml", "icra", "naacl", "neurips", "wacv"},
        )
        self.assertEqual(openreview, {"colm", "iclr", "icml", "neurips"})
        self.assertTrue({"aaai", "acl", "naacl", "3dv"}.issubset(proceedings))
        self.assertTrue({"cvpr", "iccv", "eccv", "neurips", "icml", "iclr"}.issubset(programs))
        self.assertTrue(all(item["official_homepage"].startswith("https://") for item in body["conferences"]))
        self.assertEqual(
            {item["role"] for item in body["reference_catalogs"]},
            {"discovery_ux_benchmark", "coverage_registry_cross_check"},
        )
        self.assertTrue(all(item["authoritative"] is False for item in body["reference_catalogs"]))
        self.assertEqual({item["key"] for item in body["excluded"]}, {"aistats", "miccai"})
        self.assertEqual({item["key"] for item in body["deferred"]}, {"iros", "rss", "corl"})

    def test_journal_support_is_narrow_and_defaults_off(self) -> None:
        response = self.client.get("/api/journals/support")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual({item["key"] for item in body["journals"]}, {"tmlr", "tpami"})
        self.assertFalse(body["default_enabled"])
        self.assertEqual(body["preference_scope"], "local_browser")

    def test_deadlines_keep_interest_list_and_next_twelve_months_only(self) -> None:
        first = self.client.get("/api/conferences/deadlines")
        second = self.client.get("/api/conferences/deadlines")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(
            [item["title"] for item in first.json()["deadlines"]],
            ["CVPR", "IROS"],
        )
        self.assertEqual(second.json()["cache_state"], "fresh")
        self.assertEqual(self.deadline_provider.calls, 1)

    def test_journal_support_exposes_rolling_submission_policies(self) -> None:
        response = self.client.get("/api/journals/support")

        self.assertEqual(response.status_code, 200)
        journals = response.json()["journals"]
        self.assertEqual([item["name"] for item in journals], ["TMLR", "TPAMI"])
        self.assertTrue(all(item["submission_model"] == "rolling" for item in journals))
        self.assertTrue(all(item["deadline_label"] == "No fixed deadline" for item in journals))
        self.assertTrue(all(item["policy_url"].startswith("https://") for item in journals))

    def test_deadline_parser_supports_feed_offsets_without_system_timezone_data(self) -> None:
        aoe = _deadline_datetime("2027-01-30 23:59:59", "UTC-12")
        utc = _deadline_datetime("2027-05-06 23:59:59", "UTC")

        self.assertEqual(aoe.utcoffset(), timedelta(hours=-12))
        self.assertEqual(utc.utcoffset(), timedelta(0))

    def test_deadline_normalization_repairs_future_iros_official_link(self) -> None:
        deadlines = _normalize_deadlines(
            ({
                "id": "iros27",
                "title": "IROS",
                "year": 2027,
                "deadline": "2027-03-01 23:59:59",
                "timezone": "UTC-12",
                "link": "https://iros2027-abudhabi.org/",
                "note": "Predicted deadline",
            },),
            now=datetime(2026, 9, 30, tzinfo=timezone.utc),
        )

        self.assertEqual(deadlines[0]["link"], "https://2027.ieee-iros.org/")
        self.assertEqual(deadlines[0]["confidence"], "predicted")

    def test_context_delta_reports_only_meaningful_changes(self) -> None:
        changes = _context_delta(
            {"citation_count": 10, "resources": [], "appearances": [], "checked_sources": ["openalex"]},
            {"citation_count": 13, "resources": ["repository|https://github.com/example/repo"], "appearances": [], "checked_sources": ["openalex", "hugging_face"]},
        )

        self.assertEqual([change["kind"] for change in changes], ["citations", "resources", "coverage"])

    def test_title_suggestions_are_non_blocking(self) -> None:
        response = self.client.get("/api/papers/suggestions", params={"q": "pixel"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["suggestions"][0]["title"], "PixelHacker")

    def test_exports_confirmed_workspace_to_zotero(self) -> None:
        context_id = self._create_workspace()

        response = self.client.post(f"/api/workspaces/{context_id}/zotero")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "saved")
        self.assertEqual(len(self.zotero_exporter.calls), 1)
        self.assertEqual(
            self.zotero_exporter.calls[0][0].arxiv_id,
            "2504.20438",
        )

    def test_zotero_export_reports_local_setup_error(self) -> None:
        self.zotero_exporter.failure = ZoteroExportError(
            "Enable Zotero local API.",
            status_code=503,
        )
        context_id = self._create_workspace()

        response = self.client.post(f"/api/workspaces/{context_id}/zotero")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "Enable Zotero local API.")

    def test_zotero_export_requires_an_existing_workspace(self) -> None:
        response = self.client.post("/api/workspaces/missing/zotero")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.zotero_exporter.calls, [])

    def test_related_papers_are_loaded_lazily_from_workspace(self) -> None:
        candidate = self.client.post(
            "/api/papers/resolve",
            json={"title": "PixelHacker"},
        ).json()["candidates"][0]
        context_id = self.client.post("/api/workspaces", json={
            "title": candidate["title"],
            "arxiv_id": candidate["arxiv_id"],
            "doi": candidate.get("doi"),
            "metadata": {},
        }).json()["paper"]["context_id"]

        response = self.client.get(f"/api/workspaces/{context_id}/related?limit=5")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["provider"], "openalex")
        self.assertEqual(response.json()["related_papers"][0]["title"], "Related Vision Paper")
        self.assertFalse(response.json()["from_cache"])

        cached = self.client.get(f"/api/workspaces/{context_id}/related?limit=1")
        self.assertEqual(cached.status_code, 200)
        self.assertTrue(cached.json()["from_cache"])
        self.assertEqual(self.related_paper_provider.calls, 1)

    def test_partial_related_results_use_a_short_cache_ttl(self) -> None:
        self.related_paper_provider.unavailable_providers = ("semantic_scholar",)
        context_id = self._create_workspace()

        response = self.client.get(f"/api/workspaces/{context_id}/related")
        cached = asyncio.run(
            self.repository.get_response_cache("related_papers_v6", context_id)
        )

        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(cached)
        remaining = cached.expires_at - cached.fetched_at
        self.assertGreaterEqual(remaining, timedelta(minutes=9, seconds=59))
        self.assertLessEqual(remaining, timedelta(minutes=10, seconds=1))

    def test_e2e_title_confirmation_to_completed_workspace(self) -> None:
        resolved = self.client.post(
            "/api/papers/resolve",
            json={"title": "PixelHacker"},
        )
        candidate = resolved.json()["candidates"][0]
        created = self.client.post(
            "/api/workspaces",
            json={
                "title": candidate["title"],
                "arxiv_id": candidate["arxiv_id"],
                "doi": candidate["doi"],
                "metadata": {
                    "authors": candidate["authors"],
                    "abstract": candidate["abstract"],
                    "pdf_url": candidate["pdf_url"],
                },
            },
        )
        context_id = created.json()["paper"]["context_id"]
        streamed = self.client.get(f"/api/workspaces/{context_id}/events")
        restored = self.client.get(f"/api/workspaces/{context_id}")

        terminal_sources = {
            event["source"]
            for event in self._sse_data(streamed.text)
            if event["status"] != "started"
        }
        self.assertEqual(resolved.status_code, 200)
        self.assertEqual(created.status_code, 201)
        self.assertIn("event: workspace.completed", streamed.text)
        self.assertEqual(
            terminal_sources,
            {"hugging_face", "semantic_scholar", "openreview", "papers_with_code"},
        )
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(len(restored.json()["sources"]), 4)

    def test_resolve_accepts_arxiv_url_input(self) -> None:
        response = self.client.post(
            "/api/papers/resolve",
            json={"title": "https://arxiv.org/abs/2504.20438"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["search_mode"], "identifier")
        self.assertEqual(response.json()["candidates"][0]["arxiv_id"], "2504.20438")

    def test_rejects_malformed_arxiv_ids_at_the_api_boundary(self) -> None:
        resolved = self.client.post(
            "/api/papers/resolve",
            json={"title": "PixelHacker", "arxiv_id": "not-an-arxiv-id"},
        )
        created = self.client.post(
            "/api/workspaces",
            json={
                "title": "PixelHacker",
                "arxiv_id": "../../not-an-arxiv-id",
                "metadata": {},
            },
        )

        self.assertEqual(resolved.status_code, 422)
        self.assertEqual(created.status_code, 422)

    def test_trusted_arxiv_id_is_rejected_when_official_title_does_not_match(self) -> None:
        response = self.client.post(
            "/api/papers/resolve",
            json={"title": "A different official title", "arxiv_id": "2504.20438"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["candidates"], [])

    def test_trusted_arxiv_id_accepts_a_minor_official_title_revision(self) -> None:
        self.resolver.title = "A Survey on Visual Transformer"

        response = self.client.post(
            "/api/papers/resolve",
            json={
                "title": "A Survey on Vision Transformer",
                "arxiv_id": "2504.20438",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["candidates"][0]["title"],
            "A Survey on Visual Transformer",
        )

    def test_resolve_preserves_arxiv_rate_limit_status(self) -> None:
        self.resolver.failure = ConnectorRequestError(
            "arxiv",
            SourceErrorCode.RATE_LIMITED,
            "arxiv rate limit reached",
        )

        response = self.client.post(
            "/api/papers/resolve",
            json={"title": "VideoChat-R1.5"},
        )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["detail"], "arxiv rate limit reached")


    def test_create_and_restore_workspace(self) -> None:
        created = self.client.post(
            "/api/workspaces",
            json={
                "title": "PixelHacker",
                "arxiv_id": "2504.20438",
                "metadata": {"authors": ["Example Author"], "abstract": "Fixture"},
            },
        )

        self.assertEqual(created.status_code, 201)
        context_id = created.json()["paper"]["context_id"]
        restored = self.client.get(f"/api/workspaces/{context_id}")
        self.assertEqual(restored.status_code, 200)
        self.assertEqual(restored.json()["metadata"]["authors"], ["Example Author"])
        self.assertEqual(restored.json()["sources"], [])

    def test_missing_workspace_is_404(self) -> None:
        self.assertEqual(self.client.get("/api/workspaces/missing").status_code, 404)
        self.assertEqual(
            self.client.get("/api/workspaces/missing/events").status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/api/workspaces/missing/citations").status_code,
            404,
        )

    def test_workspace_citations_are_loaded_on_demand(self) -> None:
        context_id = self._create_workspace()

        response = self.client.get(
            f"/api/workspaces/{context_id}/citations",
            params={"offset": 0, "limit": 20},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["citations"][0]["title"], "Follow-up Paper")
        self.assertEqual(self.citation_provider.calls, [(context_id, 0, 20)])

    def test_workspace_citation_rate_limit_is_not_reported_as_server_error(self) -> None:
        context_id = self._create_workspace()
        self.citation_provider.failure = ConnectorRequestError(
            "semantic_scholar",
            SourceErrorCode.RATE_LIMITED,
            "semantic_scholar rate limit reached",
            retry_after_seconds=30,
        )

        response = self.client.get(f"/api/workspaces/{context_id}/citations")

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "30")
        self.assertEqual(response.json()["detail"], "semantic_scholar rate limit reached")

    def test_events_refresh_sources_then_reuse_fresh_cache(self) -> None:
        context_id = self._create_workspace()

        first = self.client.get(f"/api/workspaces/{context_id}/events")

        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.headers["content-type"].startswith("text/event-stream"))
        self.assertIn("event: workspace.completed", first.text)
        first_events = self._sse_data(first.text)
        terminal = {
            event["source"]: event
            for event in first_events
            if event["status"] != "started"
        }
        self.assertEqual(
            set(terminal),
            {"hugging_face", "semantic_scholar", "openreview", "papers_with_code"},
        )
        self.assertEqual(terminal["openreview"]["status"], "empty")
        self.assertEqual(self.github.call_count, 0)

        restored = self.client.get(f"/api/workspaces/{context_id}").json()
        self.assertEqual(len(restored["sources"]), 4)

        second = self.client.get(f"/api/workspaces/{context_id}/events")
        second_events = self._sse_data(second.text)
        self.assertEqual(len(second_events), 4)
        self.assertTrue(all(event["from_cache"] for event in second_events))
        self.assertTrue(all(not event["stale"] for event in second_events))
        self.assertEqual(self.hugging_face.call_count, 1)
        self.assertEqual(self.semantic_scholar.call_count, 1)
        self.assertEqual(self.openreview.call_count, 1)
        self.assertEqual(self.papers_with_code.call_count, 1)

    def test_retry_source_bypasses_fresh_cache_and_calls_only_that_provider(self) -> None:
        context_id = self._create_workspace()
        self.client.get(f"/api/workspaces/{context_id}/events")

        response = self.client.get(
            f"/api/workspaces/{context_id}/sources/semantic_scholar/events"
        )
        events = self._sse_data(response.text)
        terminal = [event for event in events if event["status"] != "started"]

        self.assertEqual(response.status_code, 200)
        self.assertEqual([event["source"] for event in terminal], ["semantic_scholar"])
        self.assertFalse(terminal[0]["from_cache"])
        self.assertEqual(self.semantic_scholar.call_count, 2)
        self.assertEqual(self.hugging_face.call_count, 1)
        self.assertEqual(self.openreview.call_count, 1)
        self.assertEqual(self.papers_with_code.call_count, 1)

    def test_refresh_workspace_bypasses_fresh_cache_for_primary_sources(self) -> None:
        context_id = self._create_workspace()
        self.client.get(f"/api/workspaces/{context_id}/events")

        response = self.client.get(f"/api/workspaces/{context_id}/refresh/events")
        events = self._sse_data(response.text)
        terminal = {
            event["source"]: event
            for event in events
            if event["status"] != "started"
        }

        self.assertEqual(response.status_code, 200)
        self.assertIn("event: workspace.completed", response.text)
        self.assertEqual(
            set(terminal),
            {"hugging_face", "semantic_scholar", "openreview", "papers_with_code"},
        )
        self.assertTrue(all(not event["from_cache"] for event in terminal.values()))
        self.assertEqual(self.hugging_face.call_count, 2)
        self.assertEqual(self.semantic_scholar.call_count, 2)
        self.assertEqual(self.openreview.call_count, 2)
        self.assertEqual(self.papers_with_code.call_count, 2)
        self.assertEqual(self.github.call_count, 0)

    def test_retry_unknown_source_is_404(self) -> None:
        context_id = self._create_workspace()

        response = self.client.get(
            f"/api/workspaces/{context_id}/sources/not_a_source/events"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "workspace source not found")

    def test_hf_failure_is_isolated_and_uses_github_fallback(self) -> None:
        self.hugging_face.failure = RuntimeError("HF unavailable")
        context_id = self._create_workspace()

        response = self.client.get(f"/api/workspaces/{context_id}/events")
        terminal = {
            event["source"]: event
            for event in self._sse_data(response.text)
            if event["status"] != "started"
        }

        self.assertEqual(terminal["hugging_face"]["status"], "failed")
        self.assertEqual(terminal["semantic_scholar"]["status"], "succeeded")
        self.assertEqual(terminal["openreview"]["status"], "empty")
        self.assertEqual(terminal["papers_with_code"]["status"], "empty")
        self.assertEqual(terminal["github_repository"]["status"], "succeeded")
        self.assertEqual(self.github.call_count, 1)

    def test_pwc_and_hf_same_repository_runs_github_verification(self) -> None:
        repository = self.hugging_face.data["resources"][0]
        self.papers_with_code.data = {
            "resources": (
                ResearchArtifact(
                    ArtifactKind.REPOSITORY,
                    repository.provider_id,
                    repository.url,
                    {
                        "source": "papers_with_code",
                        "is_official_claim": True,
                        "verification_state": "index_linked",
                    },
                ),
            ),
            "cache_revision": 1,
        }
        context_id = self._create_workspace()

        response = self.client.get(f"/api/workspaces/{context_id}/events")
        terminal_sources = {
            event["source"]
            for event in self._sse_data(response.text)
            if event["status"] != "started"
        }

        self.assertIn("github_repository", terminal_sources)
        self.assertEqual(self.github.call_count, 1)

    def test_pwc_only_official_repository_runs_github_verification(self) -> None:
        self.hugging_face.data = {"resources": (), "cache_revision": 5}
        self.papers_with_code.data = {
            "resources": (
                ResearchArtifact(
                    ArtifactKind.REPOSITORY,
                    "tensorflow/tensor2tensor",
                    "https://github.com/tensorflow/tensor2tensor",
                    {
                        "source": "papers_with_code",
                        "is_official_claim": True,
                        "verification_state": "index_linked",
                    },
                ),
            ),
            "cache_revision": 1,
        }
        context_id = self._create_workspace()

        response = self.client.get(f"/api/workspaces/{context_id}/events")
        terminal_sources = {
            event["source"]
            for event in self._sse_data(response.text)
            if event["status"] != "started"
        }

        self.assertIn("github_repository", terminal_sources)
        self.assertEqual(self.github.call_count, 1)

    def test_expired_cache_is_emitted_then_refreshed(self) -> None:
        context_id = self._create_workspace()
        expired = SourcePayload(
            source="hugging_face",
            data={"resources": (), "cache_revision": 5},
            provenance_url="https://huggingface.co/papers/2504.20438",
        )
        asyncio.run(
            self.repository.put_source(
                context_id,
                expired,
                datetime.now(timezone.utc) - timedelta(seconds=1),
            )
        )

        response = self.client.get(f"/api/workspaces/{context_id}/events")
        hf_events = [
            event
            for event in self._sse_data(response.text)
            if event["source"] == "hugging_face" and event["status"] != "started"
        ]

        self.assertEqual(len(hf_events), 2)
        self.assertTrue(hf_events[0]["from_cache"])
        self.assertTrue(hf_events[0]["stale"])
        self.assertFalse(hf_events[1]["from_cache"])
        self.assertFalse(hf_events[1]["stale"])
        self.assertEqual(self.hugging_face.call_count, 1)

    def test_owned_repository_is_recreated_on_second_lifespan(self) -> None:
        owned_path = Path.cwd() / f".test-owned-{self._testMethodName}.sqlite3"
        try:
            with patch(
                "apps.api.app.get_settings",
                return_value=SimpleNamespace(database_path=owned_path),
            ):
                application = create_app(resolver=FakeResolver())
                with TestClient(application) as first:
                    self.assertEqual(first.get("/health").status_code, 200)
                with TestClient(application) as second:
                    response = second.post(
                        "/api/workspaces",
                        json={"title": "PixelHacker", "arxiv_id": "2504.20438"},
                    )
                    self.assertEqual(response.status_code, 201)
        finally:
            for suffix in ("", "-wal", "-shm"):
                owned_path.with_name(owned_path.name + suffix).unlink(missing_ok=True)

    def _create_workspace(self) -> str:
        response = self.client.post(
            "/api/workspaces",
            json={"title": "PixelHacker", "arxiv_id": "2504.20438"},
        )
        self.assertEqual(response.status_code, 201)
        return response.json()["paper"]["context_id"]

    @staticmethod
    def _sse_data(body: str) -> list[dict[str, object]]:
        payloads = [
            json.loads(line.removeprefix("data: "))
            for line in body.splitlines()
            if line.startswith("data: ")
        ]
        return [payload for payload in payloads if "source" in payload]


if __name__ == "__main__":
    unittest.main()
