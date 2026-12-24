from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from difflib import SequenceMatcher
import hashlib
import json
import secrets
import time
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta, timezone
import math
import re
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from packages.connectors import (
    AIDeadlinesClient,
    ArxivResolver,
    ConferenceProgramConnector,
    public_conference_support,
    CONFERENCE_REFERENCE_CATALOGS,
    CrossrefPublicationConnector,
    DblpConnector,
    GitHubRepositoryConnector,
    HuggingFacePapersConnector,
    HuggingFaceConferenceConnector,
    JournalCatalogConnector,
    OpenReviewConnector,
    OpenAlexConnector,
    PapersWithCodeConnector,
    ResearchConnector,
    SemanticScholarConnector,
    public_journal_support,
)
from packages.connectors.errors import ConnectorRequestError
from packages.domain import (
    InvalidPaperQuery,
    OrchestrationEvent,
    PaperIdentity,
    PaperQuery,
    SourceErrorCode,
    utc_now,
    parse_paper_query,
)
from packages.domain.query import AI_DISCOVERY_CATEGORIES
from packages.domain.title_matching import title_match_rank
from packages.orchestration import OrchestrationEngine, WorkspaceOrchestrator
from packages.orchestration.recommendations import RecommendationCoordinator
from packages.settings import PROVIDER_KEY_FIELDS, get_settings, read_provider_keys, update_provider_keys
from packages.storage import CacheCoordinator, SQLiteWorkspaceRepository


class PaperResolver(Protocol):
    async def search(self, query: PaperQuery) -> tuple[Any, ...]: ...


class CitationProvider(Protocol):
    async def fetch_citations(
        self,
        paper: PaperIdentity,
        *,
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, Any]: ...


class CitationProviderChain:
    """Choose the available citation index with the broadest valid coverage."""

    def __init__(self, providers: Sequence[CitationProvider]) -> None:
        self._providers = tuple(providers)

    async def fetch_citations(
        self,
        paper: PaperIdentity,
        *,
        offset: int = 0,
        limit: int = 20,
        preferred_provider: str | None = None,
        known_totals: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        known_totals = known_totals or {}
        providers = tuple(
            provider
            for provider in self._providers
            if preferred_provider is None
            or getattr(provider, "name", None) == preferred_provider
        )
        if preferred_provider is not None and not providers:
            raise ValueError("unknown citation provider")

        async def fetch_one(
            provider: CitationProvider,
        ) -> tuple[dict[str, Any] | None, ConnectorRequestError | None]:
            for attempt in range(2):
                try:
                    result = await provider.fetch_citations(
                        paper,
                        offset=offset,
                        limit=limit,
                    )
                except ConnectorRequestError as exc:
                    if (
                        attempt == 0
                        and exc.code is SourceErrorCode.PROVIDER_UNAVAILABLE
                    ):
                        await asyncio.sleep(0.2)
                        continue
                    return None, exc
                except (ValueError, TypeError, httpx.HTTPError):
                    if attempt == 0:
                        await asyncio.sleep(0.2)
                        continue
                    return None, ConnectorRequestError(
                        getattr(provider, "name", "citation_provider"),
                        SourceErrorCode.PROVIDER_UNAVAILABLE,
                        "citation data is temporarily unavailable",
                    )
                result.setdefault("provider", getattr(provider, "name", "unknown"))
                return result, None
            raise AssertionError("unreachable")

        attempts = await asyncio.gather(*(fetch_one(provider) for provider in providers))
        results = [result for result, _ in attempts if result is not None]
        errors = [error for _, error in attempts if error is not None]
        checked_providers = [
            str(result.get("provider") or "unknown")
            for result in results
        ]
        unavailable_providers = [
            getattr(provider, "name", "citation_provider")
            for provider, (_, error) in zip(providers, attempts, strict=True)
            if error is not None
        ]

        def coverage(result: dict[str, Any]) -> int:
            total = result.get("total")
            if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
                return max(total, offset + len(result.get("citations") or ()))
            return max(
                known_totals.get(str(result.get("provider") or ""), 0),
                offset + len(result.get("citations") or ()),
            )

        def add_index_evidence(result: dict[str, Any]) -> dict[str, Any]:
            result["available_totals"] = {
                str(candidate.get("provider") or "unknown"): coverage(candidate)
                for candidate in results
                if candidate.get("provider")
            }
            result["checked_providers"] = checked_providers
            result["unavailable_providers"] = unavailable_providers
            result["zero_verified"] = bool(results) and not errors and all(
                coverage(candidate) == 0 for candidate in results
            )
            return result

        populated = [result for result in results if result.get("citations")]
        if populated:
            chosen = max(
                populated,
                key=lambda result: (
                    coverage(result),
                    len(result.get("citations") or ()),
                ),
            )
            chosen["total"] = coverage(chosen)
            return add_index_evidence(chosen)
        if results:
            empty_result = max(results, key=coverage)
            empty_result["total"] = coverage(empty_result)
            return add_index_evidence(empty_result)
        if errors:
            raise errors[0]
        return {
            "provider": "none",
            "offset": offset,
            "total": 0,
            "next": None,
            "citations": (),
            "available_totals": {},
            "checked_providers": [],
            "unavailable_providers": [],
            "zero_verified": False,
        }


class SuggestionProvider(Protocol):
    async def autocomplete(
        self,
        query: str,
        *,
        limit: int = 6,
    ) -> tuple[dict[str, object], ...]: ...


class RelatedPaperProvider(Protocol):
    async def fetch_related(
        self,
        paper: PaperIdentity,
        *,
        limit: int = 5,
        abstract: str | None = None,
    ) -> dict[str, Any]: ...


class DeadlineProvider(Protocol):
    async def fetch(self) -> tuple[dict[str, Any], ...]: ...


class ZoteroExporter(Protocol):
    async def export(
        self,
        paper: PaperIdentity,
        metadata: dict[str, Any],
    ) -> dict[str, Any]: ...


class ZoteroExportError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


_PDF_RANGE_PATTERN = re.compile(r"^bytes=(?:\d+-\d*|\d*-\d+)$")
_ARXIV_ID_PATTERN = re.compile(
    r"^(?:\d{4}\.\d{4,5}|[A-Za-z-]+(?:\.[A-Za-z]{2})?/\d{7})$"
)
_MAX_READER_PDF_BYTES = 64 * 1024 * 1024


async def _arxiv_pdf_stream(
    arxiv_id: str,
    *,
    version: int | None = None,
    range_header: str | None = None,
) -> StreamingResponse:
    """Stream one confirmed arXiv PDF without exposing an open proxy."""

    bare_id = str(arxiv_id or "").removeprefix("arXiv:").split("v", 1)[0]
    if not _ARXIV_ID_PATTERN.fullmatch(bare_id):
        raise HTTPException(status_code=422, detail="invalid arXiv ID")
    if range_header and not _PDF_RANGE_PATTERN.fullmatch(range_header.strip()):
        raise HTTPException(status_code=416, detail="unsupported PDF byte range")

    version_suffix = f"v{version}" if isinstance(version, int) and version > 0 else ""
    pdf_url = f"https://arxiv.org/pdf/{bare_id}{version_suffix}"
    upstream_headers = {
        "Accept": "application/pdf",
        "User-Agent": "Paperdex/0.1",
    }
    if range_header:
        upstream_headers["Range"] = range_header.strip()

    client = httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(45.0, connect=8.0),
    )
    try:
        upstream = await client.send(
            client.build_request("GET", pdf_url, headers=upstream_headers),
            stream=True,
        )
    except httpx.TimeoutException as exc:
        await client.aclose()
        raise HTTPException(
            status_code=504,
            detail="arXiv PDF did not respond in time",
        ) from exc
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(
            status_code=502,
            detail="arXiv PDF is temporarily unavailable",
        ) from exc

    if upstream.status_code not in {200, 206}:
        status_code = (
            404
            if upstream.status_code == 404
            else 429
            if upstream.status_code == 429
            else 502
        )
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(
            status_code=status_code,
            detail="arXiv PDF is temporarily unavailable",
        )

    content_type = str(upstream.headers.get("content-type") or "").lower()
    if "application/pdf" not in content_type:
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(status_code=502, detail="arXiv did not return a PDF")

    content_length = str(upstream.headers.get("content-length") or "")
    declared_total = int(content_length) if content_length.isdigit() else 0
    content_range = upstream.headers.get("content-range")
    if content_range and "/" in content_range:
        total_text = content_range.rsplit("/", 1)[-1]
        if total_text.isdigit():
            declared_total = int(total_text)
    if declared_total > _MAX_READER_PDF_BYTES:
        await upstream.aclose()
        await client.aclose()
        raise HTTPException(
            status_code=413,
            detail="PDF is too large for the in-workspace reader",
        )

    async def body():
        try:
            async for chunk in upstream.aiter_raw():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    response_headers = {
        "Accept-Ranges": upstream.headers.get("accept-ranges", "bytes"),
        "Cache-Control": "public, max-age=3600",
        "Content-Disposition": (
            f'inline; filename="arXiv_{bare_id.replace("/", "_")}.pdf"'
        ),
    }
    for header in (
        "content-length",
        "content-range",
        "etag",
        "last-modified",
        "content-encoding",
    ):
        value = upstream.headers.get(header)
        if value:
            response_headers[header.title()] = value
    return StreamingResponse(
        body(),
        status_code=upstream.status_code,
        media_type="application/pdf",
        headers=response_headers,
    )


