from __future__ import annotations

import asyncio
from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
import ipaddress
import re
import time
import unicodedata
from urllib.parse import urljoin, urlparse

import httpx

from packages.connectors.errors import ConnectorRequestError, raise_for_provider_status
from packages.domain import (
    ArtifactKind,
    PaperIdentity,
    PublicationAppearance,
    ResearchArtifact,
    SourceErrorCode,
    SourcePayload,
)


@dataclass(frozen=True, slots=True)
class _ConferenceAdapter:
    key: str
    base_url: str | None
    family: str
    program_editions: tuple[tuple[str, str], ...] = ()
    archive_editions: tuple[tuple[str, str], ...] = ()
    held_year_parity: int | None = None

    def is_held(self, year: str) -> bool:
        return self.held_year_parity is None or int(year) % 2 == self.held_year_parity

    def program_base_url(self, year: str) -> str | None:
        editions = dict(self.program_editions)
        return editions.get(year) if editions else self.base_url

    def archive_url(self, year: str) -> str | None:
        return dict(self.archive_editions).get(year)

    def papers_url(self, year: str) -> str | None:
        base_url = self.program_base_url(year)
        return f"{base_url}/virtual/{year}/papers.html" if base_url else None

    def accepts_detail_path(self, path: str, year: str) -> bool:
        escaped_year = re.escape(year)
        patterns = (
            rf"/virtual/{escaped_year}/(?:poster|oral)/[^/]+/?$",
            rf"/virtual/{escaped_year}/loc/[^/]+/(?:poster|oral)/[^/]+/?$",
            rf"/virtual/{escaped_year}/[^/]+/?$",
        )
        return any(re.search(pattern, path) for pattern in patterns)


