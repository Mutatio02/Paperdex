from __future__ import annotations

from typing import Protocol

from packages.domain import PaperIdentity, SourcePayload


class ResearchConnector(Protocol):
    """Small provider boundary used by the orchestration engine."""

    name: str

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        """Fetch one provider once for a confirmed paper."""
        ...
