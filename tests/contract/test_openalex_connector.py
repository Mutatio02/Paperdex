from __future__ import annotations

import unittest

import httpx

from packages.connectors import OpenAlexConnector
from packages.domain import PaperIdentity


class OpenAlexConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_related_falls_back_to_title_when_abstract_has_no_navigable_work(self) -> None:
        queries: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            query = request.url.params["search.semantic"]
            queries.append(query)
            if query == "An abstract without useful neighbors":
                return httpx.Response(200, json={"results": [{
                    "id": "https://openalex.org/WNOARXIV",
                    "title": "A Journal-only Neighbor",
                    "authorships": [],
                    "primary_location": {},
                    "locations": [],
                }]}, request=request)
            return httpx.Response(200, json={"results": [{
                "id": "https://openalex.org/WARXIV",
                "title": "A Navigable Neighbor",
                "authorships": [],
                "primary_location": {},
                "locations": [{"landing_page_url": "https://arxiv.org/abs/2301.01234"}],
            }]}, request=request)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch_related(
                PaperIdentity("paper", "The Seed Title", "2401.00001"),
                abstract="An abstract without useful neighbors",
            )

        self.assertEqual(queries, ["An abstract without useful neighbors", "The Seed Title"])
        self.assertEqual(result["related_papers"][0]["arxiv_id"], "2301.01234")

    async def test_fetch_related_falls_back_to_title_when_abstract_is_rejected(self) -> None:
        queries: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            query = request.url.params["search.semantic"]
            queries.append(query)
            if query == "A long abstract rejected upstream":
                return httpx.Response(400, request=request)
            return httpx.Response(200, json={"results": [{
                "id": "https://openalex.org/WARXIV",
                "title": "A Navigable Neighbor",
                "authorships": [],
                "primary_location": {},
                "locations": [{"landing_page_url": "https://arxiv.org/abs/2301.01234"}],
            }]}, request=request)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(
                client=client,
                semantic_min_interval_seconds=0,
            ).fetch_related(
                PaperIdentity("paper", "The Seed Title", "2401.00001"),
                abstract="A long abstract rejected upstream",
            )

        self.assertEqual(queries, ["A long abstract rejected upstream", "The Seed Title"])
        self.assertEqual(result["related_papers"][0]["arxiv_id"], "2301.01234")

    async def test_fetch_related_preserves_provider_ranking_and_limit(self) -> None:
        title = "A Seed Paper"

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.params["search.semantic"], "A useful abstract")
            return httpx.Response(200, json={"results": [
                {
                    "id": "https://openalex.org/WSEED",
                    "title": title,
                    "authorships": [],
                    "publication_year": 2024,
                    "primary_location": {},
                    "cited_by_count": 2,
                    "doi": None,
                },
                {
                    "id": "https://openalex.org/W2",
                    "title": "First Related Paper",
                    "authorships": [],
                    "publication_year": 2022,
                    "primary_location": {},
                    "cited_by_count": 8,
                    "doi": None,
                    "ids": {"arxiv": "https://arxiv.org/abs/2201.01234"},
                },
                {
                    "id": "https://openalex.org/W1",
                    "title": "Second Related Paper",
                    "authorships": [],
                    "publication_year": 2023,
                    "primary_location": {},
                    "cited_by_count": 4,
                    "doi": None,
                    "locations": [{"landing_page_url": "https://arxiv.org/abs/2301.04321"}],
                },
            ]}, request=request)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch_related(
                PaperIdentity("paper", title, "2401.00001"),
                limit=2,
                abstract="A useful abstract",
            )

        self.assertEqual(
            [item["paper_id"] for item in result["related_papers"]],
            ["W2", "W1"],
        )
        self.assertEqual(result["related_papers"][0]["arxiv_id"], "2201.01234")
        self.assertEqual(
            result["related_papers"][0]["external_ids"]["ArXiv"],
            "2201.01234",
        )

    async def test_fetch_related_retries_one_short_semantic_rate_limit(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(
                    429,
                    headers={"retry-after": "0"},
                    request=request,
                )
            return httpx.Response(200, json={"results": [{
                "id": "https://openalex.org/WRELATED",
                "title": "Recovered Related Paper",
                "authorships": [],
                "primary_location": {},
                "locations": [{"landing_page_url": "https://arxiv.org/abs/2301.01234"}],
            }]}, request=request)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(
                client=client,
                semantic_min_interval_seconds=0,
                semantic_retry_delay_seconds=0.001,
            ).fetch_related(
                PaperIdentity("paper", "The Seed Title", "2401.00001"),
            )

        self.assertEqual(calls, 2)
        self.assertEqual(result["related_papers"][0]["arxiv_id"], "2301.01234")

    def test_maps_legacy_ieee_doi_without_conference_number(self) -> None:
        appearance = OpenAlexConnector._appearance_from_indexed_doi({
            "id": "https://openalex.org/W2018",
            "doi": "https://doi.org/10.1109/CVPR.2018.00123",
            "publication_year": 2018,
        })

        self.assertIsNotNone(appearance)
        self.assertEqual(appearance.venue, "CVPR 2018")

    async def test_generic_conference_does_not_treat_work_year_as_conference_year(self) -> None:
        title = "A Historical ICML Paper"
        payload = {"results": [{
            "id": "https://openalex.org/WICML",
            "title": title,
            "type": "conference-paper",
            "doi": None,
            "publication_year": 2017,
            "primary_location": {
                "landing_page_url": "https://proceedings.mlr.press/v70/example.html",
                "source": {
                    "id": "https://openalex.org/S1",
                    "display_name": "International Conference on Machine Learning",
                },
            },
            "locations": [{"landing_page_url": "https://arxiv.org/abs/1701.00001"}],
            "indexed_in": ["crossref"],
            "cited_by_count": 4,
        }]}
        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch(
                PaperIdentity("paper", title, "1701.00001")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "International Conference on Machine Learning")
        self.assertIsNone(appearance.conference_year)

    async def test_empty_result_does_not_expose_api_key_in_provenance(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.params["api_key"], "secret-test-key")
            return httpx.Response(200, json={"results": []}, request=request)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(
                api_key="secret-test-key",
                client=client,
            ).fetch(PaperIdentity("paper", "No Matching Work", "2401.00001"))

        self.assertEqual(result.provenance_url, "https://openalex.org")
        self.assertNotIn("secret-test-key", result.provenance_url)

    async def test_prefers_unique_exact_wacv_publication_over_arxiv_copy(self) -> None:
        title = "A Reliable WACV Paper"
        payload = {"results": [
            {
                "id": "https://openalex.org/WPUB",
                "title": title,
                "type": "conference-paper",
                "doi": "https://doi.org/10.1109/WACV61041.2025.00669",
                "publication_year": 2025,
                "primary_location": {"source": None, "landing_page_url": None},
                "locations": [],
                "indexed_in": ["crossref"],
                "cited_by_count": 3,
            },
            {
                "id": "https://openalex.org/WPRE",
                "title": title,
                "type": "preprint",
                "doi": "https://doi.org/10.48550/arxiv.2401.00001",
                "publication_year": 2024,
                "primary_location": {
                    "source": {"display_name": "arXiv"},
                    "landing_page_url": "https://arxiv.org/abs/2401.00001",
                },
                "locations": [],
                "indexed_in": ["arxiv"],
                "cited_by_count": 4,
            },
        ]}
        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=payload)
            ),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch(
                PaperIdentity("wacv-paper", title, "2401.00001")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "WACV 2025")
        self.assertEqual(appearance.conference_year, 2025)
        self.assertEqual(appearance.venue_scope, "Main conference")
        self.assertEqual(appearance.provider, "openalex")

    def test_iccv_workshop_doi_is_not_promoted_to_main_conference(self) -> None:
        appearance = OpenAlexConnector._appearance_from_indexed_doi({
            "id": "https://openalex.org/W1",
            "doi": "https://doi.org/10.1109/ICCVW69036.2025.00133",
            "publication_year": 2025,
        })

        self.assertIsNone(appearance)

    async def test_unique_exact_acl_publication_is_accepted_without_arxiv_location(self) -> None:
        title = "Video-LLaMA: An Instruction-tuned Audio-Visual Language Model for Video Understanding"
        payload = {
            "results": [{
                "id": "https://openalex.org/W123",
                "title": title,
                "type": "proceedings-article",
                "doi": "https://doi.org/10.18653/v1/2023.emnlp-demo.49",
                "primary_location": {
                    "landing_page_url": "https://aclanthology.org/2023.emnlp-demo.49/",
                    "source": {"id": "https://openalex.org/S1", "display_name": "EMNLP"},
                },
                "locations": [],
                "indexed_in": ["crossref"],
                "cited_by_count": 10,
            }, {
                "id": "https://openalex.org/W124",
                "title": title,
                "type": "preprint",
                "doi": "https://doi.org/10.48550/arxiv.2306.02858",
                "primary_location": {
                    "landing_page_url": "https://arxiv.org/abs/2306.02858",
                    "source": {"id": "https://openalex.org/S2", "display_name": "arXiv"},
                },
                "locations": [],
                "indexed_in": ["arxiv"],
                "cited_by_count": 20,
            }]
        }
        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=payload)
            ),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch(
                PaperIdentity("video-llama", title, "2306.02858")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.provider, "acl_anthology")
        self.assertEqual(appearance.venue, "EMNLP 2023")
        self.assertEqual(appearance.track, "System Demonstrations")

    async def test_autocomplete_returns_deduplicated_work_titles(self) -> None:
        payload = {
            "results": [
                {
                    "entity_type": "work",
                    "display_name": "LLaVA-OneVision: Easy Visual Task Transfer",
                    "hint": "Bo Li, Yuanhan Zhang, et al.",
                    "cited_by_count": 31,
                    "external_id": "https://doi.org/10.48550/arxiv.2408.03326",
                },
                {
                    "entity_type": "work",
                    "display_name": "LLaVA-OneVision: Easy Visual Task Transfer",
                    "hint": "Duplicate",
                    "cited_by_count": 0,
                    "external_id": None,
                },
            ]
        }
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            self.assertEqual(request.url.path, "/autocomplete/works")
            return httpx.Response(200, json=payload)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            connector = OpenAlexConnector(client=client)
            first = await connector.autocomplete("llava one")
            second = await connector.autocomplete("llava one")

        self.assertEqual(len(first), 1)
        self.assertEqual(first, second)
        self.assertEqual(first[0]["citation_count"], 31)
        self.assertEqual(first[0]["arxiv_id"], "2408.03326")
        self.assertEqual(calls, 1)

    async def test_autocomplete_compacts_spaced_model_names(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.params["q"], "Qwen2.5-VL")
            return httpx.Response(200, json={"results": []})

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            await OpenAlexConnector(client=client).autocomplete("Qwen 2.5 VL")

    async def test_autocomplete_ranks_title_prefix_before_applying_limit(self) -> None:
        titles = [
            "Artificial Intelligence Research",
            "A Survey of Agentic Robot Policy",
            "ENPIRE: Agentic Robot Policy Self-Improvement in the Real World",
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"results": [
                {"entity_type": "work", "display_name": title} for title in titles
            ]})

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            suggestions = await OpenAlexConnector(client=client).autocomplete("enpire", limit=1)
        self.assertEqual([item["title"] for item in suggestions], [titles[-1]])

    async def test_autocomplete_enriches_publication_dates_by_work_id(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/autocomplete/works":
                return httpx.Response(200, json={"results": [{
                    "id": "https://openalex.org/W123",
                    "entity_type": "work",
                    "display_name": "A dated paper",
                    "hint": "Ada Lovelace",
                }]})
            self.assertEqual(request.url.path, "/works")
            self.assertEqual(request.url.params["filter"], "openalex:W123")
            self.assertEqual(
                request.url.params["select"],
                (
                    "id,publication_date,ids,doi,type,authorships,"
                    "abstract_inverted_index,locations,primary_location"
                ),
            )
            return httpx.Response(200, json={"results": [{
                "id": "https://openalex.org/W123",
                "publication_date": "2026-09-08",
                "doi": "https://doi.org/10.1007/example",
                "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
                "abstract_inverted_index": {"Useful": [0], "abstract": [1]},
                "locations": [{
                    "landing_page_url": "https://arxiv.org/abs/2609.00008",
                }],
            }]})

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            suggestions = await OpenAlexConnector(client=client).autocomplete("dated paper")
        self.assertEqual(suggestions[0]["publication_date"], "2026-09-08")
        self.assertEqual(suggestions[0]["arxiv_id"], "2609.00008")
        self.assertEqual(suggestions[0]["doi"], "10.1007/example")
        self.assertEqual(suggestions[0]["authors"], ("Ada Lovelace",))
        self.assertEqual(suggestions[0]["abstract"], "Useful abstract")

    async def test_maps_report_without_inventing_a_venue(self) -> None:
        payload = {
            "results": [
                {
                    "id": "https://openalex.org/W1",
                    "title": "Example Technical Report",
                    "type": "report",
                    "doi": None,
                    "cited_by_count": 17,
                    "primary_location": {
                        "landing_page_url": "https://arxiv.org/abs/2501.00001",
                        "source": {
                            "display_name": "arXiv",
                            "id": "https://openalex.org/S1",
                        },
                    },
                    "locations": [
                        {"landing_page_url": "https://arxiv.org/abs/2501.00001"}
                    ],
                }
            ]
        }

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/works")
            self.assertEqual(request.url.params["search"], "Example Technical Report")
            return httpx.Response(200, json=payload)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch(
                PaperIdentity("paper", "Example Technical Report", "2501.00001")
            )

        self.assertEqual(result.data["publication_status"], "technical_report")
        self.assertEqual(result.data["appearances"], ())
        self.assertEqual(result.data["citation_fallback"]["citation_count"], 17)

    async def test_fetches_citing_papers_from_confirmed_work(self) -> None:
        resolved = {
            "results": [{
                "id": "https://openalex.org/W1",
                "title": "Exact Paper",
                "type": "article",
                "doi": "https://doi.org/10.48550/arxiv.1706.03762",
                "cited_by_count": 24,
                "primary_location": {"landing_page_url": "https://arxiv.org/abs/1706.03762", "source": None},
                "locations": [{"landing_page_url": "https://arxiv.org/abs/1706.03762"}],
            }]
        }
        citing = {
            "meta": {"count": 24},
            "results": [{
                "id": "https://openalex.org/W2",
                "title": "A Citing Paper",
                "authorships": [{"author": {"display_name": "Ada Author"}}],
                "publication_year": 2024,
                "primary_location": {
                    "landing_page_url": "https://doi.org/10.1000/example",
                    "source": {"display_name": "ICML"},
                },
                "cited_by_count": 8,
                "doi": "https://doi.org/10.1000/example",
            }],
        }

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("filter") == "cites:W1":
                self.assertEqual(request.url.params["per_page"], "100")
                self.assertEqual(request.url.params["sort"], "cited_by_count:desc")
                return httpx.Response(200, json=citing)
            return httpx.Response(200, json=resolved)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch_citations(
                PaperIdentity("paper", "Exact Paper", "1706.03762"),
                limit=15,
            )

        self.assertEqual(result["provider"], "openalex")
        self.assertEqual(result["total"], 24)
        self.assertIsNone(result["next"])
        self.assertEqual(result["citations"][0]["title"], "A Citing Paper")
        self.assertEqual(result["citations"][0]["venue"], "ICML")

    async def test_citation_page_fills_limit_after_filtering_malformed_record(self) -> None:
        resolved = {"results": [{
            "id": "https://openalex.org/W1",
            "title": "Exact Paper",
            "type": "article",
            "doi": "https://doi.org/10.48550/arxiv.1801.00001",
            "cited_by_count": 30,
            "primary_location": {"source": None},
            "locations": [{"landing_page_url": "https://arxiv.org/abs/1801.00001"}],
        }]}
        valid = [
            {
                "id": f"https://openalex.org/C{index}",
                "title": f"Citing Paper {index}",
                "authorships": [],
                "publication_year": 2020,
                "primary_location": {"source": None},
                "cited_by_count": index,
                "doi": None,
            }
            for index in range(15)
        ]
        citing = {
            "meta": {"count": 30},
            "results": [{"id": "https://openalex.org/BROKEN", "title": None}, *valid],
        }

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.params.get("filter") == "cites:W1":
                return httpx.Response(200, json=citing)
            return httpx.Response(200, json=resolved)

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch_citations(
                PaperIdentity("paper", "Exact Paper", "1801.00001"),
                limit=15,
            )

        self.assertEqual(len(result["citations"]), 15)
        self.assertEqual(result["next"], 15)

    async def test_accepts_exact_title_when_openalex_marks_work_as_arxiv_indexed(self) -> None:
        resolved = {
            "results": [{
                "id": "https://openalex.org/WBERT",
                "title": "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
                "type": "article",
                "doi": "https://doi.org/10.18653/v1/N19-1423",
                "indexed_in": ["crossref", "arxiv"],
                "cited_by_count": 12,
                "primary_location": {"source": {"display_name": "NAACL"}},
                "locations": [],
            }]
        }

        async with httpx.AsyncClient(
            base_url="https://api.openalex.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=resolved)),
        ) as client:
            result = await OpenAlexConnector(client=client).fetch(
                PaperIdentity(
                    "paper_1810_04805",
                    "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
                    "1810.04805",
                )
            )

        self.assertEqual(result.data["citation_fallback"]["citation_count"], 12)


if __name__ == "__main__":
    unittest.main()
