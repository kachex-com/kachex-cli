"""Client for kachex REST document snippets."""

from __future__ import annotations

import json
import csv
import os
import secrets
import time
from uuid import UUID
from hashlib import sha256
from http.cookiejar import LoadError, MozillaCookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
import webbrowser

from .direct_identifiers import find_direct_identifier


class kachexError(RuntimeError):
    """kachex request failed."""


MAX_SNIPPET_CONTENT_LENGTH = 290_000
DEFAULT_BASE_URL = "https://api.kachex.com"
DEFAULT_WEBSITE_URL = "https://kachex.com"


class SnippetContentLimitError(kachexError):
    """One or more local files exceed the snippet content limit."""

    def __init__(self, oversized_files: list[tuple[str | Path, int]]) -> None:
        details = "\n".join(
            f"- {path}: {length:,} characters"
            for path, length in oversized_files
        )
        super().__init__(
            "Files exceed the 290,000-character snippet limit:\n" + details
        )


def snippet_character_length(content: str) -> int:
    """Return Java-compatible String.length() for UTF-16 content."""
    return sum(2 if ord(character) > 0xFFFF else 1 for character in content)


def validate_snippet_content_length(path: str | Path, content: str) -> None:
    length = snippet_character_length(content)
    if length > MAX_SNIPPET_CONTENT_LENGTH:
        raise SnippetContentLimitError([(path, length)])


class DirectIdentifierError(kachexError):
    """Outbound document contains a regex-matched direct identifier."""

    def __init__(self, category: str) -> None:
        self.category = category
        super().__init__(
            f"Direct identifier detected ({category}); request blocked before transmission"
        )


class kachexAuthenticationError(kachexError):
    """kachex session is missing or no longer valid."""


class _ApiKeyRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward API credentials to a redirect target.
        raise kachexError("API key requests do not follow redirects")


def user_state_home() -> Path:
    """Return per-user state directory for private kachex credentials."""
    if "XDG_STATE_HOME" in os.environ:
        return Path(os.environ["XDG_STATE_HOME"])
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return Path.home() / ".local" / "state"


def default_auth_cookie_file(base_url: str) -> Path:
    """Return user-private session path, separate from project files."""
    server_id = sha256(base_url.rstrip("/").encode("utf-8")).hexdigest()
    return user_state_home() / "kachex" / "sessions" / f"{server_id}.txt"


