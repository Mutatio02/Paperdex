from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import re
from typing import Any


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SourceStatus(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    EMPTY = "empty"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class SourceErrorCode(StrEnum):
    RATE_LIMITED = "rate_limited"
    AUTHENTICATION_FAILED = "authentication_failed"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    REQUEST_REJECTED = "request_rejected"
    TIMED_OUT = "timed_out"
    UNKNOWN = "unknown"


class ArtifactKind(StrEnum):
    REPOSITORY = "repository"
    PROJECT_PAGE = "project_page"
    MODEL = "model"
    DATASET = "dataset"
    SPACE = "space"
    VIDEO = "video"
    POSTER = "poster"


@dataclass(frozen=True, slots=True)
class PaperIdentity:
    """A paper identity confirmed before external sources are queried."""

    context_id: str
    title: str
    arxiv_id: str | None = None
    doi: str | None = None


@dataclass(frozen=True, slots=True)
class PaperCandidate:
    """An arXiv title-search candidate awaiting user confirmation."""

    arxiv_id: str
    arxiv_version: int | None
    title: str
    authors: tuple[str, ...]
    abstract: str
    published_at: datetime
    updated_at: datetime
    pdf_url: str
    primary_category: str
    categories: tuple[str, ...]
    comment: str | None = None
    journal_ref: str | None = None
    doi: str | None = None


@dataclass(frozen=True, slots=True)
class ResearchArtifact:
    """A structured ML artifact linked to a paper by its provider."""

    kind: ArtifactKind
    provider_id: str
    url: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CitationSnapshot:
    """Small, time-bound citation summary for a confirmed paper."""

    semantic_scholar_id: str
    citation_count: int
    reference_count: int
    influential_citation_count: int
    url: str


@dataclass(frozen=True, slots=True)
class PublicationAppearance:
    """Venue information backed by a provider record."""

    provider: str
    provider_id: str
    venue: str
    venue_id: str
    presentation_type: str | None
    track: str | None
    decision: str | None
    url: str
    venue_scope: str | None = None
    presentation_types: tuple[str, ...] = ()
    publication_status: str | None = None
    review_availability: str | None = None
    public_review_count: int | None = None
    field_evidence: dict[str, tuple[dict[str, str], ...]] = field(default_factory=dict)
    conference_year: int | None = None

    def __post_init__(self) -> None:
        """Keep venue time separate from the paper's arXiv submission time.

        Only conference/workshop appearances may infer a year from official
        venue evidence. A provider's generic publication year is deliberately
        not used here because an arXiv-first record can precede the conference
        edition by one year.
        """
        if self.conference_year is not None:
            if not 1900 <= self.conference_year <= 2100:
                raise ValueError("conference_year must be between 1900 and 2100")
            return
        has_conference_scope = (self.venue_scope or "").casefold() in {
            "main conference",
            "workshop",
        }
        if not has_conference_scope and self.provider not in {"dblp", "acl_anthology"}:
            return
        years = {
            int(value)
            for value in re.findall(r"\b(?:19|20)\d{2}\b", f"{self.venue_id} {self.venue}")
        }
        if len(years) == 1:
            object.__setattr__(self, "conference_year", years.pop())


@dataclass(frozen=True, slots=True)
class SourcePayload:
    """Provider data with enough evidence to show where it came from."""

    source: str
    data: dict[str, Any]
    provenance_url: str
    fetched_at: datetime = field(default_factory=utc_now)

    @property
    def is_empty(self) -> bool:
        return not bool(self.data)


@dataclass(frozen=True, slots=True)
class OrchestrationEvent:
    """A progressive update consumed by the API and, later, the web UI."""

    paper_context_id: str
    source: str
    status: SourceStatus
    payload: SourcePayload | None = None
    error: str | None = None
    error_code: SourceErrorCode | None = None
    retry_after_seconds: int | None = None
    from_cache: bool = False
    stale: bool = False
    occurred_at: datetime = field(default_factory=utc_now)
