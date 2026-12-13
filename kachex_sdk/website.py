"""Crawl a website and save reachable pages and documents as readable Markdown files."""

from __future__ import annotations

import difflib
import gzip
import hashlib
import http.client
import io
import ipaddress
import json
import math
import posixpath
import re
import socket
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from .website_markdown import (
    URL_SAFE_CHARACTERS,
    absolute_markdown_links,
    markdown_links,
    parse_html_page,
)

MAX_RESPONSE_BYTES = 25 * 1024 * 1024
MAX_SITEMAPS = 50
LAYOUT_DIRECTORY = "_layout"
_USER_AGENT = "kachex-cli/0.1.0"
_PAGE_ACCEPT = (
    "text/html,application/xhtml+xml;q=0.9,text/markdown;q=0.8,text/plain;q=0.7,*/*;q=0.5"
)
_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_MARKDOWN_TYPES = frozenset({"text/markdown", "text/x-markdown"})
_MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})
_DOCUMENT_TYPES = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
_DOCUMENT_SUFFIXES = frozenset(_DOCUMENT_TYPES.values())
_GENERIC_BINARY_TYPES = frozenset({
    "", "application/octet-stream", "binary/octet-stream", "application/download",
    "application/force-download", "application/x-download", "application/zip",
})
_LAYOUT_TITLES = {
    "header": "Site header",
    "navigation": "Site navigation",
    "footer": "Site footer",
    "common": "Content repeated across pages",
}
_FETCH_ERRORS = (OSError, ValueError, http.client.HTTPException)


class WebsiteIndexError(RuntimeError):
    """Website index settings or output are invalid."""


@dataclass(frozen=True)
class WebsiteIndexResult:
    """Summary of a website indexing run."""

    indexed: int
    skipped: int
    errors: tuple[tuple[str, str], ...]
    visited: int
    truncated: bool
    duplicates_removed: int = 0
    sitemap_urls: int = 0


@dataclass
class _Document:
    url: str
    path: PurePosixPath
    title: str
    body: str
    description: str = ""
    canonical_url: str | None = None
    from_html: bool = False
    has_frontmatter: bool = False
    aliases: set[str] = field(default_factory=set)


def index_website(
    start_url: str,
    output_dir: str | Path = "website",
    *,
    timeout: float = 30,
    max_pages: int = 1000,
    render_javascript: bool = False,
    use_sitemap: bool = True,
    allowed_hosts: Iterable[str] = (),
    allow_all_hosts: bool = False,
) -> WebsiteIndexResult:
    """Index reachable same-origin pages and documents as Markdown files.

    With ``render_javascript``, the browser may load resources from the start host
    and its subdomains, from ``allowed_hosts`` (exact hosts or ``*.domain``
    patterns), or, with ``allow_all_hosts``, from any public HTTP(S) host.
    """
    if timeout <= 0:
        raise WebsiteIndexError("timeout must be positive")
    if max_pages <= 0:
        raise WebsiteIndexError("max_pages must be positive")

    try:
        start = _normalize_url(start_url)
        origin = _origin(start)
        host_patterns = tuple(_normalize_host_pattern(host) for host in allowed_hosts)
    except ValueError as error:
        raise WebsiteIndexError(str(error)) from error

    destination = Path(output_dir)
    try:
        destination.mkdir(parents=True, exist_ok=True)
        destination_root = destination.resolve()
    except OSError as error:
        raise WebsiteIndexError(f"Cannot create output directory {destination}: {error}") from error

    crawl = _Crawl(start, origin, timeout, max_pages, use_sitemap)
    if render_javascript:
        with _JavaScriptRenderer(
            origin,
            timeout,
            allowed_hosts=host_patterns,
            allow_all_hosts=allow_all_hosts,
        ) as renderer:
            crawl.run(renderer)
    else:
        crawl.run(None)
    duplicates_removed = crawl.write(destination, destination_root)
    return WebsiteIndexResult(
        indexed=crawl.indexed,
        skipped=crawl.skipped,
        errors=tuple(crawl.errors),
        visited=len(crawl.visited),
        truncated=crawl.truncated,
        duplicates_removed=duplicates_removed,
        sitemap_urls=crawl.sitemap_urls,
    )


