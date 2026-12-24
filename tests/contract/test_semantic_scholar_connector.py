from __future__ import annotations

import json
from pathlib import Path
import unittest

import httpx

from packages.connectors import SemanticScholarConnector
from packages.domain import CitationSnapshot, PaperIdentity


FIXTURE = Path(__file__).parent / "fixtures" / "semantic_scholar" / "paper_citation.json"


class SemanticScholarConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_maps_minimal_citation_snapshot(self) -> None:
        body = json.loads(FIXTURE.read_text(encoding="utf-8"))

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/graph/v1/paper/ARXIV:2504.20438")
            self.assertEqual(
                request.url.params["fields"],
                SemanticScholarConnector._fields,
            )
            return httpx.Response(200, json=body)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://api.semanticscholar.org/graph/v1",
        ) as client:
            connector = SemanticScholarConnector(client=client)
            result = await connector.fetch(self._paper())

        snapshot = result.data["citation"]
        self.assertIsInstance(snapshot, CitationSnapshot)
        self.assertEqual(snapshot.citation_count, 12)
        self.assertEqual(snapshot.reference_count, 56)
        self.assertEqual(snapshot.influential_citation_count, 1)
        self.assertEqual(result.provenance_url, body["url"])

    async def test_missing_paper_is_an_empty_result(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(404, json={"error": "not found"})
            ),
            base_url="https://api.semanticscholar.org/graph/v1",
        ) as client:
            result = await SemanticScholarConnector(client=client).fetch(self._paper())

        self.assertTrue(result.is_empty)

    async def test_rejects_mismatched_arxiv_identity(self) -> None:
        body = json.loads(FIXTURE.read_text(encoding="utf-8"))
        body["externalIds"]["ArXiv"] = "9999.99999"
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)),
            base_url="https://api.semanticscholar.org/graph/v1",
        ) as client:
            with self.assertRaisesRegex(ValueError, "different arXiv ID"):
                await SemanticScholarConnector(client=client).fetch(self._paper())

    async def test_maps_a_page_of_citing_papers(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(
                request.url.path,
                "/graph/v1/paper/ARXIV:2504.20438/citations",
            )
            self.assertEqual(request.url.params["offset"], "20")
            self.assertEqual(request.url.params["limit"], "20")
            self.assertEqual(
                request.url.params["fields"],
                SemanticScholarConnector._citation_fields,
            )
            return httpx.Response(
                200,
                json={
                    "offset": 20,
                    "next": 40,
                    "data": [
                        {
                            "isInfluential": True,
                            "citingPaper": {
                                "paperId": "citing-paper-id",
                                "title": "A Follow-up Paper",
                                "authors": [{"name": "Researcher One"}],
                                "year": 2026,
                                "venue": "CVPR",
                                "citationCount": 7,
                                "url": "https://www.semanticscholar.org/paper/citing-paper-id",
                                "externalIds": {"ArXiv": "2601.00001"},
                            },
                        }
                    ],
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://api.semanticscholar.org/graph/v1",
        ) as client:
            result = await SemanticScholarConnector(client=client).fetch_citations(
                self._paper(),
                offset=20,
                limit=20,
            )

        self.assertEqual(result["next"], 40)
        self.assertEqual(result["citations"][0]["title"], "A Follow-up Paper")
        self.assertTrue(result["citations"][0]["is_influential"])

    async def test_retries_a_short_rate_limit_once(self) -> None:
        body = json.loads(FIXTURE.read_text(encoding="utf-8"))
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(429)
            return httpx.Response(200, json=body)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://api.semanticscholar.org/graph/v1",
        ) as client:
            connector = SemanticScholarConnector(
                client=client,
                min_interval_seconds=0,
                retry_delay_seconds=0.01,
            )
            result = await connector.fetch(self._paper())

        self.assertEqual(calls, 2)
        self.assertEqual(result.data["citation"].citation_count, 12)

    async def test_maps_only_arxiv_navigable_recommendations(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(
                request.url.path,
                "/recommendations/v1/papers/forpaper/ARXIV:2504.20438",
            )
            self.assertEqual(request.url.params["from"], "all-cs")
            self.assertEqual(
                request.url.params["fields"],
                SemanticScholarConnector._recommendation_fields,
            )
            return httpx.Response(
                200,
                json={
                    "recommendedPapers": [
                        {
                            "paperId": "without-arxiv",
                            "title": "A Journal-only Neighbor",
                            "externalIds": {"DOI": "10.1/example"},
                        },
                        {
                            "paperId": "related-paper",
                            "title": "A Related Vision Paper",
                            "authors": [{"name": "Researcher One"}],
                            "year": 2024,
                            "venue": "CVPR",
                            "citationCount": 9,
                            "externalIds": {"ArXiv": "2401.01234"},
                        },
                    ]
                },
            )

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://api.semanticscholar.org/graph/v1",
        ) as client:
            result = await SemanticScholarConnector(client=client).fetch_related(
                self._paper(),
                limit=5,
            )

        self.assertEqual(result["provider"], "semantic_scholar")
        self.assertEqual(len(result["related_papers"]), 1)
        self.assertEqual(result["related_papers"][0]["arxiv_id"], "2401.01234")
        self.assertEqual(
            result["related_papers"][0]["url"],
            "https://www.semanticscholar.org/paper/related-paper",
        )

    async def test_missing_recommendation_seed_is_an_empty_result(self) -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(404)),
            base_url="https://api.semanticscholar.org/graph/v1",
        ) as client:
            result = await SemanticScholarConnector(client=client).fetch_related(
                self._paper(),
            )

        self.assertEqual(result["related_papers"], ())

    @staticmethod
    def _paper() -> PaperIdentity:
        return PaperIdentity(
            context_id="paper_2504_20438",
            title="PixelHacker",
            arxiv_id="2504.20438",
        )


if __name__ == "__main__":
    unittest.main()