class kachexClient:
    """Authenticated client for text documents stored as kachex snippets."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        *,
        email: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        if bool(email) != bool(api_key):
            raise kachexAuthenticationError("API key authentication requires both email and api_key")
        if email and ("\r" in email or "\n" in email):
            raise kachexAuthenticationError("Invalid API key email")
        if api_key and ("\r" in api_key or "\n" in api_key):
            raise kachexAuthenticationError("Invalid API key")
        self._email = email
        self._api_key = api_key
        self._auth_cookie_file = default_auth_cookie_file(base_url)
        self._cookies = MozillaCookieJar(str(self._auth_cookie_file))
        if api_key:
            self._opener = build_opener(_ApiKeyRedirectHandler())
        else:
            self._load_cookies()
            self._opener = build_opener(HTTPCookieProcessor(self._cookies))

    def setup_mfa(self) -> dict[str, str]:
        """Start MFA setup and return secret plus authenticator URI."""
        response = self._request("POST", "/api/v1/user/mfa/setup", {})
        if not isinstance(response, dict):
            raise kachexError(f"MFA setup response is not an object: {response!r}")
        return response

    def enable_mfa(self, code: str) -> list[str]:
        """Enable MFA with a current authenticator code and return recovery codes."""
        return self._mfa_recovery_codes("/api/v1/user/mfa/enable", code)

    def regenerate_mfa_recovery_codes(self, code: str) -> list[str]:
        """Regenerate MFA recovery codes with a current authenticator code."""
        return self._mfa_recovery_codes("/api/v1/user/mfa/recovery-codes", code)

    def disable_mfa(self, password: str, code: str) -> None:
        """Disable MFA with account password and authenticator or recovery code."""
        self._request(
            "POST",
            "/api/v1/user/mfa/disable",
            {"password": password, "code": code},
        )

    def login_from_browser(self, website_url: str = DEFAULT_WEBSITE_URL, timeout: float = 120.0) -> None:
        """Authorize through browser session and save the returned auth cookie."""
        website = urlparse(website_url)
        if website.scheme not in {"http", "https"} or not website.netloc:
            raise kachexError("Website URL must be an HTTP or HTTPS URL")
        if timeout <= 0:
            raise kachexError("Browser authorization timeout must be positive")

        state = secrets.token_urlsafe(32)
        callback_result: dict[str, str] = {}

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                request = urlparse(self.path)
                values = parse_qs(request.query)
                code = values.get("code", [""])[0]
                received_state = values.get("state", [""])[0]
                if request.path != "/callback" or not code or received_state != state:
                    self._respond(400, "Invalid authorization callback. You may close this window.")
                    return

                callback_result["code"] = code
                self._respond(200, "kachex CLI authorized. You may close this window.")

            def _respond(self, status: int, message: str) -> None:
                body = (
                    "<!doctype html><title>kachex CLI</title>"
                    f"<p>{message}</p>"
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *_args: Any) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), CallbackHandler)
        server.timeout = 1
        callback_url = f"http://127.0.0.1:{server.server_port}/callback"
        authorization_url = (
            website_url.rstrip("/")
            + "/cli/authorize?"
            + urlencode({"redirect_uri": callback_url, "state": state})
        )

        try:
            if not webbrowser.open(authorization_url):
                raise kachexError("Could not open browser for CLI authorization")

            deadline = time.monotonic() + timeout
            while "code" not in callback_result and time.monotonic() < deadline:
                server.handle_request()
        finally:
            server.server_close()

        if "code" not in callback_result:
            raise kachexError("Browser authorization timed out")

        self._request(
            "POST",
            "/api/auth/cli/exchange",
            {"code": callback_result["code"], "redirectUri": callback_url},
        )
        self._save_cookies()

    def require_authentication(self) -> None:
        """Verify saved session without starting an authentication flow."""
        if not self._api_key and not self._has_auth_cookie():
            raise kachexAuthenticationError("Not authenticated. Run `kachex auth` first.")
        try:
            self._request("GET", "/api/v1/workspace")
        except kachexAuthenticationError as error:
            if self._api_key:
                raise kachexAuthenticationError("API key rejected. Check email, expiration, and permissions.") from error
            raise kachexAuthenticationError(
                "Session expired or rejected. Run `kachex auth` first."
            ) from error

    def get_workspace_id(self, workspace_name: str) -> str:
        """Return ID for one exactly matching workspace name."""
        if workspace_name.strip().upper() in {"ALL", "ALL_SHARED"}:
            return workspace_name.strip().upper()
        response = self._request("GET", "/api/v1/workspace")
        if not isinstance(response, list):
            raise kachexError("Workspace list response is not an array")
        matches = [workspace for workspace in response if workspace.get("name") == workspace_name]
        if not matches:
            raise kachexError(f"Workspace not found: {workspace_name}")
        if len(matches) > 1:
            raise kachexError(f"Workspace name is ambiguous: {workspace_name}")
        try:
            return str(UUID(str(matches[0]["id"])))
        except (KeyError, TypeError, ValueError) as error:
            raise kachexError(f"Workspace lacks ID: {matches[0]!r}") from error

    def upload_text_document(
        self,
        path: str | Path,
        workspace_id: str,
        description: str | None = None,
    ) -> str:
        """Upload UTF-8 text file and return created snippet ID."""
        document = Path(path)
        content = self._document_text(document)
        validate_snippet_content_length(document, content)
        return self.upload_text(document.name, content, workspace_id, description)

    def upload_text(
        self,
        name: str,
        content: str,
        workspace_id: str,
        description: str | None = None,
    ) -> str:
        """Upload already converted text content and return created snippet ID."""
        validate_snippet_content_length(name, content)
        self._reject_direct_identifiers(name, description or "", content)

        response = self._request(
            "PUT",
            "/api/v1/snippet",
            {
                "name": name,
                "content": content,
                "description": description,
                "workspaceId": workspace_id,
            },
        )
        try:
            return str(UUID(str(response["id"])))
        except (KeyError, TypeError, ValueError) as error:
            raise kachexError(f"Upload response lacks snippet ID: {response!r}") from error

    def delete_document(self, document_id: str) -> None:
        """Delete document snippet by kachex ID."""
        self._request("DELETE", f"/api/v1/snippet/{document_id}")

    def get_document_content(self, document_id: str, workspace_id: str) -> str | None:
        """Return current snippet content, or None if snippet was deleted remotely."""
        for snippet in self.list_documents(workspace_id):
            if str(snippet.get("id")) == str(document_id):
                content = snippet.get("content")
                if isinstance(content, str):
                    return content
                raise kachexError(f"Snippet response lacks content: {snippet!r}")
        return None

    def list_documents(self, workspace_id: str) -> list[dict[str, Any]]:
        """List snippets in one kachex workspace."""
        response = self._request(
            "GET",
            f"/api/v1/snippet?workspace_id={workspace_id}",
        )
        if not isinstance(response, list):
            raise kachexError(f"Snippet list response is not an array: {response!r}")
        if not all(isinstance(snippet, dict) for snippet in response):
            raise kachexError(f"Snippet list contains invalid entry: {response!r}")
        return response

    def update_text_document(self, path: str | Path, document_id: str) -> None:
        """Replace kachex document content with UTF-8 text file content."""
        content = self._document_text(Path(path))
        validate_snippet_content_length(path, content)
        self.update_text(document_id, content)

    def update_text(self, document_id: str, content: str, name: str | None = None) -> None:
        """Replace snippet content, and optionally its name, with converted text."""
        validate_snippet_content_length(name or document_id, content)
        payload: dict[str, Any] = {"content": content}
        if name is not None:
            self._reject_direct_identifiers(name, content)
            payload["name"] = name
        else:
            self._reject_direct_identifiers(content)
        self._request("PATCH", f"/api/v1/snippet/{document_id}", payload)

    @staticmethod
    def _reject_direct_identifiers(*values: str) -> None:
        for value in values:
            category = find_direct_identifier(value)
            if category:
                raise DirectIdentifierError(category)

    @staticmethod
    def _document_text(document: Path) -> str:
        if document.suffix.lower() == ".pdf":
            try:
                from pypdf import PdfReader
            except ImportError as error:
                raise kachexError("PDF support requires pypdf; reinstall kachex-cli") from error
            try:
                return "\n".join(page.extract_text() or "" for page in PdfReader(document).pages)
            except (OSError, ValueError) as error:
                raise kachexError(f"Cannot read document {document}: {error}") from error

        if document.suffix.lower() == ".csv":
            return kachexClient._csv_markdown(document)

        if document.suffix.lower() in {
            ".docx",
            ".pptx",
            ".xlsx",
        }:
            try:
                from markitdown import MarkItDown
            except ImportError as error:
                raise kachexError(
                    "Office document support requires markitdown; reinstall kachex-cli"
                ) from error
            try:
                return MarkItDown().convert(str(document)).text_content
            except Exception as error:
                raise kachexError(f"Cannot convert document {document}: {error}") from error

        try:
            return document.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise kachexError(f"Cannot read UTF-8 document {document}: {error}") from error

    @staticmethod
    def _csv_markdown(document: Path) -> str:
        try:
            with document.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            raise kachexError(f"Cannot read CSV document {document}: {error}") from error

        if not rows:
            return ""
        width = max(map(len, rows))
        normalized = [row + [""] * (width - len(row)) for row in rows]
        escape = lambda cell: cell.replace("|", "\\|").replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")
        table = ["| " + " | ".join(map(escape, normalized[0])) + " |"]
        table.append("| " + " | ".join("---" for _ in range(width)) + " |")
        table.extend("| " + " | ".join(map(escape, row)) + " |" for row in normalized[1:])
        return "\n".join(table)

    def _request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        data = None
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["X-API-Key"] = self._api_key
            headers["X-API-Email"] = self._email
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = Request(self.base_url + endpoint, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                body = response.read()
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            if error.code in (401, 403):
                raise kachexAuthenticationError(
                    f"{method} {endpoint} failed with HTTP {error.code}: {detail}"
                ) from error
            raise kachexError(f"{method} {endpoint} failed with HTTP {error.code}: {detail}") from error
        except URLError as error:
            raise kachexError(f"{method} {endpoint} failed: {error.reason}") from error

        if not body:
            return None
        try:
            return json.loads(body)
        except json.JSONDecodeError as error:
            raise kachexError(f"{method} {endpoint} returned invalid JSON") from error

    def _mfa_recovery_codes(self, endpoint: str, code: str) -> list[str]:
        response = self._request("POST", endpoint, {"code": code})
        try:
            recovery_codes = response["recoveryCodes"]
            if not isinstance(recovery_codes, list) or not all(
                isinstance(value, str) for value in recovery_codes
            ):
                raise TypeError
            return recovery_codes
        except (KeyError, TypeError) as error:
            raise kachexError(
                f"MFA response lacks recovery codes: {response!r}"
            ) from error

    def _load_cookies(self) -> None:
        assert isinstance(self._cookies, MozillaCookieJar)
        if not self._auth_cookie_file or not self._auth_cookie_file.exists():
            return
        try:
            self._cookies.load(ignore_discard=True, ignore_expires=False)
        except (OSError, LoadError) as error:
            raise kachexError(f"Cannot load auth cookies {self._auth_cookie_file}: {error}") from error

    def _save_cookies(self) -> None:
        assert isinstance(self._cookies, MozillaCookieJar)
        try:
            self._auth_cookie_file.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self._auth_cookie_file, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(descriptor)
            if os.name != "nt":
                os.chmod(self._auth_cookie_file, 0o600)
            self._cookies.save(ignore_discard=True, ignore_expires=False)
        except OSError as error:
            raise kachexError(f"Cannot save auth cookies {self._auth_cookie_file}: {error}") from error

    def _has_auth_cookie(self) -> bool:
        now = time.time()
        return any(
            cookie.name == "kachex_token"
            and (cookie.expires is None or cookie.expires > now)
            for cookie in self._cookies
        )