class _Crawl:
    def __init__(
        self,
        start: str,
        origin: tuple[str, str, int],
        timeout: float,
        max_pages: int,
        use_sitemap: bool,
    ) -> None:
        self.start = start
        self.origin = origin
        self.timeout = timeout
        self.max_pages = max_pages
        self.use_sitemap = use_sitemap
        self.pending: deque[str] = deque([start])
        self.scheduled = {start}
        self.visited: set[str] = set()
        self.indexed = 0
        self.skipped = 0
        self.errors: list[tuple[str, str]] = []
        self.truncated = False
        self.sitemap_urls = 0
        self.documents: dict[str, _Document] = {}
        self.documents_by_path: dict[PurePosixPath, _Document] = {}
        self.layouts: dict[str, dict[str, None]] = {
            "header": {}, "navigation": {}, "footer": {},
        }

    def run(self, renderer: _JavaScriptRenderer | None) -> None:
        if self.use_sitemap:
            for url in _sitemap_urls(self.start, self.origin, self.timeout):
                if self._schedule(url):
                    self.sitemap_urls += 1

        while self.pending:
            if len(self.visited) >= self.max_pages:
                self.truncated = True
                return
            page_url = self.pending.popleft()
            if page_url in self.visited:
                continue
            self.visited.add(page_url)
            self._index(page_url, renderer)

    def _schedule(self, url: str) -> bool:
        try:
            normalized = _normalize_url(url)
        except ValueError:
            return False
        if _origin(normalized) != self.origin or normalized in self.scheduled:
            return False
        self.scheduled.add(normalized)
        self.pending.append(normalized)
        return True

    def _index(self, page_url: str, renderer: _JavaScriptRenderer | None) -> None:
        try:
            response_url, raw_content_type, body = _fetch_page(page_url, self.timeout, renderer)
            final_url = _normalize_url(response_url)
        except _FETCH_ERRORS as error:
            self.errors.append((page_url, str(error)))
            return
        if _origin(final_url) != self.origin:
            self.skipped += 1
            return

        existing = self.documents.get(final_url)
        if existing is not None:
            existing.aliases.add(page_url)
            return
        self.visited.add(final_url)

        kind, suffix = _content_kind(final_url, raw_content_type, body)
        if kind is None:
            self.skipped += 1
            return

        charset = _response_charset(raw_content_type)
        links: list[str] = []
        try:
            if kind == "html":
                document, links = self._html_document(final_url, body.decode(charset, "replace"))
            elif kind == "markdown":
                text = absolute_markdown_links(body.decode(charset, "replace"), final_url)
                document = _Document(
                    final_url, _output_path(final_url), _url_title(final_url), text,
                    has_frontmatter=text.startswith("---\n"),
                )
                links = markdown_links(text, final_url)
            elif kind == "text":
                document = _Document(
                    final_url, _output_path(final_url), _url_title(final_url),
                    body.decode(charset, "replace"),
                )
            else:
                document = _Document(
                    final_url, _output_path(final_url), _url_title(final_url),
                    _convert_document(body, suffix),
                )
        except _ConversionError as error:
            self.errors.append((final_url, str(error)))
            return

        if page_url != final_url:
            document.aliases.add(page_url)
        self.indexed += 1
        self._store(document)
        for link in links:
            self._schedule(link)

    def _html_document(self, url: str, html: str) -> tuple[_Document, list[str]]:
        page = parse_html_page(html, url)
        for kind in self.layouts:
            region = getattr(page, kind)
            if region:
                self.layouts[kind].setdefault(region, None)

        body = page.content
        aliases: set[str] = set()
        markdown = self._published_markdown(page.markdown_url)
        if markdown is not None:
            markdown_url, text = markdown
            body = absolute_markdown_links(_strip_frontmatter(text).strip(), markdown_url)
            if page.title and not re.search(r"(?m)^# ", body):
                body = f"# {page.title}\n\n{body}"
            aliases.add(markdown_url)
            self.scheduled.add(markdown_url)

        canonical = None
        if page.canonical_url:
            try:
                canonical = _normalize_url(page.canonical_url)
            except ValueError:
                canonical = None
        links = page.links + ([canonical] if canonical else [])
        document = _Document(
            url, _output_path(url), page.title, body,
            description=page.description,
            canonical_url=canonical,
            from_html=True,
            aliases=aliases,
        )
        return document, links

    def _published_markdown(self, markdown_url: str | None) -> tuple[str, str] | None:
        """Fetch Markdown a page advertises with <link rel="alternate" type="text/markdown">."""
        if not markdown_url:
            return None
        try:
            normalized = _normalize_url(markdown_url)
            if _origin(normalized) != self.origin:
                return None
            response_url, content_type, body = _http_get(
                normalized, self.timeout, "text/markdown,text/plain;q=0.9"
            )
        except _FETCH_ERRORS:
            return None
        kind, _ = _content_kind(response_url, content_type, body)
        if kind not in {"markdown", "text"}:
            return None
        text = body.decode(_response_charset(content_type), "replace")
        return (normalized, text) if text.strip() else None

    def _store(self, document: _Document) -> None:
        clash = self.documents_by_path.get(document.path)
        if clash is not None:
            clash.aliases.add(document.url)
            clash.aliases.update(document.aliases)
            return
        self.documents[document.url] = document
        self.documents_by_path[document.path] = document

    def write(self, destination: Path, destination_root: Path) -> int:
        documents, duplicates_removed = _deduplicate(list(self.documents.values()))
        common_blocks = _remove_common_blocks(documents)

        link_targets: dict[str, str] = {}
        for document in documents:
            for url in {document.url} | document.aliases:
                try:
                    link_targets.setdefault(_link_key(url), _link_key(document.url))
                except ValueError:
                    continue

        for document in documents:
            body = _rewrite_links(document.body, link_targets)
            text = body if document.has_frontmatter else _with_frontmatter(document, body)
            _write(destination, destination_root, document.path, text)

        layout_files = {
            kind: _merge_variants(variants) for kind, variants in self.layouts.items()
        }
        layout_files["common"] = "\n\n".join(common_blocks)
        for kind, body in layout_files.items():
            if not body.strip():
                continue
            path = PurePosixPath(LAYOUT_DIRECTORY, f"{kind}.md")
            title = _LAYOUT_TITLES[kind]
            text = _rewrite_links(f"# {title}\n\n{body}", link_targets)
            frontmatter = _frontmatter([("title", title), ("source_url", self.start)])
            _write(destination, destination_root, path, f"{frontmatter}{text}\n")
        return duplicates_removed


