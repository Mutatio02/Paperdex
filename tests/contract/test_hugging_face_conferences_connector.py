from __future__ import annotations

import json
import unittest

import httpx

from packages.connectors.hugging_face_conferences import HuggingFaceConferenceConnector
from packages.domain import PaperIdentity


class HuggingFaceConferenceConnectorTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def response_handler(records: list[dict[str, object]]):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(200, json={"event_id": "job-1"})
            return httpx.Response(
                200,
                text=f"event: complete\ndata: {json.dumps([{'total': len(records), 'results': records}])}\n\n",
            )

        return handler

    async def test_fetches_only_one_arxiv_id_and_maps_presentation_metadata(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                self.assertEqual(request.url.path, "/gradio_api/call/search")
                body = json.loads(request.content)
                self.assertEqual(body["data"][0], "VMamba: Visual State Space Model")
                self.assertEqual(body["data"][1], "keyword")
                self.assertEqual(body["data"][7], 20)
                self.assertNotIn("MICCAI", body["data"][2])
                return httpx.Response(200, json={"event_id": "job-1"})
            self.assertEqual(request.url.path, "/gradio_api/call/search/job-1")
            record = {
                "paper_id": "iclr2024/openreview/example",
                "conference": "ICLR",
                "year": 2024,
                "title": "VMamba: Visual State Space Model",
                "arxiv_id": "2401.10166",
                "type": "notable-top-5%",
                "award": "Outstanding Paper Honorable Mention",
                "primary_area": "deep learning",
                "paper_url": "https://openreview.net/forum?id=example",
            }
            return httpx.Response(
                200,
                text=f"event: complete\ndata: {json.dumps([{'total': 1, 'results': [record]}])}\n\n",
            )

        async with httpx.AsyncClient(
            base_url="https://ai-conferences-conference-paper-search.hf.space",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await HuggingFaceConferenceConnector(client=client).fetch(
                PaperIdentity("paper", "VMamba: Visual State Space Model", "2401.10166v2")
            )

        appearance = result.data["appearances"][0]
        metadata = result.data["conference_metadata"][0]
        self.assertEqual(appearance.venue, "ICLR 2024")
        self.assertEqual(appearance.presentation_types, ("Notable Top 5%",))
        self.assertEqual(appearance.track, None)
        self.assertEqual(metadata["primary_area"], "deep learning")
        self.assertEqual(metadata["award"], "Outstanding Paper Honorable Mention")
        self.assertEqual(result.data["query_scope"], "bounded_title_search_arxiv_verified")

    async def test_excludes_conferences_outside_the_product_scope(self) -> None:
        rows = [
            {
                "paper_id": "miccai-paper",
                "conference": "MICCAI",
                "year": 2025,
                "arxiv_id": "2501.00001",
                "type": "oral",
            },
            {
                "paper_id": "interspeech-paper",
                "conference": "Interspeech",
                "year": 2025,
                "arxiv_id": "2501.00001",
                "type": "oral",
            },
        ]
        async with httpx.AsyncClient(
            base_url="https://ai-conferences-conference-paper-search.hf.space",
            transport=httpx.MockTransport(self.response_handler(rows)),
        ) as client:
            result = await HuggingFaceConferenceConnector(client=client).fetch(
                PaperIdentity("paper", "Example", "2501.00001")
            )

        self.assertTrue(result.is_empty)

    async def test_rejects_mismatched_arxiv_rows(self) -> None:
        rows = [{
            "paper_id": "cvpr-paper",
            "conference": "CVPR",
            "year": 2025,
            "arxiv_id": "2501.99999",
            "type": "poster",
        }]
        async with httpx.AsyncClient(
            base_url="https://ai-conferences-conference-paper-search.hf.space",
            transport=httpx.MockTransport(self.response_handler(rows)),
        ) as client:
            result = await HuggingFaceConferenceConnector(client=client).fetch(
                PaperIdentity("paper", "Example", "2501.00001")
            )

        self.assertTrue(result.is_empty)

    async def test_accepts_one_exact_title_for_a_conference_paper_without_arxiv(self) -> None:
        title = "DuoFlow: JVP-Free Finite-Difference Mean Flows for One-Step Image Generation"
        rows = [{
            "paper_id": "4139",
            "conference": "ECCV",
            "year": 2026,
            "title": title,
            "arxiv_id": None,
            "type": "poster",
            "paper_url": "https://eccv.ecva.net/virtual/2026/poster/4139",
        }]
        async with httpx.AsyncClient(
            base_url="https://ai-conferences-conference-paper-search.hf.space",
            transport=httpx.MockTransport(self.response_handler(rows)),
        ) as client:
            result = await HuggingFaceConferenceConnector(client=client).fetch(
                PaperIdentity("paper_openalex_W7214974095", title, doi="10.1007/example")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "ECCV 2026")
        self.assertEqual(appearance.presentation_type, "Poster")
        self.assertEqual(result.data["query_scope"], "bounded_exact_title_search")


if __name__ == "__main__":
    unittest.main()
