from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx

from packages.connectors.acl_anthology import appearance_from_acl_doi
from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.domain import PaperIdentity, PublicationAppearance, SourceErrorCode, SourcePayload
from packages.domain.title_matching import title_match_rank


class OpenAlexConnector:
    """Resolve publication type and venue only when primary venue sources are empty."""

    name = "openalex"
    _cache_revision = 7

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.openalex.org",
        timeout_seconds: float = 6.0,
        api_key: str | None = None,
        semantic_min_interval_seconds: float = 1.05,
        semantic_retry_delay_seconds: float = 1.1,
    ) -> None:
        if semantic_min_interval_seconds < 0 or semantic_retry_delay_seconds < 0:
            raise ValueError("OpenAlex timing values must be non-negative")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=timeout_seconds,
        )
        self._api_key = api_key
        self._semantic_request_lock = asyncio.Lock()
        self._next_semantic_request_at = 0.0
        self._semantic_min_interval_seconds = semantic_min_interval_seconds
        self._semantic_retry_delay_seconds = semantic_retry_delay_seconds
        self._autocomplete_cache: dict[tuple[str, int], tuple[float, tuple[dict[str, object], ...]]] = {}
        self._work_cache: dict[str, tuple[float, dict[str, object]]] = {}

    async def autocomplete(
        self,
        query: str,
        *,
        limit: int = 6,
    ) -> tuple[dict[str, object], ...]:
        normalized = self._compact_model_name(" ".join(query.split()))
        if len(normalized) < 3:
            return ()
        cache_key = (normalized.casefold(), limit)
        cached = self._autocomplete_cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            response = await self._client.get(
                "/autocomplete/works",
                params=self._params(q=normalized),
            )
            raise_for_provider_status(response, self.name)
            raw_results = response.json().get("results", [])
        except ConnectorRequestError:
            raise
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise ConnectorRequestError(
                self.name,
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "paper suggestions are temporarily unavailable",
            ) from exc

        suggestions: list[dict[str, object]] = []
        seen: set[str] = set()
        for item in raw_results if isinstance(raw_results, list) else []:
            if not isinstance(item, dict) or item.get("entity_type") != "work":
                continue
            title = item.get("display_name")
            if not isinstance(title, str) or len(title.strip()) < 3:
                continue
            title_key = self._normalize(title)
            if title_key in seen:
                continue
            seen.add(title_key)
            suggestions.append(
                {
                    "openalex_id": item.get("id") if isinstance(item.get("id"), str) else None,
                    "title": " ".join(title.split()),
                    "hint": item.get("hint") if isinstance(item.get("hint"), str) else "",
                    "citation_count": self._non_negative_count(item.get("cited_by_count")),
                    "external_id": item.get("external_id") if isinstance(item.get("external_id"), str) else None,
                    "arxiv_id": self._arxiv_id(item.get("external_id")),
                    "publication_date": None,
                }
            )
        suggestions = sorted(
            (item for item in suggestions if title_match_rank(normalized, str(item["title"]))),
            key=lambda item: title_match_rank(normalized, str(item["title"])),
            reverse=True,
        )[:limit]
        work_ids = [
            work_id.rsplit("/", 1)[-1]
            for suggestion in suggestions
            if (work_id := suggestion["openalex_id"])
            and re.fullmatch(r"https://openalex\.org/W\d+", work_id)
        ]
        if work_ids:
            try:
                details = await self._client.get(
                    "/works",
                    params=self._params(
                        filter=f"openalex:{'|'.join(work_ids)}",
                        select=(
                            "id,publication_date,ids,doi,type,authorships,"
                            "abstract_inverted_index,locations,primary_location"
                        ),
                        per_page=len(work_ids),
                    ),
                )
                raise_for_provider_status(details, self.name)
                records = {
                    item["id"]: item
                    for item in details.json().get("results", [])
                    if isinstance(item, dict) and isinstance(item.get("id"), str)
                }
                for suggestion in suggestions:
                    record = records.get(suggestion["openalex_id"])
                    if not record:
                        continue
                    suggestion["publication_date"] = record.get("publication_date")
                    suggestion["arxiv_id"] = (
                        self._arxiv_id_from_work(record)
                        or suggestion["arxiv_id"]
                    )
                    suggestion["doi"] = self._doi(record.get("doi"))
                    suggestion["authors"] = tuple(
                        authorship["author"]["display_name"]
                        for authorship in record.get("authorships", [])
                        if isinstance(authorship, dict)
                        and isinstance(authorship.get("author"), dict)
                        and isinstance(authorship["author"].get("display_name"), str)
                    )
                    suggestion["abstract"] = self._abstract(
                        record.get("abstract_inverted_index")
                    )
                    primary = record.get("primary_location")
                    primary = primary if isinstance(primary, dict) else {}
                    source = primary.get("source")
                    source = source if isinstance(source, dict) else {}
                    suggestion["venue"] = (
                        source.get("display_name")
                        if isinstance(source.get("display_name"), str)
                        else None
                    )
                    suggestion["record_url"] = (
                        primary.get("landing_page_url")
                        if isinstance(primary.get("landing_page_url"), str)
                        else suggestion["openalex_id"]
                    )
                    suggestion["pdf_url"] = self._best_pdf_url(record)
                    suggestion["work_type"] = record.get("type")
            except (ConnectorRequestError, httpx.HTTPError, ValueError, TypeError):
                # Keep title suggestions usable when optional date enrichment fails.
                pass
        result = tuple(suggestions)
        if len(self._autocomplete_cache) >= 100:
            self._autocomplete_cache.clear()
        self._autocomplete_cache[cache_key] = (time.monotonic() + 10 * 60, result)
        return result

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        payload, provenance_url = await self._resolve_work(paper)
        if payload is None:
            return SourcePayload(self.name, {}, provenance_url)
        work_id = payload.get("id")
        work_type = payload.get("type")
        primary_location = payload.get("primary_location") or {}
        source = primary_location.get("source") or {}
        venue = source.get("display_name")
        landing_page = primary_location.get("landing_page_url")
        doi = payload.get("doi")

        acl_appearance = appearance_from_acl_doi(doi)
        indexed_appearance = acl_appearance or self._appearance_from_indexed_doi(payload)
        appearances: tuple[PublicationAppearance, ...] = (
            (indexed_appearance,) if indexed_appearance is not None else ()
        )
        if not appearances and (
            isinstance(work_id, str)
            and isinstance(venue, str)
            and venue
            and "arxiv" not in venue.casefold()
            and work_type not in {"preprint", "report"}
        ):
            appearances = (
                PublicationAppearance(
                    provider=self.name,
                    provider_id=work_id.rsplit("/", 1)[-1],
                    # Do not append OpenAlex's work publication_year here.
                    # For arXiv-first papers it can be the preprint year, not
                    # the conference edition year. DOI/program/OpenReview
                    # evidence supplies an explicit conference year elsewhere.
                    venue=venue,
                    venue_id=str(source.get("id") or venue),
                    presentation_type=None,
                    track=None,
                    decision=None,
                    url=(
                        landing_page
                        if isinstance(landing_page, str) and landing_page.startswith("http")
                        else work_id
                    ),
                    venue_scope=(
                        "Workshop" if "workshop" in venue.casefold() else None
                    ),
                    publication_status="published",
                ),
            )

        publication_status = (
            "technical_report"
            if work_type == "report"
            else "preprint"
            if work_type == "preprint"
            else "published"
            if appearances
            else None
        )
        data = {
            "work_type": work_type,
            "publication_status": publication_status,
            "doi": doi,
            "appearances": appearances,
            "citation_fallback": {
                "provider": self.name,
                "citation_count": max(0, int(payload.get("cited_by_count") or 0)),
                "url": work_id if isinstance(work_id, str) else "https://openalex.org",
            },
            "cache_revision": self._cache_revision,
        }
        return SourcePayload(
            self.name,
            data,
            work_id if isinstance(work_id, str) else "https://openalex.org",
        )

    async def fetch_citations(
        self,
        paper: PaperIdentity,
        *,
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Return works that cite the confirmed OpenAlex work."""
        if offset < 0:
            raise ValueError("offset must be non-negative")
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        work, _ = await self._resolve_work(paper)
        if work is None or not isinstance(work.get("id"), str):
            return {"provider": self.name, "offset": offset, "next": None, "citations": ()}

        work_id = str(work["id"]).rsplit("/", 1)[-1]
        page_size = 100
        page = offset // page_size + 1
        page_start = offset % page_size
        response = await self._client.get(
            "/works",
            params=self._params(
                filter=f"cites:{work_id}",
                # The first page should help a researcher orient themselves,
                # rather than being dominated by the newest zero-citation works.
                sort="cited_by_count:desc",
                page=str(page),
                per_page=str(page_size),
                select="id,title,authorships,publication_year,primary_location,cited_by_count,doi",
            ),
        )
        raise_for_provider_status(response, self.name)
        payload = response.json()
        mapped_items = tuple(
            mapped
            for item in payload.get("results", [])
            if (mapped := self._map_citation(item)) is not None
        )
        items = mapped_items[page_start:page_start + limit]
        total = self._non_negative_count((payload.get("meta") or {}).get("count"))
        consumed = offset + len(items)
        raw_count = len(payload.get("results", []))
        if len(items) == limit and consumed < total:
            next_offset: int | None = consumed
        elif raw_count == page_size and page * page_size < total:
            # Invalid or incomplete OpenAlex records can be filtered out.
            # Advance to the next provider page instead of repeating the
            # current page at the shorter mapped offset.
            next_offset = page * page_size
        else:
            next_offset = None
        return {
            "provider": self.name,
            "offset": offset,
            "total": total,
            "next": next_offset,
            "citations": items,
        }

    async def fetch_related(
        self,
        paper: PaperIdentity,
        *,
        limit: int = 5,
        abstract: str | None = None,
    ) -> dict[str, Any]:
        """Return semantic neighbors without adding work to initial orchestration."""
        if not 1 <= limit <= 30:
            raise ValueError("limit must be between 1 and 30")
        semantic_query = " ".join((abstract or paper.title).split())[:2000]
        title_query = " ".join(paper.title.split())[:2000]
        queries = [semantic_query]
        if semantic_query.casefold() != title_query.casefold():
            queries.append(title_query)
        for query in queries:
            response = await self._get_semantic(
                "/works",
                params=self._params(
                    **{"search.semantic": query},
                    # The workspace only accepts related works with an arXiv ID
                    # so every result can open inside Paperdex. Ask OpenAlex
                    # for a wider ranked pool, then keep at most ``limit``.
                    per_page="50",
                    select="id,title,authorships,publication_year,primary_location,locations,cited_by_count,doi,ids",
                ),
            )
            try:
                raise_for_provider_status(response, self.name)
            except ConnectorRequestError as exc:
                # Long abstract queries can exceed an upstream request/parser
                # boundary after URL encoding even when they satisfy the
                # documented 2,000-character semantic-search limit. Preserve
                # OpenAlex recall with the paper title instead of marking the
                # whole provider unavailable. A rejected title query still
                # propagates through the normal provider error path.
                if (
                    exc.code == SourceErrorCode.REQUEST_REJECTED
                    and query.casefold() != title_query.casefold()
                ):
                    continue
                raise
            related_items: list[dict[str, Any]] = []
            seen_arxiv_ids: set[str] = set()
            for item in response.json().get("results", []):
                if not isinstance(item, dict) or self._same_title(item.get("title"), paper.title):
                    continue
                mapped = self._map_citation(item)
                arxiv_id = mapped.get("arxiv_id") if mapped else None
                if not arxiv_id or arxiv_id in seen_arxiv_ids:
                    continue
                seen_arxiv_ids.add(arxiv_id)
                related_items.append(mapped)
                if len(related_items) >= limit:
                    break
            related = tuple(related_items)
            if related:
                return {"provider": self.name, "related_papers": related}
        return {"provider": self.name, "related_papers": ()}

    async def _get_semantic(
        self,
        path: str,
        *,
        params: dict[str, object],
    ) -> httpx.Response:
        """Respect OpenAlex's one-request-per-second semantic-search limit."""
        async with self._semantic_request_lock:
            loop = asyncio.get_running_loop()
            delay = self._next_semantic_request_at - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)

            response = await self._client.get(path, params=params)
            self._next_semantic_request_at = (
                loop.time() + self._semantic_min_interval_seconds
            )
            if response.status_code != 429:
                return response

            retry_after = response.headers.get("retry-after")
            try:
                requested_delay = float(retry_after) if retry_after else 0.0
            except ValueError:
                requested_delay = 0.0
            retry_delay = min(
                5.0,
                max(self._semantic_retry_delay_seconds, requested_delay),
            )
            if retry_delay <= 0:
                return response
            await asyncio.sleep(retry_delay)
            response = await self._client.get(path, params=params)
            self._next_semantic_request_at = (
                loop.time() + self._semantic_min_interval_seconds
            )
            return response

    async def _resolve_work(
        self,
        paper: PaperIdentity,
    ) -> tuple[dict[str, object] | None, str]:
        arxiv_id = paper.arxiv_id.split("v", 1)[0] if paper.arxiv_id else ""
        doi = self._doi(paper.doi)
        identity_key = arxiv_id or (f"doi:{doi}" if doi else f"title:{self._normalize(paper.title)}")
        cached = self._work_cache.get(identity_key)
        if cached and cached[0] > time.monotonic():
            work = cached[1]
            return work, str(work.get("id") or "https://openalex.org")
        response = await self._client.get(
            "/works",
            params=self._params(
                search=paper.title,
                per_page="5",
                select="id,title,type,doi,publication_year,primary_location,locations,indexed_in,cited_by_count",
            ),
        )
        raise_for_provider_status(response, self.name)
        results = response.json().get("results", [])
        exact_title_candidates = [
            item
            for item in results
            if isinstance(item, dict)
            and self._same_title(item.get("title"), paper.title)
        ]
        if arxiv_id:
            candidates = [
                item
                for item in exact_title_candidates
                if self._mentions_arxiv_id(item, arxiv_id)
                or self._is_arxiv_indexed(item)
            ]
        elif doi:
            candidates = [
                item for item in exact_title_candidates
                if self._doi(item.get("doi")) == doi
            ]
        else:
            candidates = exact_title_candidates if len(exact_title_candidates) == 1 else []
        # OpenAlex may merge an arXiv preprint into its final publication and
        # omit the arXiv location. A single exact-title result with an ACL DOI
        # remains safe because that DOI resolves to one official publication.
        acl_candidates = [
            item
            for item in exact_title_candidates
            if appearance_from_acl_doi(item.get("doi")) is not None
        ]
        if len(acl_candidates) == 1:
            acl_id = acl_candidates[0].get("id")
            candidates = [
                acl_candidates[0],
                *(item for item in candidates if item.get("id") != acl_id),
            ]
        published_candidates = [
            item for item in exact_title_candidates
            if self._is_published_candidate(item)
        ]
        if len(published_candidates) == 1:
            published_id = published_candidates[0].get("id")
            candidates = [
                published_candidates[0],
                *(item for item in candidates if item.get("id") != published_id),
            ]
        if not candidates:
            # The request URL can contain the optional API key. Persist only
            # a safe provider URL for an evidence-backed empty result.
            return None, "https://openalex.org"
        work = min(candidates, key=lambda item: self._candidate_rank(item, arxiv_id))
        if len(self._work_cache) >= 256:
            self._work_cache.clear()
        self._work_cache[identity_key] = (time.monotonic() + 6 * 60 * 60, work)
        work_id = work.get("id")
        return work, work_id if isinstance(work_id, str) else "https://openalex.org"

    @classmethod
    def _map_citation(cls, item: object) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        paper_id = item.get("id")
        title = item.get("title")
        if not isinstance(paper_id, str) or not isinstance(title, str) or not title.strip():
            return None
        authors = tuple(
            authorship["author"]["display_name"]
            for authorship in item.get("authorships", [])
            if isinstance(authorship, dict)
            and isinstance(authorship.get("author"), dict)
            and isinstance(authorship["author"].get("display_name"), str)
        )
        primary = item.get("primary_location") or {}
        source = primary.get("source") or {} if isinstance(primary, dict) else {}
        url = primary.get("landing_page_url") if isinstance(primary, dict) else None
        arxiv_id = cls._arxiv_id_from_work(item)
        external_ids: dict[str, str] = {}
        if item.get("doi"):
            external_ids["DOI"] = item["doi"]
        if arxiv_id:
            external_ids["ArXiv"] = arxiv_id
        return {
            "paper_id": paper_id.rsplit("/", 1)[-1],
            "title": title.strip(),
            "authors": authors,
            "year": item.get("publication_year"),
            "venue": source.get("display_name") if isinstance(source, dict) else None,
            "citation_count": cls._non_negative_count(item.get("cited_by_count")),
            "url": url if isinstance(url, str) and url.startswith("http") else paper_id,
            "arxiv_id": arxiv_id,
            "external_ids": external_ids,
            "is_influential": False,
        }

    def _params(self, **params: object) -> dict[str, object]:
        if self._api_key:
            params["api_key"] = self._api_key
        return params

    @staticmethod
    def _doi(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = value.strip().casefold().removeprefix("https://doi.org/").removeprefix("doi:")
        return normalized if normalized.startswith("10.") else None

    @staticmethod
    def _abstract(value: object) -> str | None:
        if not isinstance(value, dict):
            return None
        positioned: list[tuple[int, str]] = []
        for token, positions in value.items():
            if not isinstance(token, str) or not isinstance(positions, list):
                continue
            positioned.extend(
                (position, token)
                for position in positions
                if isinstance(position, int) and not isinstance(position, bool)
            )
        if not positioned:
            return None
        return " ".join(token for _, token in sorted(positioned))

    @staticmethod
    def _best_pdf_url(record: dict[str, object]) -> str | None:
        locations = []
        primary = record.get("primary_location")
        if isinstance(primary, dict):
            locations.append(primary)
        if isinstance(record.get("locations"), list):
            locations.extend(item for item in record["locations"] if isinstance(item, dict))
        for location in locations:
            pdf_url = location.get("pdf_url")
            if isinstance(pdf_url, str) and pdf_url.startswith("https://"):
                return pdf_url
        return None

    @staticmethod
    def _arxiv_id(value: object) -> str | None:
        if not isinstance(value, str):
            return None
        match = re.search(
            r"(?:arxiv\.org/(?:abs|pdf)/|10\.48550/arxiv\.|arxiv[.:/])"
            r"(\d{4}\.\d{4,5})(?:v\d+)?",
            value,
            re.IGNORECASE,
        )
        return match.group(1) if match else None

    @classmethod
    def _arxiv_id_from_work(cls, item: dict[str, object]) -> str | None:
        ids = item.get("ids") if isinstance(item.get("ids"), dict) else {}
        arxiv_id = cls._arxiv_id(ids.get("arxiv"))
        primary = item.get("primary_location")
        locations = [primary] if isinstance(primary, dict) else []
        raw_locations = item.get("locations")
        if isinstance(raw_locations, list):
            locations.extend(raw_locations)
        for location in locations:
            if not isinstance(location, dict):
                continue
            arxiv_id = (
                arxiv_id
                or cls._arxiv_id(location.get("landing_page_url"))
                or cls._arxiv_id(location.get("pdf_url"))
                or cls._arxiv_id(location.get("doi"))
            )
            if arxiv_id:
                return arxiv_id
        return arxiv_id

    @classmethod
    def _candidate_rank(cls, item: dict[str, object], arxiv_id: str) -> int:
        if appearance_from_acl_doi(item.get("doi")) is not None:
            return -1
        if cls._appearance_from_indexed_doi(item) is not None:
            return 0
        work_type = item.get("type")
        primary_location = item.get("primary_location") or {}
        source = primary_location.get("source") if isinstance(primary_location, dict) else {}
        venue = source.get("display_name") if isinstance(source, dict) else None
        if work_type not in {"preprint", "report"} and isinstance(venue, str) and venue:
            return 1
        landing_page = (
            primary_location.get("landing_page_url")
            if isinstance(primary_location, dict)
            else None
        )
        return 2 if isinstance(landing_page, str) and arxiv_id in landing_page else 3

    @classmethod
    def _is_published_candidate(cls, item: dict[str, object]) -> bool:
        work_type = item.get("type")
        doi = item.get("doi")
        if work_type in {"preprint", "report"}:
            return False
        if isinstance(doi, str) and "10.48550/arxiv" in doi.casefold():
            return False
        if cls._appearance_from_indexed_doi(item) is not None:
            return True
        primary = item.get("primary_location") or {}
        source = primary.get("source") if isinstance(primary, dict) else None
        venue = source.get("display_name") if isinstance(source, dict) else None
        return isinstance(venue, str) and bool(venue) and "arxiv" not in venue.casefold()

    @staticmethod
    def _appearance_from_indexed_doi(
        item: dict[str, object],
    ) -> PublicationAppearance | None:
        doi = item.get("doi")
        if not isinstance(doi, str):
            return None
        normalized_doi = doi.casefold()
        match = re.search(
            r"10\.1109/(?P<venue>cvpr|iccv|wacv|icra|iros)(?:\d+)?\.(?P<year>20\d{2})\.",
            normalized_doi,
        )
        venue_labels = {
            "cvpr": "CVPR",
            "iccv": "ICCV",
            "wacv": "WACV",
            "icra": "ICRA",
            "iros": "IROS",
        }
        if match:
            venue_key = match.group("venue")
            year = match.group("year")
            venue_label = venue_labels[venue_key]
        elif "10.1609/aaai." in normalized_doi:
            year_value = item.get("publication_year")
            if not isinstance(year_value, int) or not 2000 <= year_value <= 2100:
                return None
            venue_key = "aaai"
            year = str(year_value)
            venue_label = "AAAI"
        else:
            return None
        url = doi if doi.startswith("http") else f"https://doi.org/{doi}"
        evidence = {
            "provider": "openalex",
            "url": url,
            "provider_record_id": str(item.get("id") or doi).rsplit("/", 1)[-1],
            "verification_state": "index_linked",
        }
        return PublicationAppearance(
            provider="openalex",
            provider_id=str(item.get("id") or doi).rsplit("/", 1)[-1],
            venue=f"{venue_label} {year}",
            venue_id=f"{venue_key}-{year}",
            presentation_type=None,
            track=None,
            decision=None,
            url=url,
            venue_scope="Main conference",
            publication_status="published",
            field_evidence={"venue": (evidence,), "scope": (evidence,)},
        )

    @staticmethod
    def _mentions_arxiv_id(item: dict[str, object], arxiv_id: str) -> bool:
        values: list[object] = [item.get("doi")]
        primary = item.get("primary_location")
        locations = item.get("locations")
        if isinstance(primary, dict):
            values.extend((primary.get("landing_page_url"), primary.get("pdf_url")))
        if isinstance(locations, list):
            for location in locations:
                if isinstance(location, dict):
                    values.extend((location.get("landing_page_url"), location.get("pdf_url")))
        return any(isinstance(value, str) and arxiv_id in value for value in values)

    @staticmethod
    def _is_arxiv_indexed(item: dict[str, object]) -> bool:
        indexed_in = item.get("indexed_in")
        return isinstance(indexed_in, list) and any(
            isinstance(value, str) and value.casefold() == "arxiv"
            for value in indexed_in
        )

    @classmethod
    def _same_title(cls, left: object, right: str) -> bool:
        return isinstance(left, str) and cls._normalize(left) == cls._normalize(right)

    @staticmethod
    def _normalize(value: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))

    @staticmethod
    def _compact_model_name(value: str) -> str:
        return re.sub(
            r"\b([A-Za-z][A-Za-z0-9]*)\s+(\d+(?:\.\d+)*)\s+([A-Za-z]{1,4})\b",
            r"\1\2-\3",
            value,
        )

    @staticmethod
    def _non_negative_count(value: object) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
