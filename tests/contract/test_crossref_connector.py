from __future__ import annotations

import unittest

import httpx

from packages.connectors import CrossrefPublicationConnector
from packages.domain import PaperIdentity, SourcePayload


class CrossrefPublicationConnectorTests(unittest.IsolatedAsyncioTestCase):
    def test_does_not_confuse_acm_multimedia_retrieval_with_acm_multimedia(self) -> None:
        appearance = CrossrefPublicationConnector._appearance(
            {
                "container-title": [
                    "Proceedings of the 2023 ACM International Conference on Multimedia Retrieval"
                ],
                "published": {"date-parts": [[2023, 6, 12]]},
            },
            "10.1145/3591106.3592225",
        )

        self.assertIsNone(appearance)

    def test_does_not_confuse_acm_multimedia_asia_with_acm_multimedia(self) -> None:
        appearance = CrossrefPublicationConnector._appearance(
            {
                "container-title": [
                    "Proceedings of the 7th ACM International Conference on Multimedia in Asia"
                ],
                "published": {"date-parts": [[2025, 12, 9]]},
            },
            "10.1145/3743093.3771038",
        )

        self.assertIsNone(appearance)

    async def test_retries_one_transient_transport_failure(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ReadTimeout("", request=request)
            return httpx.Response(200, json={"message": {"items": []}})

        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await CrossrefPublicationConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Example Paper", "2501.00001"), {}
            )

        self.assertEqual(calls, 2)
        self.assertTrue(result.is_empty)

    def test_maps_legacy_ieee_doi_without_conference_number(self) -> None:
        appearance = CrossrefPublicationConnector._appearance(
            {
                "container-title": ["2018 IEEE/CVF Conference on Computer Vision and Pattern Recognition"],
                "published": {"date-parts": [[2018]]},
            },
            "10.1109/CVPR.2018.00123",
        )

        self.assertIsNotNone(appearance)
        self.assertEqual(appearance.venue, "CVPR 2018")

    async def test_searches_exact_aaai_title_only_as_publication_fallback(self) -> None:
        title = "Probabilistic Neural Circuits"

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/works")
            self.assertEqual(request.url.params["query.title"], title)
            return httpx.Response(200, json={"message": {"items": [{
                "DOI": "10.1609/aaai.v38i15.29675",
                "title": [title],
                "container-title": ["Proceedings of the AAAI Conference on Artificial Intelligence"],
                "published": {"date-parts": [[2024, 3, 24]]},
            }]}})

        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await CrossrefPublicationConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2403.06235"),
                {},
            )

        self.assertEqual(result.data["appearances"][0].venue, "AAAI 2024")

    async def test_searches_exact_iros_title_with_strong_ieee_doi(self) -> None:
        title = "Are Large Language Models Aligned with People's Social Intuitions for Human-Robot Interactions?"
        response = {"message": {"items": [{
            "DOI": "10.1109/IROS58592.2024.10801325",
            "title": [title],
            "container-title": ["2024 IEEE/RSJ International Conference on Intelligent Robots and Systems"],
            "published": {"date-parts": [[2024]]},
        }]}}
        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response)),
        ) as client:
            result = await CrossrefPublicationConnector(client=client).fetch_with_context(
                PaperIdentity("paper", title, "2403.05701"),
                {},
            )

        self.assertEqual(result.data["appearances"][0].venue, "IROS 2024")

    async def test_title_search_rejects_near_match(self) -> None:
        response = {"message": {"items": [{
            "DOI": "10.1609/aaai.v38i15.29675",
            "title": ["A Similar But Different Paper"],
            "container-title": ["Proceedings of the AAAI Conference on Artificial Intelligence"],
            "published": {"date-parts": [[2024]]},
        }]}}
        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response)),
        ) as client:
            result = await CrossrefPublicationConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Expected Exact Paper", "2401.00001"),
                {},
            )

        self.assertTrue(result.is_empty)

    def test_maps_acm_multimedia_proceedings_without_inventing_presentation(self) -> None:
        appearance = CrossrefPublicationConnector._appearance(
            {
                "container-title": ["Proceedings of the 33rd ACM International Conference on Multimedia"],
                "published": {"date-parts": [[2025]]},
            },
            "10.1145/3746027.3754821",
        )

        self.assertIsNotNone(appearance)
        self.assertEqual(appearance.venue, "ACM Multimedia 2025")
        self.assertEqual(appearance.venue_scope, "Main conference")
        self.assertIsNone(appearance.track)
        self.assertEqual(appearance.presentation_types, ())

    def test_keeps_acm_multimedia_workshop_out_of_main_scope(self) -> None:
        appearance = CrossrefPublicationConnector._appearance(
            {
                "container-title": ["Proceedings of the ACM Multimedia 2025 Workshop"],
                "published": {"date-parts": [[2025]]},
            },
            "10.1145/3701716.3715202",
        )

        self.assertIsNotNone(appearance)
        self.assertEqual(appearance.venue_scope, "Workshop")

    async def test_maps_exact_eccv_springer_record_from_openalex_doi(self) -> None:
        title = "VF-NeRF: Viewshed Fields for Rigid NeRF Registration"
        response = {
            "message": {
                "title": ["VF-NeRF: Viewshed Fields for\u00a0Rigid NeRF Registration"],
                "container-title": ["Lecture Notes in Computer Science", "Computer Vision – ECCV 2024"],
                "published": {"date-parts": [[2024, 11, 26]]},
            }
        }
        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response)),
        ) as client:
            connector = CrossrefPublicationConnector(client=client)
            result = await connector.fetch_with_context(
                PaperIdentity("paper", title, "2404.03349"),
                {
                    "openalex": SourcePayload(
                        "openalex",
                        {"doi": "https://doi.org/10.1007/978-3-031-73027-6_10"},
                        "https://openalex.org/W1",
                    )
                },
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "ECCV 2024")
        self.assertEqual(appearance.venue_scope, "Main conference")

    async def test_rejects_same_doi_when_crossref_title_differs(self) -> None:
        response = {
            "message": {
                "title": ["A Different Paper"],
                "container-title": ["Computer Vision – ECCV 2024"],
                "published": {"date-parts": [[2024]]},
            }
        }
        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response)),
        ) as client:
            result = await CrossrefPublicationConnector(client=client).fetch_with_context(
                PaperIdentity("paper", "Expected Paper", "2401.00001"),
                {"openalex": SourcePayload("openalex", {"doi": "10.1007/example"}, "https://openalex.org/W1")},
            )

        self.assertTrue(result.is_empty)


if __name__ == "__main__":
    unittest.main()
