from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from html.parser import HTMLParser
from types import SimpleNamespace
from typing import Any

import arxiv
import requests

from packages.connectors.errors import ConnectorRequestError
from packages.domain import PaperCandidate, PaperQuery, SourceErrorCode
from packages.domain.query import AI_DISCOVERY_CATEGORIES
from packages.domain.title_matching import title_match_rank


_VERSION_SUFFIX = re.compile(r"v(?P<version>\d+)$", re.IGNORECASE)


class _ArxivAbsParser(HTMLParser):
    """Read only citation metadata published by an official arXiv abs page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.metadata: dict[str, list[str]] = {}
        self.categories: list[str] = []
        self.primary_category = ""
        self._inside_subjects = False
        self._inside_primary_subject = False
        self._subject_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "meta":
            name = attributes.get("name")
            content = attributes.get("content")
            if isinstance(name, str) and isinstance(content, str):
                self.metadata.setdefault(name, []).append(content)
            return
        classes = set((attributes.get("class") or "").split())
        if tag == "td" and "subjects" in classes:
            self._inside_subjects = True
        if tag == "span" and "primary-subject" in classes:
            self._inside_primary_subject = True

    def handle_data(self, data: str) -> None:
        if self._inside_subjects:
            self._subject_text.append(data)
        if self._inside_primary_subject:
            match = re.search(r"\(([A-Za-z-]+(?:\.[A-Za-z]{2})?)\)", data)
            if match:
                self.primary_category = match.group(1)

    def handle_endtag(self, tag: str) -> None:
        if tag == "span":
            self._inside_primary_subject = False
        if tag == "td" and self._inside_subjects:
            self._inside_subjects = False
            subject_text = " ".join(self._subject_text)
            self.categories = list(dict.fromkeys(re.findall(
                r"\(([A-Za-z-]+(?:\.[A-Za-z]{2})?)\)",
                subject_text,
            )))

    def first(self, name: str) -> str | None:
        values = self.metadata.get(name)
        return values[0].strip() if values and values[0].strip() else None


class _ArxivSearchParser(HTMLParser):
    """Extract arXiv IDs and titles from the official search results page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[tuple[str, str]] = []
        self._inside_result = False
        self._inside_title = False
        self._current_id: str | None = None
        self._title_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = set((attributes.get("class") or "").split())
        if tag == "li" and "arxiv-result" in classes:
            self._inside_result = True
            self._current_id = None
            self._title_text = []
            return
        if not self._inside_result:
            return
        if tag == "a":
            href = attributes.get("href") or ""
            match = re.search(
                r"arxiv\.org/abs/((?:\d{4}\.\d{4,5}|[A-Za-z-]+(?:\.[A-Za-z]{2})?/\d{7})(?:v\d+)?)",
                href,
                re.IGNORECASE,
            )
            if match and self._current_id is None:
                self._current_id = match.group(1)
        if tag == "p" and {"title", "is-5"}.issubset(classes):
            self._inside_title = True

    def handle_data(self, data: str) -> None:
        if self._inside_title:
            self._title_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "p" and self._inside_title:
            self._inside_title = False
        if tag == "li" and self._inside_result:
            title = _clean_text(" ".join(self._title_text))
            if self._current_id and title:
                self.results.append((self._current_id, title))
            self._inside_result = False


class _BoundedSession(requests.Session):
    """Give arxiv.py's otherwise unbounded HTTP calls a product-safe limit."""

    def __init__(self, timeout_seconds: float) -> None:
        super().__init__()
        self._timeout_seconds = timeout_seconds

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", self._timeout_seconds)
        return super().request(method, url, **kwargs)