class _ConversionError(RuntimeError):
    """A downloaded document cannot be converted to Markdown."""


def _content_kind(url: str, raw_content_type: str, body: bytes) -> tuple[str | None, str]:
    content_type = raw_content_type.split(";", 1)[0].strip().lower()
    suffix = posixpath.splitext(urlsplit(url).path)[1].lower()
    if content_type in _HTML_TYPES:
        return "html", ".html"
    if content_type in _DOCUMENT_TYPES:
        return "document", _DOCUMENT_TYPES[content_type]
    if content_type in _MARKDOWN_TYPES or (
        content_type == "text/plain" and suffix in _MARKDOWN_SUFFIXES
    ):
        return "markdown", ".md"
    if content_type == "text/plain":
        return "text", ".txt"
    if content_type in _GENERIC_BINARY_TYPES and suffix in _DOCUMENT_SUFFIXES:
        return "document", suffix
    if not content_type and _looks_like_html(body):
        return "html", ".html"
    return None, ""


def _convert_document(body: bytes, suffix: str) -> str:
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader

            pages = PdfReader(io.BytesIO(body)).pages
            return "\n\n".join(
                text.strip() for page in pages if (text := page.extract_text() or "").strip()
            )
        except Exception as error:  # pypdf raises many unrelated error types
            raise _ConversionError(f"Cannot convert PDF: {error}") from error
    try:
        from markitdown import MarkItDown, StreamInfo

        result = MarkItDown().convert_stream(
            io.BytesIO(body), stream_info=StreamInfo(extension=suffix)
        )
        return result.text_content
    except Exception as error:  # converters raise library-specific errors
        raise _ConversionError(f"Cannot convert {suffix} document: {error}") from error


def _url_title(url: str) -> str:
    name = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    return name or urlsplit(url).hostname or url


