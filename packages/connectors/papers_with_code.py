from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from packages.connectors.acl_anthology import appearance_from_acl_doi
from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.domain import (
    ArtifactKind,
    PaperIdentity,
    PublicationAppearance,
    ResearchArtifact,
    SourceErrorCode,
    SourcePayload,
)


class PapersWithCodeConnector:
    """Use Papers with Code as a bounded candidate index, never as sole proof."""

    name = "papers_with_code"
    _cache_revision = 7
    _repository_limit = 3
    _project_page_limit = 2
    _hf_limit = 3

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://paperswithcode.co",
        timeout_seconds: float = 3.0,
        max_response_bytes: int = 2 * 1024 * 1024,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        if max_response_bytes <= 0:
            raise ValueError("max_response_bytes must be greater than zero")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers={
                "Accept": "application/json",
                "User-Agent": "Paperdex/0.1",
            },
            timeout=timeout_seconds,
        )
        self._endpoint = endpoint.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_response_bytes = max_response_bytes

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        if not paper.arxiv_id:
            return SourcePayload(self.name, {}, self._endpoint)
        arxiv_id = self._validated_arxiv_id(paper.arxiv_id)
        encoded_id = quote(arxiv_id, safe="")
        api_path = f"/api/v1/papers/arxiv/{encoded_id}"
        provenance_url = f"{self._endpoint}/paper/{encoded_id}"

        try:
            async with asyncio.timeout(self._timeout_seconds):
                response, body = await self._read_bounded(
                    api_path,
                    params={"include_resources": "true"},
                )
        except TimeoutError:
            raise

        if response.status_code == 404:
            return SourcePayload(self.name, {}, provenance_url)
        raise_for_provider_status(response, self.name)

        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise self._invalid_response("returned malformed JSON") from exc
        if not isinstance(payload, dict):
            raise self._invalid_response("returned an unexpected response")
        if payload.get("arxiv_id") != arxiv_id:
            raise self._invalid_response("returned a different paper ID")

        resources = [
            *self._map_repositories(payload.get("repositories")),
            *self._map_project_pages(payload.get("project_pages")),
            *self._map_hf_resources(payload, ArtifactKind.MODEL, "hf_models"),
            *self._map_hf_resources(payload, ArtifactKind.DATASET, "hf_datasets"),
            *self._map_hf_resources(payload, ArtifactKind.SPACE, "hf_spaces"),
        ]
        appearance = self._map_appearance(payload, provenance_url)
        appearances = (appearance,) if appearance is not None else ()
        hf_counts = {
            "models": self._list_count(payload.get("hf_models")),
            "datasets": self._list_count(payload.get("hf_datasets")),
            "spaces": self._list_count(payload.get("hf_spaces")),
        }
        data: dict[str, Any] = {}
        if resources or appearances or any(hf_counts.values()):
            data = {
                "resources": tuple(resources),
                "appearances": appearances,
                "hf_counts": hf_counts,
                "cache_revision": self._cache_revision,
            }
        return SourcePayload(self.name, data, provenance_url)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _read_bounded(
        self,
        path: str,
        *,
        params: dict[str, str],
    ) -> tuple[httpx.Response, bytes]:
        async with self._client.stream("GET", path, params=params) as response:
            content_length = response.headers.get("content-length")
            if content_length and content_length.isdigit():
                if int(content_length) > self._max_response_bytes:
                    raise self._invalid_response("response exceeded the size limit")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > self._max_response_bytes:
                    raise self._invalid_response("response exceeded the size limit")
                chunks.append(chunk)
            return response, b"".join(chunks)

    def _map_repositories(self, raw: object) -> list[ResearchArtifact]:
        if not isinstance(raw, list):
            return []
        official_items = [
            item
            for item in raw
            if isinstance(item, dict)
            and item.get("is_official") is True
            and self._github_identity(item.get("url")) is not None
        ][: self._repository_limit]
        ambiguous_official_claim = len(official_items) > 1
        resources: list[ResearchArtifact] = []
        for item in official_items:
            parsed = self._github_identity(item.get("url"))
            if parsed is None:
                continue
            provider_id, url = parsed
            synthetic_repository = bool(
                re.fullmatch(r"pwc-\d+/paper-\d+", provider_id, re.IGNORECASE)
            )
            trusted_single_official = (
                not ambiguous_official_claim and not synthetic_repository
            )
            metadata: dict[str, Any] = {
                "source": self.name,
                "is_official_claim": True,
                "verification_state": (
                    "pwc_official" if trusted_single_official else "unverified"
                ),
                "relationship": (
                    "pwc_official_repository"
                    if trusted_single_official
                    else "indexed_repository_candidate"
                ),
                "reason": (
                    "Papers with Code marks multiple repositories official for this paper; an independent cross-check is required"
                    if ambiguous_official_claim
                    else "Papers with Code returned an auto-generated repository placeholder; independent confirmation is required"
                    if synthetic_repository
                    else "Papers with Code lists this as the paper's single official repository"
                ),
                "provider_record_id": str(item.get("id") or provider_id),
            }
            stars = item.get("num_stars")
            if isinstance(stars, int) and not isinstance(stars, bool) and stars >= 0:
                metadata["stars"] = stars
            resources.append(
                ResearchArtifact(ArtifactKind.REPOSITORY, provider_id, url, metadata)
            )
        return resources

    def _map_project_pages(self, raw: object) -> list[ResearchArtifact]:
        if not isinstance(raw, list):
            return []
        resources: list[ResearchArtifact] = []
        for item in raw:
            if len(resources) >= self._project_page_limit:
                break
            if not isinstance(item, dict) or item.get("is_official") is not True:
                continue
            url = item.get("url")
            if not self._is_public_web_url(url):
                continue
            resources.append(
                ResearchArtifact(
                    ArtifactKind.PROJECT_PAGE,
                    str(url),
                    str(url),
                    {
                        "source": self.name,
                        "is_official_claim": True,
                        "verification_state": "index_linked",
                        "relationship": "indexed_project_page_candidate",
                        "reason": "Marked official by the Papers with Code index; this is an index claim, not independent proof",
                        "provider_record_id": str(item.get("id") or url),
                    },
                )
            )
        return resources

    def _map_hf_resources(
        self,
        payload: dict[str, Any],
        kind: ArtifactKind,
        field: str,
    ) -> list[ResearchArtifact]:
        raw = payload.get(field)
        if not isinstance(raw, list):
            return []
        resources: list[ResearchArtifact] = []
        seen: set[str] = set()
        for value in raw:
            parsed = self._hf_identity(value, kind)
            if parsed is None:
                continue
            provider_id, url = parsed
            key = url.casefold().rstrip("/")
            if key in seen:
                continue
            seen.add(key)
            resources.append(
                ResearchArtifact(
                    kind,
                    provider_id,
                    url,
                    {
                        "source": self.name,
                        "is_official_claim": False,
                        "verification_state": "community_artifact",
                        "relationship": "index_selected_hf_artifact",
                        "reason": "Selected by the Papers with Code index as related; this does not prove official ownership",
                        "provider_record_id": provider_id,
                        "relevance_signal": "papers_with_code",
                    },
                )
            )
            if len(resources) >= self._hf_limit:
                break
        return resources

    def _map_appearance(
        self,
        payload: dict[str, Any],
        provenance_url: str,
    ) -> PublicationAppearance | None:
        proceeding = payload.get("proceeding")
        if not isinstance(proceeding, str) or not proceeding.strip():
            return None
        venue = re.sub(r"\s+\d{1,2}\s*$", "", proceeding).strip()
        conference_url = payload.get("conference_url_abs")
        acl_appearance: PublicationAppearance | None = None
        if self._is_public_web_url(conference_url):
            parsed_conference_url = urlparse(str(conference_url))
            if parsed_conference_url.hostname in {"aclanthology.org", "www.aclanthology.org"}:
                record_id = parsed_conference_url.path.strip("/").split("/", 1)[0]
                acl_appearance = appearance_from_acl_doi(
                    f"10.18653/v1/{record_id}"
                )
        if acl_appearance is not None:
            venue = acl_appearance.venue
        presentations = tuple(
            label
            for label in ("Oral", "Spotlight", "Highlight", "Poster")
            if re.search(rf"\b{label}\b", venue, re.IGNORECASE)
        )
        venue = re.sub(
            r"(?:\s*[-·:]?\s*)(?:oral|poster|spotlight|highlight|regular)\s*$",
            "",
            venue,
            flags=re.IGNORECASE,
        ).strip()
        if not venue or self._is_non_venue_label(venue):
            return None
        provider_id = str(payload.get("id") or payload["arxiv_id"])
        venue_id = payload.get("conference_slug") or payload.get("conference_name") or venue
        evidence_url = (
            str(conference_url)
            if self._is_public_web_url(conference_url)
            else provenance_url
        )
        evidence = {
            "provider": self.name,
            "url": evidence_url,
            "provider_record_id": provider_id,
            "verification_state": "index_linked",
        }
        field_evidence = {
            "venue": (evidence,),
            "scope": (evidence,),
        }
        if presentations:
            field_evidence["presentation"] = (evidence,)
        venue_year = re.search(r"\b(20\d{2})\b", venue)
        return PublicationAppearance(
            provider=self.name,
            provider_id=provider_id,
            venue=venue,
            venue_id=(
                acl_appearance.venue_id
                if acl_appearance is not None
                else str(venue_id)
            ),
            presentation_type=" · ".join(presentations) or None,
            track=acl_appearance.track if acl_appearance is not None else None,
            decision=None,
            url=evidence_url,
            venue_scope=(
                acl_appearance.venue_scope
                if acl_appearance is not None
                else "Workshop" if "workshop" in venue.casefold() else "Main conference"
            ),
            presentation_types=presentations,
            publication_status="published",
            field_evidence=field_evidence,
            conference_year=(
                acl_appearance.conference_year
                if acl_appearance is not None
                else int(venue_year.group(1)) if venue_year else None
            ),
        )

    @staticmethod
    def _is_non_venue_label(venue: str) -> bool:
        normalized = " ".join(re.findall(r"[a-z0-9]+", venue.casefold()))
        return bool(
            re.search(r"\b(?:arxiv|preprint|technical report|tech report)\b", normalized)
            or re.fullmatch(r"(?:google|meta|openai|deepmind|microsoft) research(?: 20\d{2})?", normalized)
        )

    @staticmethod
    def _validated_arxiv_id(value: str | None) -> str:
        if not value or not re.fullmatch(r"(?:\d{4}\.\d{4,5}|[a-z-]+/\d{7})(?:v\d+)?", value, re.I):
            raise ValueError("Papers with Code requires a valid confirmed arXiv ID")
        return re.sub(r"v\d+$", "", value, flags=re.I)

    @classmethod
    def _github_identity(cls, value: object) -> tuple[str, str] | None:
        if not cls._is_public_web_url(value):
            return None
        parsed = urlparse(str(value))
        parts = [part for part in parsed.path.split("/") if part]
        if parsed.hostname not in {"github.com", "www.github.com"} or len(parts) < 2:
            return None
        provider_id = f"{parts[0]}/{parts[1].removesuffix('.git')}"
        return provider_id, f"https://github.com/{provider_id}"

    @classmethod
    def _hf_identity(
        cls,
        value: object,
        kind: ArtifactKind,
    ) -> tuple[str, str] | None:
        if not cls._is_public_web_url(value):
            return None
        parsed = urlparse(str(value))
        if parsed.hostname not in {"huggingface.co", "www.huggingface.co"}:
            return None
        parts = [part for part in parsed.path.split("/") if part]
        prefix = {
            ArtifactKind.MODEL: None,
            ArtifactKind.DATASET: "datasets",
            ArtifactKind.SPACE: "spaces",
        }[kind]
        if prefix is not None:
            if len(parts) < 3 or parts[0] != prefix:
                return None
            owner, name = parts[1], parts[2]
            path = f"{prefix}/{owner}/{name}"
        else:
            if len(parts) < 2 or parts[0] in {"datasets", "spaces"}:
                return None
            owner, name = parts[0], parts[1]
            path = f"{owner}/{name}"
        return f"{owner}/{name}", f"https://huggingface.co/{path}"

    @staticmethod
    def _is_public_web_url(value: object) -> bool:
        if not isinstance(value, str):
            return False
        parsed = urlparse(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.netloc)

    @staticmethod
    def _list_count(value: object) -> int:
        return len(value) if isinstance(value, list) else 0

    def _invalid_response(self, detail: str) -> ConnectorRequestError:
        return ConnectorRequestError(
            self.name,
            SourceErrorCode.REQUEST_REJECTED,
            f"{self.name} {detail}",
        )
