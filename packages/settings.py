from __future__ import annotations

import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path, PurePosixPath, PureWindowsPath
import sys

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def user_database_path(*, platform: str | None = None, environ: dict[str, str] | None = None, home: Path | None = None) -> Path:
    """Place each local installation's database in the current user's data directory."""
    platform = platform or sys.platform
    environ = environ if environ is not None else os.environ
    path_type = Path if platform == sys.platform else PureWindowsPath if platform == "win32" else PurePosixPath
    if platform == "win32":
        base = path_type(environ.get("LOCALAPPDATA") or (home or Path.home()) / "AppData" / "Local")
        return base / "Paperdex" / "paperdex.sqlite3"
    home = home or Path.home()
    if platform == "darwin":
        return path_type(home) / "Library" / "Application Support" / "Paperdex" / "paperdex.sqlite3"
    xdg_home = environ.get("XDG_DATA_HOME", "")
    base = path_type(xdg_home) if xdg_home and path_type(xdg_home).is_absolute() else path_type(home) / ".local" / "share"
    return base / "paperdex" / "paperdex.sqlite3"


PROVIDER_KEY_FIELDS = (
    "openalex_api_key",
    "semantic_scholar_api_key",
    "hf_token",
    "github_token",
    "gemini_api_key",
)


def provider_keys_path() -> Path:
    return user_database_path().with_name("provider-keys.json")


def read_provider_keys() -> dict[str, str]:
    try:
        saved = json.loads(provider_keys_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(saved, dict):
        raise ValueError("Invalid local provider configuration")
    return {
        key: saved[key]
        for key in PROVIDER_KEY_FIELDS
        if isinstance(saved.get(key), str) and saved[key]
    }


def update_provider_keys(changes: dict[str, str | None]) -> None:
    path = provider_keys_path()
    saved = read_provider_keys()
    for name, value in changes.items():
        if name not in PROVIDER_KEY_FIELDS:
            raise ValueError("Unknown provider configuration field")
        if value is None:
            saved.pop(name, None)
        else:
            saved[name] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(saved, temporary)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


class Settings(BaseSettings):
    """Local provider credentials; public connectors may be used without tokens."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        extra="ignore",
    )

    semantic_scholar_api_key: str | None = None
    openalex_api_key: str | None = None
    hf_token: str | None = None
    github_token: str | None = None
    github_username: str | None = Field(default=None, pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3-flash-preview"
    database_path: Path = Field(default_factory=user_database_path)

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        return init_settings, env_settings, read_provider_keys, dotenv_settings, file_secret_settings

    @field_validator("semantic_scholar_api_key", "openalex_api_key", "hf_token", "github_token", "github_username", "gemini_api_key", mode="before")
    @classmethod
    def empty_string_is_missing(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
