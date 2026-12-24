from __future__ import annotations

import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath

from packages.settings import Settings, user_database_path


class SettingsTests(unittest.TestCase):
    def test_empty_credentials_are_optional(self) -> None:
        settings = Settings(
            _env_file=None,
            semantic_scholar_api_key="",
            hf_token="   ",
            github_token=None,
        )

        self.assertIsNone(settings.semantic_scholar_api_key)
        self.assertIsNone(settings.hf_token)
        self.assertIsNone(settings.github_token)

    def test_default_database_location_is_per_user_and_platform_specific(self) -> None:
        home = PurePosixPath("/home/researcher")
        self.assertEqual(
            user_database_path(platform="linux", environ={}, home=home),
            home / ".local/share/paperdex/paperdex.sqlite3",
        )
        self.assertEqual(
            user_database_path(platform="linux", environ={"XDG_DATA_HOME": "/data/researcher"}, home=home),
            PurePosixPath("/data/researcher/paperdex/paperdex.sqlite3"),
        )
        self.assertEqual(
            user_database_path(platform="darwin", environ={}, home=home),
            home / "Library/Application Support/Paperdex/paperdex.sqlite3",
        )
        self.assertEqual(
            user_database_path(platform="win32", environ={"LOCALAPPDATA": "C:/Users/researcher/AppData/Local"}, home=home),
            PureWindowsPath("C:/Users/researcher/AppData/Local/Paperdex/paperdex.sqlite3"),
        )

    def test_explicit_database_path_overrides_user_default(self) -> None:
        default = Settings(_env_file=None)
        explicit = Settings(_env_file=None, database_path=Path("custom/papers.sqlite3"))
        self.assertEqual(default.database_path, user_database_path())
        self.assertEqual(explicit.database_path, Path("custom/papers.sqlite3"))
        self.assertNotIn("database_path", default.model_fields_set)
        self.assertIn("database_path", explicit.model_fields_set)


if __name__ == "__main__":
    unittest.main()
