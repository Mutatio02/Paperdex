from __future__ import annotations

import unittest

import httpx

from packages.connectors import DblpConnector
from packages.connectors.acl_anthology import appearance_from_acl_doi
from packages.connectors.errors import ConnectorRequestError
from packages.domain import PaperIdentity, SourceErrorCode


class DblpConnectorTests(unittest.IsolatedAsyncioTestCase):
    def test_emnlp_acl_volume_mapping_is_conservative_across_supported_years(self) -> None:
        cases = (
            ("10.18653/v1/D17-1001", "EMNLP 2017", None, None),
            ("10.18653/v1/2024.emnlp-main.1", "EMNLP 2024", "Main Conference", None),
            ("10.18653/v1/2024.emnlp-industry.1", "EMNLP 2024", "Main Conference", "Industry Track"),
            ("10.18653/v1/2024.findings-emnlp.1", "Findings of EMNLP 2024", None, "Findings"),
            ("10.18653/v1/2024.emnlp-srw.1", "EMNLP 2024", "Workshop", "Student Research Workshop"),
        )
        for doi, venue, scope, track in cases:
            with self.subTest(doi=doi):
                appearance = appearance_from_acl_doi(doi)
                self.assertIsNotNone(appearance)
                self.assertEqual(appearance.venue, venue)
                self.assertEqual(appearance.conference_year, int(venue[-4:]))
                self.assertEqual(appearance.venue_scope, scope)
                self.assertEqual(appearance.track, track)

    def test_acl_anthology_doi_maps_acl_volumes_without_guessing_presentation(self) -> None:
        cases = (
            ("10.18653/v1/P17-1001", "ACL 2017", None, None),
            ("10.18653/v1/2025.acl-long.1", "ACL 2025", "Main Conference", "Long Papers"),
            ("10.18653/v1/2025.acl-short.1", "ACL 2025", "Main Conference", "Short Papers"),
            ("10.18653/v1/2025.acl-demo.1", "ACL 2025", "Main Conference", "System Demonstrations"),
            ("10.18653/v1/2025.findings-acl.1", "Findings of ACL 2025", None, "Findings"),
        )
        for doi, venue, scope, track in cases:
            with self.subTest(doi=doi):
                appearance = appearance_from_acl_doi(doi)
                self.assertIsNotNone(appearance)
                self.assertEqual(appearance.venue, venue)
                self.assertEqual(appearance.conference_year, int(venue[-4:]))
                self.assertEqual(appearance.venue_scope, scope)
                self.assertEqual(appearance.track, track)
                self.assertEqual(appearance.presentation_types, ())

    async def test_emnlp_acl_doi_maps_official_demo_track(self) -> None:
        payload = {
            "result": {"hits": {"hit": [{"info": {
                "title": "Video-LLaMA: An Instruction-tuned Audio-Visual Language Model for Video Understanding",
                "venue": "EMNLP",
                "year": "2023",
                "key": "conf/emnlp/ZhangLB23",
                "type": "Conference and Workshop Papers",
                "doi": "10.18653/V1/2023.EMNLP-DEMO.49",
            }}]}}
        }
        async with httpx.AsyncClient(
            base_url="https://dblp.org",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=payload)
            ),
        ) as client:
            result = await DblpConnector(client=client).fetch(
                PaperIdentity(
                    "video-llama",
                    "Video-LLaMA: An Instruction-tuned Audio-Visual Language Model for Video Understanding",
                    "2306.02858",
                )
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.provider, "acl_anthology")
        self.assertEqual(appearance.venue, "EMNLP 2023")
        self.assertEqual(appearance.venue_scope, "Main Conference")
        self.assertEqual(appearance.track, "System Demonstrations")
        self.assertEqual(
            appearance.url,
            "https://aclanthology.org/2023.emnlp-demo.49/",
        )
        self.assertEqual(
            appearance.field_evidence["venue"][0]["verification_state"],
            "verified",
        )

    async def test_requested_conference_venues_are_kept_as_publication_metadata(self) -> None:
        for venue in ("ACL", "EMNLP", "ICRA", "IROS"):
            with self.subTest(venue=venue):
                payload = {
                    "result": {"hits": {"hit": [{"info": {
                        "title": f"Example {venue} Paper.",
                        "venue": venue,
                        "year": "2024",
                        "key": f"conf/{venue.casefold()}/Example24",
                        "type": "Conference and Workshop Papers",
                    }}]}}
                }
                async with httpx.AsyncClient(
                    base_url="https://dblp.org",
                    transport=httpx.MockTransport(lambda request, p=payload: httpx.Response(200, json=p)),
                ) as client:
                    result = await DblpConnector(client=client).fetch(
                        PaperIdentity("paper", f"Example {venue} Paper", "2401.00001")
                    )
                self.assertEqual(result.data["appearances"][0].venue, f"{venue} 2024")
                self.assertEqual(result.data["appearances"][0].conference_year, 2024)
                self.assertIsNone(result.data["appearances"][0].presentation_type)
    async def test_maps_unique_exact_title_to_publication_venue(self) -> None:
        payload = {
            "result": {
                "hits": {
                    "hit": [
                        {
                            "info": {
                                "title": "Example Paper.",
                                "venue": "CVPR",
                                "year": "2025",
                                "key": "conf/cvpr/Example25",
                                "type": "Conference and Workshop Papers",
                                "doi": "10.1000/example",
                            }
                        }
                    ]
                }
            }
        }
        async with httpx.AsyncClient(
            base_url="https://dblp.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        ) as client:
            result = await DblpConnector(client=client).fetch(
                PaperIdentity("paper", "Example Paper", "2501.00001")
            )

        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "CVPR 2025")
        self.assertEqual(appearance.conference_year, 2025)
        self.assertIsNone(appearance.venue_scope)
        self.assertEqual(appearance.publication_status, "published")

    async def test_ambiguous_exact_titles_are_not_accepted(self) -> None:
        info = {
            "title": "Example Paper",
            "venue": "Venue",
            "year": "2025",
            "key": "conf/example/One",
        }
        payload = {"result": {"hits": {"hit": [{"info": info}, {"info": info}]}}}
        async with httpx.AsyncClient(
            base_url="https://dblp.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        ) as client:
            result = await DblpConnector(client=client).fetch(
                PaperIdentity("paper", "Example Paper", "2501.00001")
            )

        self.assertTrue(result.is_empty)

    async def test_prefers_one_conference_record_over_corr_copy(self) -> None:
        conference = {
            "title": "Exact Paper",
            "venue": "ICML",
            "year": "2021",
            "key": "conf/icml/Exact21",
            "type": "Conference and Workshop Papers",
        }
        corr = {
            "title": "Exact Paper",
            "venue": "CoRR",
            "year": "2021",
            "key": "journals/corr/abs-2101-00001",
            "type": "Informal and Other Publications",
        }
        payload = {"result": {"hits": {"hit": [{"info": corr}, {"info": conference}]}}}
        async with httpx.AsyncClient(
            base_url="https://dblp.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        ) as client:
            result = await DblpConnector(client=client).fetch(
                PaperIdentity("paper", "Exact Paper", "2101.00001")
            )

        self.assertEqual(result.data["appearances"][0].venue, "ICML 2021")

    async def test_corr_record_does_not_claim_a_peer_reviewed_venue(self) -> None:
        payload = {
            "result": {
                "hits": {
                    "hit": [
                        {
                            "info": {
                                "title": "A Technical Report",
                                "venue": "CoRR",
                                "year": "2026",
                                "key": "journals/corr/abs-2601-00001",
                                "type": "Informal and Other Publications",
                                "doi": "10.48550/arXiv.2601.00001",
                            }
                        }
                    ]
                }
            }
        }
        async with httpx.AsyncClient(
            base_url="https://dblp.org",
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=payload)
            ),
        ) as client:
            result = await DblpConnector(client=client).fetch(
                PaperIdentity("paper", "A Technical Report", "2601.00001")
            )

        self.assertNotIn("appearances", result.data)
        self.assertEqual(result.data["work_type"], "Informal and Other Publications")

    async def test_network_failure_has_a_useful_provider_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("", request=request)

        async with httpx.AsyncClient(
            base_url="https://dblp.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            with self.assertRaises(ConnectorRequestError) as raised:
                await DblpConnector(
                    client=client,
                    min_interval_seconds=0,
                    retry_delay_seconds=0,
                ).fetch(
                    PaperIdentity("paper", "Example Paper", "2501.00001")
                )

        self.assertEqual(raised.exception.code, SourceErrorCode.PROVIDER_UNAVAILABLE)
        self.assertEqual(str(raised.exception), "dblp is temporarily unavailable")

    async def test_retries_one_transient_rate_limit(self) -> None:
        payload = {"result": {"hits": {"hit": []}}}
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(429 if calls == 1 else 200, json=payload)

        async with httpx.AsyncClient(
            base_url="https://dblp.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await DblpConnector(
                client=client,
                min_interval_seconds=0,
                retry_delay_seconds=0,
            ).fetch(PaperIdentity("paper", "Example Paper", "2501.00001"))

        self.assertEqual(calls, 2)
        self.assertTrue(result.is_empty)


if __name__ == "__main__":
    unittest.main()