class ArxivResolver:
    """Resolve a title to a small, ranked set of arXiv candidates."""

    _fallback_trigger_score = 0.72
    _minimum_candidate_score = 0.55
    _discovery_pool_size = 30
    _low_information_terms = {
        "paper", "papers", "report", "technical", "study", "studies",
        "approach", "method", "model", "models", "work", "using",
    }

    def __init__(
        self,
        *,
        client: Any | None = None,
        max_results: int = 5,
        retry_delay_seconds: float = 3.0,
        cache_ttl_seconds: float = 10 * 60,
        request_timeout_seconds: float = 12.0,
        html_session: requests.Session | None = None,
        prefer_html_title_search: bool | None = None,
    ) -> None:
        if not 1 <= max_results <= 10:
            raise ValueError("max_results must be between 1 and 10")
        if retry_delay_seconds < 0 or cache_ttl_seconds < 0 or request_timeout_seconds <= 0:
            raise ValueError("arXiv timing values must be non-negative")

        uses_default_client = client is None
        if uses_default_client:
            library_client = arxiv.Client(
                page_size=self._discovery_pool_size,
                delay_seconds=3.0,
                num_retries=1,
            )
            # arxiv.py does not expose a timeout option and its default
            # requests.Session can wait indefinitely. Keep the library's
            # parsing/rate-limit behavior while bounding network I/O.
            library_client._session = _BoundedSession(request_timeout_seconds)
            self._client = library_client
        else:
            self._client = client
        self._html_session = html_session or _BoundedSession(request_timeout_seconds)
        self._html_timeout_seconds = min(6.0, request_timeout_seconds)
        self._prefer_html_title_search = (
            uses_default_client
            if prefer_html_title_search is None
            else prefer_html_title_search
        )
        self._max_results = max_results
        self._retry_delay_seconds = retry_delay_seconds
        self._cache_ttl_seconds = cache_ttl_seconds
        self._request_lock = asyncio.Lock()
        self._cache: dict[str, tuple[float, tuple[PaperCandidate, ...]]] = {}

    async def search(self, query: PaperQuery) -> tuple[PaperCandidate, ...]:
        """Run the synchronous library outside the FastAPI event loop."""
        cache_key = f"title:{query.normalized_title.casefold()}"
        cached = self._cached(cache_key)
        if cached is not None:
            return cached
        try:
            async with self._request_lock:
                cached = self._cached(cache_key)
                if cached is not None:
                    return cached
                results = await self._with_rate_limit_retry(
                    self._search_sync,
                    query.normalized_title,
                )
        except arxiv.HTTPError as exc:
            if exc.status == 429:
                code = SourceErrorCode.RATE_LIMITED
                message = "arxiv rate limit reached"
            elif exc.status >= 500:
                code = SourceErrorCode.PROVIDER_UNAVAILABLE
                message = "arxiv is temporarily unavailable"
            else:
                code = SourceErrorCode.REQUEST_REJECTED
                message = "arxiv rejected the search request"
            raise ConnectorRequestError("arxiv", code, message) from exc
        except requests.exceptions.RequestException as exc:
            raise ConnectorRequestError(
                "arxiv",
                SourceErrorCode.PROVIDER_UNAVAILABLE,
                "arxiv is temporarily unavailable",
            ) from exc

        candidates = [
            self._to_candidate(result)
            for result in results
            if self._title_matches(
                query.normalized_title,
                result.title,
                minimum_score=self._minimum_candidate_score,
            )
        ]
        candidates.sort(
            key=lambda candidate: (
                title_match_rank(query.normalized_title, candidate.title),
                self._title_score(query.normalized_title, candidate.title),
            ),
            reverse=True,
        )
        result = tuple(candidates)
        self._store(cache_key, result)
        return result

    async def search_keywords(self, query: PaperQuery) -> tuple[PaperCandidate, ...]:
        tokens = self._distinctive_tokens(query.normalized_title)[:8]
        if not tokens:
            return ()
        cache_key = f"keywords:{query.normalized_title.casefold()}"
        scope = " OR ".join(f"cat:{category}" for category in AI_DISCOVERY_CATEGORIES)
        terms = " AND ".join(f"(ti:{token} OR abs:{token})" for token in tokens)
        try:
            async with self._request_lock:
                cached = self._cached(cache_key)
                if cached is not None:
                    return cached
                rows = await self._with_rate_limit_retry(
                    self._run_search, f"({scope}) AND ({terms})", self._discovery_pool_size
                )
        except arxiv.HTTPError as exc:
            self._raise_provider_error(exc)
        except requests.exceptions.RequestException as exc:
            raise ConnectorRequestError(
                "arxiv", SourceErrorCode.PROVIDER_UNAVAILABLE, "arxiv is temporarily unavailable"
            ) from exc

        def relevance(candidate: PaperCandidate) -> tuple[int, int]:
            title_terms = set(re.findall(r"[^\W_]+", candidate.title.casefold()))
            abstract_terms = set(re.findall(r"[^\W_]+", candidate.abstract.casefold()))
            lexical_weight = sum(2 if token in title_terms else token in abstract_terms for token in tokens)
            return title_match_rank(query.normalized_title, candidate.title), lexical_weight

        allowed = set(AI_DISCOVERY_CATEGORIES)
        candidates = []
        for row in self._deduplicate(rows):
            if allowed.intersection((*row.categories, row.primary_category)):
                candidate = self._to_candidate(row)
                if relevance(candidate)[1] > 0:
                    candidates.append(candidate)
        ranked = sorted(candidates, key=relevance, reverse=True)
        if len(tokens) == 1:
            # A single broad term can dominate one area. Give equally strong
            # title matches from another area a chance to appear on page one.
            seen_categories = set()
            first_per_category = []
            remaining = []
            for candidate in ranked:
                group = (relevance(candidate), candidate.primary_category)
                if group in seen_categories:
                    remaining.append(candidate)
                else:
                    seen_categories.add(group)
                    first_per_category.append(candidate)
            ranked = sorted(first_per_category + remaining, key=relevance, reverse=True)
        result = tuple(ranked[:self._max_results])
        self._store(cache_key, result)
        return result

    async def search_by_id(self, arxiv_id: str) -> tuple[PaperCandidate, ...]:
        """Resolve a trusted identifier from official arXiv metadata."""
        clean_id = re.sub(r"v\d+$", "", arxiv_id.strip(), flags=re.IGNORECASE)
        if not re.fullmatch(
            r"(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})",
            clean_id,
            re.IGNORECASE,
        ):
            raise ValueError("invalid arXiv ID")
        cache_key = f"id:{clean_id.casefold()}"
        cached = self._cached(cache_key)
        if cached is not None:
            return cached
        try:
            # An exact ID does not need the rate-limited Atom search endpoint.
            # The official abs page exposes complete citation metadata and is
            # materially faster during API throttling. Keep the Atom lookup as
            # a fallback only when the abs page itself is unavailable.
            results = await asyncio.to_thread(self._search_abs_id_sync, clean_id)
        except requests.exceptions.RequestException:
            results = []
            provider_error: arxiv.HTTPError | requests.exceptions.RequestException | None = None
            try:
                async with self._request_lock:
                    cached = self._cached(cache_key)
                    if cached is not None:
                        return cached
                    results = await self._with_rate_limit_retry(self._search_id_sync, clean_id)
            except arxiv.HTTPError as exc:
                provider_error = exc
            except requests.exceptions.RequestException as exc:
                provider_error = exc
            if isinstance(provider_error, arxiv.HTTPError):
                self._raise_provider_error(provider_error)
            if provider_error is not None:
                raise ConnectorRequestError(
                    "arxiv",
                    SourceErrorCode.PROVIDER_UNAVAILABLE,
                    "arxiv is temporarily unavailable",
                ) from provider_error
        result = tuple(self._to_candidate(item) for item in results)
        self._store(cache_key, result)
        return result

    async def _with_rate_limit_retry(self, function: Any, *args: Any) -> list[Any]:
        try:
            return await asyncio.to_thread(function, *args)
        except arxiv.HTTPError as exc:
            if exc.status != 429 or self._retry_delay_seconds <= 0:
                raise
            await asyncio.sleep(self._retry_delay_seconds)
            return await asyncio.to_thread(function, *args)

    def _cached(self, key: str) -> tuple[PaperCandidate, ...] | None:
        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        self._cache.pop(key, None)
        return None

    def _store(self, key: str, value: tuple[PaperCandidate, ...]) -> None:
        if len(self._cache) >= 128:
            self._cache.clear()
        self._cache[key] = (time.monotonic() + self._cache_ttl_seconds, value)

    @staticmethod
    def _raise_provider_error(exc: arxiv.HTTPError) -> None:
        if exc.status == 429:
            code = SourceErrorCode.RATE_LIMITED
            message = "arxiv rate limit reached"
        elif exc.status >= 500:
            code = SourceErrorCode.PROVIDER_UNAVAILABLE
            message = "arxiv is temporarily unavailable"
        else:
            code = SourceErrorCode.REQUEST_REJECTED
            message = "arxiv rejected the search request"
        raise ConnectorRequestError("arxiv", code, message) from exc

    def _search_sync(self, title: str) -> list[Any]:
        if self._prefer_html_title_search:
            try:
                official_results = self._search_html_title_sync(title)
            except requests.exceptions.RequestException:
                official_results = []
            if official_results:
                return official_results

        safe_title = " ".join(title.replace('"', " ").split())
        prepared_title = self._prepare_phrase(safe_title)
        collected: list[Any] = []

        phrase_results = self._run_search(f'ti:"{prepared_title}"')
        collected.extend(phrase_results)
        if self._has_close_match(title, phrase_results):
            return self._deduplicate(collected)

        # arXiv's phrase parser is brittle around punctuation, extra words and
        # short model tokens. Use at most one bounded fallback request: AND
        # when the provider returned weak candidates, OR when it returned none.
        distinctive = self._distinctive_tokens(title)
        if not distinctive:
            return self._deduplicate(collected)
        operator = " AND " if phrase_results else " OR "
        fallback_results = self._run_search(
            operator.join(f"ti:{token}" for token in distinctive[:8])
        )
        collected.extend(fallback_results)
        return self._deduplicate(collected)

    def _run_search(self, query: str, max_results: int | None = None) -> list[Any]:
        return list(
            self._client.results(
                arxiv.Search(
                    query=query,
                    max_results=max_results or self._max_results,
                    sort_by=arxiv.SortCriterion.Relevance,
                    sort_order=arxiv.SortOrder.Descending,
                )
            )
        )

    def _search_id_sync(self, arxiv_id: str) -> list[Any]:
        return list(
            self._client.results(
                arxiv.Search(id_list=[arxiv_id], max_results=1)
            )
        )

    def _search_abs_id_sync(self, arxiv_id: str) -> list[Any]:
        response = self._html_session.get(
            f"https://arxiv.org/abs/{arxiv_id}",
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=self._html_timeout_seconds,
        )
        if response.status_code == 404:
            return []
        response.raise_for_status()
        if len(response.content) > 2 * 1024 * 1024:
            raise requests.exceptions.ContentDecodingError("arXiv abs page is too large")
        parser = _ArxivAbsParser()
        parser.feed(response.text)
        parsed_id = parser.first("citation_arxiv_id")
        title = parser.first("citation_title")
        abstract = parser.first("citation_abstract")
        published = self._parse_abs_date(parser.first("citation_date"))
        updated = self._parse_abs_date(parser.first("citation_online_date")) or published
        if (
            parsed_id != arxiv_id
            or not title
            or abstract is None
            or published is None
            or updated is None
            or not parser.primary_category
        ):
            raise requests.exceptions.ContentDecodingError(
                "arXiv abs page metadata is incomplete"
            )
        pdf_url = parser.first("citation_pdf_url") or f"https://arxiv.org/pdf/{arxiv_id}"
        categories = tuple(parser.categories) or (parser.primary_category,)
        return [SimpleNamespace(
            entry_id=f"https://arxiv.org/abs/{arxiv_id}",
            title=title,
            authors=tuple(
                SimpleNamespace(name=author)
                for author in parser.metadata.get("citation_author", [])
                if author.strip()
            ),
            summary=abstract,
            published=published,
            updated=updated,
            pdf_url=pdf_url,
            primary_category=parser.primary_category,
            categories=categories,
            comment=None,
            journal_ref=None,
            doi=self._publication_doi(parser.first("citation_doi")),
        )]

    def _search_html_title_sync(self, title: str) -> list[Any]:
        response = self._html_session.get(
            "https://arxiv.org/search/",
            params={
                "query": " ".join(title.split()),
                "searchtype": "title",
                "abstracts": "show",
                "order": "-announced_date_first",
                "size": "25",
            },
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=self._html_timeout_seconds,
        )
        response.raise_for_status()
        if len(response.content) > 2 * 1024 * 1024:
            raise requests.exceptions.ContentDecodingError(
                "arXiv search page is too large"
            )
        parser = _ArxivSearchParser()
        parser.feed(response.text)
        exact_ids = [
            arxiv_id
            for arxiv_id, candidate_title in parser.results
            if _title_key(candidate_title) == _title_key(title)
        ]
        if not exact_ids:
            exact_ids = [
                arxiv_id
                for arxiv_id, candidate_title in parser.results
                if title_match_rank(title, candidate_title) >= 4
            ]
        matching_ids = {_VERSION_SUFFIX.sub("", arxiv_id) for arxiv_id in exact_ids}
        if len(matching_ids) != 1:
            return []
        clean_id = next(iter(matching_ids))
        return self._search_abs_id_sync(clean_id)

    @staticmethod
    def _parse_abs_date(value: str | None) -> datetime | None:
        if not value:
            return None
        for date_format in ("%Y/%m/%d", "%Y-%m-%d"):
            try:
                return datetime.strptime(value, date_format).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        return None

    @staticmethod
    def _publication_doi(value: str | None) -> str | None:
        if not value or "10.48550/arxiv" in value.casefold():
            return None
        return value

    @classmethod
    def _distinctive_tokens(cls, title: str) -> list[str]:
        tokens = [
            token.casefold()
            for token in re.findall(r"[^\W_]+", title, re.UNICODE)
            if len(token) >= 2 and token.casefold() not in cls._low_information_terms
        ]
        return sorted(dict.fromkeys(tokens), key=lambda item: (-len(item), item))

    @classmethod
    def _has_close_match(cls, title: str, results: list[Any]) -> bool:
        return any(
            cls._title_matches(
                title,
                getattr(result, "title", ""),
                minimum_score=cls._fallback_trigger_score,
            )
            for result in results
        )

    @classmethod
    def _title_matches(
        cls,
        query: str,
        candidate: str,
        *,
        minimum_score: float,
    ) -> bool:
        query_key = _title_key(query)
        candidate_key = _title_key(candidate)
        return (
            title_match_rank(query, candidate) >= 2
            or cls._title_score(query, candidate) >= minimum_score
            or (len(query_key) >= 8 and query_key in candidate_key)
        )

    @staticmethod
    def _compact_model_name(title: str) -> str:
        return re.sub(
            r"\b([A-Za-z][A-Za-z0-9]*)\s+(\d+(?:\.\d+)*)\s+([A-Za-z]{1,4})\b",
            r"\1\2-\3",
            title,
        )

    @classmethod
    def _prepare_phrase(cls, title: str) -> str:
        compact = cls._compact_model_name(title)
        return re.sub(
            r"\s+(?:paper|papers|article)\s*$",
            "",
            compact,
            flags=re.IGNORECASE,
        ).strip()

    @staticmethod
    def _deduplicate(results: list[Any]) -> list[Any]:
        unique: list[Any] = []
        seen: set[str] = set()
        for result in results:
            key = str(getattr(result, "entry_id", "")) or str(id(result))
            if key in seen:
                continue
            seen.add(key)
            unique.append(result)
        return unique

    @staticmethod
    def _to_candidate(result: Any) -> PaperCandidate:
        source_id = result.entry_id.rsplit("/abs/", 1)[-1]
        version_match = _VERSION_SUFFIX.search(source_id)
        version = int(version_match.group("version")) if version_match else None
        arxiv_id = _VERSION_SUFFIX.sub("", source_id)

        return PaperCandidate(
            arxiv_id=arxiv_id,
            arxiv_version=version,
            title=_clean_text(result.title),
            authors=tuple(author.name for author in result.authors),
            abstract=_clean_text(result.summary),
            published_at=result.published,
            updated_at=result.updated,
            pdf_url=result.pdf_url,
            primary_category=result.primary_category,
            categories=tuple(result.categories),
            comment=result.comment,
            journal_ref=result.journal_ref,
            doi=result.doi,
        )

    @staticmethod
    def _title_score(query: str, candidate: str) -> float:
        return SequenceMatcher(None, _title_key(query), _title_key(candidate)).ratio()


def _clean_text(value: str) -> str:
    return " ".join(value.split())


def _title_key(value: str) -> str:
    return "".join(character.casefold() for character in value if character.isalnum())
