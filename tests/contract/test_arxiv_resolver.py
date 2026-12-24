from __future__ import annotations

import json
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import arxiv
import requests

from packages.connectors import ArxivResolver
from packages.connectors.arxiv_resolver import _BoundedSession
from packages.connectors.errors import ConnectorRequestError
from packages.domain import SourceErrorCode
from packages.domain import parse_paper_query


FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "arxiv"
    / "title_search_videochat_r1_5.json"
)


class FakeArxivClient:
    def __init__(self, results: list[SimpleNamespace]) -> None:
        self._results = results
        self.call_count = 0

    def results(self, search) -> list[SimpleNamespace]:
        self.call_count += 1
        return self._results


class FailingArxivClient:
    def results(self, search):
        raise arxiv.HTTPError("https://export.arxiv.org/api/query", 1, 429)


class NetworkFailingArxivClient:
    def results(self, search):
        raise requests.exceptions.ProxyError("proxy unavailable")


class FakeHtmlSession:
    def __init__(self, html: str, status_code: int = 200) -> None:
        self.html = html
        self.status_code = status_code
        self.urls: list[str] = []

    def get(self, url: str, **kwargs) -> requests.Response:
        self.urls.append(url)
        response = requests.Response()
        response.status_code = self.status_code
        response.url = url
        response.encoding = "utf-8"
        response._content = self.html.encode("utf-8")
        return response


class SequenceHtmlSession:
    def __init__(self, responses: list[tuple[int, str]]) -> None:
        self.responses = responses
        self.urls: list[str] = []

    def get(self, url: str, **kwargs) -> requests.Response:
        self.urls.append(url)
        status_code, html = self.responses.pop(0)
        response = requests.Response()
        response.status_code = status_code
        response.url = url
        response.encoding = "utf-8"
        response._content = html.encode("utf-8")
        return response


class SequencedArxivClient:
    def __init__(self, responses: list[list[SimpleNamespace]]) -> None:
        self.responses = responses
        self.queries: list[str] = []

    def results(self, search) -> list[SimpleNamespace]:
        self.queries.append(search.query)
        index = min(len(self.queries) - 1, len(self.responses) - 1)
        return self.responses[index]


class ArxivResolverContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_keyword_fallback_weights_title_and_accepts_ai_cross_listing(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        for field in ("published", "updated"):
            record[field] = datetime.fromisoformat(record[field])
        rows = [
            {"title": "Policy Learning", "summary": "Robot recovery",
             "entry_id": "https://arxiv.org/abs/2607.08449", "primary_category": "cs.AI", "categories": ("cs.AI",)},
            {"title": "Robot Recovery", "summary": "", "entry_id": "https://arxiv.org/abs/2607.08448",
             "primary_category": "cs.SY", "categories": ("cs.SY", "cs.RO")},
            {"title": "Robot Recovery", "summary": "", "entry_id": "https://arxiv.org/abs/2607.08450",
             "primary_category": "cs.SY", "categories": ("cs.SY",)},
        ]
        client = SequencedArxivClient([[SimpleNamespace(**{**record, **row}) for row in rows]])
        candidates = await ArxivResolver(client=client).search_keywords(parse_paper_query("robot recovery"))
        self.assertEqual([item.arxiv_id for item in candidates], ["2607.08448", "2607.08449"])
        self.assertIn("cat:cs.RO", client.queries[0])
        self.assertIn("ti:recovery OR abs:recovery", client.queries[0])

    async def test_short_title_prefixes_resolve_without_full_titles(self) -> None:
        cases = {
            "harness": "Harness VLA: Steering Frozen VLAs into Reliable Manipulation Primitives via Memory-Guided Agents",
            "agenticroborl": "AgenticRoboRL: Bringing Coding-Agent Post-Training to Agentic Robotics",
            "enpire": "ENPIRE: Agentic Robot Policy Self-Improvement in the Real World",
        }
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        for field in ("published", "updated"):
            record[field] = datetime.fromisoformat(record[field])
        for query, title in cases.items():
            with self.subTest(query=query):
                client = FakeArxivClient([SimpleNamespace(**{**record, "title": title})])
                candidates = await ArxivResolver(client=client).search(parse_paper_query(query))
                self.assertEqual([candidate.title for candidate in candidates], [title])

    def test_default_http_session_applies_a_bounded_timeout(self) -> None:
        session = _BoundedSession(7.5)
        captured: dict[str, object] = {}

        def send(request, **kwargs):
            captured.update(kwargs)
            return requests.Response()

        session.send = send  # type: ignore[method-assign]
        session.get("https://export.arxiv.org/api/query")

        self.assertEqual(captured["timeout"], 7.5)

    async def test_maps_real_response_shape_to_candidate(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        record["published"] = datetime.fromisoformat(record["published"])
        record["updated"] = datetime.fromisoformat(record["updated"])
        result = SimpleNamespace(**record)
        client = FakeArxivClient([result])
        resolver = ArxivResolver(client=client)

        candidates = await resolver.search(parse_paper_query("VideoChat-R1.5"))

        self.assertEqual(client.call_count, 1)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].arxiv_id, "2509.21100")
        self.assertEqual(candidates[0].arxiv_version, 1)
        self.assertEqual(candidates[0].primary_category, "cs.CV")
        self.assertEqual(candidates[0].authors[0], "Ziang Yan")

    async def test_maps_arxiv_rate_limit_to_connector_error(self) -> None:
        resolver = ArxivResolver(client=FailingArxivClient(), retry_delay_seconds=0)

        with self.assertRaises(ConnectorRequestError) as caught:
            await resolver.search(parse_paper_query("VideoChat-R1.5"))

        self.assertEqual(caught.exception.code, SourceErrorCode.RATE_LIMITED)

    async def test_maps_arxiv_network_failure_to_provider_unavailable(self) -> None:
        resolver = ArxivResolver(
            client=NetworkFailingArxivClient(),
            html_session=FakeHtmlSession("", status_code=503),
        )

        with self.assertRaises(ConnectorRequestError) as caught:
            await resolver.search(parse_paper_query("VideoChat-R1.5"))

        self.assertEqual(caught.exception.code, SourceErrorCode.PROVIDER_UNAVAILABLE)

    async def test_exact_title_uses_official_arxiv_search_then_abs_page(self) -> None:
        search_html = """
        <li class="arxiv-result">
          <p class="list-title is-inline-block"><a href="https://arxiv.org/abs/2304.02643">arXiv:2304.02643</a></p>
          <p class="title is-5 mathjax">Segment Anything</p>
        </li>
        """
        abs_html = """
        <html><head>
          <meta name="citation_title" content="Segment Anything" />
          <meta name="citation_author" content="Kirillov, Alexander" />
          <meta name="citation_date" content="2023/04/05" />
          <meta name="citation_pdf_url" content="https://arxiv.org/pdf/2304.02643" />
          <meta name="citation_arxiv_id" content="2304.02643" />
          <meta name="citation_abstract" content="An official arXiv abstract." />
        </head><body><td class="tablecell subjects">
          <span class="primary-subject">Computer Vision (cs.CV)</span>
        </td></body></html>
        """
        html_session = SequenceHtmlSession([(200, search_html), (200, abs_html)])
        resolver = ArxivResolver(
            client=FailingArxivClient(),
            retry_delay_seconds=0,
            html_session=html_session,
            prefer_html_title_search=True,
        )

        result = await resolver.search(parse_paper_query("Segment Anything"))

        self.assertEqual(result[0].arxiv_id, "2304.02643")
        self.assertEqual(
            html_session.urls,
            ["https://arxiv.org/search/", "https://arxiv.org/abs/2304.02643"],
        )

    async def test_retries_empty_phrase_search_with_title_tokens(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        query_title = "Context-Sensitive Semantic Reasoning in Large Language Models"
        record["title"] = query_title
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        record["published"] = datetime.fromisoformat(record["published"])
        record["updated"] = datetime.fromisoformat(record["updated"])
        client = SequencedArxivClient([[], [SimpleNamespace(**record)]])

        candidates = await ArxivResolver(client=client).search(
            parse_paper_query(query_title)
        )

        self.assertEqual(len(candidates), 1)
        self.assertEqual(len(client.queries), 2)
        self.assertIn(" OR ", client.queries[1])

    async def test_extra_generic_word_is_removed_from_fallback(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["title"] = "Segment Anything"
        record["entry_id"] = "https://arxiv.org/abs/2304.02643v1"
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        record["published"] = datetime.fromisoformat(record["published"])
        record["updated"] = datetime.fromisoformat(record["updated"])
        client = SequencedArxivClient([[], [SimpleNamespace(**record)]])

        candidates = await ArxivResolver(client=client).search(
            parse_paper_query("Segment Anything paper")
        )

        self.assertEqual(candidates[0].arxiv_id, "2304.02643")
        self.assertNotIn("paper", client.queries[0])

    async def test_low_similarity_phrase_results_trigger_relaxed_search(self) -> None:
        wrong = json.loads(FIXTURE.read_text(encoding="utf-8"))
        wrong["title"] = "MC-LLaVA: Multi-Concept Personalized Vision-Language Model"
        wrong["entry_id"] = "https://arxiv.org/abs/2411.11706v1"
        wrong["authors"] = [SimpleNamespace(name=name) for name in wrong["authors"]]
        wrong["published"] = datetime.fromisoformat(wrong["published"])
        wrong["updated"] = datetime.fromisoformat(wrong["updated"])
        correct = dict(wrong)
        correct["title"] = "LLaVA-OneVision: Easy Visual Task Transfer"
        correct["entry_id"] = "https://arxiv.org/abs/2408.03326v1"
        client = SequencedArxivClient([
            [SimpleNamespace(**wrong)],
            [SimpleNamespace(**correct)],
        ])

        candidates = await ArxivResolver(client=client).search(
            parse_paper_query("LLaVA One Vision")
        )

        self.assertEqual([item.arxiv_id for item in candidates], ["2408.03326"])
        self.assertIn(" AND ", client.queries[1])

    async def test_empty_typo_search_uses_one_relaxed_or_request(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["title"] = "Segment Anything"
        record["entry_id"] = "https://arxiv.org/abs/2304.02643v1"
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        record["published"] = datetime.fromisoformat(record["published"])
        record["updated"] = datetime.fromisoformat(record["updated"])
        client = SequencedArxivClient([[], [SimpleNamespace(**record)]])

        candidates = await ArxivResolver(client=client).search(
            parse_paper_query("Semgent Anything")
        )

        self.assertEqual(candidates[0].arxiv_id, "2304.02643")
        self.assertEqual(len(client.queries), 2)
        self.assertIn(" OR ", client.queries[1])

    async def test_compacts_spaced_model_version_before_first_request(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["title"] = "Qwen2.5-VL Technical Report"
        record["entry_id"] = "https://arxiv.org/abs/2502.13923v1"
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        record["published"] = datetime.fromisoformat(record["published"])
        record["updated"] = datetime.fromisoformat(record["updated"])
        client = SequencedArxivClient([[SimpleNamespace(**record)]])

        candidates = await ArxivResolver(client=client).search(
            parse_paper_query("Qwen 2.5 VL Technical Report")
        )

        self.assertEqual(candidates[0].arxiv_id, "2502.13923")
        self.assertIn('Qwen2.5-VL', client.queries[0])
        self.assertEqual(len(client.queries), 1)

    async def test_reuses_a_recent_title_search(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        record["published"] = datetime.fromisoformat(record["published"])
        record["updated"] = datetime.fromisoformat(record["updated"])
        client = FakeArxivClient([SimpleNamespace(**record)])
        resolver = ArxivResolver(client=client)
        query = parse_paper_query("VideoChat-R1.5")

        first = await resolver.search(query)
        second = await resolver.search(query)

        self.assertEqual(first, second)
        self.assertEqual(client.call_count, 1)

    async def test_resolves_a_trusted_autocomplete_arxiv_id(self) -> None:
        record = json.loads(FIXTURE.read_text(encoding="utf-8"))
        record["entry_id"] = "https://arxiv.org/abs/2509.21100v1"
        record["authors"] = [SimpleNamespace(name=name) for name in record["authors"]]
        record["published"] = datetime.fromisoformat(record["published"])
        record["updated"] = datetime.fromisoformat(record["updated"])

        class IdClient(FakeArxivClient):
            def results(self, search):
                self.asserted_id_list = search.id_list
                return super().results(search)

        client = IdClient([SimpleNamespace(**record)])
        result = await ArxivResolver(
            client=client,
            html_session=FakeHtmlSession("", status_code=503),
        ).search_by_id("2509.21100")

        self.assertEqual(result[0].arxiv_id, "2509.21100")
        self.assertEqual(client.asserted_id_list, ["2509.21100"])

    async def test_trusted_id_prefers_official_arxiv_abs_metadata(self) -> None:
        html = """
        <html><head>
          <meta name="citation_title" content="Diagnose, Correct, and Learn from Manipulation Failures via Visual Symbols" />
          <meta name="citation_author" content="Zeng, Xianchao" />
          <meta name="citation_author" content="Zhou, Xinyu" />
          <meta name="citation_date" content="2025/12/02" />
          <meta name="citation_online_date" content="2026/03/26" />
          <meta name="citation_pdf_url" content="https://arxiv.org/pdf/2512.02787" />
          <meta name="citation_arxiv_id" content="2512.02787" />
          <meta name="citation_abstract" content="A verified abstract from arXiv." />
        </head><body>
          <td class="tablecell subjects">
            <span class="primary-subject">Robotics (cs.RO)</span>;
            Computer Vision and Pattern Recognition (cs.CV)
          </td>
        </body></html>
        """
        html_session = FakeHtmlSession(html)
        resolver = ArxivResolver(
            client=FailingArxivClient(),
            retry_delay_seconds=0,
            html_session=html_session,
        )

        result = await resolver.search_by_id("2512.02787")

        self.assertEqual(result[0].arxiv_id, "2512.02787")
        self.assertEqual(result[0].title, "Diagnose, Correct, and Learn from Manipulation Failures via Visual Symbols")
        self.assertEqual(result[0].authors, ("Zeng, Xianchao", "Zhou, Xinyu"))
        self.assertEqual(result[0].primary_category, "cs.RO")
        self.assertEqual(result[0].categories, ("cs.RO", "cs.CV"))
        self.assertEqual(result[0].published_at.isoformat(), "2025-12-02T00:00:00+00:00")
        self.assertEqual(html_session.urls, ["https://arxiv.org/abs/2512.02787"])


if __name__ == "__main__":
    unittest.main()
