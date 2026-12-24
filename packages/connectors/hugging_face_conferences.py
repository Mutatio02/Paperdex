from __future__ import annotations

import json
import re
import unicodedata
from typing import Any
from urllib.parse import urlparse

import httpx

from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.domain import PaperIdentity, PublicationAppearance, SourceErrorCode, SourcePayload


SUPPORTED_HF_CONFERENCES = frozenset({
    "3DV",
    "AAAI",
    "ACL",
    "COLM",
    "CVPR",
    "ECCV",
    "EMNLP",
    "ICCV",
    "ICLR",
    "ICML",
    "ICRA",
    "NAACL",
    "NeurIPS",
    "WACV",
})


_PRESENTATION_LABELS = {
    "poster": "Poster",
    "spotlight": "Spotlight",
    "oral": "Oral",
    "highlight": "Highlight",
    "notable-top-25%": "Notable Top 25%",
    "notable top 25%": "Notable Top 25%",
    "notable-top-5%": "Notable Top 5%",
    "notable top 5%": "Notable Top 5%",
    "talk": "Talk",
}


class HuggingFaceConferenceConnector:
    """Fetch conference metadata for one confirmed arXiv paper.

    The connector uses the hosted ``ai-conferences/all-papers`` dataset as a
    live, paper-level index. It never downloads or mirrors the full corpus.
    """

    name = "conference_catalog"
    _cache_revision = 2
    dataset_id = "ai-conferences/all-papers"
    dataset_url = "https://huggingface.co/datasets/ai-conferences/all-papers"

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://ai-conferences-conference-paper-search.hf.space",
        timeout_seconds: float = 5.0,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=timeout_seconds,
        )

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        arxiv_id = paper.arxiv_id.split("v", 1)[0] if paper.arxiv_id else None
        try:
            queued = await self._client.post(
                "/gradio_api/call/search",
                json={
                    "data": [
                        paper.title,
                        "keyword",
                        sorted(SUPPORTED_HF_CONFERENCES),
                        None,
                        None,
                        None,
                        "relevance",
                        20,
                    ],
                },
            )
            raise_for_provider_status(queued, self.name)
            event_id = queued.json().get("event_id")
            if not isinstance(event_id, str) or not event_id:
                raise ValueError("conference search did not return an event ID")
            response = await self._client.get(f"/gradio_api/call/search/{event_id}")
            raise_for_provider_status(response, self.name)
            payload = self._completed_event(response.text)
        except ConnectorRequestError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise ConnectorRequestError(
                self.name,
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "conference metadata is temporarily unavailable",
            ) from exc

        records = self._records(payload)
        appearances: list[PublicationAppearance] = []
        metadata: list[dict[str, object]] = []
        seen: set[tuple[str, int]] = set()
        for record in records:
            record_title = self._clean_text(record.get("title"))
            identity_matches = (
                self._arxiv_id(record.get("arxiv_id")) == arxiv_id
                if arxiv_id
                else bool(record_title)
                and self._normalize_title(record_title) == self._normalize_title(paper.title)
            )
            if not identity_matches:
                continue
            conference = record.get("conference")
            year = record.get("year")
            if conference not in SUPPORTED_HF_CONFERENCES or not self._valid_year(year):
                continue
            key = (conference, year)
            if key in seen:
                continue
            seen.add(key)

            presentation = self._presentation_label(record.get("type"))
            award = self._clean_text(record.get("award"))
            primary_area = self._clean_text(record.get("primary_area"))
            paper_url = self._public_url(record.get("paper_url")) or self.dataset_url
            evidence = {
                "provider": self.name,
                "url": self.dataset_url,
                "verification_state": "conference_catalog_index",
            }
            field_evidence = {"venue": (evidence,)}
            if presentation:
                field_evidence["presentation"] = (evidence,)
            appearances.append(
                PublicationAppearance(
                    provider=self.name,
                    provider_id=str(
                        record.get("paper_id")
                        or f"{conference}-{year}-{arxiv_id or self._normalize_title(paper.title)}"
                    ),
                    venue=f"{conference} {year}",
                    venue_id=f"hf:ai-conferences:{conference}:{year}",
                    presentation_type=presentation,
                    presentation_types=(presentation,) if presentation else (),
                    track=None,
                    decision="Accept",
                    url=paper_url,
                    venue_scope="Main conference",
                    publication_status="published",
                    field_evidence=field_evidence,
                    conference_year=year,
                )
            )
            metadata.append({
                "conference": conference,
                "year": year,
                "presentation_type": presentation,
                "award": award,
                # Primary area is a research category, not a conference track.
                "primary_area": primary_area,
                "paper_url": paper_url,
                "source": self.name,
            })

        data: dict[str, Any] = {}
        if appearances:
            data = {
                "appearances": tuple(appearances),
                "conference_metadata": tuple(metadata),
                "cache_revision": self._cache_revision,
                "query_scope": (
                    "bounded_title_search_arxiv_verified"
                    if arxiv_id
                    else "bounded_exact_title_search"
                ),
            }
        return SourcePayload(self.name, data, self.dataset_url)

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @staticmethod
    def _completed_event(content: str) -> object:
        event = ""
        for line in content.splitlines():
            if line.startswith("event:"):
                event = line.partition(":")[2].strip()
            elif event == "complete" and line.startswith("data:"):
                return json.loads(line.partition(":")[2].strip())
        raise ValueError("conference search did not return a completed result")

    @staticmethod
    def _records(payload: object) -> tuple[dict[str, Any], ...]:
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            raise ValueError("Hugging Face conference search returned an invalid response")
        results = payload[0].get("results")
        if not isinstance(results, list):
            raise ValueError("Hugging Face conference search returned invalid results")
        return tuple(record for record in results if isinstance(record, dict))

    @staticmethod
    def _arxiv_id(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        match = re.search(
            r"(?:arxiv:|arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5})(?:v\d+)?",
            value,
            re.IGNORECASE,
        )
        return match.group(1) if match else None

    @staticmethod
    def _valid_year(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and 2013 <= value <= 2100

    @staticmethod
    def _clean_text(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        clean = " ".join(value.split())
        return clean or None

    @staticmethod
    def _normalize_title(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value)
        return " ".join(re.findall(r"[a-z0-9]+", normalized.casefold()))

    @classmethod
    def _presentation_label(cls, value: object) -> str | None:
        clean = cls._clean_text(value)
        return _PRESENTATION_LABELS.get(clean.casefold()) if clean else None

    @staticmethod
    def _public_url(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        parsed = urlparse(value)
        return value if parsed.scheme in {"http", "https"} and parsed.netloc else None