class ZoteroDesktopExporter:
    """Save one confirmed paper and its PDF through Zotero's local API."""

    _base_url = "http://127.0.0.1:23119"
    _base_headers = {
        "Zotero-API-Version": "3",
        "Zotero-Allowed-Request": "true",
        "User-Agent": "Paperdex/0.1",
    }
    _max_pdf_bytes = 64 * 1024 * 1024

    def __init__(self) -> None:
        self._remembered_api_key: str | None = None

    async def export(
        self,
        paper: PaperIdentity,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                headers=self._base_headers,
                follow_redirects=True,
                timeout=httpx.Timeout(10.0, connect=2.0),
            ) as client:
                root = await client.get("/api/")
                if root.status_code == 403:
                    raise ZoteroExportError(
                        "Enable 'Allow other applications on this computer to communicate with Zotero' in Zotero Settings > Advanced, then try again.",
                        status_code=503,
                    )
                root.raise_for_status()
                server_id = root.headers.get("Zotero-Server-ID")
                if not server_id:
                    raise ZoteroExportError(
                        "This Zotero version did not provide a local server ID.",
                        status_code=502,
                    )

                parent_key = await self._find_existing(client, paper)
                parent_existed = bool(parent_key)
                if not parent_key:
                    item = await self._build_item(client, paper, metadata)
                    saved = await self._save_item(client, server_id, item)
                    parent_key = self._saved_item_key(saved, "paper metadata")

                attachment = await self._find_pdf_attachment(
                    client,
                    parent_key,
                    paper,
                )
                if attachment and attachment.get("md5"):
                    return {
                        "status": "already_exists",
                        "item_key": parent_key,
                        "attachment_key": attachment.get("key"),
                        "message": "This paper and its PDF are already in your Zotero library.",
                    }

                pdf_url, filename, pdf_bytes = await self._download_pdf(paper)
                attachment_key = str(attachment.get("key") or "") if attachment else ""
                if not attachment_key:
                    attachment_item = self._build_attachment_item(
                        parent_key,
                        pdf_url,
                        filename,
                    )
                    saved_attachment = await self._save_item(
                        client,
                        server_id,
                        attachment_item,
                    )
                    attachment_key = self._saved_item_key(
                        saved_attachment,
                        "PDF attachment",
                    )

                await self._upload_attachment_file(
                    client,
                    server_id,
                    attachment_key,
                    filename,
                    pdf_bytes,
                )
                return {
                    "status": "saved",
                    "item_key": parent_key,
                    "attachment_key": attachment_key,
                    "message": (
                        "Added the PDF to the existing Zotero item."
                        if parent_existed
                        else "Saved the paper and PDF to your Zotero library."
                    ),
                }
        except ZoteroExportError:
            raise
        except httpx.ConnectError as exc:
            raise ZoteroExportError(
                "Open the Zotero desktop app, then try again.",
                status_code=503,
            ) from exc
        except httpx.TimeoutException as exc:
            raise ZoteroExportError(
                "Zotero did not respond in time. Check the Zotero window for an authorization prompt.",
                status_code=504,
            ) from exc
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            raise ZoteroExportError(
                "Zotero could not save this paper.",
                status_code=502,
            ) from exc

    async def _authorize(
        self,
        client: httpx.AsyncClient,
        server_id: str,
    ) -> tuple[str, bool]:
        authorization = await client.post(
            "/api/local/authorize",
            headers={"Zotero-Server-ID": server_id},
            json={"appName": "Paperdex"},
            timeout=60.0,
        )
        if authorization.status_code == 403:
            raise ZoteroExportError(
                "Zotero did not allow Paperdex to save this paper.",
                status_code=409,
            )
        if authorization.status_code == 429:
            raise ZoteroExportError(
                "Zotero authorization was requested too often. Wait briefly and try again.",
                status_code=429,
            )
        authorization.raise_for_status()
        body = authorization.json()
        api_key = body.get("key") if isinstance(body, dict) else None
        if not api_key:
            raise ZoteroExportError(
                "Zotero authorization did not return a write key.",
                status_code=502,
            )
        return str(api_key), bool(body.get("remember"))

    async def _authorized_post(
        self,
        client: httpx.AsyncClient,
        server_id: str,
        path: str,
        **kwargs: Any,
    ) -> httpx.Response:
        api_key = self._remembered_api_key
        remembered = bool(api_key)
        if not api_key:
            api_key, remembered = await self._authorize(client, server_id)

        supplied_headers = dict(kwargs.pop("headers", {}) or {})
        response = await client.post(
            path,
            headers={
                **supplied_headers,
                "Zotero-Server-ID": server_id,
                "Zotero-API-Key": api_key,
            },
            **kwargs,
        )
        if response.status_code == 401:
            self._remembered_api_key = None
            api_key, remembered = await self._authorize(client, server_id)
            response = await client.post(
                path,
                headers={
                    **supplied_headers,
                    "Zotero-Server-ID": server_id,
                    "Zotero-API-Key": api_key,
                },
                **kwargs,
            )
        if response.status_code == 401:
            raise ZoteroExportError(
                "Zotero authorization expired before the paper was saved. Try again.",
                status_code=401,
            )
        self._remembered_api_key = api_key if remembered else None
        return response

    async def _save_item(
        self,
        client: httpx.AsyncClient,
        server_id: str,
        item: dict[str, Any],
    ) -> httpx.Response:
        return await self._authorized_post(
            client,
            server_id,
            "/api/users/0/items",
            headers={"Zotero-Write-Token": secrets.token_hex(16)},
            json=[item],
        )

    @staticmethod
    def _saved_item_key(response: httpx.Response, label: str) -> str:
        response.raise_for_status()
        body = response.json()
        successful = body.get("successful") or {}
        first = successful.get("0") if isinstance(successful, dict) else None
        key = first.get("key") if isinstance(first, dict) else None
        if key:
            return str(key)
        failed = body.get("failed") or {}
        detail = failed.get("0") if isinstance(failed, dict) else None
        raise ZoteroExportError(
            f"Zotero rejected the {label}{f': {detail}' if detail else '.'}",
            status_code=502,
        )

    async def _find_existing(
        self,
        client: httpx.AsyncClient,
        paper: PaperIdentity,
    ) -> str | None:
        arxiv_id = self._bare_arxiv_id(paper.arxiv_id)
        response = await client.get(
            "/api/users/0/items",
            params={"q": arxiv_id, "qmode": "everything", "limit": 25},
        )
        if response.status_code == 403:
            return None
        response.raise_for_status()
        expected_title = _paper_title_key(paper.title)
        for result in response.json():
            data = result.get("data") if isinstance(result, dict) else None
            if not isinstance(data, dict):
                continue
            if data.get("parentItem") or data.get("itemType") == "attachment":
                continue
            searchable = " ".join(
                str(data.get(field) or "")
                for field in ("url", "extra", "archiveID")
            ).casefold()
            if arxiv_id.casefold() in searchable or _paper_title_key(
                str(data.get("title") or "")
            ) == expected_title:
                return str(data.get("key") or result.get("key") or "") or None
        return None

    async def _find_pdf_attachment(
        self,
        client: httpx.AsyncClient,
        parent_key: str,
        paper: PaperIdentity,
    ) -> dict[str, Any] | None:
        response = await client.get(f"/api/users/0/items/{parent_key}/children")
        response.raise_for_status()
        arxiv_id = self._bare_arxiv_id(paper.arxiv_id).casefold()
        for result in response.json():
            data = result.get("data") if isinstance(result, dict) else None
            if not isinstance(data, dict):
                continue
            if data.get("itemType") != "attachment":
                continue
            content_type = str(data.get("contentType") or "").casefold()
            searchable = " ".join(
                str(data.get(field) or "")
                for field in ("url", "filename", "title")
            ).casefold()
            if content_type == "application/pdf" and (
                not arxiv_id or arxiv_id in searchable
            ):
                return {
                    "key": str(data.get("key") or result.get("key") or ""),
                    "md5": str(data.get("md5") or ""),
                }
        return None

    async def _download_pdf(
        self,
        paper: PaperIdentity,
    ) -> tuple[str, str, bytes]:
        arxiv_id = self._bare_arxiv_id(paper.arxiv_id)
        if not arxiv_id:
            raise ZoteroExportError(
                "A confirmed arXiv ID is required to attach the PDF.",
                status_code=422,
            )
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
        filename = f"arXiv_{arxiv_id.replace('/', '_')}.pdf"
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                timeout=httpx.Timeout(45.0, connect=8.0),
                headers={"User-Agent": self._base_headers["User-Agent"]},
            ) as pdf_client:
                async with pdf_client.stream("GET", pdf_url) as response:
                    response.raise_for_status()
                    declared_size = int(response.headers.get("content-length") or 0)
                    if declared_size > self._max_pdf_bytes:
                        raise ZoteroExportError(
                            "The arXiv PDF is too large to attach automatically.",
                            status_code=413,
                        )
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > self._max_pdf_bytes:
                            raise ZoteroExportError(
                                "The arXiv PDF is too large to attach automatically.",
                                status_code=413,
                            )
                        chunks.append(chunk)
            pdf_bytes = b"".join(chunks)
        except ZoteroExportError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise ZoteroExportError(
                "The paper metadata was found, but its arXiv PDF could not be downloaded.",
                status_code=502,
            ) from exc
        if not pdf_bytes.startswith(b"%PDF-"):
            raise ZoteroExportError(
                "arXiv did not return a valid PDF for this paper.",
                status_code=502,
            )
        return pdf_url, filename, pdf_bytes

    @staticmethod
    def _build_attachment_item(
        parent_key: str,
        pdf_url: str,
        filename: str,
    ) -> dict[str, Any]:
        return {
            "itemType": "attachment",
            "parentItem": parent_key,
            "linkMode": "imported_url",
            "title": "Full Text PDF",
            "url": pdf_url,
            "contentType": "application/pdf",
            "charset": "",
            "filename": filename,
            "note": "",
            "tags": [],
            "relations": {},
        }

    async def _upload_attachment_file(
        self,
        client: httpx.AsyncClient,
        server_id: str,
        attachment_key: str,
        filename: str,
        pdf_bytes: bytes,
    ) -> None:
        file_path = f"/api/users/0/items/{attachment_key}/file"
        file_metadata = {
            "md5": hashlib.md5(pdf_bytes).hexdigest(),  # nosec: Zotero file identity
            "filename": filename,
            "filesize": str(len(pdf_bytes)),
            "mtime": str(int(time.time() * 1000)),
        }
        authorization = await self._authorized_post(
            client,
            server_id,
            file_path,
            headers={"If-None-Match": "*"},
            data=file_metadata,
        )
        authorization.raise_for_status()
        upload = authorization.json()
        if upload.get("exists"):
            return
        upload_url = upload.get("url")
        upload_key = upload.get("uploadKey")
        if not upload_url or not upload_key:
            raise ZoteroExportError(
                "Zotero did not provide a PDF upload destination.",
                status_code=502,
            )
        prefix = str(upload.get("prefix") or "").encode()
        suffix = str(upload.get("suffix") or "").encode()
        async with httpx.AsyncClient(timeout=45.0) as upload_client:
            uploaded = await upload_client.post(
                str(upload_url),
                headers={
                    "Content-Type": str(
                        upload.get("contentType") or "application/octet-stream"
                    )
                },
                content=prefix + pdf_bytes + suffix,
            )
        if uploaded.status_code not in {200, 201, 204}:
            raise ZoteroExportError(
                "Zotero could not store the downloaded PDF file.",
                status_code=502,
            )
        registered = await self._authorized_post(
            client,
            server_id,
            file_path,
            headers={"If-None-Match": "*"},
            data={"upload": str(upload_key)},
        )
        if registered.status_code not in {200, 204}:
            raise ZoteroExportError(
                "Zotero received the PDF but could not attach it to the paper.",
                status_code=502,
            )

    async def _build_item(
        self,
        client: httpx.AsyncClient,
        paper: PaperIdentity,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        types_response = await client.get("/api/itemTypes")
        types_response.raise_for_status()
        item_types = {
            str(value.get("itemType") or "")
            for value in types_response.json()
            if isinstance(value, dict)
        }
        item_type = "preprint" if "preprint" in item_types else "journalArticle"
        fields_response = await client.get(
            "/api/itemTypeFields",
            params={"itemType": item_type},
        )
        fields_response.raise_for_status()
        allowed_fields = {
            str(value.get("field") or "")
            for value in fields_response.json()
            if isinstance(value, dict)
        }
        item: dict[str, Any] = {"itemType": item_type}

        arxiv_id = self._bare_arxiv_id(paper.arxiv_id)
        values = {
            "title": paper.title,
            "abstractNote": metadata.get("abstract"),
            "date": str(metadata.get("published_at") or "")[:10],
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "DOI": paper.doi,
            "repository": "arXiv",
            "archive": "arXiv",
            "archiveID": arxiv_id,
            "libraryCatalog": "arXiv",
            "extra": f"arXiv: {arxiv_id}",
        }
        for field, value in values.items():
            if field in allowed_fields and value:
                item[field] = value
        authors = metadata.get("authors") or ()
        item["creators"] = [
            self._creator_for_author(str(author))
            for author in authors
            if str(author).strip()
        ]
        item["tags"] = [
            {"tag": str(category)}
            for category in (metadata.get("categories") or ())
            if str(category).strip()
        ]
        item["collections"] = []
        item["relations"] = {}
        return item

    @staticmethod
    def _bare_arxiv_id(arxiv_id: str | None) -> str:
        return str(arxiv_id or "").removeprefix("arXiv:").split("v", 1)[0]

    @staticmethod
    def _creator_for_author(author: str) -> dict[str, str]:
        normalized = author.strip()
        if "," in normalized:
            last_name, first_name = (part.strip() for part in normalized.split(",", 1))
            if last_name and first_name:
                return {
                    "creatorType": "author",
                    "firstName": first_name,
                    "lastName": last_name,
                }
        return {"creatorType": "author", "name": normalized}


class RelatedPaperProviderChain:
    """Merge independent scholarly recommendations without blocking on one index."""

    def __init__(self, providers: Sequence[RelatedPaperProvider]) -> None:
        self._providers = tuple(providers)

    async def fetch_related(
        self,
        paper: PaperIdentity,
        *,
        limit: int = 5,
        abstract: str | None = None,
    ) -> dict[str, Any]:
        candidate_limit = min(30, max(25, limit * 5))

        async def fetch_one(
            provider: RelatedPaperProvider,
        ) -> tuple[dict[str, Any] | None, ConnectorRequestError | None]:
            result: dict[str, Any] | None = None
            for attempt in range(3):
                try:
                    result = await provider.fetch_related(
                        paper,
                        limit=candidate_limit,
                        abstract=abstract,
                    )
                    break
                except ConnectorRequestError as exc:
                    if attempt < 2 and exc.code in {
                        SourceErrorCode.PROVIDER_UNAVAILABLE,
                        SourceErrorCode.RATE_LIMITED,
                    }:
                        delay = exc.retry_after_seconds or 0.2
                        await asyncio.sleep(
                            min(2.0, max(0.2, delay) * (attempt + 1))
                        )
                        continue
                    return None, exc
                except (ValueError, TypeError, httpx.HTTPError):
                    if attempt < 2:
                        await asyncio.sleep(0.2 * (attempt + 1))
                        continue
                    return None, ConnectorRequestError(
                        getattr(provider, "name", "related_paper_provider"),
                        SourceErrorCode.PROVIDER_UNAVAILABLE,
                        "related-paper data is temporarily unavailable",
                    )
            if result is None:
                return None, None
            result.setdefault("provider", getattr(provider, "name", "unknown"))
            return result, None

        attempts = await asyncio.gather(*(fetch_one(provider) for provider in self._providers))
        results = [result for result, _ in attempts if result is not None]
        errors = [error for _, error in attempts if error is not None]
        checked_providers = [str(result.get("provider") or "unknown") for result in results]
        unavailable_providers = [
            getattr(provider, "name", "related_paper_provider")
            for provider, (_, error) in zip(self._providers, attempts, strict=True)
            if error is not None
        ]
        provider_errors = {
            getattr(provider, "name", "related_paper_provider"): error.code.value
            for provider, (_, error) in zip(self._providers, attempts, strict=True)
            if error is not None
        }

        seed_keys = {
            f"arxiv:{paper.arxiv_id.strip().removeprefix('arXiv:').split('v', 1)[0]}"
            if paper.arxiv_id else "",
            self._title_key(paper.title),
        } - {"", "title:"}
        merged: dict[str, dict[str, Any]] = {}
        rank_constant = 60
        for result in results:
            provider_name = str(result.get("provider") or "unknown")
            for rank, raw_item in enumerate(result.get("related_papers") or (), start=1):
                if not isinstance(raw_item, dict):
                    continue
                item = dict(raw_item)
                key = self._related_key(item)
                if not key or key in seed_keys:
                    continue
                entry = merged.get(key)
                if entry is None:
                    entry = {
                        "item": item,
                        "score": 0.0,
                        "best_rank": rank,
                        "providers": [],
                        "provider_ranks": {},
                    }
                    merged[key] = entry
                entry["score"] += 1.0 / (rank_constant + rank)
                entry["best_rank"] = min(entry["best_rank"], rank)
                if provider_name not in entry["providers"]:
                    entry["providers"].append(provider_name)
                entry["provider_ranks"][provider_name] = min(
                    rank,
                    entry["provider_ranks"].get(provider_name, rank),
                )
                current_count = entry["item"].get("citation_count")
                candidate_count = item.get("citation_count")
                if isinstance(candidate_count, int) and (
                    not isinstance(current_count, int) or candidate_count > current_count
                ):
                    entry["item"]["citation_count"] = candidate_count

        max_rrf = max((entry["score"] for entry in merged.values()), default=1.0)
        max_citations = max(
            (
                int(entry["item"].get("citation_count") or 0)
                for entry in merged.values()
                if isinstance(entry["item"].get("citation_count"), int)
            ),
            default=0,
        )
        current_year = utc_now().year
        for entry in merged.values():
            item = entry["item"]
            citation_count = max(0, int(item.get("citation_count") or 0))
            impact = math.log1p(citation_count) / math.log1p(max_citations) if max_citations else 0.0
            year = item.get("year")
            recency = (
                max(0.0, 1.0 - max(0, current_year - year) / 10.0)
                if isinstance(year, int)
                else 0.0
            )
            entry["recommendation_score"] = (
                0.55 * (entry["score"] / max_rrf)
                + 0.20 * min(1.0, len(entry["providers"]) / max(1, len(self._providers)))
                + 0.15 * impact
                + 0.10 * recency
            )

        ranked = sorted(
            merged.values(),
            key=lambda entry: (
                -entry["recommendation_score"],
                entry["best_rank"],
                -len(entry["providers"]),
            ),
        )
        related_papers: list[dict[str, Any]] = []
        contributing_providers: list[str] = []
        for entry in ranked[:limit]:
            item = entry["item"]
            item["related_providers"] = tuple(entry["providers"])
            item["consensus_count"] = len(entry["providers"])
            item["related_provider_ranks"] = dict(entry["provider_ranks"])
            item["recommendation_score"] = round(entry["recommendation_score"], 6)
            for provider_name in entry["providers"]:
                if provider_name not in contributing_providers:
                    contributing_providers.append(provider_name)
            related_papers.append(item)

        if related_papers:
            provider_name = (
                "combined" if len(contributing_providers) > 1 else contributing_providers[0]
            )
            return {
                "provider": provider_name,
                "related_papers": tuple(related_papers),
                "checked_providers": checked_providers,
                "unavailable_providers": unavailable_providers,
                "provider_errors": provider_errors,
                "candidate_pool_size": candidate_limit,
            }
        if results:
            return {
                "provider": "none",
                "related_papers": (),
                "checked_providers": checked_providers,
                "unavailable_providers": unavailable_providers,
                "provider_errors": provider_errors,
            }
        if errors:
            raise errors[0]
        return {
            "provider": "none",
            "related_papers": (),
            "checked_providers": [],
            "unavailable_providers": [],
            "provider_errors": {},
        }

    @staticmethod
    def _related_key(item: dict[str, Any]) -> str:
        external_ids = item.get("external_ids")
        arxiv_id = item.get("arxiv_id")
        if not isinstance(arxiv_id, str) and isinstance(external_ids, dict):
            arxiv_id = external_ids.get("ArXiv")
        if isinstance(arxiv_id, str) and arxiv_id.strip():
            return f"arxiv:{arxiv_id.strip().removeprefix('arXiv:').split('v', 1)[0]}"
        title = item.get("title")
        if not isinstance(title, str):
            return ""
        return RelatedPaperProviderChain._title_key(title)

    @staticmethod
    def _title_key(title: str) -> str:
        normalized = "".join(character for character in title.casefold() if character.isalnum())
        return f"title:{normalized}" if normalized else ""

    @staticmethod
    def _provider_label(provider: str) -> str:
        return "Semantic Scholar" if provider == "semantic_scholar" else "OpenAlex" if provider == "openalex" else provider


def _limit_related_response(
    result: dict[str, Any],
    limit: int,
    *,
    from_cache: bool,
    order: str = "recommended",
    stale: bool = False,
    refresh_error: str | None = None,
) -> dict[str, Any]:
    """Return a caller-sized copy while retaining a single ten-item cache entry."""

    response = dict(result)
    papers = list(result.get("related_papers") or ())
    if order == "latest":
        papers = sorted(
            enumerate(papers),
            key=lambda pair: (
                -(pair[1].get("year") if isinstance(pair[1].get("year"), int) else -1),
                pair[0],
            ),
        )
        papers = [item for _, item in papers]
    response["related_papers"] = tuple(papers[:limit])
    response["from_cache"] = from_cache
    response["cache_state"] = "stale" if stale else "fresh" if from_cache else "live"
    if refresh_error:
        response["refresh_error"] = refresh_error
    return response


DEADLINE_CONFERENCES = frozenset({
    "NeurIPS", "ICML", "ICLR", "AAAI",
    "CVPR", "ICCV", "ECCV", "WACV", "3DV",
    "ACL", "EMNLP", "NAACL", "COLM",
    "ICRA", "IROS", "RSS", "CoRL",
})


def _deadline_datetime(value: object, timezone_name: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip() or value.strip().casefold() in {"tba", "n/a"}:
        return None
    raw = value.strip().replace("T", " ")
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed
    zone_name = str(timezone_name or "UTC").strip()
    if zone_name.casefold() in {"aoe", "anywhere on earth"}:
        zone = timezone(timedelta(hours=-12))
    elif zone_name.casefold() in {"utc", "gmt", "z"}:
        zone = timezone.utc
    else:
        offset_match = re.fullmatch(
            r"(?:UTC|GMT)\s*([+-])(\d{1,2})(?::?(\d{2}))?",
            zone_name,
            flags=re.IGNORECASE,
        )
        if offset_match:
            hours = int(offset_match.group(2))
            minutes = int(offset_match.group(3) or 0)
            if hours > 14 or minutes > 59:
                return None
            direction = 1 if offset_match.group(1) == "+" else -1
            zone = timezone(direction * timedelta(hours=hours, minutes=minutes))
        else:
            try:
                zone = ZoneInfo(zone_name)
            except ZoneInfoNotFoundError:
                return None
    return parsed.replace(tzinfo=zone)


def _deadline_link(record: dict[str, Any], title: str) -> str:
    """Use a stable official URL when the upstream row carries a stale host."""
    year = record.get("year")
    if title == "IROS" and isinstance(year, int) and year >= 2026:
        return f"https://{year}.ieee-iros.org/"
    return str(record.get("link") or "")


def _normalize_deadlines(
    records: Sequence[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], ...]:
    checked_at = now or utc_now()
    horizon = checked_at + timedelta(days=366)
    normalized: list[dict[str, Any]] = []
    for record in records:
        title = str(record.get("title") or "").strip()
        if title not in DEADLINE_CONFERENCES:
            continue
        deadline = _deadline_datetime(record.get("deadline"), record.get("timezone"))
        if deadline is None:
            continue
        deadline_utc = deadline.astimezone(timezone.utc)
        if not checked_at <= deadline_utc <= horizon:
            continue
        note = str(record.get("note") or "").strip()
        normalized.append({
            "id": str(record.get("id") or f"{title}-{record.get('year') or ''}"),
            "title": title,
            "year": record.get("year"),
            "deadline": deadline.isoformat(),
            "abstract_deadline": (
                abstract.isoformat()
                if (abstract := _deadline_datetime(record.get("abstract_deadline"), record.get("timezone")))
                else None
            ),
            "timezone": str(record.get("timezone") or "UTC"),
            "date": str(record.get("date") or ""),
            "place": str(record.get("place") or ""),
            "subjects": tuple(record.get("sub") or ()),
            "link": _deadline_link(record, title),
            "note": note,
            "confidence": "predicted" if "predict" in note.casefold() else "official_dataset",
        })
    normalized.sort(key=lambda item: item["deadline"])
    return tuple(normalized)


class ResolvePaperRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3)
    arxiv_id: str | None = Field(
        default=None,
        pattern=r"^(?:\d{4}\.\d{4,5}|[A-Za-z-]+(?:\.[A-Za-z]{2})?/\d{7})(?:v\d+)?$",
    )


class CreateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=3)
    arxiv_id: str | None = Field(
        default=None,
        pattern=r"^(?:\d{4}\.\d{4,5}|[A-Za-z-]+(?:\.[A-Za-z]{2})?/\d{7})(?:v\d+)?$",
    )
    doi: str | None = None
    openalex_id: str | None = Field(default=None, pattern=r"^https://openalex\.org/W\d+$")
    metadata: dict[str, Any] = Field(default_factory=dict)


