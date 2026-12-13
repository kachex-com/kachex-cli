import io
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from kachex_sdk.client import kachexAuthenticationError
from kachex_sdk.metadata import DocumentRecord
from kachex_sdk.settings import kachexSettings

WORKSPACE_ID = "00000000-0000-4000-8000-000000000007"
SNIPPET_IDS = (
    "00000000-0000-4000-8000-000000000042",
    "00000000-0000-4000-8000-000000000084",
    "00000000-0000-4000-8000-000000000126",
)


class MainTests(TestCase):
    def test_cli_commands_use_api_key_environment(self) -> None:
        client = Mock()
        client.get_workspace_id.return_value = WORKSPACE_ID
        with (
            patch.object(sys, "argv", ["kachex", "sync"]),
            patch.dict(os.environ, {"KACHEX_EMAIL": "user@example.com", "KACHEX_API_KEY": "secret"}, clear=True),
            patch("kachex_sdk.__main__.kachexSettings.load", return_value=kachexSettings.defaults()),
            patch("kachex_sdk.__main__.kachexClient", return_value=client) as create_client,
            patch("kachex_sdk.__main__.DocumentMetadata.load"),
            patch("kachex_sdk.__main__.sync_documents", return_value=Mock(uploaded=0, updated=0, deleted=0, pulled=0)),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            from kachex_sdk.__main__ import main
            main()
        self.assertEqual(create_client.call_args.kwargs, {"email": "user@example.com", "api_key": "secret"})
        client.require_authentication.assert_called_once_with()

    def test_init_writes_default_settings(self) -> None:
        with TemporaryDirectory() as directory:
            settings_path = Path(directory) / "kachex.settings.json"
            with (
                patch.object(sys, "argv", ["kachex", "--settings", str(settings_path), "init"]),
                patch("sys.stdout", new_callable=io.StringIO),
            ):
                from kachex_sdk.__main__ import main

                main()

            self.assertEqual(kachexSettings.load(settings_path), kachexSettings.defaults())

    def test_auth_uses_browser_session_without_loading_metadata(self) -> None:
        client = Mock()
        with (
            patch.object(sys, "argv", ["kachex", "auth"]),
            patch.dict(os.environ, {}, clear=True),
            patch("kachex_sdk.__main__.kachexSettings.load", return_value=kachexSettings.defaults()),
            patch("kachex_sdk.__main__.kachexClient", return_value=client),
            patch("kachex_sdk.__main__.DocumentMetadata.load") as load_metadata,
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            from kachex_sdk.__main__ import main

            main()

        client.login_from_browser.assert_called_once_with("https://kachex.com")
        load_metadata.assert_not_called()

    def test_browser_auth_uses_website_session(self) -> None:
        client = Mock()
        with (
            patch.object(sys, "argv", ["kachex", "auth", "--website-url", "https://app.example"]),
            patch("kachex_sdk.__main__.kachexSettings.load", return_value=kachexSettings.defaults()),
            patch("kachex_sdk.__main__.kachexClient", return_value=client),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            from kachex_sdk.__main__ import main

            main()

        client.login_from_browser.assert_called_once_with("https://app.example")

    def test_export_cookie_command_is_removed(self) -> None:
        with (
            patch.object(sys, "argv", ["kachex", "export-cookie"]),
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            from kachex_sdk.__main__ import main

            with self.assertRaises(SystemExit) as error:
                main()

        self.assertEqual(error.exception.code, 2)
        self.assertIn("invalid choice", stderr.getvalue())

    def test_sync_never_starts_login(self) -> None:
        client = Mock()
        client.require_authentication.side_effect = kachexAuthenticationError(
            "Not authenticated. Run `kachex auth` first."
        )
        with (
            patch.object(sys, "argv", ["kachex", "sync"]),
            patch("kachex_sdk.__main__.kachexSettings.load", return_value=kachexSettings.defaults()),
            patch("kachex_sdk.__main__.kachexClient", return_value=client),
            patch("kachex_sdk.__main__.DocumentMetadata.load", return_value=Mock()),
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            from kachex_sdk.__main__ import main

            with self.assertRaises(SystemExit):
                main()

        client.login_from_browser.assert_not_called()

    def test_teardown_deletes_only_configured_workspace_snippets(self) -> None:
        client = Mock()
        client.get_workspace_id.return_value = WORKSPACE_ID
        metadata = Mock()
        metadata.documents = {
            "/documents/first.md": DocumentRecord(SNIPPET_IDS[0], WORKSPACE_ID, "first.md", "first"),
            "/documents/second.md": DocumentRecord(SNIPPET_IDS[1], WORKSPACE_ID, "second.md", "second"),
            "/documents/other.md": DocumentRecord(SNIPPET_IDS[2], "00000000-0000-4000-8000-000000000008", "other.md", "other"),
        }
        with (
            patch.object(sys, "argv", ["kachex", "teardown"]),
            patch("kachex_sdk.__main__.kachexSettings.load", return_value=kachexSettings.defaults()),
            patch("kachex_sdk.__main__.kachexClient", return_value=client),
            patch("kachex_sdk.__main__.DocumentMetadata.load", return_value=metadata),
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            from kachex_sdk.__main__ import main

            main()

        client.require_authentication.assert_called_once_with()
        client.get_workspace_id.assert_called_once_with("default")
        self.assertEqual(
            client.delete_document.call_args_list,
            [((SNIPPET_IDS[0],),), ((SNIPPET_IDS[1],),)],
        )
        self.assertEqual(
            metadata.remove.call_args_list,
            [(("/documents/first.md",),), (("/documents/second.md",),)],
        )
        self.assertEqual(metadata.save.call_count, 2)
        self.assertEqual(stdout.getvalue(), "deleted=2\n")
