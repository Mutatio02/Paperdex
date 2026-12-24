from __future__ import annotations

import unittest

import httpx

from packages.connectors import JournalCatalogConnector
from packages.connectors.journal_registry import journal_key_from_evidence
from packages.domain import PaperIdentity


class JournalCatalogConnectorTests(unittest.IsolatedAsyncioTestCase):
    def test_registry_recognizes_tmlr_and_tpami_only(self) -> None:
        self.assertEqual(journal_key_from_evidence("TMLR"), "tmlr")
        self.assertEqual(
            journal_key_from_evidence("IEEE Trans. Pattern Anal. Mach. Intell."),
            "tpami",
        )
        self.assertIsNone(journal_key_from_evidence("J. Mach. Learn. Res."))

    async def test_returns_only_exact_supported_journal_records(self) -> None:
        payload = {"message": {"items": [
            {
                "title": ["Exact Paper."],
                "container-title": ["IEEE Transactions on Pattern Analysis and Machine Intelligence"],
                "published": {"date-parts": [[2025, 3]]},
                "DOI": "10.1109/TPAMI.2025.1",
            },
            {
                "title": ["Exact Paper"],
                "container-title": ["Journal of Machine Learning Research"],
                "published": {"date-parts": [[2025]]},
                "DOI": "10.1000/jmlr",
            },
            {
                "title": ["Different Paper"],
                "container-title": ["Transactions on Machine Learning Research"],
                "published": {"date-parts": [[2025]]},
                "DOI": "10.1000/tmlr",
            },
        ]}}
        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        ) as client:
            result = await JournalCatalogConnector(client=client).fetch(
                PaperIdentity("paper", "Exact Paper", "2501.00001")
            )

        self.assertEqual(len(result.data["appearances"]), 1)
        appearance = result.data["appearances"][0]
        self.assertEqual(appearance.venue, "TPAMI 2025")
        self.assertEqual(appearance.venue_scope, "Journal")
        self.assertEqual(result.data["supported_journals"], ("TMLR", "TPAMI"))

    async def test_returns_empty_when_only_an_unselected_journal_matches(self) -> None:
        payload = {"message": {"items": [{
            "title": ["Exact Paper"],
            "container-title": ["International Journal of Computer Vision"],
            "published": {"date-parts": [[2025]]},
            "DOI": "10.1000/ijcv",
        }]}}
        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)),
        ) as client:
            result = await JournalCatalogConnector(client=client).fetch(
                PaperIdentity("paper", "Exact Paper", "2501.00001")
            )
        self.assertTrue(result.is_empty)

    async def test_accepts_a_minor_title_revision_for_the_same_tpami_record(self) -> None:
        payload = {"message": {"items": [{
            "title": ["A Survey on Vision Transformer"],
            "container-title": ["IEEE Transactions on Pattern Analysis and Machine Intelligence"],
            "published": {"date-parts": [[2023, 1]]},
            "DOI": "10.1109/TPAMI.2022.3152247",
        }]}}
        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/works/10.1109/TPAMI.2022.3152247")
            return httpx.Response(200, json={"message": payload["message"]["items"][0]})

        async with httpx.AsyncClient(
            base_url="https://api.crossref.org",
            transport=httpx.MockTransport(handler),
        ) as client:
            result = await JournalCatalogConnector(client=client).fetch(
                PaperIdentity(
                    "paper",
                    "A Survey on Visual Transformer",
                    "2012.12556",
                    "10.1109/TPAMI.2022.3152247",
                )
            )

        self.assertEqual(result.data["appearances"][0].venue, "TPAMI 2023")


if __name__ == "__main__":
    unittest.main()
