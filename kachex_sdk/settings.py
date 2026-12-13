"""Configuration loaded from kachex.settings.json."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


class SettingsError(RuntimeError):
    """kachex settings are missing or invalid."""


@dataclass(frozen=True)
class kachexSettings:
    """kachex CLI sync settings kept in kachex.settings.json."""

    server_url: str
    workspace_name: str
    document_root: str
    document_endings: tuple[str, ...]
    metadata_file: str
    request_timeout_seconds: float
    ignored_directories: tuple[str, ...]

    @classmethod
    def load(cls, path: str | Path) -> "kachexSettings":
        """Load existing settings."""
        settings_path = Path(path)
        if not settings_path.exists():
            raise SettingsError(
                f"kachex settings not found: {settings_path}. Run `kachex init` first."
            )
        try:
            raw = json.loads(settings_path.read_text(encoding="utf-8"))
            endings = tuple(_normalize_ending(ending) for ending in raw["document_endings"])
            if not endings:
                raise ValueError("document_endings cannot be empty")
            ignored_directories = raw["ignored_directories"]
            if not isinstance(ignored_directories, list):
                raise ValueError("ignored_directories must be an array")
            timeout = float(raw["request_timeout_seconds"])
            if timeout <= 0:
                raise ValueError("request_timeout_seconds must be positive")
            return cls(
                server_url=_required_string(raw, "server_url"),
                workspace_name=_required_string(raw, "workspace_name"),
                document_root=_required_string(raw, "document_root"),
                document_endings=endings,
                metadata_file=_required_string(raw, "metadata_file"),
                request_timeout_seconds=timeout,
                ignored_directories=tuple(
                    _required_string({"value": value}, "value")
                    for value in ignored_directories
                ),
            )
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            raise SettingsError(f"Invalid kachex settings {settings_path}: {error}") from error

    @classmethod
    def defaults(cls) -> "kachexSettings":
        """Return settings written on first CLI use."""
        return cls(
            server_url="https://api.kachex.com",
            workspace_name="default",
            document_root="docs",
            document_endings=("md", "txt", "pdf", "docx", "xlsx", "pptx", "csv"),
            metadata_file="kachex.metadata.json",
            request_timeout_seconds=30,
            ignored_directories=(".git", ".venv", "node_modules"),
        )

    def save(self, path: str | Path) -> None:
        """Write settings JSON."""
        settings_path = Path(path)
        payload = {
            "server_url": self.server_url,
            "workspace_name": self.workspace_name,
            "document_root": self.document_root,
            "document_endings": self.document_endings,
            "metadata_file": self.metadata_file,
            "request_timeout_seconds": self.request_timeout_seconds,
            "ignored_directories": self.ignored_directories,
        }
        try:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except OSError as error:
            raise SettingsError(f"Cannot write kachex settings {settings_path}: {error}") from error


def _normalize_ending(ending: object) -> str:
    if not isinstance(ending, str):
        raise ValueError("document_endings values must be strings")
    normalized = ending.lower().lstrip(".")
    if not normalized:
        raise ValueError("document_endings values cannot be empty")
    return normalized


def _required_string(values: dict[str, object], key: str) -> str:
    value = values[key]
    if not isinstance(value, str) or not value:
        raise ValueError(f"{key} must be a non-empty string")
    return value
