from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile

from packages.settings import user_database_path


LEGACY_DATABASE_PATH = Path(__file__).resolve().parents[2] / "runtime" / "paper_context.sqlite3"


def prepare_local_database(path: Path, *, legacy_path: Path = LEGACY_DATABASE_PATH) -> Path:
    """Migrate the existing user DB before the older project DB, including WAL data.

    Explicit database overrides and an existing Paperdex DB always take priority.
    Keep the source intact so a failed migration never destroys the user's data.
    """
    destination = Path(path)
    if destination != user_database_path() or destination.exists():
        return destination
    data_root = destination.parent.parent
    candidates = (
        data_root / "PaperContext" / "paper_context.sqlite3",
        data_root / "papercontext" / "paper_context.sqlite3",
        data_root / "BridgeAI" / "paper_context.sqlite3",
        data_root / "bridgeai" / "paper_context.sqlite3",
        legacy_path,
    )
    source_path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if source_path is None:
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix="paperdex-migration-", suffix=".sqlite3", dir=destination.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
        with closing(sqlite3.connect(f"{source_path.resolve().as_uri()}?mode=ro", uri=True)) as source, closing(sqlite3.connect(temporary_path)) as target:
            source.backup(target)
        if not destination.exists():
            os.replace(temporary_path, destination)
            temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return destination
