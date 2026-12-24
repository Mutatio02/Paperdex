from .arxiv_resolver import ArxivResolver
from .ai_deadlines import AIDeadlinesClient
from .base import ResearchConnector
from .errors import ConnectorRequestError
from .fake import FakeConnector
from .github_repository import GitHubRepositoryConnector
from .conference_program import ConferenceProgramConnector
from .conference_registry import (
    CONFERENCE_BY_KEY,
    CONFERENCE_REFERENCE_CATALOGS,
    CONFERENCE_SUPPORT,
    canonical_openreview_venue,
    conference_key_from_evidence,
    public_conference_support,
)
from .crossref import CrossrefPublicationConnector
from .dblp import DblpConnector
from .hugging_face import HuggingFacePapersConnector
from .hugging_face_conferences import HuggingFaceConferenceConnector
from .journal_catalog import JournalCatalogConnector
from .journal_registry import public_journal_support
from .openreview import OpenReviewConnector
from .openalex import OpenAlexConnector
from .papers_with_code import PapersWithCodeConnector
from .semantic_scholar import SemanticScholarConnector

__all__ = [
    "ArxivResolver",
    "AIDeadlinesClient",
    "ConnectorRequestError",
    "FakeConnector",
    "GitHubRepositoryConnector",
    "ConferenceProgramConnector",
    "CONFERENCE_BY_KEY",
    "CONFERENCE_REFERENCE_CATALOGS",
    "CONFERENCE_SUPPORT",
    "canonical_openreview_venue",
    "conference_key_from_evidence",
    "public_conference_support",
    "CrossrefPublicationConnector",
    "DblpConnector",
    "HuggingFacePapersConnector",
    "HuggingFaceConferenceConnector",
    "JournalCatalogConnector",
    "public_journal_support",
    "OpenReviewConnector",
    "OpenAlexConnector",
    "PapersWithCodeConnector",
    "SemanticScholarConnector",
    "ResearchConnector",
]
