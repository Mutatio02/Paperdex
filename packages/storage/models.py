from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from packages.domain import PaperIdentity, SourcePayload, utc_now


@dataclass(frozen=True, slots=True)
class StoredPaperContext:
    identity: PaperIdentity
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CachedSource:
    paper_context_id: str
    payload: SourcePayload
    expires_at: datetime

    def is_expired(self, now: datetime | None = None) -> bool:
        return self.expires_at <= (now or utc_now())


@dataclass(frozen=True, slots=True)
class CachedResponse:
    """A short-lived API response cache kept outside workspace source progress."""

    namespace: str
    cache_key: str
    data: dict[str, Any]
    fetched_at: datetime
    expires_at: datetime

    def is_expired(self, now: datetime | None = None) -> bool:
        return self.expires_at <= (now or utc_now())


@dataclass(frozen=True, slots=True)
class ContextSnapshot:
    paper_context_id: str
    data: dict[str, Any]
    captured_at: datetime
