from __future__ import annotations

import json
from pathlib import Path
import unittest

import httpx

from packages.connectors import OpenReviewConnector
from packages.domain import PaperIdentity


FIXTURE = Path(__file__).parent / "fixtures" / "openreview" / "exact_title_search.json"
TITLE = "Federated Residual Low-Rank Adaptation of Large Language Models"


class OpenReviewConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_filters_dblp_and_maps_official_submission(self) -> None:
        body = json.loads(FIXTURE.read_text(encoding="utf-8"))

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/notes/search"):
                self.assertEqual(request.url.params["type"], "exact")
                self.assertEqual(request.url.params["content"], "title")
                self.assertEqual(request.url.params["source"], "forum")
            else:
                self.assertEqual(request.url.params["details"], "directReplies")
            return httpx.Response(200, json=body)

        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(self.paper())

        appearances = result.data["appearances"]
        self.assertEqual(len(appearances), 1)
        self.assertEqual(appearances[0].venue, "ICLR 2025")
        self.assertEqual(appearances[0].presentation_type, "Poster")
        self.assertIsNone(appearances[0].track)
        self.assertEqual(appearances[0].presentation_types, ("Poster",))
        self.assertEqual(appearances[0].venue_scope, "Main conference")
        self.assertEqual(appearances[0].review_availability, "public_record_available")
        self.assertIsNone(appearances[0].decision)

    async def test_no_official_submission_is_empty(self) -> None:
        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"count": 0, "notes": []})
            ),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(self.paper())

        self.assertTrue(result.is_empty)

    async def test_workshop_is_scope_not_presentation_type(self) -> None:
        note = {
            "id": "workshop-note",
            "invitations": ["ICLR.cc/2026/Workshop/Test/-/Submission"],
            "content": {
                "title": {"value": TITLE},
                "venue": {"value": "ICLR 2026 Workshop"},
                "venueid": {"value": "ICLR.cc/2026/Workshop/Test"},
            },
        }
        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"notes": [note]})
            ),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(self.paper())

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue_scope, "Workshop")
        self.assertIsNone(appearance.presentation_type)
        self.assertEqual(appearance.presentation_types, ())

    async def test_regular_track_is_accepted_without_inventing_presentation(self) -> None:
        title = "Native Active Perception as Reasoning for Omni-Modal Understanding"
        note = {
            "id": "3dLPVNhFZh",
            "invitations": ["ICML.cc/2026/Conference/-/Submission"],
            "content": {
                "title": {"value": title},
                "venue": {"value": "ICML 2026 regular"},
                "venueid": {"value": "ICML.cc/2026/Conference"},
                "primary_area": {"value": "Applications->Computer Vision"},
            },
        }
        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"notes": [note]})
            ),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(
                PaperIdentity("paper_2606_19341", title, "2606.19341")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.publication_status, "accepted")
        self.assertEqual(appearance.venue_scope, "Main conference")
        self.assertEqual(appearance.presentation_types, ())
        self.assertEqual(appearance.venue, "ICML 2026")
        self.assertIsNone(appearance.track)

    async def test_tmlr_is_a_journal_not_a_main_conference(self) -> None:
        note = {
            "id": "tmlr-paper",
            "pdate": 1717200000000,
            "invitations": ["TMLR/-/Submission"],
            "content": {
                "title": {"value": TITLE},
                "venue": {"value": "Accepted by TMLR"},
                "venueid": {"value": "TMLR"},
            },
        }
        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"notes": [note]})
            ),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(self.paper())

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "TMLR")
        self.assertEqual(appearance.venue_scope, "Journal")
        self.assertEqual(appearance.publication_status, "accepted")
        self.assertEqual(appearance.conference_year, 2024)

    async def test_normalizes_title_and_rejects_conflicting_arxiv_id(self) -> None:
        note = {
            "id": "normalized",
            "invitations": ["ICLR.cc/2025/Conference/-/Submission"],
            "content": {
                "title": {"value": "Federated Residual Low–Rank Adaptation of Large Language Models"},
                "venue": {"value": "ICLR 2025 Poster"},
                "venueid": {"value": "ICLR.cc/2025/Conference"},
                "arxiv_id": {"value": "arXiv:9999.00001"},
            },
        }
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, json={"notes": [note]})

        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(self.paper())

        self.assertTrue(result.is_empty)
        self.assertEqual(calls, 2)

    async def test_uses_api_v1_fallback_and_counts_public_reviews(self) -> None:
        note = {
            "id": "legacy",
            "invitation": "NeurIPS.cc/2022/Conference/-/Submission",
            "content": {
                "title": TITLE,
                "venue": "NeurIPS 2022 Poster",
                "venueid": "NeurIPS.cc/2022/Conference",
            },
            "details": {
                "directReplies": [
                    {"invitations": ["NeurIPS.cc/2022/Conference/-/Official_Review"]},
                    {"invitations": ["NeurIPS.cc/2022/Conference/-/Comment"]},
                ]
            },
        }

        def v2_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"notes": []})

        def v1_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"notes": [note]})

        async with (
            httpx.AsyncClient(base_url="https://api2.openreview.net", transport=httpx.MockTransport(v2_handler)) as v2,
            httpx.AsyncClient(base_url="https://api.openreview.net", transport=httpx.MockTransport(v1_handler)) as v1,
        ):
            result = await OpenReviewConnector(client=v2, legacy_client=v1).fetch(self.paper())

        appearance = result.data["appearances"][0]
        self.assertEqual(result.data["api_version"], "v1")
        self.assertEqual(appearance.public_review_count, 1)
        self.assertEqual(appearance.review_availability, "public_reviews_available")
        self.assertEqual(appearance.field_evidence["venue"][0]["verification_state"], "official_record")

    async def test_keeps_rejected_submission_as_review_record_not_venue(self) -> None:
        note = {
            "id": "rejected",
            "invitations": ["ICLR.cc/2024/Conference/-/Submission"],
            "content": {
                "title": {"value": TITLE},
                "venue": {"value": "Submitted to ICLR 2024"},
                "venueid": {"value": "ICLR.cc/2024/Conference/Rejected_Submission"},
            },
        }

        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"notes": [note]})
            ),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(self.paper())

        self.assertEqual(result.data["appearances"], ())
        self.assertEqual(result.data["review_records"][0].publication_status, "rejected")

    async def test_adds_year_from_official_venue_identifier(self) -> None:
        note = {
            "id": "colm",
            "invitations": ["colmweb.org/COLM/2024/Conference/-/Submission"],
            "content": {
                "title": {"value": TITLE},
                "venue": {"value": "COLM"},
                "venueid": {"value": "colmweb.org/COLM/2024/Conference"},
            },
        }
        async with httpx.AsyncClient(
            base_url="https://api2.openreview.net",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"notes": [note]})
            ),
        ) as client:
            result = await OpenReviewConnector(client=client).fetch(self.paper())

        self.assertEqual(result.data["appearances"][0].venue, "COLM 2024")
        self.assertEqual(result.data["appearances"][0].publication_status, "accepted")

    async def test_normalizes_supported_openreview_conference_names(self) -> None:
        cases = (
            ("robot-learning.org/CoRL/2025/Conference", "CoRL 2025"),
            ("aistats.org/AISTATS/2025/Conference", "AISTATS 2025"),
            ("auai.org/UAI/2025/Conference", "UAI 2025"),
            ("MLSys.org/2025/Conference", "MLSys 2025"),
            ("acmmm.org/ACMMM/2025/Conference", "ACM Multimedia 2025"),
        )
        for venue_id, expected in cases:
            with self.subTest(venue_id=venue_id):
                note = {
                    "id": venue_id.replace("/", "-"),
                    "invitations": [f"{venue_id}/-/Submission"],
                    "content": {
                        "title": {"value": TITLE},
                        "venue": {"value": f"Accepted at {venue_id.split('/')[-3]}"},
                        "venueid": {"value": venue_id},
                    },
                }
                async with httpx.AsyncClient(
                    base_url="https://api2.openreview.net",
                    transport=httpx.MockTransport(
                        lambda request, note=note: httpx.Response(200, json={"notes": [note]})
                    ),
                ) as client:
                    result = await OpenReviewConnector(client=client).fetch(self.paper())

                appearance = result.data["appearances"][0]
                self.assertEqual(appearance.venue, expected)
                self.assertEqual(appearance.venue_scope, "Main conference")
                self.assertEqual(appearance.publication_status, "accepted")

    @staticmethod
    def paper() -> PaperIdentity:
        return PaperIdentity("paper_openreview", TITLE, "2501.00001")


if __name__ == "__main__":
    unittest.main()
