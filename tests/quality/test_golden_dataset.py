from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import unittest
from urllib.parse import urlparse


DATASET = Path(__file__).with_name("golden_papers.json")


class GoldenPaperDatasetTests(unittest.TestCase):
    def test_contains_fifty_unique_evidence_backed_cases(self) -> None:
        papers = json.loads(DATASET.read_text(encoding="utf-8"))
        self.assertEqual(len(papers), 50)
        self.assertEqual(len({item["arxiv_id"] for item in papers}), 50)
        self.assertEqual(len({item["title"].casefold() for item in papers}), 50)
        for item in papers:
            self.assertTrue(item["title"])
            self.assertRegex(item["arxiv_id"], r"^\d{4}\.\d{4,5}$")
            self.assertTrue(item["evidence_urls"])
            for url in item["evidence_urls"]:
                self.assertEqual(urlparse(url).scheme, "https")
                self.assertTrue(urlparse(url).hostname)

    def test_matches_the_planned_case_distribution(self) -> None:
        papers = json.loads(DATASET.read_text(encoding="utf-8"))
        core_papers = [item for item in papers if not item.get("evaluation_only")]
        self.assertEqual(
            Counter(item["category"] for item in core_papers),
            Counter({
                "main_poster": 5,
                "oral": 4,
                "spotlight_highlight": 4,
                "workshop": 5,
                "technical_report": 3,
                "arxiv_only": 2,
                "journal_publication": 1,
                "openreview_v1": 3,
                "title_variant": 3,
            }),
        )
        self.assertEqual(sum(bool(item.get("evaluation_only")) for item in papers), 20)


if __name__ == "__main__":
    unittest.main()
