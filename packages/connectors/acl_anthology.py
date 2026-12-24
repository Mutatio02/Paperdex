from __future__ import annotations

import re

from packages.domain import PublicationAppearance


_ACL_DOI_PATTERN = re.compile(
    r"(?:https?://doi\.org/)?10\.18653/v1/(?P<record>[a-z0-9.-]+)",
    re.IGNORECASE,
)
_ACL_RECORD_PATTERN = re.compile(
    r"^(?P<year>\d{4})\.(?P<venue>[a-z]+)-(?P<volume>[a-z0-9-]+)\.(?P<number>\d+)$",
    re.IGNORECASE,
)
_LEGACY_EMNLP_PATTERN = re.compile(r"^d(?P<year>1[7-9])-(?P<number>\d{4})$")
_LEGACY_ACL_PATTERN = re.compile(r"^p(?P<year>1[7-9])-(?P<number>\d{4})$")


def appearance_from_acl_doi(doi: object) -> PublicationAppearance | None:
    """Map an ACL Anthology DOI to conservative, official venue metadata.

    The DOI is already an exact publication identifier, so this avoids a
    second title search. Only volumes whose meaning is stable are enriched;
    unknown volumes keep the official venue but do not guess scope or track.
    """
    if not isinstance(doi, str):
        return None
    doi_match = _ACL_DOI_PATTERN.search(doi.strip())
    if doi_match is None:
        return None
    record_id = doi_match.group("record").lower()
    record_match = _ACL_RECORD_PATTERN.fullmatch(record_id)
    legacy_emnlp = _LEGACY_EMNLP_PATTERN.fullmatch(record_id)
    legacy_acl = _LEGACY_ACL_PATTERN.fullmatch(record_id)
    if record_match is None and legacy_emnlp is None and legacy_acl is None:
        return None

    if legacy_emnlp is not None or legacy_acl is not None:
        legacy_match = legacy_emnlp or legacy_acl
        assert legacy_match is not None
        series = "emnlp" if legacy_emnlp is not None else "acl"
        year = f"20{legacy_match.group('year')}"
        volume = "legacy"
    else:
        assert record_match is not None
        record_venue = record_match.group("venue").lower()
        volume = record_match.group("volume").lower()
        if record_venue in {"acl", "emnlp"}:
            series = record_venue
        elif record_venue == "findings" and volume in {"acl", "emnlp"}:
            series = volume
            volume = "findings"
        else:
            return None
        year = record_match.group("year")

    venue_label = "ACL" if series == "acl" else "EMNLP"
    venue = f"{venue_label} {year}"
    scope: str | None = None
    track: str | None = None
    if volume == "findings":
        venue = f"Findings of {venue_label} {year}"
        track = "Findings"
    elif volume in {"main", "long", "short"}:
        scope = "Main Conference"
        if volume == "long":
            track = "Long Papers"
        elif volume == "short":
            track = "Short Papers"
    elif volume in {"demo", "demos"}:
        scope = "Main Conference"
        track = "System Demonstrations"
    elif volume == "industry":
        scope = "Main Conference"
        track = "Industry Track"
    elif volume in {"srw", "student"}:
        scope = "Workshop"
        track = "Student Research Workshop"

    url = f"https://aclanthology.org/{record_id}/"
    evidence = {
        "provider": "acl_anthology",
        "url": url,
        "provider_record_id": record_id,
        "verification_state": "verified",
    }
    field_evidence = {
        "venue": (evidence,),
        "scope": (evidence,),
    }
    if track:
        field_evidence["track"] = (evidence,)

    return PublicationAppearance(
        provider="acl_anthology",
        provider_id=record_id,
        venue=venue,
        venue_id=f"{series}-{year}",
        presentation_type=None,
        track=track,
        decision=None,
        url=url,
        venue_scope=scope,
        publication_status="published",
        field_evidence=field_evidence,
        conference_year=int(year),
    )