def _strip_frontmatter(text: str) -> str:
    match = re.match(r"---\n.*?\n---\n", text, re.DOTALL)
    return text[match.end():] if match else text


def _frontmatter(fields: list[tuple[str, str | None]]) -> str:
    lines = [f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields if value]
    return "---\n" + "\n".join(lines) + "\n---\n\n"


def _with_frontmatter(document: _Document, body: str) -> str:
    canonical = document.canonical_url if document.canonical_url != document.url else None
    frontmatter = _frontmatter([
        ("title", document.title),
        ("description", document.description),
        ("source_url", document.url),
        ("canonical_url", canonical),
    ])
    return f"{frontmatter}{body.strip()}\n" if body.strip() else frontmatter


def _deduplicate(documents: list[_Document]) -> tuple[list[_Document], int]:
    """Drop documents with identical bodies, preferring plain URL paths."""
    ordered = sorted(
        documents,
        key=lambda document: (
            "--query-" in document.path.name,
            len(document.path.parts),
            document.path.as_posix(),
        ),
    )
    representative = {id(document): document for document in ordered}

    def resolve(document: _Document) -> _Document:
        while representative[id(document)] is not document:
            document = representative[id(document)]
        return document

    # Pages can differ only by links to duplicate pages (e.g. ?returnUrl= variants),
    # so compare bodies with links resolved to their kept page until nothing merges.
    for _ in range(5):
        by_key: dict[str, _Document] = {}
        for document in ordered:
            for url in {document.url} | document.aliases:
                try:
                    by_key.setdefault(_link_key(url), document)
                except ValueError:
                    continue

        def resolved_link(match: re.Match[str]) -> str:
            url, _, fragment = match.group(1).partition("#")
            try:
                target = by_key.get(_link_key(url))
            except ValueError:
                target = None
            if target is None:
                return match.group(0)
            return f"](<page:{resolve(target).path.as_posix()}#{fragment}>)"

        kept_by_digest: dict[bytes, _Document] = {}
        merged = False
        for document in ordered:
            if resolve(document) is not document:
                continue
            body = _MARKDOWN_LINK.sub(resolved_link, document.body.strip())
            digest = hashlib.sha256(body.encode("utf-8")).digest()
            kept = kept_by_digest.setdefault(digest, document)
            if kept is not document:
                representative[id(document)] = kept
                merged = True
        if not merged:
            break

    removed = 0
    for document in ordered:
        kept = resolve(document)
        if kept is not document:
            kept.aliases.add(document.url)
            kept.aliases.update(document.aliases)
            removed += 1
    return [document for document in documents if resolve(document) is document], removed


def _split_blocks(markdown: str) -> list[str]:
    """Split Markdown at blank lines without splitting fenced code blocks."""
    blocks: list[str] = []
    current: list[str] = []
    fence: str | None = None
    for line in markdown.split("\n"):
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if fence is not None:
            current.append(line)
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) \
                    and not line.strip().strip(fence[0]):
                fence = None
            continue
        if marker:
            fence = marker.group(1)
        if not line.strip():
            if current:
                blocks.append("\n".join(current))
                current = []
            continue
        current.append(line)
    if current:
        blocks.append("\n".join(current))
    return blocks


def _remove_common_blocks(documents: list[_Document]) -> list[str]:
    """Move paragraphs that repeat on most HTML pages out of the page content."""
    pages = [document for document in documents if document.from_html]
    if len(pages) < 5:
        return []
    threshold = max(3, math.ceil(len(pages) * 0.6))
    counts: Counter[str] = Counter()
    for page in pages:
        counts.update(set(_split_blocks(page.body)))
    common = {
        block for block, count in counts.items()
        if count >= threshold and not block.startswith(("#", "```", "~~~"))
    }
    if not common:
        return []

    removed: dict[str, None] = {}
    for page in pages:
        blocks = _split_blocks(page.body)
        kept = [block for block in blocks if block not in common]
        if len(kept) != len(blocks):
            for block in blocks:
                if block in common:
                    removed.setdefault(block, None)
            page.body = "\n\n".join(kept)
    return list(removed)


