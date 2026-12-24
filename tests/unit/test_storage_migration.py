from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from packages.storage.migration import prepare_local_database


class StorageMigrationTests(unittest.TestCase):
    def test_previous_user_database_wins_over_project_snapshot_and_existing_target_is_kept(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
            root = Path(temporary)
            old_user = root / "PaperContext" / "paper_context.sqlite3"
            old_user.parent.mkdir()
            legacy = root / "runtime" / "paper_context.sqlite3"
            legacy.parent.mkdir()
            for path, title in ((old_user, "Latest saved paper"), (legacy, "Old project snapshot")):
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("CREATE TABLE papers (title TEXT)")
                    db.execute("INSERT INTO papers VALUES (?)", (title,))
            destination = root / "Paperdex" / "paperdex.sqlite3"
            with patch("packages.storage.migration.user_database_path", return_value=destination):
                prepare_local_database(destination, legacy_path=legacy)
                with closing(sqlite3.connect(destination)) as db, db:
                    self.assertEqual(db.execute("SELECT title FROM papers").fetchall(), [("Latest saved paper",)])
                    db.execute("INSERT INTO papers VALUES ('Paperdex addition')")
                prepare_local_database(destination, legacy_path=legacy)
            with closing(sqlite3.connect(destination)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM papers").fetchone()[0], 2)
            self.assertTrue(old_user.is_file())

    def test_existing_project_database_is_copied_once_without_modifying_source(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
            root = Path(temporary)
            legacy = root / "runtime" / "paper_context.sqlite3"
            legacy.parent.mkdir()
            source = sqlite3.connect(legacy)
            source.execute("PRAGMA journal_mode = WAL")
            source.execute("CREATE TABLE papers (title TEXT)")
            source.execute("INSERT INTO papers VALUES ('FailSafe')")
            source.commit()
            destination = root / "user-data" / "paper_context.sqlite3"
            with patch("packages.storage.migration.user_database_path", return_value=destination):
                prepare_local_database(destination, legacy_path=legacy)
                source.execute("INSERT INTO papers VALUES ('New paper')")
                source.commit()
                prepare_local_database(destination, legacy_path=legacy)
            copied = sqlite3.connect(destination)
            try:
                self.assertEqual(copied.execute("SELECT title FROM papers").fetchall(), [("FailSafe",)])
            finally:
                copied.close()
            self.assertEqual(source.execute("SELECT COUNT(*) FROM papers").fetchone()[0], 2)
            source.close()

    def test_explicit_custom_path_does_not_copy_legacy_database(self) -> None:
        with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
            root = Path(temporary)
            custom = root / "custom.sqlite3"
            legacy = root / "legacy.sqlite3"
            legacy.touch()
            with patch("packages.storage.migration.user_database_path", return_value=root / "default.sqlite3"):
                self.assertEqual(prepare_local_database(custom, legacy_path=legacy), custom)
            self.assertFalse(custom.exists())
