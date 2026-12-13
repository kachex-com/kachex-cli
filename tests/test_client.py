import os
import stat
import sys
from threading import Thread
import time
from http.cookiejar import Cookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import urlopen

from kachex_sdk.client import (
    kachexAuthenticationError,
    kachexClient,
    kachexError,
    SnippetContentLimitError,
    default_auth_cookie_file,
)

WORKSPACE_ID = "00000000-0000-4000-8000-000000000007"
SNIPPET_ID = "00000000-0000-4000-8000-000000000042"


class KachexClientTests(TestCase):
    def test_api_key_requires_email_and_skips_cookie_loading(self) -> None:
        with self.assertRaises(kachexAuthenticationError):
            kachexClient("https://kachex.example", api_key="secret")
        with self.assertRaises(kachexAuthenticationError):
            kachexClient("https://kachex.example", email="user@example.com")
        with patch.object(kachexClient, "_load_cookies") as load:
            client = kachexClient("https://kachex.example", email="user@example.com", api_key="secret")
        load.assert_not_called()
        client._request = Mock(return_value=[])
        client.require_authentication()
        client._request.assert_called_once_with("GET", "/api/v1/workspace")

    def test_api_key_headers_reach_server_and_are_not_forwarded_on_redirect(self) -> None:
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(dict(self.headers))
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/leak")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"[]")

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = kachexClient(f"http://127.0.0.1:{server.server_port}", email="user@example.com", api_key="secret")
            self.assertEqual(client._request("GET", "/api/v1/workspace"), [])
            self.assertEqual(received[0]["X-Api-Key"], "secret")
            self.assertEqual(received[0]["X-Api-Email"], "user@example.com")
            self.assertNotIn("Cookie", received[0])
            with self.assertRaisesRegex(kachexError, "do not follow redirects"):
                client._request("GET", "/redirect")
            self.assertEqual(len(received), 2)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_virtual_workspace_ids_support_aggregate_reads(self) -> None:
        client = kachexClient("https://kachex.example", email="user@example.com", api_key="secret")
        self.assertEqual(client.get_workspace_id("all"), "ALL")
        self.assertEqual(client.get_workspace_id("all_shared"), "ALL_SHARED")

    def test_get_document_content_uses_workspace_snippet_list(self) -> None:
        client = kachexClient("https://kachex.example")
        client._request = Mock(
            return_value=[{"id": SNIPPET_ID, "content": "# Remote content"}]
        )

        self.assertEqual(client.get_document_content(SNIPPET_ID, WORKSPACE_ID), "# Remote content")
        client._request.assert_called_once_with(
            "GET", f"/api/v1/snippet?workspace_id={WORKSPACE_ID}"
        )

    def test_csv_document_converts_to_markdown_table(self) -> None:
        with TemporaryDirectory() as directory:
            document = Path(directory) / "data.csv"
            document.write_text("name,value\nAlpha,1\nBeta|Gamma,2\n", encoding="utf-8")

            content = kachexClient._document_text(document)

        self.assertEqual(
            content,
            "| name | value |\n| --- | --- |\n| Alpha | 1 |\n| Beta\\|Gamma | 2 |",
        )

    def test_upload_and_update_reject_oversized_content_before_request(self) -> None:
        with TemporaryDirectory() as directory:
            document = Path(directory) / "large.md"
            document.write_text("x" * 290_001, encoding="utf-8")
            client = kachexClient("https://kachex.example")
            client._request = Mock()

            with self.assertRaisesRegex(SnippetContentLimitError, "large.md"):
                client.upload_text_document(document, WORKSPACE_ID)
            with self.assertRaisesRegex(SnippetContentLimitError, "large.md"):
                client.update_text_document(document, SNIPPET_ID)

            client._request.assert_not_called()

    def test_office_document_converts_to_markdown(self) -> None:
        converter = Mock(return_value=SimpleNamespace(text_content="# Quarterly report"))
        markitdown = ModuleType("markitdown")
        markitdown.MarkItDown = Mock(return_value=SimpleNamespace(convert=converter))
        with TemporaryDirectory() as directory:
            document = Path(directory) / "report.docx"
            document.touch()
            with patch.dict(sys.modules, {"markitdown": markitdown}):
                content = kachexClient._document_text(document)

        self.assertEqual(content, "# Quarterly report")
        converter.assert_called_once_with(str(document))

    def test_mfa_management_endpoints(self) -> None:
        client = kachexClient("https://kachex.example")
        client._request = Mock(side_effect=[
            {"secret": "secret", "otpauthUri": "otpauth://totp/kachex"},
            {"recoveryCodes": ["CODE-ONE"]},
            {"recoveryCodes": ["CODE-TWO"]},
            None,
        ])

        self.assertEqual(
            client.setup_mfa(),
            {"secret": "secret", "otpauthUri": "otpauth://totp/kachex"},
        )
        self.assertEqual(client.enable_mfa("123456"), ["CODE-ONE"])
        self.assertEqual(
            client.regenerate_mfa_recovery_codes("123456"), ["CODE-TWO"]
        )
        client.disable_mfa("password", "123456")
        client._request.assert_has_calls([
            call("POST", "/api/v1/user/mfa/setup", {}),
            call("POST", "/api/v1/user/mfa/enable", {"code": "123456"}),
            call("POST", "/api/v1/user/mfa/recovery-codes", {"code": "123456"}),
            call(
                "POST",
                "/api/v1/user/mfa/disable",
                {"password": "password", "code": "123456"},
            ),
        ])

    def test_login_from_browser_exchanges_callback_code(self) -> None:
        client = kachexClient("https://kachex.example")
        client._request = Mock()
        client._save_cookies = Mock()

        def open_browser(url: str) -> bool:
            query = parse_qs(urlparse(url).query)
            redirect_uri = query["redirect_uri"][0]
            state = query["state"][0]

            def send_callback() -> None:
                callback = redirect_uri + "?" + urlencode({"code": "code", "state": state})
                with urlopen(callback, timeout=2):
                    pass

            Thread(target=send_callback, daemon=True).start()
            return True

        with patch("kachex_sdk.client.webbrowser.open", side_effect=open_browser):
            client.login_from_browser("http://localhost:4200", timeout=2)

        client._request.assert_called_once_with(
            "POST",
            "/api/auth/cli/exchange",
            {"code": "code", "redirectUri": client._request.call_args.args[2]["redirectUri"]},
        )
        client._save_cookies.assert_called_once_with()

    def test_get_workspace_id_matches_exact_name(self) -> None:
        client = kachexClient("https://kachex.example")
        client._request = Mock(
            return_value=[{"id": "00000000-0000-4000-8000-000000000003", "name": "default"}, {"id": WORKSPACE_ID, "name": "product"}]
        )

        self.assertEqual(client.get_workspace_id("product"), WORKSPACE_ID)
        client._request.assert_called_once_with("GET", "/api/v1/workspace")

    def test_get_workspace_id_rejects_missing_name(self) -> None:
        client = kachexClient("https://kachex.example")
        client._request = Mock(return_value=[])

        with self.assertRaisesRegex(kachexError, "Workspace not found: missing"):
            client.get_workspace_id("missing")

    def test_persists_auth_cookie_with_owner_only_permissions(self) -> None:
        with TemporaryDirectory() as directory:
            previous_state_home = os.environ.get("XDG_STATE_HOME")
            os.environ["XDG_STATE_HOME"] = directory
            try:
                cookie_file = default_auth_cookie_file("https://kachex.example")
                client = kachexClient("https://kachex.example")
                client._cookies.set_cookie(_auth_cookie())

                client._save_cookies()
                restored_client = kachexClient("https://kachex.example")
            finally:
                if previous_state_home is None:
                    del os.environ["XDG_STATE_HOME"]
                else:
                    os.environ["XDG_STATE_HOME"] = previous_state_home

            self.assertTrue(restored_client._has_auth_cookie())
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(cookie_file.stat().st_mode), 0o600)

    def test_require_authentication_accepts_saved_session(self) -> None:
        client = kachexClient("https://kachex.example")
        client._cookies.set_cookie(_auth_cookie())
        client._request = Mock(return_value=[])

        client.require_authentication()

        client._request.assert_called_once_with("GET", "/api/v1/workspace")

    def test_require_authentication_rejects_missing_session(self) -> None:
        client = kachexClient("https://kachex.example")
        client._request = Mock()

        with self.assertRaisesRegex(
            kachexAuthenticationError, "Not authenticated. Run `kachex auth` first."
        ):
            client.require_authentication()

        client._request.assert_not_called()

    def test_require_authentication_rejects_expired_session(self) -> None:
        client = kachexClient("https://kachex.example")
        client._cookies.set_cookie(_auth_cookie())
        client._request = Mock(side_effect=kachexAuthenticationError("expired"))

        with self.assertRaisesRegex(
            kachexAuthenticationError, "Session expired or rejected. Run `kachex auth` first."
        ):
            client.require_authentication()

    def test_default_cookie_file_uses_server_specific_state_directory(self) -> None:
        with TemporaryDirectory() as directory:
            previous_state_home = os.environ.get("XDG_STATE_HOME")
            os.environ["XDG_STATE_HOME"] = directory
            try:
                first = default_auth_cookie_file("https://kachex.example")
                second = default_auth_cookie_file("https://other.example")
                client = kachexClient("https://kachex.example")
            finally:
                if previous_state_home is None:
                    del os.environ["XDG_STATE_HOME"]
                else:
                    os.environ["XDG_STATE_HOME"] = previous_state_home

            self.assertEqual(first.parent, Path(directory) / "kachex" / "sessions")
            self.assertNotEqual(first, second)
            self.assertEqual(client._auth_cookie_file, first)


def _auth_cookie() -> Cookie:
    return Cookie(
        version=0,
        name="kachex_token",
        value="token",
        port=None,
        port_specified=False,
        domain="kachex.example",
        domain_specified=False,
        domain_initial_dot=False,
        path="/",
        path_specified=True,
        secure=True,
        expires=int(time.time()) + 60,
        discard=False,
        comment=None,
        comment_url=None,
        rest={"HttpOnly": None},
        rfc2109=False,
    )