def _merge_variants(variants: dict[str, None]) -> str:
    """Merge layout variants line by line, keeping their order (e.g. expanded sidebars)."""
    merged: list[str] = []
    for variant in variants:
        lines = variant.split("\n")
        if not merged:
            merged = lines
            continue
        matcher = difflib.SequenceMatcher(a=merged, b=lines, autojunk=False)
        combined: list[str] = []
        for tag, base_start, base_end, start, end in matcher.get_opcodes():
            combined.extend(merged[base_start:base_end])
            if tag in {"insert", "replace"}:
                combined.extend(lines[start:end])
        merged = combined
    text = "\n".join(merged)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_MARKDOWN_LINK = re.compile(r"\]\(<([^<>\s]+)>\)")


def _link_key(url: str) -> str:
    return quote(_normalize_url(url), safe=URL_SAFE_CHARACTERS)


def _rewrite_links(markdown: str, targets: dict[str, str]) -> str:
    """Point links to crawled pages at the absolute URL of the page that was kept."""

    def replace(match: re.Match[str]) -> str:
        url, _, fragment = match.group(1).partition("#")
        try:
            target = targets.get(_link_key(url))
        except ValueError:
            return match.group(0)
        if target is None:
            return match.group(0)
        return f"](<{target}#{fragment}>)" if fragment else f"](<{target}>)"

    lines = []
    fence: str | None = None
    for line in markdown.split("\n"):
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if fence is None and marker:
            fence = marker.group(1)
        elif fence is not None and marker and marker.group(1)[0] == fence[0] \
                and len(marker.group(1)) >= len(fence) and not line.strip().strip(fence[0]):
            fence = None
        elif fence is None:
            line = _MARKDOWN_LINK.sub(replace, line)
        lines.append(line)
    return "\n".join(lines)


def _write(destination: Path, destination_root: Path, path: PurePosixPath, text: str) -> None:
    target = destination.joinpath(*path.parts)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.parent.resolve().relative_to(destination_root)
            target.resolve().relative_to(destination_root)
        except ValueError as error:
            raise WebsiteIndexError(f"Output path is outside output directory: {target}") from error
        if target.is_symlink():
            raise WebsiteIndexError(f"Output path is a symbolic link: {target}")
        target.write_text(text, encoding="utf-8")
    except WebsiteIndexError:
        raise
    except (OSError, UnicodeError) as error:
        raise WebsiteIndexError(f"Cannot write {target}: {error}") from error


def _sitemap_urls(start: str, origin: tuple[str, str, int], timeout: float) -> list[str]:
    """Return sitemap page URLs below the start URL's directory."""
    parts = urlsplit(start)
    root = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
    scope = parts.path if parts.path.endswith("/") else posixpath.dirname(parts.path) + "/"

    candidates: deque[str] = deque()
    try:
        _, _, robots = _http_get(urljoin(root, "robots.txt"), timeout, "text/plain")
        for line in robots.decode("utf-8", "replace").splitlines():
            match = re.match(r"\s*sitemap\s*:\s*(\S+)", line, re.IGNORECASE)
            if match:
                candidates.append(urljoin(root, match.group(1)))
    except _FETCH_ERRORS:
        pass
    if not candidates:
        candidates.append(urljoin(root, "sitemap.xml"))

    seen: set[str] = set()
    pages: list[str] = []
    while candidates and len(seen) < MAX_SITEMAPS:
        try:
            sitemap_url = _normalize_url(candidates.popleft())
        except ValueError:
            continue
        if sitemap_url in seen or _origin(sitemap_url) != origin:
            continue
        seen.add(sitemap_url)
        try:
            _, _, data = _http_get(sitemap_url, timeout, "application/xml,text/xml;q=0.9")
            if data[:2] == b"\x1f\x8b":
                with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
                    data = archive.read(MAX_RESPONSE_BYTES + 1)
                if len(data) > MAX_RESPONSE_BYTES:
                    continue
            tree = ElementTree.fromstring(data)
        except (*_FETCH_ERRORS, ElementTree.ParseError, EOFError):
            continue

        is_index = tree.tag.rsplit("}", 1)[-1] == "sitemapindex"
        for element in tree.iter():
            if element.tag.rsplit("}", 1)[-1] != "loc" or not element.text:
                continue
            location = element.text.strip()
            if is_index:
                candidates.append(location)
                continue
            try:
                page = _normalize_url(location)
            except ValueError:
                continue
            if _origin(page) == origin and urlsplit(page).path.startswith(scope):
                pages.append(page)
    return pages


