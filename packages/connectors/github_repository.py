from __future__ import annotations

import base64
import html as html_module
import ipaddress
import re
from urllib.parse import urlparse

import httpx

from packages.connectors.errors import raise_for_provider_status
from packages.domain import ArtifactKind, PaperIdentity, ResearchArtifact, SourcePayload


class GitHubRepositoryConnector:
    """Find one cross-checked repository candidate from README and title evidence."""

    name = "github_repository"
    _cache_revision = 21
    _paper_pdf_probe_bytes = 1024 * 1024
    _repository_search_limit = 5
    _negative_relationship_patterns = (
        r"\bindependent\s+(?:reimplementation|implementation|reproduction)\b",
        r"\bunofficial\s+(?:reimplementation|implementation|reproduction|repository)\b",
        r"\bno\s+(?:official|reference)\s+code\s+(?:was\s+)?released\b",
        r"\bnot\s+(?:an?\s+)?official\s+(?:implementation|repository|release)\b",
    )

    def __init__(
        self,
        *,
        token: str | None = None,
        client: httpx.AsyncClient | None = None,
        paper_client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.github.com",
        paper_endpoint: str = "https://arxiv.org",
        timeout_seconds: float = 5.0,
    ) -> None:
        self._authenticated = bool(token)
        self._owns_client = client is None
        self._owns_paper_client = paper_client is None
        self._client = client or httpx.AsyncClient(
            base_url=endpoint,
            headers={
                **({"Authorization": f"Bearer {token}"} if token else {}),
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "Paperdex/0.1",
            },
            timeout=timeout_seconds,
            follow_redirects=True,
        )
        self._paper_client = paper_client or httpx.AsyncClient(
            base_url=paper_endpoint,
            headers={"User-Agent": "Paperdex/0.1"},
            timeout=timeout_seconds,
        )

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        return await self.fetch_with_context(paper, {})

    async def fetch_with_context(
        self,
        paper: PaperIdentity,
        context: dict[str, SourcePayload],
    ) -> SourcePayload:
        if not paper.arxiv_id:
            return SourcePayload(self.name, {}, "https://github.com")

        contextual_candidates = self._context_repositories(context)
        paper_response = await self._paper_client.get(f"/html/{paper.arxiv_id}")
        provenance_url = str(paper_response.request.url)
        paper_discovery = "paper_html"
        paper_project_pages: list[str] = []
        if paper_response.status_code == 404:
            # arXiv HTML is not available for every paper/version. Provider
            # candidates can still be validated against the GitHub README.
            paper_candidates = []
        else:
            raise_for_provider_status(paper_response, self.name)
            paper_candidates = self._github_repositories_in_paper(paper_response.text)
            paper_project_pages = self._declared_project_pages(paper_response.text)

        project_candidates = await self._project_page_repositories(
            context,
            paper,
        )
        if paper_project_pages:
            project_candidates.update(
                await self._project_page_repositories(
                    {},
                    paper,
                    extra_pages=[
                        ("paper_html_project_page", url)
                        for url in paper_project_pages
                    ],
                )
            )

        # arXiv's abstract page often exposes an official project URL in the
        # Comments field even when the experimental HTML and PDF byte probe do
        # not expose it. Follow only URLs explicitly labelled as a project
        # page/site, then require the linked repository README to cite the
        # selected paper before returning it.
        if not paper_candidates and not project_candidates:
            abstract_project_pages = await self._arxiv_abstract_project_pages(
                paper.arxiv_id
            )
            if abstract_project_pages:
                project_candidates.update(
                    await self._project_page_repositories(
                        {},
                        paper,
                        extra_pages=[
                            ("arxiv_abstract_project_page", url)
                            for url in abstract_project_pages
                        ],
                    )
                )

        # The paper is stronger evidence than global GitHub search. Probe only
        # the first PDF megabyte when HTML and project pages did not expose a
        # repository; indexed candidates do not suppress this bounded check.
        # This keeps PWC/HF useful as candidate suppliers without allowing them
        # to replace evidence authored into the selected paper itself.
        search_candidates: dict[str, set[str]] = {}
        if (
            not paper_candidates
            and not project_candidates
        ):
            paper_candidates, paper_project_pages = await self._paper_pdf_links(
                paper.arxiv_id
            )
            paper_discovery = "paper_pdf_range"
            if paper_project_pages:
                project_candidates.update(
                    await self._project_page_repositories(
                        {},
                        paper,
                        extra_pages=[
                            ("paper_pdf_project_page", url)
                            for url in paper_project_pages
                        ],
                    )
                )
        # Exact-title repository search is a last-resort candidate supplier.
        # It is cheaper but less authoritative than a direct paper link and
        # therefore runs only after the bounded paper probe found no candidate.
        if (
            self._authenticated
            and (not paper_candidates or len(paper_candidates) > 1)
            and not contextual_candidates
            and not project_candidates
        ):
            search_candidates = await self._repository_search_candidates(paper)
        if (
            not paper_candidates
            and not project_candidates
            and not contextual_candidates
            and not search_candidates
        ):
            return SourcePayload(
                source=self.name,
                data={},
                provenance_url=provenance_url,
            )
        candidates: list[str] = []
        seen_candidates: set[str] = set()
        # Direct paper and indexed project-page links are stronger than index
        # candidates. Normalize before applying the request budget so the same
        # repository with different casing cannot crowd out stronger evidence.
        for provider_id in (
            *paper_candidates,
            *project_candidates,
            *contextual_candidates,
            *search_candidates,
        ):
            normalized_id = provider_id.casefold()
            if normalized_id in seen_candidates:
                continue
            seen_candidates.add(normalized_id)
            candidates.append(provider_id)
        confirmed_by_repository: dict[
            str,
            tuple[str, set[str], bool, bool, set[str], str | None],
        ] = {}
        context_sources_by_id = self._sources_by_normalized_id(contextual_candidates)
        project_sources_by_id = self._sources_by_normalized_id(project_candidates)
        search_sources_by_id = self._sources_by_normalized_id(search_candidates)
        paper_candidate_ids = {candidate.casefold() for candidate in paper_candidates}
        project_candidate_ids = {candidate.casefold() for candidate in project_candidates}
        paper_and_pwc: dict[str, tuple[str, set[str], set[str]]] = {}
        for provider_id in candidates[:3]:
            resolved = await self._resolve_repository(provider_id)
            if resolved is None:
                continue
            canonical_id, repository_url = resolved
            normalized_provider_id = provider_id.casefold()
            index_sources = set(context_sources_by_id.get(normalized_provider_id, set()))
            index_sources.update(project_sources_by_id.get(normalized_provider_id, set()))
            index_sources.update(search_sources_by_id.get(normalized_provider_id, set()))
            if normalized_provider_id in paper_candidate_ids and "papers_with_code" in index_sources:
                previous_overlap = paper_and_pwc.get(canonical_id)
                candidate_ids = {provider_id}
                if previous_overlap is not None:
                    index_sources.update(previous_overlap[1])
                    candidate_ids.update(previous_overlap[2])
                paper_and_pwc[canonical_id] = (
                    repository_url,
                    index_sources,
                    candidate_ids,
                )
            confirms_paper, negative_reason = await self._readme_evidence(
                canonical_id,
                paper,
            )
            if not confirms_paper:
                continue
            previous = confirmed_by_repository.get(canonical_id)
            paper_links_repository = normalized_provider_id in paper_candidate_ids
            project_links_repository = normalized_provider_id in project_candidate_ids
            candidate_ids = {provider_id}
            if previous is not None:
                index_sources.update(previous[1])
                paper_links_repository = paper_links_repository or previous[2]
                project_links_repository = project_links_repository or previous[3]
                candidate_ids.update(previous[4])
                negative_reason = negative_reason or previous[5]
            confirmed_by_repository[canonical_id] = (
                repository_url,
                index_sources,
                paper_links_repository,
                project_links_repository,
                candidate_ids,
                negative_reason,
            )

        if len(paper_and_pwc) == 1:
            provider_id, (repository_url, index_sources, candidate_ids) = next(
                iter(paper_and_pwc.items())
            )
            overlap_evidence = confirmed_by_repository.get(provider_id)
            if overlap_evidence is not None and overlap_evidence[5]:
                paper_and_pwc = {}
            else:
                artifact = ResearchArtifact(
                    kind=ArtifactKind.REPOSITORY,
                    provider_id=provider_id,
                    url=repository_url,
                    metadata={
                        "source": self.name,
                        "relationship": "paper_and_pwc_cross_checked_repository",
                        "discovered_by": f"{paper_discovery}_and_papers_with_code",
                        "confidence": "strong",
                        "verification_state": "cross_confirmed",
                        "reason": "The selected paper links this repository and Papers with Code independently lists the same canonical URL",
                        "evidence_sources": tuple(sorted(index_sources)),
                        "replaces_provider_ids": tuple(
                            sorted(candidate for candidate in candidate_ids if candidate != provider_id)
                        ),
                    },
                )
                return SourcePayload(
                    source=self.name,
                    data={"resources": (artifact,), "cache_revision": self._cache_revision},
                    provenance_url=provenance_url,
                )

        if len(confirmed_by_repository) != 1:
            # arXiv abstracts sometimes state the implementation URL directly
            # even when the repository README does not link back to the paper.
            # Accept only one URL that appears next to an explicit source-code
            # claim; a bare GitHub link can still be a dependency or baseline.
            abstract_claims = await self._arxiv_abstract_code_claims(paper.arxiv_id)
            if len(abstract_claims) == 1:
                claimed_id = abstract_claims[0]
                resolved = await self._resolve_repository(claimed_id)
                if resolved is not None:
                    canonical_id, repository_url = resolved
                    artifact = ResearchArtifact(
                        kind=ArtifactKind.REPOSITORY,
                        provider_id=canonical_id,
                        url=repository_url,
                        metadata={
                            "source": self.name,
                            "relationship": "paper_declared_source_code",
                            "confidence": "strong",
                            "verification_state": "paper_linked",
                            "reason": "The arXiv abstract explicitly identifies this URL as the source code repository",
                            "evidence_sources": ("arxiv_abstract",),
                            "replaces_provider_ids": (
                                (claimed_id,) if claimed_id != canonical_id else ()
                            ),
                        },
                    )
                    return SourcePayload(
                        source=self.name,
                        data={"resources": (artifact,), "cache_revision": self._cache_revision},
                        provenance_url=f"https://arxiv.org/abs/{paper.arxiv_id}",
                    )

        if len(confirmed_by_repository) != 1:
            # A PDF can contain cited repositories as well as the authors' code.
            # Keep precision-first behavior: disambiguate only when exactly one
            # README-confirmed candidate is also linked by the selected paper or
            # its indexed project page.
            independently_supported = {
                provider_id: evidence
                for provider_id, evidence in confirmed_by_repository.items()
                if (
                    evidence[3]
                    or (evidence[2] and evidence[1])
                    or len(evidence[1]) >= 2
                    or "github_repository_search" in evidence[1]
                )
            }
            if len(independently_supported) == 1:
                confirmed_by_repository = independently_supported
            else:
                return SourcePayload(
                    source=self.name,
                    data={},
                    provenance_url=provenance_url,
                )

        if len(confirmed_by_repository) != 1:
            return SourcePayload(
                source=self.name,
                data={},
                provenance_url=provenance_url,
            )

        provider_id, (
            repository_url,
            index_sources,
            paper_links_repository,
            project_links_repository,
            candidate_ids,
            negative_reason,
        ) = next(iter(confirmed_by_repository.items()))
        trusted_index_sources = index_sources - {"papers_with_code_unverified"}
        cross_indexed = (
            len(trusted_index_sources) >= 2
            or {
                "hugging_face",
                "papers_with_code_unverified",
            }.issubset(index_sources)
        )
        if negative_reason:
            artifact = ResearchArtifact(
                kind=ArtifactKind.REPOSITORY,
                provider_id=provider_id,
                url=repository_url,
                metadata={
                    "source": self.name,
                    "relationship": "independent_implementation",
                    "confidence": "low",
                    "verification_state": "rejected",
                    "reason": negative_reason,
                    "evidence_sources": tuple(sorted(index_sources)),
                    "replaces_provider_ids": tuple(sorted(candidate_ids)),
                },
            )
            return SourcePayload(
                source=self.name,
                data={"resources": (artifact,), "cache_revision": self._cache_revision},
                provenance_url=provenance_url,
            )

        # Paper↔README reciprocity can also describe a survey, reading list, or
        # cited dependency. Require one independent implementation signal:
        # an indexed project page, a paper link plus an index, or agreement
        # across two indexes. A bare reciprocal link remains only a candidate.
        independently_verified = (
            project_links_repository
            or (
                paper_links_repository
                and (
                    bool(trusted_index_sources)
                    or paper_discovery == "paper_pdf_range"
                )
            )
            or cross_indexed
        )
        if not independently_verified:
            discovered_by_search = "github_repository_search" in index_sources
            discovered_by_paper = paper_links_repository and not index_sources
            artifact = ResearchArtifact(
                kind=ArtifactKind.REPOSITORY,
                provider_id=provider_id,
                url=repository_url,
                metadata={
                    "source": self.name,
                    "relationship": (
                        "repository_search_readme_candidate"
                        if discovered_by_search
                        else "paper_readme_reciprocal_candidate"
                        if discovered_by_paper
                        else "pwc_readme_confirmed_candidate"
                    ),
                    "confidence": "medium",
                    "verification_state": "index_linked",
                    "is_official_claim": bool(
                        {"papers_with_code", "github_repository_search"}
                        & index_sources
                    ),
                    "reason": (
                        "GitHub repository metadata describes this as an official or reference implementation and the README cites the exact paper; ownership is not independently verified"
                        if discovered_by_search
                        else "The paper and README link each other, but no independent index or official project page identifies this as the implementation"
                        if discovered_by_paper
                        else "Papers with Code lists this as official and the README cites the paper; ownership is not independently verified"
                    ),
                    "evidence_sources": tuple(sorted(index_sources)),
                    "replaces_provider_ids": tuple(sorted(candidate_ids)),
                },
            )
            return SourcePayload(
                source=self.name,
                data={"resources": (artifact,), "cache_revision": self._cache_revision},
                provenance_url=provenance_url,
            )
        artifact = ResearchArtifact(
            kind=ArtifactKind.REPOSITORY,
            provider_id=provider_id,
            url=repository_url,
            metadata={
                "source": self.name,
                "relationship": "cross_checked_repository",
                "discovered_by": (
                    f"{paper_discovery}_and_github_readme"
                    if paper_links_repository
                    else "paper_pdf_project_page_and_github_readme"
                    if "paper_pdf_project_page" in index_sources
                    else "project_page_and_github_readme"
                    if project_links_repository
                    else "provider_candidates_and_github_readme"
                ),
                "confidence": "strong",
                "verification_state": "cross_confirmed",
                "reason": (
                    "The paper links this repository and its README links back to the paper"
                    if paper_links_repository
                    else "A project page linked by the paper links this repository and its README links back to the paper"
                    if "paper_pdf_project_page" in index_sources
                    else "An indexed project page links this repository and its README links back to the paper"
                    if project_links_repository
                    else "The repository README links the paper and the same URL is supported by multiple paper indexes"
                    if cross_indexed
                    else "The repository README links back to the paper and confirms the indexed candidate"
                ),
                "evidence_sources": tuple(sorted(index_sources)),
                "replaces_provider_ids": tuple(
                    sorted(candidate for candidate in candidate_ids if candidate != provider_id)
                ),
            },
        )
        return SourcePayload(
            source=self.name,
            data={"resources": (artifact,), "cache_revision": self._cache_revision},
            provenance_url=provenance_url,
        )

    async def _repository_search_candidates(
        self,
        paper: PaperIdentity,
    ) -> dict[str, set[str]]:
        """Find self-declared official/reference repositories by exact title.

        Repository search is only a candidate supplier. A result still has to
        cite the selected paper in its README and is never promoted to the
        cross-confirmed tier from this signal alone.
        """
        title = " ".join(paper.title.split())[:180]
        if not title:
            return {}
        try:
            response = await self._client.get(
                "/search/repositories",
                params={
                    "q": f'"{title}" in:name,description,readme fork:false archived:false',
                    "per_page": self._repository_search_limit,
                },
            )
            if response.status_code in {403, 404, 422, 429}:
                return {}
            raise_for_provider_status(response, self.name)
            items = response.json().get("items", [])
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            return {}

        candidates: dict[str, set[str]] = {}
        implementation_claim = re.compile(
            r"\b(?:official|reference)\s+(?:code|implementation|repository|repo)\b",
            re.IGNORECASE,
        )
        broader_implementation_claim = re.compile(
            r"\b(?:implementation\s+of|code\s+(?:for|of)|"
            r"authors?['’]s?\s+(?:code|implementation))\b",
            re.IGNORECASE,
        )
        for item in items[: self._repository_search_limit]:
            if not isinstance(item, dict):
                continue
            if item.get("fork") or item.get("archived") or item.get("disabled"):
                continue
            provider_id = item.get("full_name")
            description = item.get("description")
            if not isinstance(provider_id, str) or "/" not in provider_id:
                continue
            if not isinstance(description, str) or not (
                implementation_claim.search(description)
                or broader_implementation_claim.search(description)
            ):
                continue
            candidates.setdefault(provider_id, set()).add("github_repository_search")
        return candidates

    async def _paper_pdf_links(self, arxiv_id: str) -> tuple[list[str], list[str]]:
        """Probe the first PDF megabyte for repository and GitHub Pages links."""
        try:
            data = bytearray()
            async with self._paper_client.stream(
                "GET",
                f"/pdf/{arxiv_id}",
                headers={"Range": f"bytes=0-{self._paper_pdf_probe_bytes - 1}"},
            ) as response:
                if response.status_code == 404:
                    return [], []
                raise_for_provider_status(response, self.name)
                async for chunk in response.aiter_bytes():
                    remaining = self._paper_pdf_probe_bytes - len(data)
                    if remaining <= 0:
                        break
                    data.extend(chunk[:remaining])
                    if len(data) >= self._paper_pdf_probe_bytes:
                        break
        except httpx.HTTPError:
            return [], []
        # URLs embedded in a PDF are ASCII-compatible. Latin-1 preserves every
        # byte and avoids the cost/risk of a full PDF parser.
        text = data.decode("latin-1", errors="ignore")
        return (
            self._github_repositories_in_paper(text),
            self._github_pages_in_paper(text),
        )

    async def _arxiv_abstract_code_claims(self, arxiv_id: str) -> list[str]:
        try:
            response = await self._paper_client.get(f"/abs/{arxiv_id}")
            if response.status_code == 404:
                return []
            raise_for_provider_status(response, self.name)
        except httpx.HTTPError:
            return []
        html = response.text
        claims: list[str] = []
        url_pattern = re.compile(
            r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
            re.IGNORECASE,
        )
        claim_pattern = re.compile(
            r"\b(?:source\s+code|official\s+(?:code|implementation)|"
            r"code\s+(?:is|will\s+be)\s+(?:publicly\s+)?(?:available|released)|"
            r"implementation\s+(?:is|will\s+be)\s+(?:publicly\s+)?available)\b",
            re.IGNORECASE,
        )
        for match in url_pattern.finditer(html):
            window = html[max(0, match.start() - 260): min(len(html), match.end() + 120)]
            if not claim_pattern.search(window):
                continue
            provider_id = match.group(1).removesuffix(".git").strip("./")
            if provider_id.casefold() in {"arxiv/html_feedback", "brucemiller/latexml"}:
                continue
            claims.append(provider_id)
        return list(dict.fromkeys(claims))[:2]

    async def _arxiv_abstract_project_pages(self, arxiv_id: str) -> list[str]:
        """Return project pages explicitly declared in arXiv's Comments area."""
        try:
            response = await self._paper_client.get(f"/abs/{arxiv_id}")
            if response.status_code == 404:
                return []
            raise_for_provider_status(response, self.name)
        except httpx.HTTPError:
            return []
        return self._declared_project_pages(response.text)

    @staticmethod
    def _context_repositories(
        context: dict[str, SourcePayload],
    ) -> dict[str, set[str]]:
        repositories: dict[str, set[str]] = {}
        canonical_ids: dict[str, str] = {}
        for source in ("papers_with_code", "hugging_face"):
            payload = context.get(source)
            if payload is None:
                continue
            for resource in payload.data.get("resources", ()):
                if getattr(resource, "kind", None) is not ArtifactKind.REPOSITORY:
                    continue
                provider_id = getattr(resource, "provider_id", None)
                if not isinstance(provider_id, str) or "/" not in provider_id:
                    continue
                evidence_source = source
                if source == "papers_with_code":
                    metadata = getattr(resource, "metadata", {}) or {}
                    # PWC can return related/evaluation repositories alongside
                    # its curated official implementation. Keep those as
                    # candidates, but never let a non-official row become the
                    # independent PWC evidence required for strong promotion.
                    if metadata.get("verification_state") == "unverified":
                        evidence_source = "papers_with_code_unverified"
                normalized_id = provider_id.casefold()
                canonical_id = canonical_ids.setdefault(normalized_id, provider_id)
                repositories.setdefault(canonical_id, set()).add(evidence_source)
        return repositories

    @staticmethod
    def _sources_by_normalized_id(
        candidates: dict[str, set[str]],
    ) -> dict[str, set[str]]:
        """Merge evidence for canonical GitHub IDs without case sensitivity."""
        normalized: dict[str, set[str]] = {}
        for provider_id, sources in candidates.items():
            normalized.setdefault(provider_id.casefold(), set()).update(sources)
        return normalized

    async def _project_page_repositories(
        self,
        context: dict[str, SourcePayload],
        paper: PaperIdentity,
        *,
        extra_pages: list[tuple[str, str]] | None = None,
    ) -> dict[str, set[str]]:
        pages: list[tuple[str, str]] = []
        for source in ("papers_with_code", "hugging_face"):
            payload = context.get(source)
            if payload is None:
                continue
            for resource in payload.data.get("resources", ()):
                if getattr(resource, "kind", None) is not ArtifactKind.PROJECT_PAGE:
                    continue
                url = getattr(resource, "url", None)
                if isinstance(url, str) and url.startswith(("http://", "https://")):
                    pages.append((source, url))
        pages.extend(extra_pages or [])

        repositories: dict[str, set[str]] = {}
        for source, url in pages[:2]:
            page_repositories: set[str] = set()
            try:
                response = await self._paper_client.get(url)
                if response.status_code == 200:
                    for provider_id in self._github_repositories_in_paper(response.text):
                        repositories.setdefault(provider_id, set()).add(source)
                        page_repositories.add(provider_id)
            except httpx.HTTPError:
                pass

            # An official GitHub Pages project can become stale while the
            # organization's repository remains active. Search only inside
            # that same owner namespace, never across all of GitHub.
            owner = self._github_pages_owner(url)
            if owner and not page_repositories:
                try:
                    search = await self._client.get(
                        "/search/code",
                        params={"q": f'"{paper.arxiv_id}" org:{owner}'},
                    )
                    if search.status_code == 200:
                        provider_ids = list(
                            dict.fromkeys(
                                item.get("repository", {}).get("full_name")
                                for item in search.json().get("items", [])[:5]
                                if isinstance(item, dict)
                                and isinstance(
                                    item.get("repository", {}).get("full_name"),
                                    str,
                                )
                            )
                        )
                        page_repository = self._github_pages_repository(url)
                        implementation_ids = [
                            provider_id
                            for provider_id in provider_ids
                            if not page_repository
                            or provider_id.casefold() != page_repository.casefold()
                        ]
                        # A GitHub Pages source repository often contains the
                        # paper ID but is not the implementation. Prefer other
                        # repositories in the same owner; retain the page repo
                        # only when it is the sole candidate.
                        for provider_id in (implementation_ids or provider_ids)[:3]:
                            if "/" in provider_id:
                                repositories.setdefault(provider_id, set()).add(source)
                except (httpx.HTTPError, ValueError, TypeError):
                    pass
        return repositories

    @staticmethod
    def _github_pages_owner(url: str) -> str | None:
        hostname = (urlparse(url).hostname or "").casefold()
        if not hostname.endswith(".github.io"):
            return None
        owner = hostname.removesuffix(".github.io")
        return owner if owner and "." not in owner else None

    @classmethod
    def _github_pages_repository(cls, url: str) -> str | None:
        owner = cls._github_pages_owner(url)
        path_parts = [part for part in urlparse(url).path.split("/") if part]
        if not owner or not path_parts:
            return None
        return f"{owner}/{path_parts[0]}"

    @staticmethod
    def _github_pages_in_paper(value: str) -> list[str]:
        matches = re.findall(
            r"https?://[A-Za-z0-9_.-]+\.github\.io(?:/[A-Za-z0-9_./%-]*)?",
            value,
            flags=re.IGNORECASE,
        )
        return list(dict.fromkeys(match.rstrip("./") for match in matches))[:2]

    @classmethod
    def _declared_project_pages(cls, value: str) -> list[str]:
        """Extract public URLs next to an explicit project-page declaration."""
        decoded = html_module.unescape(value)
        anchor_pattern = re.compile(
            r"href\s*=\s*['\"](https?://[^'\"<>\s]+)['\"]",
            re.IGNORECASE,
        )
        declaration_pattern = re.compile(
            r"\b(?:project\s+(?:page|site|website)|paper\s+website)\b",
            re.IGNORECASE,
        )
        pages: list[str] = []
        for match in anchor_pattern.finditer(decoded):
            window = decoded[max(0, match.start() - 220): min(len(decoded), match.end() + 120)]
            if not declaration_pattern.search(window):
                continue
            url = match.group(1).rstrip(".,;)")
            if not cls._is_public_project_url(url):
                continue
            if url not in pages:
                pages.append(url)
        return pages[:2]

    @staticmethod
    def _is_public_project_url(value: str) -> bool:
        parsed = urlparse(value)
        hostname = parsed.hostname
        if parsed.scheme not in {"http", "https"} or not hostname:
            return False
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            return hostname.casefold() not in {
                "localhost",
                "arxiv.org",
                "www.arxiv.org",
                "github.com",
                "www.github.com",
            }
        return not (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
        if self._owns_paper_client:
            await self._paper_client.aclose()

    @classmethod
    def _github_repositories_in_paper(cls, html: str) -> list[str]:
        matches = re.findall(
            r"https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
            html,
            flags=re.IGNORECASE,
        )
        ignored = {"arxiv/html_feedback", "brucemiller/latexml"}
        unique: list[str] = []
        for match in matches:
            provider_id = match.removesuffix(".git").strip("./")
            if provider_id.casefold() in ignored or provider_id in unique:
                continue
            unique.append(provider_id)
        return unique

    async def _readme_evidence(
        self,
        provider_id: str,
        paper: PaperIdentity,
    ) -> tuple[bool, str | None]:
        response = await self._client.get(f"/repos/{provider_id}/readme")
        if response.status_code == 404:
            return False, None
        raise_for_provider_status(response, self.name)
        payload = response.json()
        content = payload.get("content")
        if not isinstance(content, str):
            return False, None
        try:
            readme = base64.b64decode(content).decode("utf-8", errors="ignore")
        except (ValueError, TypeError):
            return False, None
        normalized_readme = self._normalize(readme)
        confirms_paper = (
            paper.arxiv_id in readme
            or self._normalize(paper.title) in normalized_readme
        )
        if not confirms_paper:
            return False, None
        for pattern in self._negative_relationship_patterns:
            if re.search(pattern, normalized_readme, re.IGNORECASE):
                return (
                    True,
                    "The repository describes itself as an independent or unofficial implementation, so it is not treated as official code",
                )
        return True, None

    async def _resolve_repository(self, provider_id: str) -> tuple[str, str] | None:
        """Resolve renamed or transferred repositories before checking README."""
        response = await self._client.get(f"/repos/{provider_id}")
        if response.status_code == 404:
            return None
        if response.status_code in {301, 302, 307, 308}:
            location = response.headers.get("location")
            if not location:
                return None
            response = await self._client.get(location)
        raise_for_provider_status(response, self.name)
        payload = response.json()
        canonical_id = payload.get("full_name")
        repository_url = payload.get("html_url")
        if not isinstance(canonical_id, str) or "/" not in canonical_id:
            return None
        if not isinstance(repository_url, str) or urlparse(repository_url).netloc != "github.com":
            repository_url = f"https://github.com/{canonical_id}"
        return canonical_id, repository_url

    @staticmethod
    def _normalize(value: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))
