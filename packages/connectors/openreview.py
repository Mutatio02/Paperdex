from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import re
import unicodedata
from typing import Any

import httpx

from packages.connectors.errors import raise_for_provider_status
from packages.connectors.conference_registry import canonical_openreview_venue
from packages.domain import PaperIdentity, PublicationAppearance, SourcePayload


class OpenReviewConnector:
    """Resolve official public OpenReview submissions across API v2 and v1."""

    name = "openreview"
    _cache_revision = 8
    _presentation_types = ("Oral", "Spotlight", "Highlight", "Poster")

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        legacy_client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api2.openreview.net",
        legacy_endpoint: str = "https://api.openreview.net",
        timeout_seconds: float = 5.0,
    ) -> None:
        headers = {"User-Agent": "Paperdex/0.1"}
        self._owns_client = client is None
        self._owns_legacy_client = legacy_client is None and client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers=headers,
            timeout=timeout_seconds,
        )
        # Injected clients share their mock transport for deterministic tests.
        self._legacy_client = legacy_client or (
            self._client
            if client is not None
            else httpx.AsyncClient(
                base_url=legacy_endpoint,
                headers=headers,
                timeout=timeout_seconds,
            )
        )

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        response = await self._search(self._client, paper.title, api_version="v2")
        records = await self._appearances(
            self._client,
            response,
            paper,
            api_version="v2",
        )
        provenance = str(response.request.url)
        api_version = "v2"

        if not records:
            legacy = await self._search(
                self._legacy_client,
                paper.title,
                api_version="v1",
            )
            records = await self._appearances(
                self._legacy_client,
                legacy,
                paper,
                api_version="v1",
            )
            provenance = str(legacy.request.url)
            api_version = "v1"

        appearances = tuple(
            record
            for record in records
            if record.publication_status in {"accepted", "published"}
        )
        return SourcePayload(
            source=self.name,
            data={
                "appearances": appearances,
                "review_records": records,
                "api_version": api_version,
                "cache_revision": self._cache_revision,
            }
            if records
            else {},
            provenance_url=provenance,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
        if self._owns_legacy_client:
            await self._legacy_client.aclose()

    async def _search(
        self,
        client: httpx.AsyncClient,
        title: str,
        *,
        api_version: str,
    ) -> httpx.Response:
        params: dict[str, str | int] = {
            "term": title,
            "type": "exact",
            "content": "title",
            "limit": 10,
        }
        if api_version == "v2":
            params["source"] = "forum"
        response = await client.get("/notes/search", params=params)
        raise_for_provider_status(response, self.name)
        return response

    async def _appearances(
        self,
        client: httpx.AsyncClient,
        response: httpx.Response,
        paper: PaperIdentity,
        *,
        api_version: str,
    ) -> tuple[PublicationAppearance, ...]:
        notes = [
            note
            for note in response.json().get("notes", [])
            if self._is_official_submission(note, paper)
        ][:3]
        hydrated = await asyncio.gather(
            *(self._hydrate_review_details(client, note) for note in notes)
        )
        return tuple(
            appearance
            for note in hydrated
            if (appearance := self._map_appearance(note, api_version=api_version))
            is not None
        )

    async def _hydrate_review_details(
        self,
        client: httpx.AsyncClient,
        note: dict[str, Any],
    ) -> dict[str, Any]:
        details = note.get("details", {})
        if details.get("directReplies") is not None or not note.get("id"):
            return note
        try:
            response = await client.get(
                "/notes",
                params={"id": note["id"], "details": "directReplies"},
            )
            if not response.is_success:
                return note
            matches = response.json().get("notes", [])
            return next(
                (item for item in matches if item.get("id") == note.get("id")),
                note,
            )
        except (httpx.HTTPError, ValueError):
            return note

    @classmethod
    def _is_official_submission(
        cls,
        note: dict[str, Any],
        paper: PaperIdentity,
    ) -> bool:
        content = note.get("content", {})
        returned_title = cls._value(content, "title")
        if not returned_title or cls._title_key(returned_title) != cls._title_key(paper.title):
            return False

        returned_arxiv = cls._first_value(content, "arxiv_id", "arxiv", "arxivid")
        if paper.arxiv_id and returned_arxiv:
            normalized = returned_arxiv.casefold().removeprefix("arxiv:").strip()
            if normalized != paper.arxiv_id.casefold():
                return False
        returned_doi = cls._first_value(content, "doi", "DOI")
        if paper.doi and returned_doi and cls._doi_key(returned_doi) != cls._doi_key(paper.doi):
            return False

        venue_id = cls._value(content, "venueid") or cls._value(content, "venue_id")
        if not venue_id or venue_id.casefold().startswith("dblp.org/"):
            return False
        invitations = note.get("invitations", [])
        if isinstance(invitations, str):
            invitations = [invitations]
        invitation = note.get("invitation")
        if isinstance(invitation, str):
            invitations = [*invitations, invitation]
        markers = ("/-/Submission", "/-/Blind_Submission", "/-/Full_Submission")
        return any(any(marker in value for marker in markers) for value in invitations)

    @classmethod
    def _map_appearance(
        cls,
        note: dict[str, Any],
        *,
        api_version: str,
    ) -> PublicationAppearance | None:
        content = note.get("content", {})
        note_id = note.get("id")
        venue = cls._value(content, "venue")
        venue_id = cls._value(content, "venueid") or cls._value(content, "venue_id")
        if not note_id or not venue or not venue_id:
            return None
        year_match = re.search(r"\b(20\d{2})\b", venue_id)
        if year_match and not re.search(r"\b20\d{2}\b", venue):
            venue = f"{venue} {year_match.group(1)}"

        status_venue = venue
        explicit = cls._value(content, "presentation_type")
        presentations = tuple(
            kind
            for kind in cls._presentation_types
            if (explicit and kind.casefold() in explicit.casefold())
            or re.search(rf"\b{kind}\b", venue, re.IGNORECASE)
        )
        venue = cls._normalize_venue_label(venue)
        venue = canonical_openreview_venue(venue, venue_id)
        decision = cls._value(content, "decision")
        publication_status = cls._publication_status(status_venue, venue_id, decision)
        review_count = cls._public_review_count(note)
        forum_url = f"https://openreview.net/forum?id={note_id}"
        evidence = {
            "provider": cls.name,
            "url": forum_url,
            "provider_record_id": str(note_id),
            "verification_state": "official_record",
        }
        scope = cls._venue_scope(venue, venue_id)
        publication_year = int(year_match.group(1)) if year_match else None
        if publication_year is None and scope == "Journal":
            published_at = note.get("pdate")
            if isinstance(published_at, (int, float)) and not isinstance(published_at, bool):
                publication_year = datetime.fromtimestamp(
                    published_at / 1000,
                    tz=timezone.utc,
                ).year
        field_evidence = {
            "venue": (evidence,),
            "scope": (evidence,),
            "review": (evidence,),
        }
        track = cls._value(content, "track")
        if track:
            field_evidence["track"] = (evidence,)
        if presentations:
            field_evidence["presentation"] = (evidence,)

        return PublicationAppearance(
            provider=cls.name,
            provider_id=str(note_id),
            venue=venue,
            venue_id=venue_id,
            presentation_type=" · ".join(presentations) or None,
            track=track,
            decision=decision,
            url=forum_url,
            venue_scope=scope,
            presentation_types=presentations,
            publication_status=publication_status,
            review_availability=(
                "public_reviews_available" if review_count else "public_record_available"
            ),
            public_review_count=review_count,
            field_evidence=field_evidence,
            conference_year=publication_year,
        )

    @staticmethod
    def _normalize_venue_label(venue: str) -> str:
        """Keep presentation and acceptance labels out of the Venue field."""
        normalized = re.sub(
            r"(?:\s*[-·:]?\s*)(?:oral|poster|spotlight|highlight|regular)\s*$",
            "",
            venue,
            flags=re.IGNORECASE,
        ).strip()
        return re.sub(
            r"^(?:accepted|published)\s+(?:by|at|to)\s+",
            "",
            normalized,
            flags=re.IGNORECASE,
        ).strip()

    @staticmethod
    def _venue_scope(venue: str, venue_id: str) -> str:
        evidence = f"{venue} {venue_id}".casefold()
        if "workshop" in evidence:
            return "Workshop"
        if any(
            marker in evidence
            for marker in (
                "tmlr",
                "transactions on machine learning research",
                "journal",
            )
        ):
            return "Journal"
        return "Main conference"

    @staticmethod
    def _publication_status(
        venue: str,
        venue_id: str,
        decision: str | None,
    ) -> str | None:
        evidence = f"{venue} {venue_id} {decision or ''}".casefold()
        if any(marker in evidence for marker in ("rejected", "withdrawn", "desk_reject")):
            return "rejected"
        if any(marker in evidence for marker in ("submitted to", "under review")):
            return "under_review"
        if any(
            marker in evidence
            for marker in ("accept", "oral", "spotlight", "highlight", "poster", "regular")
        ):
            return "accepted"
        if "/conference" in venue_id.casefold() or "/workshop" in venue_id.casefold():
            return "accepted"
        return None

    @staticmethod
    def _public_review_count(note: dict[str, Any]) -> int:
        details = note.get("details", {})
        replies = details.get("directReplies") or details.get("replies") or []
        count = 0
        for reply in replies:
            invitations = reply.get("invitations", [])
            if isinstance(invitations, str):
                invitations = [invitations]
            if any("Official_Review" in invitation for invitation in invitations):
                count += 1
        return count

    @staticmethod
    def _title_key(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value).casefold()
        return " ".join(
            "".join(
                character if character.isalnum() else " "
                for character in normalized
            ).split()
        )

    @staticmethod
    def _doi_key(value: str) -> str:
        return value.casefold().removeprefix("https://doi.org/").removeprefix("doi:").strip()

    @classmethod
    def _first_value(cls, content: dict[str, Any], *fields: str) -> str | None:
        return next((value for field in fields if (value := cls._value(content, field))), None)

    @staticmethod
    def _value(content: dict[str, Any], field: str) -> str | None:
        raw = content.get(field)
        if isinstance(raw, dict):
            raw = raw.get("value")
        return raw if isinstance(raw, str) and raw else None
