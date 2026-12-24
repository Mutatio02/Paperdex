from __future__ import annotations

import unittest

from packages.domain import InvalidPaperQuery, parse_paper_query


class PaperQueryTests(unittest.TestCase):
    def test_normalizes_paper_title_whitespace(self) -> None:
        query = parse_paper_query("  VideoChat-R1.5:   Temporal Reasoning  ")

        self.assertEqual(query.normalized_title, "VideoChat-R1.5: Temporal Reasoning")

    def test_rejects_empty_input(self) -> None:
        with self.assertRaises(InvalidPaperQuery):
            parse_paper_query("   ")

    def test_recognizes_arxiv_identifiers(self) -> None:
        for value in ("2505.21049", "arXiv:2505.21049v2", "https://arxiv.org/pdf/2505.21049v2.pdf"):
            with self.subTest(value=value):
                self.assertEqual(parse_paper_query(value).arxiv_id, "2505.21049")

    def test_rejects_other_url(self) -> None:
        with self.assertRaises(InvalidPaperQuery):
            parse_paper_query("https://example.com/paper")

    def test_rejects_too_short_title(self) -> None:
        with self.assertRaises(InvalidPaperQuery):
            parse_paper_query("AI")


if __name__ == "__main__":
    unittest.main()