class _ProgramHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.media_sources: list[str] = []
        self.poster_sources: list[str] = []
        self.text_parts: list[str] = []
        self._href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a" and values.get("href"):
            self._href = values["href"]
            self._link_text = []
        if tag in {"iframe", "video", "source"} and values.get("src"):
            self.media_sources.append(values["src"] or "")
        if tag == "img" and values.get("src"):
            self.poster_sources.append(values["src"] or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.links.append((" ".join(self._link_text).strip(), self._href))
            self._href = None
            self._link_text = []

    def handle_data(self, data: str) -> None:
        clean = " ".join(data.split())
        if clean:
            self.text_parts.append(clean)
            if self._href is not None:
                self._link_text.append(clean)


class ConferenceProgramConnector:
    """Verify publication details against official conference pages."""

    name = "conference_program"
    _cache_revision = 16
    _adapters = {
        "cvpr": _ConferenceAdapter("cvpr", "https://cvpr.thecvf.com", "miniconf"),
        "iccv": _ConferenceAdapter(
            "iccv", None, "miniconf",
            program_editions=(("2025", "https://iccv.thecvf.com"),),
            archive_editions=(
                ("2017", "https://openaccess.thecvf.com/ICCV2017"),
                ("2019", "https://openaccess.thecvf.com/ICCV2019"),
                ("2021", "https://openaccess.thecvf.com/ICCV2021"),
                ("2023", "https://openaccess.thecvf.com/ICCV2023"),
                ("2025", "https://openaccess.thecvf.com/ICCV2025"),
            ),
            held_year_parity=1,
        ),
        "eccv": _ConferenceAdapter(
            "eccv", None, "miniconf",
            program_editions=(("2024", "https://eccv.ecva.net"),),
            archive_editions=(
                ("2018", "https://www.ecva.net/papers/eccv_2018/papers.php"),
                ("2020", "https://www.ecva.net/papers/eccv_2020/papers.php"),
                ("2022", "https://eccv2022.ecva.net/program/accepted-papers/"),
                ("2024", "https://eccv.ecva.net/virtual/2024/papers.html"),
            ),
            held_year_parity=0,
        ),
        "wacv": _ConferenceAdapter("wacv", "https://wacv.thecvf.com", "miniconf"),
        "neurips": _ConferenceAdapter("neurips", "https://neurips.cc", "miniconf"),
        "icml": _ConferenceAdapter("icml", "https://icml.cc", "miniconf"),
        "iclr": _ConferenceAdapter("iclr", "https://iclr.cc", "openreview"),
    }
    _video_hosts = (
        "youtube.com",
        "youtube-nocookie.com",
        "youtu.be",
        "vimeo.com",
        "slideslive.com",
    )
    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 5.0,
        media_timeout_seconds: float = 1.5,
        max_response_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=timeout_seconds,
            follow_redirects=True,
        )
        self._media_timeout_seconds = media_timeout_seconds
        self._max_response_bytes = max_response_bytes
        self._calendar_cache: dict[str, tuple[float, str]] = {}
        self._listing_cache: dict[str, tuple[float, str]] = {}
        self._search_cache: dict[tuple[str, str], tuple[float, tuple[str, ...]]] = {}
        self._search_workshop_evidence: dict[tuple[str, str], bool] = {}
        self._calendar_lock = asyncio.Lock()

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        return SourcePayload(self.name, {}, "https://openreview.net")

    async def fetch_with_context(
        self,
        paper: PaperIdentity,
        context: dict[str, SourcePayload],
    ) -> SourcePayload:
        base_appearance = self._best_appearance(context)
        indexed_sources = {
            source
            for source, payload in context.items()
            if payload.data.get("appearances")
        }
        # OpenAlex sometimes resolves an accepted conference paper only to an
        # institutional repository or a later journal version. In that narrow
        # case, an exact unique match in an official program may add the
        # missing conference appearance. Do not scan when another index has
        # already made an unsupported publication claim.
        may_discover = not indexed_sources or indexed_sources.issubset(
            {"openalex", "dblp"}
        )
        if base_appearance is None and may_discover:
            base_appearance = await self._discover_exact_program_appearance(paper)
        target = self._program_target(base_appearance)
        if base_appearance is None or target is None:
            return SourcePayload(self.name, {}, base_appearance.url if base_appearance else "")
        adapter, year = target
        if not adapter.is_held(year):
            return self._support_payload(base_appearance, year, "not_held", None)
        papers_url = adapter.papers_url(year)
        if papers_url is None:
            archive_url = adapter.archive_url(year)
            return self._support_payload(
                base_appearance,
                year,
                "metadata_only" if archive_url else "unavailable",
                archive_url,
            )
        program_base_url = adapter.program_base_url(year)
        if program_base_url is None:
            return SourcePayload(self.name, {}, base_appearance.url)
        listing_html = await self._listing_html(papers_url, paper.title)
        if not listing_html:
            return SourcePayload(self.name, {}, papers_url)
        detail_paths = self._find_detail_paths(
            self._parse(listing_html).links,
            paper.title,
            year,
            adapter,
        )
        # ICLR's main paper index can omit workshop papers. Its official search
        # returns matching workshop pages, which in turn link to the exact
        # paper detail pages. Follow only this official, exact-title two-hop
        # route and keep the request count bounded.
        if adapter.family == "openreview" and (
            not detail_paths or base_appearance.venue_scope == "Workshop"
        ):
            try:
                search_paths = await self._iclr_search_detail_paths(
                    adapter,
                    year,
                    paper.title,
                )
                detail_paths = tuple(dict.fromkeys((*detail_paths, *search_paths)))[:3]
            except (httpx.HTTPError, ValueError):
                pass
        if not detail_paths:
            return SourcePayload(self.name, {}, papers_url)

        detail_urls = [urljoin(program_base_url, path) for path in detail_paths]
        responses = await asyncio.gather(
            *(self._get_bounded(url) for url in detail_urls),
            return_exceptions=True,
        )
        pages: list[tuple[str, _ProgramHTMLParser]] = []
        for detail_url, response in zip(detail_urls, responses, strict=True):
            if not isinstance(response, httpx.Response) or not response.is_success:
                continue
            parser = self._parse(response.text)
            if self._page_matches(parser.text_parts, paper.title):
                pages.append((detail_url, parser))
        if not pages:
            return SourcePayload(self.name, {}, papers_url)

        detail_url = pages[0][0]
        presentation_types = tuple(
            label
            for label in ("Oral", "Spotlight", "Highlight", "Poster")
            if any(
                label in self._presentation_types(url, parser.text_parts, paper.title)
                for url, parser in pages
            )
        )
        calendar_presentations: tuple[str, ...] = ()
        calendar_url: str | None = None
        if adapter.family == "miniconf":
            calendar_url = f"{program_base_url}/virtual/{year}/calendar"
            try:
                calendar_html = await self._calendar_html(calendar_url)
                calendar_presentations = self._calendar_presentations(
                    calendar_html,
                    paper.title,
                )
            except (httpx.HTTPError, ValueError):
                calendar_presentations = ()
        presentation_types = tuple(
            label
            for label in ("Oral", "Spotlight", "Highlight", "Poster")
            if label in {*presentation_types, *calendar_presentations}
        )
        venue_scope = (
            "Workshop"
            if any(
                self._venue_scope(base_appearance, parser.text_parts, paper.title)
                == "Workshop"
                for _, parser in pages
            )
            else "Main conference"
        )
        resources: list[ResearchArtifact] = []
        for page_url, parser in pages:
            if len(resources) >= 2:
                break
            found = await self._verified_media_resources(parser, page_url, paper.title)
            known_urls = {item.url for item in resources}
            resources.extend(item for item in found if item.url not in known_urls)
            resources = resources[:2]
        record_id = urlparse(detail_url).path.rstrip("/").rsplit("/", 1)[-1]
        evidence_items = tuple(
            {
                "provider": self.name,
                "url": page_url,
                "provider_record_id": urlparse(page_url).path.rstrip("/").rsplit("/", 1)[-1],
                "verification_state": "official_program",
            }
            for page_url, _ in pages
        )
        presentation_evidence = evidence_items
        if calendar_presentations and calendar_url:
            presentation_evidence = (
                *presentation_evidence,
                {
                    "provider": self.name,
                    "url": calendar_url,
                    "provider_record_id": f"{adapter.key}-{year}-calendar",
                    "verification_state": "official_program",
                },
            )
        field_evidence = {
            **base_appearance.field_evidence,
            "venue": evidence_items,
            "scope": evidence_items,
        }
        if presentation_types:
            field_evidence["presentation"] = presentation_evidence
        appearance = PublicationAppearance(
            provider=self.name,
            provider_id=record_id,
            venue=base_appearance.venue,
            venue_id=base_appearance.venue_id,
            presentation_type=" · ".join(presentation_types) or None,
            track=base_appearance.track,
            decision=base_appearance.decision,
            url=detail_url,
            venue_scope=venue_scope,
            presentation_types=presentation_types,
            publication_status=base_appearance.publication_status or "published",
            review_availability=base_appearance.review_availability,
            public_review_count=base_appearance.public_review_count,
            field_evidence=field_evidence,
        )
        return SourcePayload(
            self.name,
            {
                "appearances": (appearance,),
                "resources": tuple(resources),
                "program_url": detail_url,
                "cache_revision": self._cache_revision,
            },
            detail_url,
        )

    def _support_payload(
        self,
        appearance: PublicationAppearance,
        year: str,
        status: str,
        archive_url: str | None,
    ) -> SourcePayload:
        provenance_url = archive_url or appearance.url
        return SourcePayload(
            self.name,
            {
                "program_support": {
                    "venue": appearance.venue,
                    "year": year,
                    "status": status,
                    "archive_url": archive_url,
                },
                "cache_revision": self._cache_revision,
            },
            provenance_url,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get_bounded(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        response = await self._client.get(url, params=params)
        if len(response.content) > self._max_response_bytes:
            raise ValueError("conference program response exceeded the size limit")
        return response

    async def _calendar_html(self, url: str) -> str:
        now = time.monotonic()
        cached = self._calendar_cache.get(url)
        if cached and cached[0] > now:
            return cached[1]
        async with self._calendar_lock:
            cached = self._calendar_cache.get(url)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            response = await self._get_bounded(url)
            if not response.is_success:
                return ""
            self._calendar_cache[url] = (time.monotonic() + 6 * 60 * 60, response.text)
            return response.text

    async def _listing_html(self, url: str, title: str) -> str:
        now = time.monotonic()
        cached = self._listing_cache.get(url)
        if cached and cached[0] > now:
            return cached[1]
        response = await self._get_bounded(url, params={"search": title})
        if response.status_code == 404:
            return ""
        raise_for_provider_status(response, self.name)
        self._listing_cache[url] = (time.monotonic() + 6 * 60 * 60, response.text)
        return response.text

    async def _discover_exact_program_appearance(
        self,
        paper: PaperIdentity,
    ) -> PublicationAppearance | None:
        if not paper.arxiv_id:
            return None
        arxiv_year = 2000 + int(paper.arxiv_id[:2])
        years = (str(arxiv_year), str(arxiv_year + 1))

        async def find_one(
            adapter: _ConferenceAdapter,
            year: str,
        ) -> tuple[_ConferenceAdapter, str, tuple[str, ...]] | None:
            if not adapter.is_held(year):
                return None
            papers_url = adapter.papers_url(year)
            if papers_url is None:
                return None
            paths: tuple[str, ...] = ()
            try:
                html = await self._listing_html(papers_url, paper.title)
                paths = self._find_detail_paths(
                    self._parse(html).links,
                    paper.title,
                    year,
                    adapter,
                )
            except ConnectorRequestError:
                raise
            except (httpx.HTTPError, RuntimeError, ValueError):
                # ICLR's official search is independent from papers.html and
                # is the only official index that also exposes workshop-only
                # papers. Let it recover an exact match when the listing is
                # unavailable, while keeping other adapters fail-closed.
                if adapter.family != "openreview":
                    return None
            if adapter.family == "openreview" and not paths:
                try:
                    paths = await self._iclr_search_detail_paths(
                        adapter,
                        year,
                        paper.title,
                    )
                except ConnectorRequestError:
                    raise
                except (httpx.HTTPError, RuntimeError, ValueError):
                    return None
            return (adapter, year, paths) if paths else None

        attempts = await asyncio.gather(
            *(
                find_one(adapter, year)
                for adapter in self._adapters.values()
                for year in years
            ),
            return_exceptions=True,
        )
        matches = [
            item
            for item in attempts
            if isinstance(item, tuple) and len(item) == 3
        ]
        unique = {(item[0].key, item[1]): item for item in matches}
        if len(unique) != 1:
            rate_limit = next(
                (
                    item
                    for item in attempts
                    if isinstance(item, ConnectorRequestError)
                    and item.code is SourceErrorCode.RATE_LIMITED
                ),
                None,
            )
            if rate_limit is not None and not unique:
                raise rate_limit
            return None
        adapter, year, paths = next(iter(unique.values()))
        base_url = adapter.program_base_url(year)
        if base_url is None:
            return None
        detail_url = urljoin(base_url, paths[0])
        search_key = (year, self._normalize(paper.title))
        venue_scope = (
            "Workshop"
            if adapter.family == "openreview"
            and self._search_workshop_evidence.get(search_key, False)
            else "Main conference"
        )
        evidence = {
            "provider": self.name,
            "url": detail_url,
            "provider_record_id": urlparse(detail_url).path.rstrip("/").rsplit("/", 1)[-1],
            "verification_state": "official_program",
        }
        return PublicationAppearance(
            provider=self.name,
            provider_id=evidence["provider_record_id"],
            venue=f"{adapter.key.upper()} {year}",
            venue_id=f"{adapter.key}-{year}",
            presentation_type=None,
            track=None,
            decision=None,
            url=detail_url,
            venue_scope=venue_scope,
            publication_status="published",
            field_evidence={"venue": (evidence,), "scope": (evidence,)},
        )

    async def _iclr_search_detail_paths(
        self,
        adapter: _ConferenceAdapter,
        year: str,
        title: str,
    ) -> tuple[str, ...]:
        cache_key = (year, self._normalize(title))
        cached = self._search_cache.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        search_url = f"{adapter.base_url}/virtual/{year}/search"
        response = await self._get_bounded(search_url, params={"query": title})
        raise_for_provider_status(response, self.name)
        links = self._parse(response.text).links
        direct = self._find_detail_paths(links, title, year, adapter)
        expected = self._title_keys(title)
        workshop_paths = tuple(
            dict.fromkeys(
                href
                for text, href in links
                if expected.intersection(self._title_keys(text))
                and re.search(
                    rf"/virtual/{re.escape(year)}/workshop/[^/]+/?$",
                    urlparse(href).path,
                )
            )
        )[:4]
        if not workshop_paths:
            self._search_workshop_evidence[cache_key] = False
            self._search_cache[cache_key] = (
                time.monotonic() + 6 * 60 * 60,
                direct,
            )
            return direct
        workshop_responses = await asyncio.gather(
            *(self._get_bounded(urljoin(adapter.base_url, path)) for path in workshop_paths),
            return_exceptions=True,
        )
        nested: list[str] = list(direct)
        for item in workshop_responses:
            if not isinstance(item, httpx.Response) or not item.is_success:
                continue
            nested.extend(
                self._find_detail_paths(
                    self._parse(item.text).links,
                    title,
                    year,
                    adapter,
                )
            )
        result = tuple(dict.fromkeys(nested))[:3]
        self._search_workshop_evidence[cache_key] = True
        self._search_cache[cache_key] = (
            time.monotonic() + 6 * 60 * 60,
            result,
        )
        return result

    @staticmethod
    def _parse(html: str) -> _ProgramHTMLParser:
        parser = _ProgramHTMLParser()
        parser.feed(html)
        # MiniConf pages can expose poster images through structured page data.
        parser.poster_sources.extend(
            unescape(match.group(1)).replace(r"\/", "/")
            for match in re.finditer(
                r'["\'](?:image|thumbnailUrl)["\']\s*:\s*["\']([^"\']+)["\']',
                html,
                flags=re.IGNORECASE,
            )
        )
        return parser

    @classmethod
    def _best_appearance(cls, context: dict[str, SourcePayload]) -> PublicationAppearance | None:
        candidates: list[tuple[int, int, PublicationAppearance]] = []
        source_rank = {
            "openreview": 0,
            "papers_with_code": 1,
            "dblp": 2,
            "openalex": 3,
            "crossref": 4,
        }
        for source in ("openreview", "papers_with_code", "dblp", "openalex", "crossref"):
            payload = context.get(source)
            appearances = payload.data.get("appearances", ()) if payload else ()
            for appearance in appearances:
                if cls._program_target(appearance) is not None:
                    scope_rank = 1 if appearance.venue_scope == "Workshop" else 0
                    candidates.append((scope_rank, source_rank[source], appearance))
        return min(candidates, default=(0, 0, None), key=lambda item: item[:2])[2]

    @classmethod
    def _program_target(
        cls,
        appearance: PublicationAppearance | None,
    ) -> tuple[_ConferenceAdapter, str] | None:
        if appearance is None:
            return None
        venue = appearance.venue.casefold()
        provider_key = next((key for key in cls._adapters if key in venue), None)
        year_match = re.search(r"\b(20\d{2})\b", appearance.venue)
        if provider_key is None or year_match is None:
            return None
        return cls._adapters[provider_key], year_match.group(1)

    @classmethod
    def _find_detail_paths(
        cls,
        links: list[tuple[str, str]],
        title: str,
        year: str,
        adapter: _ConferenceAdapter,
    ) -> tuple[str, ...]:
        expected = cls._title_keys(title)
        matched: list[str] = []
        for text, href in links:
            parsed = urlparse(href)
            if not expected.intersection(cls._title_keys(text)):
                continue
            if adapter.accepts_detail_path(parsed.path, year):
                matched.append(href)
        unique = tuple(dict.fromkeys(matched))
        return tuple(
            sorted(
                unique,
                key=lambda value: (
                    0 if "/oral/" in urlparse(value).path.casefold() else
                    1 if "/poster/" in urlparse(value).path.casefold() else 2
                ),
            )[:3]
        )

    @classmethod
    def _page_matches(cls, parts: list[str], title: str) -> bool:
        expected = cls._title_keys(title)
        return any(expected.intersection(cls._title_keys(part)) for part in parts)

    @classmethod
    def _paper_header(cls, parts: list[str], title: str) -> str:
        abstract_index = next(
            (index for index, part in enumerate(parts) if part.casefold() == "abstract"),
            len(parts),
        )
        expected = cls._title_keys(title)
        title_indexes = [
            index
            for index, part in enumerate(parts[:abstract_index])
            if expected.intersection(cls._title_keys(part))
        ]
        start = title_indexes[-1] + 1 if title_indexes else 0
        return " ".join(parts[start:abstract_index])

    @classmethod
    def _calendar_presentations(cls, html: str, title: str) -> tuple[str, ...]:
        if not html:
            return ()
        expected = cls._title_keys(title)
        found: set[str] = set()
        block_pattern = re.compile(
            r'<div[^>]+class=["\'][^"\']*\b(?P<label>oral|spotlight|highlight)\b[^"\']*["\'][^>]*>(?P<body>.*?)</div>',
            re.IGNORECASE | re.DOTALL,
        )
        for match in block_pattern.finditer(html):
            text = unescape(re.sub(r"<[^>]+>", " ", match.group("body")))
            normalized_text = cls._normalize(text)
            if any(
                key and f" {key} " in f" {normalized_text} "
                for key in expected
            ):
                found.add(match.group("label").title())
        return tuple(
            label for label in ("Oral", "Spotlight", "Highlight") if label in found
        )

    @classmethod
    def _presentation_types(
        cls,
        detail_url: str,
        parts: list[str],
        title: str,
    ) -> tuple[str, ...]:
        header = cls._paper_header(parts, title)
        path = urlparse(detail_url).path.casefold()
        return tuple(
            label
            for label in ("Oral", "Spotlight", "Highlight", "Poster")
            if (label == "Oral" and "/oral/" in path)
            or (label == "Poster" and "/poster/" in path)
            or re.search(rf"\b{label}\b", header, re.IGNORECASE)
        )

    @classmethod
    def _venue_scope(
        cls,
        appearance: PublicationAppearance,
        parts: list[str],
        title: str,
    ) -> str:
        if appearance.venue_scope == "Workshop":
            return "Workshop"
        header = cls._paper_header(parts, title)
        evidence = " ".join(filter(None, (appearance.venue, appearance.track, header)))
        return "Workshop" if re.search(r"\bworkshop\b", evidence, re.IGNORECASE) else "Main conference"

    async def _verified_media_resources(
        self,
        parser: _ProgramHTMLParser,
        detail_url: str,
        paper_title: str,
    ) -> list[ResearchArtifact]:
        del paper_title
        candidates = self._media_candidates(parser, detail_url, "official_program")
        return await self._validate_candidates(candidates[:2], detail_url)

    @classmethod
    def _media_candidates(
        cls,
        parser: _ProgramHTMLParser,
        base_url: str,
        verification_state: str,
    ) -> list[tuple[ArtifactKind, str, str, str]]:
        candidates: list[tuple[ArtifactKind, str, str, str]] = []
        for text, href in parser.links:
            lowered = text.casefold()
            url = urljoin(base_url, href)
            if "poster" in lowered and cls._is_poster_asset(url):
                candidates.append((ArtifactKind.POSTER, "Conference poster", url, verification_state))
            elif any(label in lowered for label in ("video", "recording", "talk")) and cls._is_video_asset(url):
                label = "Demo video" if "demo" in lowered else "Presentation video"
                candidates.append((ArtifactKind.VIDEO, label, url, verification_state))
        for source in parser.poster_sources:
            url = urljoin(base_url, source)
            if cls._is_official_poster_asset(url):
                candidates.append((ArtifactKind.POSTER, "Conference poster", url, verification_state))
        for source in parser.media_sources:
            url = urljoin(base_url, source)
            if cls._is_video_asset(url):
                candidates.append((ArtifactKind.VIDEO, "Official paper video", url, verification_state))
        seen: set[str] = set()
        unique = [
            item
            for item in candidates
            if not (item[2].split("#", 1)[0] in seen or seen.add(item[2].split("#", 1)[0]))
        ]
        return [
            next(item for item in unique if item[0] is kind)
            for kind in (ArtifactKind.POSTER, ArtifactKind.VIDEO)
            if any(item[0] is kind for item in unique)
        ]

    async def _validate_candidates(
        self,
        candidates: list[tuple[ArtifactKind, str, str, str]],
        source_page: str,
    ) -> list[ResearchArtifact]:
        results = await asyncio.gather(
            *(
                self._validate_media(kind, label, url, state, source_page)
                for kind, label, url, state in candidates
            ),
            return_exceptions=True,
        )
        return [item for item in results if isinstance(item, ResearchArtifact)]

    async def _validate_media(
        self,
        kind: ArtifactKind,
        label: str,
        url: str,
        verification_state: str,
        source_page: str,
    ) -> ResearchArtifact | None:
        if not self._is_public_url(url):
            return None
        try:
            response = await self._client.head(
                url,
                timeout=self._media_timeout_seconds,
                follow_redirects=True,
            )
            if response.status_code in {405, 501}:
                response = await self._client.get(
                    url,
                    headers={"Range": "bytes=0-0"},
                    timeout=self._media_timeout_seconds,
                    follow_redirects=True,
                )
            if not response.is_success:
                return None
        except httpx.HTTPError:
            return None
        content_type = response.headers.get("content-type", "").split(";", 1)[0].casefold()
        final_url = str(response.url)
        if not self._is_public_url(final_url):
            return None
        host = (urlparse(final_url).hostname or "").casefold()
        if kind is ArtifactKind.POSTER:
            if not (content_type.startswith("image/") or content_type == "application/pdf"):
                return None
            media_type = "image" if content_type.startswith("image/") else "pdf"
        else:
            if not (
                content_type.startswith("video/")
                or any(provider in host for provider in self._video_hosts)
            ):
                return None
            media_type = "video"
        public_url = self._external_video_url(final_url) if kind is ArtifactKind.VIDEO else final_url
        return ResearchArtifact(
            kind=kind,
            provider_id=label,
            url=public_url,
            metadata={
                "source": self.name,
                "verification_state": verification_state,
                "relationship": "official_conference_media",
                "reason": "Linked from the official conference program page",
                "source_page_url": source_page,
                "content_type": content_type,
                "media_type": media_type,
                "availability": "available",
            },
        )

    @staticmethod
    def _normalize(value: str) -> str:
        normalized = unicodedata.normalize("NFKC", value).casefold()
        return " ".join(
            "".join(
                character if character.isalnum() else " "
                for character in normalized
            ).split()
        )

    @classmethod
    def _title_keys(cls, value: str) -> set[str]:
        normalized = cls._normalize(value)
        keys = {normalized}
        if normalized.startswith("t re thinking "):
            keys.add(normalized.removeprefix("t "))
        return keys

    @staticmethod
    def _is_public_url(value: str) -> bool:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        try:
            address = ipaddress.ip_address(parsed.hostname)
            return not (address.is_private or address.is_loopback or address.is_link_local)
        except ValueError:
            return parsed.hostname.casefold() not in {"localhost"}

    @classmethod
    def _is_poster_asset(cls, value: str) -> bool:
        if not cls._is_public_url(value):
            return False
        path = urlparse(value).path.casefold()
        return "posterpdf" in path or path.endswith((".pdf", ".png", ".jpg", ".jpeg", ".webp"))

    @classmethod
    def _is_official_poster_asset(cls, value: str) -> bool:
        if not cls._is_poster_asset(value):
            return False
        return "poster" in urlparse(value).path.casefold()

    @classmethod
    def _is_video_asset(cls, value: str) -> bool:
        if not cls._is_public_url(value):
            return False
        parsed = urlparse(value)
        host = (parsed.hostname or "").casefold()
        path = parsed.path.casefold()
        return any(provider in host for provider in cls._video_hosts) or path.endswith((".mp4", ".webm"))

    @staticmethod
    def _external_video_url(value: str) -> str:
        parsed = urlparse(value)
        host = (parsed.hostname or "").casefold()
        path_parts = [part for part in parsed.path.split("/") if part]
        if host in {
            "www.youtube.com",
            "youtube.com",
            "www.youtube-nocookie.com",
            "youtube-nocookie.com",
        } and len(path_parts) >= 2 and path_parts[0].casefold() == "embed":
            return f"https://www.youtube.com/watch?v={path_parts[1]}"
        return value
