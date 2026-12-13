import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from kachex_sdk.settings import kachexSettings, SettingsError


class KachexSettingsTests(TestCase):
    def test_load_rejects_missing_settings(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kachex.settings.json"

            with self.assertRaisesRegex(
                SettingsError, "kachex settings not found: .*Run `kachex init` first."
            ):
                kachexSettings.load(path)

            self.assertFalse(path.exists())

    def test_load_normalizes_document_endings(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kachex.settings.json"
            path.write_text(
                json.dumps(
                    {
                        "server_url": "https://kachex.example",
                        "workspace_name": "product",
                        "document_root": "knowledge",
                        "document_endings": [".MD", "pdf"],
                        "metadata_file": "kachex.documents.json",
                        "request_timeout_seconds": 12,
                        "ignored_directories": [".git"],
                    }
                ),
                encoding="utf-8",
            )

            settings = kachexSettings.load(path)

            self.assertEqual(settings.document_endings, ("md", "pdf"))
            self.assertEqual(settings.workspace_name, "product")