def create_app(
    *,
    repository: SQLiteWorkspaceRepository | None = None,
    resolver: PaperResolver | None = None,
    connectors: Sequence[ResearchConnector] | None = None,
    citation_provider: CitationProvider | None = None,
    suggestion_provider: SuggestionProvider | None = None,
    related_paper_provider: RelatedPaperProvider | None = None,
    deadline_provider: DeadlineProvider | None = None,
    zotero_exporter: ZoteroExporter | None = None,
) -> FastAPI:
    owns_repository = repository is None
    owns_connectors = connectors is None

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        if application.state.repository is None:
            from packages.storage.migration import prepare_local_database

            settings = get_settings()
            database_path = settings.database_path
            if "database_path" not in getattr(settings, "model_fields_set", set()):
                database_path = prepare_local_database(database_path)
            application.state.repository = SQLiteWorkspaceRepository(
                database_path
            )
        await application.state.repository.prune_expired_response_cache(
            utc_now() - timedelta(days=30)
        )
        if application.state.connectors is None:
            application.state.connectors = _default_connectors(get_settings())
        application.state.workspace_orchestrator = WorkspaceOrchestrator(
            OrchestrationEngine(
                application.state.connectors,
                timeout_seconds=5,
                source_timeouts={
                    "dblp": 24,
                    "github_repository": 8,
                    "conference_program": 15,
                    "crossref": 8,
                    "journal_catalog": 12,
                },
                max_concurrency=4,
            ),
            CacheCoordinator(application.state.repository),
        )
        if citation_provider is None:
            citation_sources = tuple(
                    connector
                    for connector in application.state.connectors
                    if connector.name in {"semantic_scholar", "openalex"}
                    and hasattr(connector, "fetch_citations")
            )
            citation_sources = tuple(
                sorted(
                    citation_sources,
                    key=lambda connector: 0 if connector.name == "openalex" else 1,
                )
            )
            application.state.citation_provider = (
                CitationProviderChain(citation_sources) if citation_sources else None
            )
        if suggestion_provider is None:
            application.state.suggestion_provider = next(
                (
                    connector
                    for connector in application.state.connectors
                    if connector.name == "openalex" and hasattr(connector, "autocomplete")
                ),
                None,
            )
        if related_paper_provider is None:
            related_sources = tuple(
                connector
                for connector in application.state.connectors
                if connector.name in {"openalex", "semantic_scholar"}
                and hasattr(connector, "fetch_related")
            )
            related_sources = tuple(
                sorted(
                    related_sources,
                    key=lambda connector: 0 if connector.name == "openalex" else 1,
                )
            )
            application.state.related_paper_provider = (
                RelatedPaperProviderChain(related_sources) if related_sources else None
            )
        application.state.recommendations = RecommendationCoordinator(application.state.repository)
        try:
            yield
        finally:
            await application.state.recommendations.close()
            application.state.workspace_orchestrator = None
            if owns_connectors and application.state.connectors is not None:
                await asyncio.gather(
                    *(
                        connector.close()
                        for connector in application.state.connectors
                        if hasattr(connector, "close")
                    ),
                    return_exceptions=True,
                )
                application.state.connectors = None
            if citation_provider is None:
                application.state.citation_provider = None
            if suggestion_provider is None:
                application.state.suggestion_provider = None
            if related_paper_provider is None:
                application.state.related_paper_provider = None
            if owns_repository and application.state.repository is not None:
                await application.state.repository.close()
                application.state.repository = None

    application = FastAPI(
        title="Paperdex Research Workspace API",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.repository = repository
    application.state.resolver = resolver or ArxivResolver()
    application.state.connectors = tuple(connectors) if connectors is not None else None
    application.state.workspace_orchestrator = None
    application.state.citation_provider = citation_provider
    application.state.suggestion_provider = suggestion_provider
    application.state.related_paper_provider = related_paper_provider
    application.state.deadline_provider = deadline_provider or AIDeadlinesClient()
    application.state.zotero_exporter = zotero_exporter or ZoteroDesktopExporter()
    application.state.related_cache_locks = {}

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/api/conferences/support")
    async def conference_support() -> dict[str, Any]:
        conferences = public_conference_support()
        return {
            "conferences": conferences,
            "openreview": tuple(item for item in conferences if item["openreview_years"]),
            "proceedings": tuple(item for item in conferences if item["proceedings_provider"]),
            "program_media": tuple(item for item in conferences if item["program_years"]),
            "reference_catalogs": CONFERENCE_REFERENCE_CATALOGS,
            "excluded": (
                {"key": "aistats", "name": "AISTATS", "reason": "excluded by product scope"},
                {"key": "miccai", "name": "MICCAI", "reason": "excluded by product scope"},
            ),
            "deferred": (
                {"key": "iros", "name": "IROS", "reason": "paper metadata provider deferred"},
                {"key": "rss", "name": "RSS", "reason": "paper metadata provider deferred"},
                {"key": "corl", "name": "CoRL", "reason": "paper metadata provider deferred"},
            ),
        }

    @application.get("/api/conferences/deadlines")
    async def conference_deadlines(request: Request) -> dict[str, Any]:
        cache_namespace = "conference_deadlines_v2"
        cache_key = "interest-list-next-12-months"
        cached = await request.app.state.repository.get_response_cache(cache_namespace, cache_key)
        if cached is not None and not cached.is_expired():
            return {
                **cached.data,
                "cache_state": "fresh",
                "last_checked_at": cached.fetched_at,
            }
        try:
            raw = await request.app.state.deadline_provider.fetch()
            deadlines = _normalize_deadlines(raw)
            data = {
                "deadlines": deadlines,
                "window_months": 12,
                "conferences": tuple(sorted(DEADLINE_CONFERENCES)),
                "source_url": AIDeadlinesClient.feed_url,
            }
            await request.app.state.repository.put_response_cache(
                cache_namespace,
                cache_key,
                data,
                utc_now() + timedelta(hours=6),
            )
            return {**data, "cache_state": "live", "last_checked_at": utc_now()}
        except ConnectorRequestError as exc:
            if cached is not None:
                return {
                    **cached.data,
                    "cache_state": "stale",
                    "last_checked_at": cached.fetched_at,
                    "refresh_error": exc.code.value,
                }
            raise HTTPException(
                status_code=503,
                detail="Conference deadlines cannot be checked right now.",
            ) from exc

    @application.get("/api/journals/support")
    async def journal_support() -> dict[str, Any]:
        return {
            "journals": public_journal_support(),
            "default_enabled": False,
            "preference_scope": "local_browser",
        }

    @application.post("/api/papers/resolve")
    async def resolve_paper(body: ResolvePaperRequest, request: Request) -> dict[str, Any]:
        try:
            query = parse_paper_query(body.title)
        except InvalidPaperQuery as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        resolver = request.app.state.resolver
        search_mode = "title"
        try:
            identifier = query.arxiv_id or body.arxiv_id
            if identifier and hasattr(resolver, "search_by_id"):
                candidates = await resolver.search_by_id(identifier)
                search_mode = "identifier"
                if query.arxiv_id is None:
                    candidates = tuple(
                        candidate
                        for candidate in candidates
                        if _paper_titles_compatible(
                            query.normalized_title,
                            str(getattr(candidate, "title", "")),
                        )
                    )
            else:
                title_error = None
                try:
                    candidates = await resolver.search(query)
                except ConnectorRequestError as exc:
                    title_error = exc
                    candidates = ()
                if not candidates and request.app.state.suggestion_provider is not None:
                    try:
                        suggestions = await request.app.state.suggestion_provider.autocomplete(
                            query.normalized_title,
                            limit=8,
                        )
                    except ConnectorRequestError:
                        suggestions = ()
                    exact_suggestions = tuple(
                        suggestion
                        for suggestion in suggestions
                        if _paper_title_key(str(suggestion.get("title") or ""))
                        == _paper_title_key(query.normalized_title)
                    )
                    if len(exact_suggestions) == 1:
                        candidates = (_candidate_from_index(exact_suggestions[0]),)
                    elif not exact_suggestions:
                        prefix_suggestions = (
                            suggestion
                            for suggestion in suggestions
                            if suggestion.get("arxiv_id")
                            and title_match_rank(
                                query.normalized_title, str(suggestion.get("title") or "")
                            ) >= 4
                        )
                        candidates = tuple(_candidate_from_index(item) for item in prefix_suggestions)
                titles = [item["title"] if isinstance(item, dict) else item.title for item in candidates]
                title_ranks = [title_match_rank(query.normalized_title, title) for title in titles]
                short_single_word = query.normalized_title.isalnum() and len(query.normalized_title) <= 7
                acronym_match = any(
                    (first := re.match(r"[^\W_]+", title))
                    and first[0].isupper()
                    and first[0].casefold() == query.normalized_title.casefold()
                    for title in titles
                )
                needs_keywords = max(title_ranks, default=0) < 3 or (
                    short_single_word and 5 not in title_ranks and not acronym_match
                )
                if needs_keywords and hasattr(resolver, "search_keywords"):
                    try:
                        discovered = await resolver.search_keywords(query)
                    except ConnectorRequestError:
                        if not candidates:
                            raise
                    else:
                        if discovered:
                            # Keep direct title matches ahead of abstract-only matches
                            # and use arXiv identity to deduplicate the two result lists.
                            merged = {item.arxiv_id: item for item in discovered}
                            for item, rank in zip(candidates, title_ranks, strict=True):
                                if (
                                    rank >= 3 and not isinstance(item, dict)
                                    and set(AI_DISCOVERY_CATEGORIES).intersection(
                                        (*item.categories, item.primary_category)
                                    )
                                ):
                                    merged.setdefault(item.arxiv_id, item)
                            candidates = tuple(sorted(
                                merged.values(),
                                key=lambda item: title_match_rank(
                                    query.normalized_title,
                                    item.title,
                                ),
                                reverse=True,
                            ))
                            search_mode = "keywords"
                if not candidates and title_error is not None:
                    raise title_error
        except ConnectorRequestError as exc:
            status_code = 429 if exc.code is SourceErrorCode.RATE_LIMITED else 502
            headers = (
                {"Retry-After": str(exc.retry_after_seconds)}
                if exc.retry_after_seconds is not None
                else None
            )
            raise HTTPException(
                status_code=status_code,
                detail=str(exc),
                headers=headers,
            ) from exc
        return {
            "query": query.normalized_title,
            "search_mode": search_mode,
            "candidates": jsonable_encoder(candidates),
        }

    @application.post("/api/workspaces/{context_id}/gemini")
    async def recommend_with_gemini(
        context_id: str,
        request: Request,
        kind: str = Query(default="related", pattern="^(related|citations)$"),
    ) -> dict[str, Any]:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise HTTPException(503, "Configure GEMINI_API_KEY in the local .env file.")
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(404, "workspace not found")
        if kind == "related":
            result = await get_workspace_related_papers(context_id, request, limit=10, order="recommended")
            candidates = result.get("related_papers") or []
        else:
            result = await get_workspace_citations(
                context_id, request, offset=0, limit=30, provider_name=None
            )
            candidates = result.get("citations") or []
        if not candidates:
            return {"items": [], "candidate_count": 0, "kind": kind}
        response = await request.app.state.recommendations.select(
            settings, stored.identity.title, stored.metadata.get("abstract") or "",
            candidates, kind,
        )
        return jsonable_encoder({**response, "source_provider": result.get("provider")})

    @application.get("/api/integrations/status")
    async def integration_status() -> dict[str, Any]:
        settings = get_settings()
        return {
            "gemini_configured": bool(settings.gemini_api_key),
            "github_username": settings.github_username,
            "configured_keys": {name: bool(getattr(settings, name)) for name in PROVIDER_KEY_FIELDS},
        }

    @application.put("/api/integrations/keys")
    async def save_integration_keys(request: Request) -> dict[str, Any]:
        allowed_origins = {
            "http://paperdex.localhost:5173",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        }
        if (
            request.client is None
            or request.client.host not in {"127.0.0.1", "::1"}
            or request.headers.get("origin") not in allowed_origins
            or request.headers.get("sec-fetch-site") != "same-origin"
        ):
            raise HTTPException(403, "Open Paperdex locally to change API keys.")
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            raise HTTPException(415, "API key settings require JSON.")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(413, "API key settings exceed the size limit.")
            body.extend(chunk)
        try:
            changes = json.loads(body)
        except (ValueError, UnicodeError):
            raise HTTPException(400, "Enter valid API key settings.") from None
        if not isinstance(changes, dict) or not changes or not changes.keys() <= set(PROVIDER_KEY_FIELDS):
            raise HTTPException(400, "Choose a supported provider.")
        for value in changes.values():
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,512}", value)
            ):
                raise HTTPException(400, "Each API key must contain 1 to 512 non-space ASCII characters.")
        try:
            update_provider_keys(changes)
            saved = read_provider_keys()
        except (OSError, ValueError):
            raise HTTPException(500, "Could not update the local API key settings.") from None
        return {"saved_keys": {name: name in saved for name in PROVIDER_KEY_FIELDS}}

    @application.get("/api/integrations/keys")
    async def integration_key_status() -> dict[str, bool]:
        try:
            saved = read_provider_keys()
        except (OSError, ValueError):
            raise HTTPException(500, "Could not read the local API key settings.") from None
        return {name: name in saved for name in PROVIDER_KEY_FIELDS}

    @application.get("/api/papers/suggestions")
    async def suggest_papers(
        request: Request,
        q: str = Query(min_length=3, max_length=200),
        limit: int = Query(default=6, ge=1, le=8),
    ) -> dict[str, Any]:
        provider = request.app.state.suggestion_provider
        if provider is None:
            return {"suggestions": []}
        try:
            suggestions = await provider.autocomplete(q, limit=limit)
        except ConnectorRequestError:
            # Typeahead must never block an explicit title search.
            suggestions = ()
        return {"suggestions": jsonable_encoder(suggestions)}

    @application.post("/api/workspaces", status_code=201)
    async def create_workspace(
        body: CreateWorkspaceRequest,
        request: Request,
    ) -> dict[str, Any]:
        if not body.arxiv_id and not body.doi and not body.openalex_id:
            raise HTTPException(
                status_code=422,
                detail="A confirmed arXiv, DOI, or OpenAlex identifier is required.",
            )
        context_id = _context_id_for_identity(
            arxiv_id=body.arxiv_id,
            doi=body.doi,
            openalex_id=body.openalex_id,
        )
        paper = PaperIdentity(
            context_id=context_id,
            title=" ".join(body.title.split()),
            arxiv_id=body.arxiv_id,
            doi=body.doi,
        )
        metadata = {
            **body.metadata,
            **({"openalex_id": body.openalex_id} if body.openalex_id else {}),
        }
        stored = await request.app.state.repository.upsert_paper(paper, metadata)
        return _workspace_response(stored, ())

    @application.get("/api/workspaces/{context_id}")
    async def get_workspace(context_id: str, request: Request) -> dict[str, Any]:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        sources = await request.app.state.repository.list_sources(context_id)
        return _workspace_response(stored, sources)

    @application.get("/api/workspaces/{context_id}/pdf")
    async def read_workspace_pdf(
        context_id: str,
        request: Request,
    ) -> StreamingResponse:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        if not stored.identity.arxiv_id:
            raise HTTPException(status_code=422, detail="workspace has no arXiv PDF")
        raw_version = stored.metadata.get("arxiv_version")
        version = (
            int(raw_version)
            if isinstance(raw_version, int) and not isinstance(raw_version, bool)
            else None
        )
        return await _arxiv_pdf_stream(
            stored.identity.arxiv_id,
            version=version,
            range_header=request.headers.get("range"),
        )

    @application.post("/api/workspaces/{context_id}/zotero")
    async def export_workspace_to_zotero(
        context_id: str,
        request: Request,
    ) -> dict[str, Any]:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        try:
            result = await request.app.state.zotero_exporter.export(
                stored.identity,
                stored.metadata,
            )
        except ZoteroExportError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=str(exc),
            ) from exc
        return jsonable_encoder(result)

    @application.get("/api/workspaces/{context_id}/citations")
    async def get_workspace_citations(
        context_id: str,
        request: Request,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=20, ge=1, le=100),
        provider_name: str | None = Query(
            default=None,
            alias="provider",
            pattern="^(openalex|semantic_scholar)$",
        ),
    ) -> dict[str, Any]:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        provider = request.app.state.citation_provider
        if provider is None:
            raise HTTPException(
                status_code=503,
                detail="citation details are unavailable",
            )
        cache_namespace = "citation_pages_v1"
        cache_key = f"{context_id}:{provider_name or 'auto'}:{offset}:{limit}"
        cached = await request.app.state.repository.get_response_cache(
            cache_namespace, cache_key
        )
        if cached is not None and not cached.is_expired():
            return jsonable_encoder({
                **cached.data,
                "from_cache": True,
                "cache_state": "fresh",
            })
        try:
            if isinstance(provider, CitationProviderChain):
                known_totals: dict[str, int] = {}
                for cached in await request.app.state.repository.list_sources(context_id):
                    data = cached.payload.data
                    if cached.payload.source == "semantic_scholar":
                        snapshot = data.get("citation")
                    elif cached.payload.source == "openalex":
                        snapshot = data.get("citation_fallback")
                    else:
                        continue
                    count = (
                        snapshot.get("citation_count")
                        if isinstance(snapshot, dict)
                        else getattr(snapshot, "citation_count", None)
                    )
                    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                        known_totals[cached.payload.source] = count
                result = await provider.fetch_citations(
                    stored.identity,
                    offset=offset,
                    limit=limit,
                    preferred_provider=provider_name,
                    known_totals=known_totals,
                )
            else:
                result = await provider.fetch_citations(
                    stored.identity,
                    offset=offset,
                    limit=limit,
                )
        except ConnectorRequestError as exc:
            if cached is not None:
                return jsonable_encoder({
                    **cached.data,
                    "from_cache": True,
                    "cache_state": "stale",
                    "refresh_error": exc.code.value,
                })
            status_code = (
                429 if exc.code is SourceErrorCode.RATE_LIMITED else 502
            )
            headers = (
                {"Retry-After": str(exc.retry_after_seconds)}
                if exc.retry_after_seconds is not None
                else None
            )
            raise HTTPException(
                status_code=status_code,
                detail=str(exc),
                headers=headers,
            ) from exc
        await request.app.state.repository.put_response_cache(
            cache_namespace,
            cache_key,
            result,
            utc_now() + timedelta(minutes=30),
        )
        return jsonable_encoder({
            **result,
            "from_cache": False,
            "cache_state": "live",
        })

    @application.get("/api/workspaces/{context_id}/related")
    async def get_workspace_related_papers(
        context_id: str,
        request: Request,
        limit: int = Query(default=5, ge=1, le=10),
        order: str = Query(default="recommended", pattern="^(recommended|latest)$"),
    ) -> dict[str, Any]:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        provider = request.app.state.related_paper_provider
        if provider is None:
            raise HTTPException(status_code=503, detail="related papers are unavailable")
        cache_namespace = "related_papers_v6"
        cache_key = stored.identity.context_id
        cached = await request.app.state.repository.get_response_cache(
            cache_namespace,
            cache_key,
        )
        if cached is not None and not cached.is_expired():
            return jsonable_encoder(_limit_related_response(
                cached.data, limit, from_cache=True, order=order
            ))

        locks: dict[str, asyncio.Lock] = request.app.state.related_cache_locks
        lock = locks.setdefault(cache_key, asyncio.Lock())
        try:
            async with lock:
                cached = await request.app.state.repository.get_response_cache(
                    cache_namespace,
                    cache_key,
                )
                if cached is not None and not cached.is_expired():
                    return jsonable_encoder(
                        _limit_related_response(
                            cached.data, limit, from_cache=True, order=order
                        )
                    )
                abstract = stored.metadata.get("abstract")
                result = await provider.fetch_related(
                    stored.identity,
                    limit=30,
                    abstract=abstract if isinstance(abstract, str) else None,
                )
                unavailable = result.get("unavailable_providers") or ()
                related = result.get("related_papers") or ()
                ttl = (
                    timedelta(minutes=10)
                    if unavailable
                    else timedelta(hours=6)
                    if related
                    else timedelta(hours=1)
                )
                await request.app.state.repository.put_response_cache(
                    cache_namespace,
                    cache_key,
                    result,
                    utc_now() + ttl,
                )
        except ConnectorRequestError as exc:
            if cached is not None:
                return jsonable_encoder(_limit_related_response(
                    cached.data,
                    limit,
                    from_cache=True,
                    order=order,
                    stale=True,
                    refresh_error=exc.code.value,
                ))
            status_code = 429 if exc.code is SourceErrorCode.RATE_LIMITED else 502
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        except (ValueError, TypeError, httpx.HTTPError) as exc:
            if cached is not None:
                return jsonable_encoder(_limit_related_response(
                    cached.data,
                    limit,
                    from_cache=True,
                    order=order,
                    stale=True,
                    refresh_error=SourceErrorCode.PROVIDER_UNAVAILABLE.value,
                ))
            raise HTTPException(
                status_code=502,
                detail="related papers are temporarily unavailable",
            ) from exc
        finally:
            if not lock.locked():
                locks.pop(cache_key, None)
        return jsonable_encoder(_limit_related_response(
            result, limit, from_cache=False, order=order
        ))

    @application.get("/api/workspaces/{context_id}/events")
    async def stream_workspace_events(
        context_id: str,
        request: Request,
        include_journals: bool = Query(default=False),
    ) -> StreamingResponse:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")

        async def event_stream():
            async for chunk in _stream_orchestration_sse(
                request=request,
                context_id=context_id,
                mode="workspace",
                events=request.app.state.workspace_orchestrator.stream(
                    stored.identity,
                    include_journals=include_journals,
                ),
                plan=request.app.state.workspace_orchestrator.execution_plan(
                    include_journals=include_journals,
                ),
                repository=request.app.state.repository,
            ):
                yield chunk

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @application.get("/api/workspaces/{context_id}/sources/{source}/events")
    async def retry_workspace_source(
        context_id: str,
        source: str,
        request: Request,
    ) -> StreamingResponse:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        orchestrator = request.app.state.workspace_orchestrator
        if source not in orchestrator.retryable_sources:
            raise HTTPException(status_code=404, detail="workspace source not found")

        async def event_stream():
            async for event in orchestrator.retry_source(stored.identity, source):
                if await request.is_disconnected():
                    break
                yield _encode_sse(event)
            if not await request.is_disconnected():
                await _capture_context_snapshot(request.app.state.repository, context_id)
                yield _encode_workspace_completed(context_id)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @application.get("/api/workspaces/{context_id}/refresh/events")
    async def refresh_workspace_sources(
        context_id: str,
        request: Request,
        include_journals: bool = Query(default=False),
    ) -> StreamingResponse:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")

        async def event_stream():
            async for chunk in _stream_orchestration_sse(
                request=request,
                context_id=context_id,
                mode="refresh",
                events=request.app.state.workspace_orchestrator.refresh(
                    stored.identity,
                    include_journals=include_journals,
                ),
                plan=request.app.state.workspace_orchestrator.execution_plan(
                    include_journals=include_journals,
                ),
                repository=request.app.state.repository,
            ):
                yield chunk

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @application.get("/api/orchestration/runs")
    async def get_orchestration_runs(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        runs = await request.app.state.repository.list_orchestration_runs(limit=limit)
        return {"runs": jsonable_encoder(runs)}

    @application.get("/api/workspaces/{context_id}/changes")
    async def get_workspace_changes(context_id: str, request: Request) -> dict[str, Any]:
        stored = await request.app.state.repository.get_paper(context_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="workspace not found")
        snapshots = await request.app.state.repository.list_context_snapshots(
            context_id, limit=2
        )
        if not snapshots:
            snapshot = await _capture_context_snapshot(
                request.app.state.repository, context_id
            )
            snapshots = (snapshot,)
        latest = snapshots[0]
        previous = snapshots[1] if len(snapshots) > 1 else None
        return jsonable_encoder({
            "last_checked_at": latest.captured_at,
            "previous_checked_at": previous.captured_at if previous else None,
            "baseline": previous is None,
            "changes": _context_delta(previous.data if previous else None, latest.data),
        })

    return application


async def _capture_context_snapshot(repository: Any, context_id: str) -> Any:
    sources = await repository.list_sources(context_id)
    resources: set[str] = set()
    appearances: set[str] = set()
    citation_count = 0
    checked_sources: set[str] = set()
    for cached in sources:
        checked_sources.add(cached.payload.source)
        data = jsonable_encoder(cached.payload.data)
        for resource in data.get("resources") or ():
            if not isinstance(resource, dict):
                continue
            url = str(resource.get("url") or "").strip()
            kind = str(resource.get("kind") or "resource").strip()
            if url:
                resources.add(f"{kind}|{url}")
        for appearance in data.get("appearances") or ():
            if not isinstance(appearance, dict):
                continue
            venue = str(appearance.get("venue") or "").strip()
            url = str(appearance.get("url") or "").strip()
            if venue:
                appearances.add(f"{venue}|{url}")
        for key in ("citation", "citation_fallback"):
            value = data.get(key)
            if isinstance(value, dict):
                count = value.get("citation_count")
                if isinstance(count, int) and not isinstance(count, bool):
                    citation_count = max(citation_count, count)
    snapshot_data = {
        "checked_sources": sorted(checked_sources),
        "resources": sorted(resources),
        "appearances": sorted(appearances),
        "citation_count": citation_count,
    }
    return await repository.put_context_snapshot(context_id, snapshot_data)


def _context_delta(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
) -> tuple[dict[str, str], ...]:
    if previous is None:
        return ()
    changes: list[dict[str, str]] = []
    previous_citations = int(previous.get("citation_count") or 0)
    current_citations = int(current.get("citation_count") or 0)
    if current_citations != previous_citations:
        direction = "increased" if current_citations > previous_citations else "changed"
        changes.append({
            "kind": "citations",
            "label": f"Citation snapshot {direction} from {previous_citations} to {current_citations}.",
        })
    for field, kind, singular in (
        ("resources", "resources", "research resource"),
        ("appearances", "publication", "publication record"),
    ):
        before = set(previous.get(field) or ())
        after = set(current.get(field) or ())
        added = after - before
        removed = before - after
        if added:
            changes.append({
                "kind": kind,
                "label": f"{len(added)} new {singular}{'' if len(added) == 1 else 's'} found.",
            })
        if removed:
            changes.append({
                "kind": kind,
                "label": f"{len(removed)} previously linked {singular}{'' if len(removed) == 1 else 's'} no longer returned.",
            })
    added_sources = set(current.get("checked_sources") or ()) - set(previous.get("checked_sources") or ())
    if added_sources:
        changes.append({
            "kind": "coverage",
            "label": f"Coverage added from {', '.join(sorted(added_sources))}.",
        })
    return tuple(changes)


def _paper_title_key(title: str) -> str:
    return "".join(character.casefold() for character in title if character.isalnum())


def _candidate_from_index(suggestion: dict[str, object]) -> dict[str, object]:
    """Convert one exact bibliographic index match into a workspace candidate."""
    publication_date = suggestion.get("publication_date")
    published_at = (
        f"{publication_date}T00:00:00Z"
        if isinstance(publication_date, str)
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", publication_date)
        else None
    )
    doi = suggestion.get("doi")
    if not isinstance(doi, str):
        external_id = suggestion.get("external_id")
        doi = (
            external_id.removeprefix("https://doi.org/")
            if isinstance(external_id, str) and external_id.startswith("https://doi.org/10.")
            else None
        )
    authors = suggestion.get("authors")
    return {
        "arxiv_id": suggestion.get("arxiv_id"),
        "arxiv_version": None,
        "openalex_id": suggestion.get("openalex_id"),
        "title": " ".join(str(suggestion.get("title") or "").split()),
        "authors": tuple(authors) if isinstance(authors, (list, tuple)) else (),
        "abstract": str(suggestion.get("abstract") or ""),
        "published_at": published_at,
        "updated_at": published_at,
        "pdf_url": suggestion.get("pdf_url"),
        "primary_category": "",
        "categories": (),
        "comment": None,
        "journal_ref": suggestion.get("venue"),
        "doi": doi,
        "record_url": suggestion.get("record_url") or suggestion.get("openalex_id"),
        "record_source": "openalex",
    }


def _paper_titles_compatible(requested: str, official: str) -> bool:
    requested_key = _paper_title_key(requested)
    official_key = _paper_title_key(official)
    if requested_key == official_key:
        return True
    if min(len(requested_key), len(official_key)) < 16:
        return False
    requested_tokens = set(re.findall(r"[a-z0-9]+", requested.casefold()))
    official_tokens = set(re.findall(r"[a-z0-9]+", official.casefold()))
    union = requested_tokens | official_tokens
    token_overlap = len(requested_tokens & official_tokens) / len(union) if union else 0.0
    return (
        token_overlap >= 0.6
        and SequenceMatcher(None, requested_key, official_key).ratio() >= 0.86
    )


def _default_connectors(settings: Any) -> tuple[ResearchConnector, ...]:
    connectors: list[ResearchConnector] = [
        HuggingFacePapersConnector(token=getattr(settings, "hf_token", None)),
        HuggingFaceConferenceConnector(),
        JournalCatalogConnector(),
        SemanticScholarConnector(
            api_key=getattr(settings, "semantic_scholar_api_key", None)
        ),
        OpenReviewConnector(),
        PapersWithCodeConnector(),
        DblpConnector(),
        OpenAlexConnector(api_key=getattr(settings, "openalex_api_key", None)),
        CrossrefPublicationConnector(),
        ConferenceProgramConnector(),
    ]
    connectors.append(GitHubRepositoryConnector(token=getattr(settings, "github_token", None)))
    return tuple(connectors)


def _encode_sse(event: OrchestrationEvent) -> str:
    body = json.dumps(
        jsonable_encoder(event),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    event_id = (
        f"{event.paper_context_id}:{event.source}:"
        f"{event.occurred_at.isoformat()}"
    )
    return f"id: {event_id}\nevent: source.{event.status.value}\ndata: {body}\n\n"


def _encode_workspace_plan(
    context_id: str,
    run_id: str,
    plan: dict[str, object],
) -> str:
    body = json.dumps(
        {
            "paper_context_id": context_id,
            "run_id": run_id,
            **plan,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"retry: 2000\nevent: workspace.plan\ndata: {body}\n\n"


def _encode_workspace_completed(context_id: str, run_id: str | None = None) -> str:
    body = json.dumps(
        {
            "paper_context_id": context_id,
            **({"run_id": run_id} if run_id else {}),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"event: workspace.completed\ndata: {body}\n\n"


def _encode_workspace_state(
    event_name: str,
    context_id: str,
    run_id: str,
    **details: object,
) -> str:
    body = json.dumps(
        {
            "paper_context_id": context_id,
            "run_id": run_id,
            **details,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"event: {event_name}\ndata: {body}\n\n"


async def _stream_orchestration_sse(
    *,
    request: Request,
    context_id: str,
    mode: str,
    events: AsyncIterator[OrchestrationEvent],
    plan: dict[str, object],
    repository: Any,
    budget_seconds: float = 30.0,
    heartbeat_seconds: float = 10.0,
) -> AsyncIterator[str]:
    """Stream one bounded run with heartbeats and explicit terminal states."""
    run_id = secrets.token_hex(8)
    planned_sources = tuple(
        source
        for source in plan.get("sources", ())
        if isinstance(source, dict)
    )
    await _record_orchestration_metric(
        repository,
        "start_orchestration_run",
        run_id,
        context_id,
        mode,
        planned_sources,
    )
    yield _encode_workspace_plan(context_id, run_id, plan)
    queue: asyncio.Queue[tuple[str, OrchestrationEvent | Exception | None]] = asyncio.Queue()

    async def pump() -> None:
        try:
            async for event in events:
                await queue.put(("event", event))
        except Exception as exc:
            await queue.put(("error", exc))
        finally:
            await queue.put(("done", None))

    task = asyncio.create_task(pump())
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    ready_sent = False
    try:
        while True:
            if await request.is_disconnected():
                await _record_orchestration_metric(
                    repository, "finish_orchestration_run", run_id, "disconnected"
                )
                return
            remaining = budget_seconds - (loop.time() - started_at)
            if remaining <= 0:
                await _capture_context_snapshot(repository, context_id)
                await _record_orchestration_metric(
                    repository, "finish_orchestration_run", run_id, "timed_out"
                )
                yield _encode_workspace_state(
                    "workspace.timed_out",
                    context_id,
                    run_id,
                    message="Some source checks exceeded the workspace time budget.",
                )
                return
            try:
                kind, payload = await asyncio.wait_for(
                    queue.get(),
                    timeout=min(heartbeat_seconds, remaining),
                )
            except TimeoutError:
                yield f": heartbeat {utc_now().isoformat()}\n\n"
                continue

            if kind == "event" and isinstance(payload, OrchestrationEvent):
                await _record_orchestration_metric(
                    repository, "record_orchestration_event", run_id, payload
                )
                yield _encode_sse(payload)
                if not ready_sent and payload.status.value != "started":
                    ready_sent = True
                    await _record_orchestration_metric(
                        repository, "mark_orchestration_ready", run_id
                    )
                    yield _encode_workspace_state(
                        "workspace.ready",
                        context_id,
                        run_id,
                        message="Core paper context is available while enrichment continues.",
                    )
                continue
            if kind == "error" and isinstance(payload, Exception):
                await _record_orchestration_metric(
                    repository, "finish_orchestration_run", run_id, "failed"
                )
                yield _encode_workspace_state(
                    "workspace.failed",
                    context_id,
                    run_id,
                    message="The orchestration pipeline stopped unexpectedly.",
                )
                return
            if kind == "done":
                await _capture_context_snapshot(repository, context_id)
                await _record_orchestration_metric(
                    repository, "finish_orchestration_run", run_id, "completed"
                )
                yield _encode_workspace_completed(context_id, run_id)
                return
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _record_orchestration_metric(
    repository: Any,
    method_name: str,
    *args: object,
) -> None:
    """Keep local diagnostics from ever interrupting the research workflow."""
    method = getattr(repository, method_name, None)
    if method is None:
        return
    try:
        await method(*args)
    except Exception:
        return


def _context_id(arxiv_id: str) -> str:
    safe_id = "".join(character if character.isalnum() else "_" for character in arxiv_id)
    return f"paper_{safe_id}"


def _context_id_for_identity(
    *,
    arxiv_id: str | None,
    doi: str | None,
    openalex_id: str | None,
) -> str:
    if arxiv_id:
        return _context_id(arxiv_id)
    if openalex_id:
        work_id = openalex_id.rsplit("/", 1)[-1]
        return f"paper_openalex_{work_id}"
    normalized_doi = str(doi or "").strip().casefold().removeprefix("https://doi.org/")
    digest = hashlib.sha256(normalized_doi.encode("utf-8")).hexdigest()[:20]
    return f"paper_doi_{digest}"


def _workspace_response(stored: Any, sources: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "paper": jsonable_encoder(stored.identity),
        "metadata": jsonable_encoder(stored.metadata),
        "created_at": stored.created_at.isoformat(),
        "updated_at": stored.updated_at.isoformat(),
        "sources": [
            {
                "source": item.payload.source,
                "payload": jsonable_encoder(item.payload.data),
                "provenance_url": item.payload.provenance_url,
                "fetched_at": item.payload.fetched_at.isoformat(),
                "expires_at": item.expires_at.isoformat(),
                "expired": item.is_expired(),
            }
            for item in sources
        ],
    }


app = create_app()
