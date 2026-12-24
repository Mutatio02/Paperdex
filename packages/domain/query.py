from __future__ import annotations

import re
from dataclasses import dataclass

AI_DISCOVERY_CATEGORIES = ("cs.AI", "cs.LG", "cs.CV", "cs.CL", "cs.RO", "stat.ML")


class InvalidPaperQuery(ValueError):
    """Raised when an input cannot be handled by the MVP resolver."""


@dataclass(frozen=True, slots=True)
class PaperQuery:
    raw: str
    normalized_title: str
    arxiv_id: str | None = None


def parse_arxiv_identifier(value: str) -> str | None:
    match = re.fullmatch(
        r"(?:(?:https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/)|(?:arxiv:\s*))?"
        r"(?P<id>\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v[1-9]\d*)?"
        r"(?:\.pdf)?/?(?:[?#][^\s]*)?",
        value,
        re.IGNORECASE,
    )
    return match["id"] if match else None


def parse_paper_query(value: str) -> PaperQuery:
    """Validate and normalize the title-only input supported by the MVP."""
    raw = value.strip()
    if not raw:
        raise InvalidPaperQuery("paper title is required")

    if arxiv_id := parse_arxiv_identifier(raw):
        return PaperQuery(raw=raw, normalized_title=raw, arxiv_id=arxiv_id)

    if re.match(r"^[a-z][a-z0-9+.-]*://", raw, re.IGNORECASE):
        raise InvalidPaperQuery("enter a paper title or an arXiv URL")

    if len(raw) < 3:
        raise InvalidPaperQuery("paper title must contain at least 3 characters")

    return PaperQuery(
        raw=raw,
        normalized_title=" ".join(raw.split()),
    )
