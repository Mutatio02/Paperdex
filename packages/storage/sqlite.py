from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from threading import Lock
from typing import Any

from packages.domain import OrchestrationEvent, PaperIdentity, SourcePayload, utc_now
from packages.storage.codec import decode_payload, encode_payload
from packages.storage.models import CachedResponse, CachedSource, ContextSnapshot, StoredPaperContext


class SQLiteWorkspaceRepository:
    """Local cache repository hidden behind a PostgreSQL-replaceable boundary."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = Lock()
        self._initialize()

    async def upsert_paper(
        self,
        paper: PaperIdentity,
        metadata: dict[str, Any] | None = None,
    ) -> StoredPaperContext:
        return await asyncio.to_thread(self._upsert_paper, paper, metadata or {})

    async def get_paper(self, context_id: str) -> StoredPaperContext | None:
        return await asyncio.to_thread(self._get_paper, context_id)

    async def put_source(
        self,
        paper_context_id: str,
        payload: SourcePayload,
        expires_at: datetime,
    ) -> CachedSource:
        return await asyncio.to_thread(
            self._put_source,
            paper_context_id,
            payload,
            expires_at,
        )

    async def get_source(self, context_id: str, source: str) -> CachedSource | None:
        return await asyncio.to_thread(self._get_source, context_id, source)

    async def list_sources(self, context_id: str) -> tuple[CachedSource, ...]:
        return await asyncio.to_thread(self._list_sources, context_id)

    async def get_response_cache(
        self,
        namespace: str,
        cache_key: str,
    ) -> CachedResponse | None:
        return await asyncio.to_thread(self._get_response_cache, namespace, cache_key)

    async def put_response_cache(
        self,
        namespace: str,
        cache_key: str,
        data: dict[str, Any],
        expires_at: datetime,
    ) -> CachedResponse:
        return await asyncio.to_thread(
            self._put_response_cache,
            namespace,
            cache_key,
            data,
            expires_at,
        )

    async def put_context_snapshot(
        self,
        paper_context_id: str,
        data: dict[str, Any],
    ) -> ContextSnapshot:
        return await asyncio.to_thread(self._put_context_snapshot, paper_context_id, data)

    async def list_context_snapshots(
        self,
        paper_context_id: str,
        *,
        limit: int = 2,
    ) -> tuple[ContextSnapshot, ...]:
        return await asyncio.to_thread(self._list_context_snapshots, paper_context_id, limit)

    async def prune_expired_response_cache(self, before: datetime) -> int:
        return await asyncio.to_thread(self._prune_expired_response_cache, before)

    async def start_orchestration_run(
        self,
        run_id: str,
        paper_context_id: str,
        mode: str,
        planned_sources: tuple[dict[str, Any], ...],
    ) -> None:
        await asyncio.to_thread(
            self._start_orchestration_run,
            run_id,
            paper_context_id,
            mode,
            planned_sources,
        )

    async def record_orchestration_event(
        self,
        run_id: str,
        event: OrchestrationEvent,
    ) -> None:
        await asyncio.to_thread(self._record_orchestration_event, run_id, event)

    async def mark_orchestration_ready(self, run_id: str) -> None:
        await asyncio.to_thread(self._mark_orchestration_ready, run_id)

    async def finish_orchestration_run(self, run_id: str, status: str) -> None:
        await asyncio.to_thread(self._finish_orchestration_run, run_id, status)

    async def list_orchestration_runs(self, *, limit: int = 50) -> tuple[dict[str, Any], ...]:
        return await asyncio.to_thread(self._list_orchestration_runs, limit)

    async def close(self) -> None:
        await asyncio.to_thread(self._close)

    def _initialize(self) -> None:
        with self._lock, self._connection:
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._connection.execute("PRAGMA journal_mode = WAL")
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS paper_contexts (
                    context_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    arxiv_id TEXT,
                    doi TEXT,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_contexts_arxiv_id
                    ON paper_contexts(arxiv_id) WHERE arxiv_id IS NOT NULL;
                CREATE TABLE IF NOT EXISTS source_cache (
                    paper_context_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    provenance_url TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY (paper_context_id, source),
                    FOREIGN KEY (paper_context_id)
                        REFERENCES paper_contexts(context_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_source_cache_expires_at
                    ON source_cache(expires_at);
                CREATE TABLE IF NOT EXISTS response_cache (
                    namespace TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY (namespace, cache_key)
                );
                CREATE INDEX IF NOT EXISTS idx_response_cache_expires_at
                    ON response_cache(expires_at);
                CREATE TABLE IF NOT EXISTS context_snapshots (
                    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    paper_context_id TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    FOREIGN KEY (paper_context_id)
                        REFERENCES paper_contexts(context_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_context_snapshots_paper_time
                    ON context_snapshots(paper_context_id, captured_at DESC);
                CREATE TABLE IF NOT EXISTS orchestration_runs (
                    run_id TEXT PRIMARY KEY,
                    paper_context_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    planned_sources_json TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    ready_at TEXT,
                    completed_at TEXT,
                    status TEXT NOT NULL,
                    FOREIGN KEY (paper_context_id)
                        REFERENCES paper_contexts(context_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_orchestration_runs_started
                    ON orchestration_runs(started_at DESC);
                CREATE TABLE IF NOT EXISTS orchestration_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    from_cache INTEGER NOT NULL,
                    stale INTEGER NOT NULL,
                    error_code TEXT,
                    occurred_at TEXT NOT NULL,
                    FOREIGN KEY (run_id)
                        REFERENCES orchestration_runs(run_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_orchestration_events_run_time
                    ON orchestration_events(run_id, occurred_at);
                """
            )

    def _upsert_paper(
        self,
        paper: PaperIdentity,
        metadata: dict[str, Any],
    ) -> StoredPaperContext:
        now = utc_now().isoformat()
        with self._lock, self._connection:
            existing = self._connection.execute(
                "SELECT metadata_json FROM paper_contexts WHERE context_id = ?",
                (paper.context_id,),
            ).fetchone()
            merged_metadata: dict[str, Any] = {}
            if existing is not None:
                try:
                    decoded = json.loads(existing["metadata_json"])
                    if isinstance(decoded, dict):
                        merged_metadata.update(decoded)
                except (json.JSONDecodeError, TypeError):
                    pass
            for key, value in metadata.items():
                if value not in (None, "", [], {}, ()):
                    merged_metadata[key] = value
            metadata_json = json.dumps(
                merged_metadata,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            self._connection.execute(
                """
                INSERT INTO paper_contexts
                    (context_id, title, arxiv_id, doi, metadata_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(context_id) DO UPDATE SET
                    title=excluded.title,
                    arxiv_id=excluded.arxiv_id,
                    doi=excluded.doi,
                    metadata_json=excluded.metadata_json,
                    updated_at=excluded.updated_at
                """,
                (paper.context_id, paper.title, paper.arxiv_id, paper.doi, metadata_json, now, now),
            )
        stored = self._get_paper(paper.context_id)
        if stored is None:  # pragma: no cover - protects against storage corruption.
            raise RuntimeError("paper context was not persisted")
        return stored

    def _get_paper(self, context_id: str) -> StoredPaperContext | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM paper_contexts WHERE context_id = ?",
                (context_id,),
            ).fetchone()
        if row is None:
            return None
        return StoredPaperContext(
            identity=PaperIdentity(
                context_id=row["context_id"],
                title=row["title"],
                arxiv_id=row["arxiv_id"],
                doi=row["doi"],
            ),
            metadata=json.loads(row["metadata_json"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def _put_source(
        self,
        paper_context_id: str,
        payload: SourcePayload,
        expires_at: datetime,
    ) -> CachedSource:
        encoded = json.dumps(
            encode_payload(payload),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO source_cache
                    (paper_context_id, source, payload_json, provenance_url, fetched_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(paper_context_id, source) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    provenance_url=excluded.provenance_url,
                    fetched_at=excluded.fetched_at,
                    expires_at=excluded.expires_at
                """,
                (
                    paper_context_id,
                    payload.source,
                    encoded,
                    payload.provenance_url,
                    payload.fetched_at.isoformat(),
                    expires_at.isoformat(),
                ),
            )
        cached = self._get_source(paper_context_id, payload.source)
        if cached is None:  # pragma: no cover
            raise RuntimeError("source payload was not persisted")
        return cached

    def _get_source(self, context_id: str, source: str) -> CachedSource | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT paper_context_id, payload_json, expires_at
                FROM source_cache
                WHERE paper_context_id = ? AND source = ?
                """,
                (context_id, source),
            ).fetchone()
        return self._row_to_cached(row) if row else None

    def _list_sources(self, context_id: str) -> tuple[CachedSource, ...]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT paper_context_id, payload_json, expires_at
                FROM source_cache
                WHERE paper_context_id = ?
                ORDER BY source
                """,
                (context_id,),
            ).fetchall()
        return tuple(self._row_to_cached(row) for row in rows)

    def _put_response_cache(
        self,
        namespace: str,
        cache_key: str,
        data: dict[str, Any],
        expires_at: datetime,
    ) -> CachedResponse:
        fetched_at = utc_now()
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO response_cache
                    (namespace, cache_key, data_json, fetched_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(namespace, cache_key) DO UPDATE SET
                    data_json=excluded.data_json,
                    fetched_at=excluded.fetched_at,
                    expires_at=excluded.expires_at
                """,
                (
                    namespace,
                    cache_key,
                    encoded,
                    fetched_at.isoformat(),
                    expires_at.isoformat(),
                ),
            )
        cached = self._get_response_cache(namespace, cache_key)
        if cached is None:  # pragma: no cover
            raise RuntimeError("API response cache was not persisted")
        return cached

    def _get_response_cache(
        self,
        namespace: str,
        cache_key: str,
    ) -> CachedResponse | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT namespace, cache_key, data_json, fetched_at, expires_at
                FROM response_cache
                WHERE namespace = ? AND cache_key = ?
                """,
                (namespace, cache_key),
            ).fetchone()
        if row is None:
            return None
        return CachedResponse(
            namespace=row["namespace"],
            cache_key=row["cache_key"],
            data=json.loads(row["data_json"]),
            fetched_at=datetime.fromisoformat(row["fetched_at"]),
            expires_at=datetime.fromisoformat(row["expires_at"]),
        )

    def _put_context_snapshot(
        self,
        paper_context_id: str,
        data: dict[str, Any],
    ) -> ContextSnapshot:
        captured_at = utc_now()
        encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        with self._lock, self._connection:
            latest = self._connection.execute(
                """
                SELECT snapshot_json, captured_at FROM context_snapshots
                WHERE paper_context_id = ? ORDER BY snapshot_id DESC LIMIT 1
                """,
                (paper_context_id,),
            ).fetchone()
            if latest is not None and latest["snapshot_json"] == encoded:
                return ContextSnapshot(
                    paper_context_id=paper_context_id,
                    data=json.loads(latest["snapshot_json"]),
                    captured_at=datetime.fromisoformat(latest["captured_at"]),
                )
            self._connection.execute(
                """
                INSERT INTO context_snapshots
                    (paper_context_id, snapshot_json, captured_at)
                VALUES (?, ?, ?)
                """,
                (paper_context_id, encoded, captured_at.isoformat()),
            )
            self._connection.execute(
                """
                DELETE FROM context_snapshots
                WHERE paper_context_id = ? AND snapshot_id NOT IN (
                    SELECT snapshot_id FROM context_snapshots
                    WHERE paper_context_id = ? ORDER BY snapshot_id DESC LIMIT 20
                )
                """,
                (paper_context_id, paper_context_id),
            )
        return ContextSnapshot(paper_context_id, data, captured_at)

    def _list_context_snapshots(
        self,
        paper_context_id: str,
        limit: int,
    ) -> tuple[ContextSnapshot, ...]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT snapshot_json, captured_at FROM context_snapshots
                WHERE paper_context_id = ? ORDER BY snapshot_id DESC LIMIT ?
                """,
                (paper_context_id, max(1, min(limit, 20))),
            ).fetchall()
        return tuple(
            ContextSnapshot(
                paper_context_id=paper_context_id,
                data=json.loads(row["snapshot_json"]),
                captured_at=datetime.fromisoformat(row["captured_at"]),
            )
            for row in rows
        )

    def _prune_expired_response_cache(self, before: datetime) -> int:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "DELETE FROM response_cache WHERE expires_at < ?",
                (before.isoformat(),),
            )
        return max(0, cursor.rowcount)

    def _start_orchestration_run(
        self,
        run_id: str,
        paper_context_id: str,
        mode: str,
        planned_sources: tuple[dict[str, Any], ...],
    ) -> None:
        started_at = utc_now().isoformat()
        encoded_plan = json.dumps(
            planned_sources,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO orchestration_runs
                    (run_id, paper_context_id, mode, planned_sources_json,
                     started_at, ready_at, completed_at, status)
                VALUES (?, ?, ?, ?, ?, NULL, NULL, 'running')
                """,
                (run_id, paper_context_id, mode, encoded_plan, started_at),
            )
            self._connection.execute(
                """
                DELETE FROM orchestration_runs
                WHERE run_id NOT IN (
                    SELECT run_id FROM orchestration_runs
                    ORDER BY started_at DESC LIMIT 200
                )
                """
            )

    def _record_orchestration_event(
        self,
        run_id: str,
        event: OrchestrationEvent,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO orchestration_events
                    (run_id, source, status, from_cache, stale, error_code, occurred_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    event.source,
                    event.status.value,
                    int(event.from_cache),
                    int(event.stale),
                    event.error_code.value if event.error_code else None,
                    event.occurred_at.isoformat(),
                ),
            )

    def _mark_orchestration_ready(self, run_id: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE orchestration_runs
                SET ready_at = COALESCE(ready_at, ?), status = 'ready'
                WHERE run_id = ?
                """,
                (utc_now().isoformat(), run_id),
            )

    def _finish_orchestration_run(self, run_id: str, status: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE orchestration_runs
                SET completed_at = ?, status = ?
                WHERE run_id = ?
                """,
                (utc_now().isoformat(), status, run_id),
            )

    def _list_orchestration_runs(self, limit: int) -> tuple[dict[str, Any], ...]:
        safe_limit = max(1, min(limit, 200))
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT
                    run_id,
                    paper_context_id,
                    mode,
                    planned_sources_json,
                    started_at,
                    ready_at,
                    completed_at,
                    status,
                    (
                        SELECT COUNT(DISTINCT events.source) FROM orchestration_events events
                        WHERE events.run_id = runs.run_id
                        AND events.status != 'started'
                    ) AS finished_sources,
                    (
                        SELECT COUNT(DISTINCT events.source) FROM orchestration_events events
                        WHERE events.run_id = runs.run_id
                        AND events.status = 'succeeded'
                    ) AS result_sources,
                    (
                        SELECT COUNT(DISTINCT events.source) FROM orchestration_events events
                        WHERE events.run_id = runs.run_id
                        AND events.status IN ('failed', 'timed_out')
                    ) AS error_sources
                FROM orchestration_runs runs
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return tuple({
            "run_id": row["run_id"],
            "paper_context_id": row["paper_context_id"],
            "mode": row["mode"],
            "planned_sources": json.loads(row["planned_sources_json"]),
            "started_at": row["started_at"],
            "ready_at": row["ready_at"],
            "completed_at": row["completed_at"],
            "status": row["status"],
            "finished_sources": row["finished_sources"],
            "result_sources": row["result_sources"],
            "error_sources": row["error_sources"],
        } for row in rows)

    @staticmethod
    def _row_to_cached(row: sqlite3.Row) -> CachedSource:
        return CachedSource(
            paper_context_id=row["paper_context_id"],
            payload=decode_payload(json.loads(row["payload_json"])),
            expires_at=datetime.fromisoformat(row["expires_at"]),
        )

    def _close(self) -> None:
        with self._lock:
            self._connection.close()