def _http_get(url: str, timeout: float, accept: str) -> tuple[str, str, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise OSError(f"Response exceeds {MAX_RESPONSE_BYTES // (1024 * 1024)} MB")
        return response.geturl(), response.headers.get("Content-Type") or "", body


def _fetch_page(
    page_url: str,
    timeout: float,
    renderer: _JavaScriptRenderer | None,
) -> tuple[str, str, bytes]:
    suffix = posixpath.splitext(urlsplit(page_url).path)[1].lower()
    if renderer is not None and suffix not in _DOCUMENT_SUFFIXES | _MARKDOWN_SUFFIXES:
        return renderer.fetch(page_url)
    return _http_get(page_url, timeout, _PAGE_ACCEPT)


class _JavaScriptRenderer:
    def __init__(
        self,
        origin: tuple[str, str, int],
        timeout: float,
        *,
        allowed_hosts: tuple[str, ...] = (),
        allow_all_hosts: bool = False,
    ) -> None:
        self.origin = origin
        self.timeout = timeout
        self.allowed_hosts = (*_site_host_patterns(origin[1]), *allowed_hosts)
        self.allow_all_hosts = allow_all_hosts
        self._public_hosts: dict[str, bool] = {}
        self._playwright = None
        self._browser = None
        self._page = None
        self._pending_requests: dict[str, int] = {}

    def __enter__(self) -> _JavaScriptRenderer:
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
            from playwright.sync_api import sync_playwright
        except ImportError as error:
            raise WebsiteIndexError(
                "JavaScript rendering needs the browser extra. Install "
                "`kachex-cli[browser]` and run `playwright install chromium`."
            ) from error

        self._timeout_error = PlaywrightTimeoutError
        self._playwright_error = PlaywrightError
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=True)
            context = self._browser.new_context(service_workers="block")
            self._page = context.new_page()
            self._page.route("**/*", self._route_request)
            self._page.on("request", self._request_started)
            self._page.on("requestfinished", self._request_finished)
            self._page.on("requestfailed", self._request_finished)
        except Exception as error:
            self.__exit__(None, None, None)
            raise WebsiteIndexError(
                "Cannot start Chromium. Run `playwright install chromium` and retry."
            ) from error
        return self

    def __exit__(self, *_: object) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None
        if self._playwright is not None:
            self._playwright.stop()
            self._playwright = None

    def fetch(self, page_url: str) -> tuple[str, str, bytes]:
        timeout_ms = max(1, int(self.timeout * 1000))
        try:
            response = self._page.goto(
                page_url,
                wait_until="domcontentloaded",
                timeout=timeout_ms,
            )
            if response is None:
                raise OSError("Browser received no HTTP response")
            content_type = response.headers.get("content-type", "")
            if content_type and content_type.split(";", 1)[0].strip().lower() not in _HTML_TYPES:
                if response.status >= 400:
                    raise OSError(f"HTTP {response.status}")
                return self._page.url, content_type, response.body()
            self._wait_for_requests(timeout_ms)
            if response.status >= 400:
                raise OSError(f"HTTP {response.status}")
            return (
                self._page.url,
                content_type,
                self._page.content().encode("utf-8"),
            )
        except self._timeout_error as error:
            raise OSError(f"Browser navigation timed out: {page_url}") from error
        except self._playwright_error as error:
            raise OSError(str(error)) from error

    def _wait_for_requests(self, timeout_ms: int) -> None:
        deadline = time.monotonic() + min(timeout_ms, 3000) / 1000
        while True:
            while self._pending_requests and time.monotonic() < deadline:
                remaining_ms = max(
                    1,
                    min(50, int((deadline - time.monotonic()) * 1000)),
                )
                self._page.wait_for_timeout(remaining_ms)

            # Give delayed page scripts time to start fetches, then drain those requests.
            self._page.wait_for_timeout(500)
            if not self._pending_requests or time.monotonic() >= deadline:
                return

    def _request_started(self, request: object) -> None:
        request_url = request.url  # type: ignore[attr-defined]
        self._pending_requests[request_url] = (
            self._pending_requests.get(request_url, 0) + 1
        )

    def _request_finished(self, request: object) -> None:
        request_url = request.url  # type: ignore[attr-defined]
        pending = self._pending_requests.get(request_url, 0)
        if pending <= 1:
            self._pending_requests.pop(request_url, None)
        else:
            self._pending_requests[request_url] = pending - 1

    def _route_request(self, route: object) -> None:
        request_url = route.request.url  # type: ignore[attr-defined]
        if self._request_allowed(request_url):
            route.continue_()  # type: ignore[attr-defined]
        else:
            route.abort()  # type: ignore[attr-defined]

    def _request_allowed(self, request_url: str) -> bool:
        try:
            scheme, host, _ = _origin(_normalize_url(request_url))
        except ValueError:
            return False
        if scheme == self.origin[0] and any(
            _host_matches(host, pattern) for pattern in self.allowed_hosts
        ):
            return True
        return self.allow_all_hosts and self._is_public_host(host)

    def _is_public_host(self, host: str) -> bool:
        """Return whether every address of ``host`` is publicly routable."""
        cached = self._public_hosts.get(host)
        if cached is not None:
            return cached
        try:
            addresses = {
                info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            }
            public = bool(addresses) and all(
                ipaddress.ip_address(address.split("%", 1)[0]).is_global
                for address in addresses
            )
        except (OSError, ValueError):
            public = False
        self._public_hosts[host] = public
        return public


