from __future__ import annotations

from datetime import datetime
from typing import Any

from packages.domain import (
    ArtifactKind,
    CitationSnapshot,
    PublicationAppearance,
    ResearchArtifact,
    SourcePayload,
)


def encode_payload(payload: SourcePayload) -> dict[str, Any]:
    return {
        "source": payload.source,
        "data": _encode(payload.data),
        "provenance_url": payload.provenance_url,
        "fetched_at": payload.fetched_at.isoformat(),
    }


def decode_payload(value: dict[str, Any]) -> SourcePayload:
    return SourcePayload(
        source=value["source"],
        data=_decode(value["data"]),
        provenance_url=value["provenance_url"],
        fetched_at=datetime.fromisoformat(value["fetched_at"]),
    )


def _encode(value: Any) -> Any:
    if isinstance(value, ResearchArtifact):
        return {
            "__type__": "ResearchArtifact",
            "kind": value.kind.value,
            "provider_id": value.provider_id,
            "url": value.url,
            "metadata": _encode(value.metadata),
        }
    if isinstance(value, CitationSnapshot):
        return {
            "__type__": "CitationSnapshot",
            "semantic_scholar_id": value.semantic_scholar_id,
            "citation_count": value.citation_count,
            "reference_count": value.reference_count,
            "influential_citation_count": value.influential_citation_count,
            "url": value.url,
        }
    if isinstance(value, PublicationAppearance):
        return {
            "__type__": "PublicationAppearance",
            "provider": value.provider,
            "provider_id": value.provider_id,
            "venue": value.venue,
            "venue_id": value.venue_id,
            "presentation_type": value.presentation_type,
            "track": value.track,
            "decision": value.decision,
            "url": value.url,
            "venue_scope": value.venue_scope,
            "presentation_types": _encode(value.presentation_types),
            "publication_status": value.publication_status,
            "review_availability": value.review_availability,
            "public_review_count": value.public_review_count,
            "field_evidence": _encode(value.field_evidence),
            "conference_year": value.conference_year,
        }
    if isinstance(value, datetime):
        return {"__type__": "datetime", "value": value.isoformat()}
    if isinstance(value, tuple):
        return {"__type__": "tuple", "items": [_encode(item) for item in value]}
    if isinstance(value, list):
        return [_encode(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _encode(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"unsupported cache value: {type(value).__name__}")


def _decode(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode(item) for item in value]
    if not isinstance(value, dict):
        return value
    value_type = value.get("__type__")
    if value_type == "ResearchArtifact":
        return ResearchArtifact(
            kind=ArtifactKind(value["kind"]),
            provider_id=value["provider_id"],
            url=value["url"],
            metadata=_decode(value["metadata"]),
        )
    if value_type == "CitationSnapshot":
        return CitationSnapshot(
            semantic_scholar_id=value["semantic_scholar_id"],
            citation_count=value["citation_count"],
            reference_count=value["reference_count"],
            influential_citation_count=value["influential_citation_count"],
            url=value["url"],
        )
    if value_type == "PublicationAppearance":
        # Cache rows written before provider-neutral appearances used an
        # OpenReview-specific identifier. Decode them without discarding the
        # rest of the workspace cache; CacheCoordinator will refresh the old
        # OpenReview payload revision in the background.
        provider = value.get("provider") or "openreview"
        provider_id = value.get("provider_id") or value.get("openreview_id")
        return PublicationAppearance(
            provider=provider,
            provider_id=provider_id,
            venue=value["venue"],
            venue_id=value["venue_id"],
            presentation_type=value["presentation_type"],
            track=value["track"],
            decision=value["decision"],
            url=value["url"],
            venue_scope=value.get("venue_scope"),
            presentation_types=tuple(_decode(value.get("presentation_types", ()))),
            publication_status=value.get("publication_status"),
            review_availability=value.get("review_availability"),
            public_review_count=value.get("public_review_count"),
            field_evidence=_decode(value.get("field_evidence", {})),
            conference_year=value.get("conference_year"),
        )
    if value_type == "datetime":
        return datetime.fromisoformat(value["value"])
    if value_type == "tuple":
        return tuple(_decode(item) for item in value["items"])
    return {key: _decode(item) for key, item in value.items()}
