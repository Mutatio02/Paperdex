from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from packages.domain import PaperIdentity, SourcePayload


@dataclass(slots=True)
class FakeConnector:
    """Deterministic connector for developing the engine without API calls."""

    name: str
    delay_seconds: float = 0
    data: dict[str, Any] = field(default_factory=dict)
    provenance_url: str = "https://example.invalid"
    failure: Exception | None = None
    call_count: int = field(default=0, init=False)

    async def fetch(self, paper: PaperIdentity) -> SourcePayload:
        self.call_count += 1
        await asyncio.sleep(self.delay_seconds)
        if self.failure is not None:
            raise self.failure
        return SourcePayload(
            source=self.name,
            data=self.data,
            provenance_url=self.provenance_url,
        )