def _normalize_url(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"Only absolute HTTP or HTTPS URLs are supported: {url}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs with embedded credentials are not supported")

    host = parts.hostname.lower()
    port = parts.port
    default_port = 80 if scheme == "http" else 443
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != default_port:
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    path = posixpath.normpath(path)
    if not path.startswith("/"):
        path = f"/{path}"
    if parts.path.endswith("/") and not path.endswith("/"):
        path = f"{path}/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _site_host_patterns(host: str) -> tuple[str, ...]:
    """Return the start host and its subdomains; ``www.`` hosts cover the parent domain."""
    if _is_ip_address(host):
        return (host,)
    site = host.removeprefix("www.")
    return (site, f"*.{site}")


def _normalize_host_pattern(pattern: str) -> str:
    """Validate an ``--allow-host`` value: an exact host or ``*.domain``."""
    value = pattern.strip().lower().rstrip(".")
    domain = value.removeprefix("*.")
    if (
        not domain
        or "*" in domain
        or "/" in domain
        or ":" in domain and not _is_ip_address(domain)
        or domain != value and _is_ip_address(domain)
    ):
        raise ValueError(
            f"Invalid allowed host {pattern!r}: use a host name such as api.example.com "
            "or a pattern such as *.example.com"
        )
    return value


def _host_matches(host: str, pattern: str) -> bool:
    if pattern.startswith("*."):
        return host.endswith(pattern[1:])
    return host == pattern


def _is_ip_address(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return False
    return True


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname or "", port


def _output_path(url: str) -> PurePosixPath:
    parts = urlsplit(url)
    components = [
        _safe_component(component)
        for component in parts.path.split("/")
        if component
    ]
    if not components:
        components = ["index"]
    elif parts.path.endswith("/"):
        components.append("index")

    filename = components[-1]
    if filename.lower().endswith(".md"):
        filename = filename[:-3]
    if parts.query:
        query_hash = hashlib.sha256(parts.query.encode("utf-8")).hexdigest()[:10]
        filename = f"{filename}--query-{query_hash}"
    components[-1] = f"{filename}.md"
    if components[0] == LAYOUT_DIRECTORY:
        components[0] = f"{LAYOUT_DIRECTORY}-page"
    return PurePosixPath(*components)


def _safe_component(component: str) -> str:
    decoded = unquote(component)
    if decoded in {".", ".."}:
        return "%2E" * len(decoded)
    return quote(decoded, safe="-._~") or "_"


def _response_charset(content_type: str) -> str:
    match = re.search(r"charset\s*=\s*['\"]?([^;\s'\"]+)", content_type, re.IGNORECASE)
    return match.group(1) if match else "utf-8"


def _looks_like_html(body: bytes) -> bool:
    prefix = body.lstrip()[:200].lower()
    return prefix.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))
