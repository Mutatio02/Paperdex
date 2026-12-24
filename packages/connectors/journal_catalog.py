from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote

import httpx

from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.connectors.journal_registry import journal_key_from_evidence, journal_name
from packages.domain import PaperIdentity, PublicationAppearance, SourceErrorCode, SourcePayload


class JournalCatalogConnector:
    """Look up only the two journal venues enabled by the product policy."""

    name = "journal_catalog"
    _cache_revision = 4

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.crossref.org",
        timeout_seconds: float = 10.0,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=timeout_seconds,
        )

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        try:
            doi = self._doi(paper.doi)
            if doi:
                response = await self._client.get(f"/works/{quote(doi, safe='')}")
            else:
                response = await self._client.get(
                    "/works",
                    params={
                        "query.title": paper.title,
                        "rows": "10",
                        "select": "DOI,title,container-title,published,published-print,published-online,issued,type,URL",
                    },
                )
            raise_for_provider_status(response, self.name)
            payload = response.json()
        except ConnectorRequestError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise ConnectorRequestError(
                self.name,
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "journal metadata is temporarily unavailable",
            ) from exc

        appearances: list[PublicationAppearance] = []
        seen: set[tuple[str, str]] = set()
        for item in self._items(payload):
            titles = item.get("title")
            title = titles[0] if isinstance(titles, list) and titles else None
            if not self._same_title(title, paper.title):
                continue
            containers = item.get("container-title")
            venue = containers[0] if isinstance(containers, list) and containers else None
            doi = item.get("DOI")
            year = self._published_year(item)
            journal_key = journal_key_from_evidence(venue)
            if not (
                journal_key
                and isinstance(doi, str)
                and doi
                and isinstance(year, int)
            ):
                continue
            identity = (journal_key, str(year))
            if identity in seen:
                continue
            seen.add(identity)
            record_url = f"https://doi.org/{doi}"
            evidence = {
                "provider": self.name,
                "url": record_url,
                "provider_record_id": doi,
                "verification_state": "journal_index",
            }
            appearances.append(PublicationAppearance(
                provider=self.name,
                provider_id=doi,
                venue=f"{journal_name(journal_key)} {year}",
                venue_id=journal_key,
                presentation_type=None,
                track=None,
                decision=None,
                url=record_url,
                venue_scope="Journal",
                publication_status="published",
                conference_year=year,
                field_evidence={"venue": (evidence,), "scope": (evidence,)},
            ))

        return SourcePayload(
            self.name,
            {
                "appearances": tuple(appearances),
                "supported_journals": ("TMLR", "TPAMI"),
                "cache_revision": self._cache_revision,
                "query_scope": "exact_title_supported_journals",
            } if appearances else {},
            str(response.request.url),
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @staticmethod
    def _items(payload: dict[str, Any]) -> tuple[dict[str, Any], ...]:
        message = payload.get("message", {})
        if isinstance(message, dict) and isinstance(message.get("DOI"), str):
            return (message,)
        raw = message.get("items", []) if isinstance(message, dict) else []
        if not isinstance(raw, list):
            return ()
        return tuple(item for item in raw if isinstance(item, dict))

    @staticmethod
    def _published_year(item: dict[str, Any]) -> int | None:
        for field in ("published", "published-print", "published-online", "issued"):
            value = item.get(field)
            parts = value.get("date-parts") if isinstance(value, dict) else None
            if (
                isinstance(parts, list)
                and parts
                and isinstance(parts[0], list)
                and parts[0]
                and isinstance(parts[0][0], int)
                and 2000 <= parts[0][0] <= 2100
            ):
                return parts[0][0]
        return None

    @staticmethod
    def _doi(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value.strip(), flags=re.IGNORECASE)
        return normalized if re.fullmatch(r"10\.\d{4,9}/\S+", normalized) else None

    @classmethod
    def _same_title(cls, left: object, right: str) -> bool:
        if not isinstance(left, str):
            return False
        left_normalized = cls._normalize(left)
        right_normalized = cls._normalize(right)
        if left_normalized == right_normalized:
            return True
        left_tokens = set(left_normalized.split())
        right_tokens = set(right_normalized.split())
        union = left_tokens | right_tokens
        token_overlap = len(left_tokens & right_tokens) / len(union) if union else 0.0
        return (
            min(len(left_normalized), len(right_normalized)) >= 16
            and token_overlap >= 0.6
            and SequenceMatcher(None, left_normalized, right_normalized).ratio() >= 0.86
        )

    @staticmethod
    def _normalize(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value).casefold()
        return " ".join(re.findall(r"[a-z0-9]+", normalized))
