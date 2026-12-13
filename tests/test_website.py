from __future__ import annotations

import io
import os
import sys
import urllib.error
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from kachex_sdk.website import (
    WebsiteIndexError,
    WebsiteIndexResult,
    _JavaScriptRenderer,
    index_website,
)
from kachex_sdk.website_markdown import (
    absolute_markdown_links,
    html_fragment_markdown,
    parse_html_page,
)


class _Response:
    def __init__(
        self,
        url: str,
        body: str | bytes,
        content_type: str | None = "text/html; charset=utf-8",
    ) -> None:
        self._url = url
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = Message()
        if content_type:
            self.headers["Content-Type"] = content_type

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def geturl(self) -> str:
        return self._url

    def read(self, size: int = -1) -> bytes:
        return self._body if size < 0 else self._body[:size]


def _site(pages: dict[str, object], requested: list[str] | None = None):
    """Serve pages as HTML strings or (body, content type) tuples; everything else is 404."""

    def open_url(request: object, timeout: float) -> _Response:
        url = request.full_url  # type: ignore[attr-defined]
        if requested is not None:
            requested.append(url)
        if url not in pages:
            raise urllib.error.HTTPError(url, 404, "Not Found", Message(), None)
        page = pages[url]
        if isinstance(page, tuple):
            return _Response(url, page[0], page[1])
        return _Response(url, page)

    return patch("kachex_sdk.website.urllib.request.urlopen", side_effect=open_url)


def _read(directory: str, *parts: str) -> str:
    return Path(directory, *parts).read_text(encoding="utf-8")


class WebsiteIndexTests(TestCase):
    def test_crawls_same_origin_links_and_writes_markdown(self) -> None:
        pages = {
            "https://docs.example.test/": (
                "<html><head><title>Home</title></head><body>"
                '<p>See <a href="guide/">guide</a>.</p>'
                '<p><a href="https://docs.example.test/contact.html#top">contact</a> or '
                '<a href="https://other.example.test/nope">external</a></p>'
                "</body></html>"
            ),
            "https://docs.example.test/guide/": (
                "<html><body><h1>Guide</h1><p>Start here.</p>"
                '<a href="../contact.html">Contact</a></body></html>'
            ),
            "https://docs.example.test/contact.html": "<html><body>Contact page</body></html>",
        }
        requested: list[str] = []

        with TemporaryDirectory() as directory:
            with _site(pages, requested):
                result = index_website("https://docs.example.test/", directory, use_sitemap=False)

            self.assertEqual(result, WebsiteIndexResult(3, 0, (), 3, False))
            self.assertEqual(len(requested), 3)
            self.assertEqual(
                _read(directory, "index.md"),
                '---\ntitle: "Home"\nsource_url: "https://docs.example.test/"\n---\n\n'
                "# Home\n\nSee [guide](<https://docs.example.test/guide/>).\n\n"
                "[contact](<https://docs.example.test/contact.html#top>) or "
                "[external](<https://other.example.test/nope>)\n",
            )
            self.assertIn(
                "# Guide\n\nStart here.\n\n[Contact](<https://docs.example.test/contact.html>)\n",
                _read(directory, "guide", "index.md"),
            )
            self.assertTrue(Path(directory, "contact.html.md").exists())

    def test_makes_markdown_links_absolute(self) -> None:
        markdown = (
            '[a](../a.md "Title") ![img](<img/x y.png>) [b](https://x.test/b)\n'
            "[top](#top) [mail](mailto:me@x.test)\n"
            "[ref]: /ref\n"
            "```\n[code](code.md)\n```"
        )
        self.assertEqual(
            absolute_markdown_links(markdown, "https://docs.example.test/guide/page.md"),
            '[a](<https://docs.example.test/a.md> "Title") '
            "![img](<https://docs.example.test/guide/img/x%20y.png>) [b](<https://x.test/b>)\n"
            "[top](#top) [mail](<mailto:me@x.test>)\n"
            "[ref]: <https://docs.example.test/ref>\n"
            "```\n[code](code.md)\n```",
        )

    def test_page_limit_reports_truncation(self) -> None:
        pages = {
            "https://docs.example.test/": ('<html><a href="next">next</a></html>', None),
        }
        with TemporaryDirectory() as directory:
            with _site(pages):
                result = index_website(
                    "https://docs.example.test/", directory, max_pages=1, use_sitemap=False
                )

        self.assertEqual(result.indexed, 1)
        self.assertEqual(result.visited, 1)
        self.assertTrue(result.truncated)

    def test_removes_duplicate_content_and_keeps_plain_url(self) -> None:
        sign_in = (
            '<html><body><h1>Sign in</h1><a href="/forgot?returnUrl={0}">Forgot</a></body></html>'
        )
        pages = {
            "https://docs.example.test/": (
                '<html><body><a href="/login">login</a>'
                '<a href="/login?returnUrl=%2Fconsole">console</a>'
                '<a href="/login?returnUrl=%2Faccount">account</a></body></html>'
            ),
            "https://docs.example.test/login": sign_in.format("%2F"),
            "https://docs.example.test/login?returnUrl=%2Fconsole": sign_in.format("%2Fconsole"),
            "https://docs.example.test/login?returnUrl=%2Faccount": sign_in.format("%2Faccount"),
            "https://docs.example.test/forgot?returnUrl=%2F": "<html><h1>Reset</h1></html>",
            "https://docs.example.test/forgot?returnUrl=%2Fconsole": "<html><h1>Reset</h1></html>",
            "https://docs.example.test/forgot?returnUrl=%2Faccount": "<html><h1>Reset</h1></html>",
        }

        with TemporaryDirectory() as directory:
            with _site(pages):
                result = index_website("https://docs.example.test/", directory, use_sitemap=False)

            self.assertEqual(result.indexed, 7)
            self.assertEqual(result.duplicates_removed, 4)
            self.assertTrue(Path(directory, "login.md").exists())
            self.assertEqual(list(Path(directory).glob("login--query-*.md")), [])
            self.assertIn("- [console](<https://docs.example.test/login>)", _read(directory, "index.md"))

    def test_splits_layout_into_separate_files(self) -> None:
        layout = (
            '<header><a href="/">Logo</a><nav><a href="/a">A</a><a href="/b">B</a></nav></header>'
            '<aside><nav><ul><li><a href="/a">A</a>{0}</li><li><a href="/b">B</a></li></ul>'
            "</nav></aside>"
            "<main><h1>{1}</h1><p>{1} body</p></main>"
            "<footer><p>© Example</p></footer>"
        )
        pages = {
            "https://docs.example.test/": layout.format("", "Home"),
            "https://docs.example.test/a": layout.format(
                '<ul><li><a href="/a/one">One</a></li></ul>', "A"
            ),
            "https://docs.example.test/b": layout.format("", "B"),
            "https://docs.example.test/a/one": layout.format("", "One"),
        }

        with TemporaryDirectory() as directory:
            with _site(pages):
                index_website("https://docs.example.test/", directory, use_sitemap=False)

            page = _read(directory, "a.md")
            self.assertTrue(page.endswith("# A\n\nA body\n"), page)
            header = _read(directory, "_layout", "header.md")
            base = "https://docs.example.test"
            self.assertIn(f"[Logo](<{base}/>)", header)
            self.assertIn(f"- [A](<{base}/a>)\n- [B](<{base}/b>)", header)
            self.assertIn(f"- [A](<{base}/a>)\n  - [One](<{base}/a/one>)\n- [B](<{base}/b>)",
                          _read(directory, "_layout", "navigation.md"))
            self.assertIn("© Example", _read(directory, "_layout", "footer.md"))

    def test_moves_paragraphs_repeated_on_most_pages_to_common_file(self) -> None:
        pages = {
            "https://docs.example.test/": "<p>Accept cookies?</p>" + "".join(
                f'<a href="/p{index}">p{index}</a>' for index in range(5)
            ),
        }
        for index in range(5):
            pages[f"https://docs.example.test/p{index}"] = (
                f"<h1>Page {index}</h1><p>Accept cookies?</p><p>Unique {index}</p>"
            )

        with TemporaryDirectory() as directory:
            with _site(pages):
                index_website("https://docs.example.test/", directory, use_sitemap=False)

            self.assertNotIn("Accept cookies?", _read(directory, "p1.md"))
            self.assertIn("Unique 1", _read(directory, "p1.md"))
            self.assertIn("Accept cookies?", _read(directory, "_layout", "common.md"))

    def test_discovers_pages_from_sitemap_within_start_directory(self) -> None:
        pages = {
            "https://docs.example.test/robots.txt": (
                "Sitemap: https://docs.example.test/sitemap-index.xml", "text/plain"
            ),
            "https://docs.example.test/sitemap-index.xml": (
                '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                "<sitemap><loc>https://docs.example.test/pages.xml</loc></sitemap>"
                "</sitemapindex>",
                "application/xml",
            ),
            "https://docs.example.test/pages.xml": (
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                "<url><loc>https://docs.example.test/docs/hidden</loc></url>"
                "<url><loc>https://docs.example.test/blog/post</loc></url>"
                "<url><loc>https://other.example.test/docs/x</loc></url>"
                "</urlset>",
                "application/xml",
            ),
            "https://docs.example.test/docs/": "<h1>Docs</h1>",
            "https://docs.example.test/docs/hidden": "<h1>Hidden</h1>",
        }

        with TemporaryDirectory() as directory:
            with _site(pages):
                result = index_website("https://docs.example.test/docs/", directory)

            self.assertEqual(result.sitemap_urls, 1)
            self.assertEqual(result.indexed, 2)
            self.assertTrue(Path(directory, "docs", "hidden.md").exists())
            self.assertFalse(Path(directory, "blog").exists())

    def test_converts_markdown_and_office_documents(self) -> None:
        pages = {
            "https://docs.example.test/": (
                '<a href="/readme.md">Readme</a><a href="/guide.docx">Guide</a>'
                '<a href="/logo.png">Logo</a>'
            ),
            "https://docs.example.test/readme.md": (
                "# Readme\n\nSee [guide](guide.docx).", "text/markdown; charset=utf-8"
            ),
            "https://docs.example.test/guide.docx": (
                b"PK-docx", "application/octet-stream"
            ),
            "https://docs.example.test/logo.png": (b"\x89PNG", "image/png"),
        }

        with TemporaryDirectory() as directory:
            with (
                _site(pages),
                patch(
                    "kachex_sdk.website._convert_document", return_value="# Guide\n\nConverted"
                ) as convert,
            ):
                result = index_website("https://docs.example.test/", directory, use_sitemap=False)

            self.assertEqual((result.indexed, result.skipped), (3, 1))
            convert.assert_called_once_with(b"PK-docx", ".docx")
            self.assertIn(
                "See [guide](<https://docs.example.test/guide.docx>).",
                _read(directory, "readme.md"),
            )
            self.assertIn(
                'source_url: "https://docs.example.test/guide.docx"\n---\n\n# Guide\n\nConverted',
                _read(directory, "guide.docx.md"),
            )

    def test_prefers_markdown_published_by_the_page(self) -> None:
        pages = {
            "https://docs.example.test/": (
                '<html><head><title>Guide</title>'
                '<link rel="alternate" type="text/markdown" href="/index.md"></head>'
                "<body><div>Rendered noise</div></body></html>"
            ),
            "https://docs.example.test/index.md": (
                "---\ntitle: x\n---\nAuthor **Markdown**", "text/markdown"
            ),
        }

        with TemporaryDirectory() as directory:
            with _site(pages):
                index_website("https://docs.example.test/", directory, use_sitemap=False)

            self.assertTrue(_read(directory, "index.md").endswith("# Guide\n\nAuthor **Markdown**\n"))

    def test_rejects_non_http_urls(self) -> None:
        with self.assertRaisesRegex(WebsiteIndexError, "Only absolute HTTP or HTTPS"):
            index_website("file:///tmp/page.html")

    def test_javascript_rendering_discovers_rendered_links(self) -> None:
        pages = {
            "https://spa.example.test/": (
                "https://spa.example.test/",
                "text/html; charset=utf-8",
                b'<html><body><a href="about">About</a></body></html>',
            ),
            "https://spa.example.test/about": (
                "https://spa.example.test/about",
                "text/html; charset=utf-8",
                b"<html><body><h1>About</h1></body></html>",
            ),
        }
        with TemporaryDirectory() as directory:
            with patch("kachex_sdk.website._JavaScriptRenderer") as renderer_type:
                renderer = renderer_type.return_value.__enter__.return_value
                renderer.fetch.side_effect = pages.__getitem__
                result = index_website(
                    "https://spa.example.test/",
                    directory,
                    render_javascript=True,
                    use_sitemap=False,
                )

            self.assertEqual(result.indexed, 2)
            self.assertEqual(
                _read(directory, "about.md"),
                '---\nsource_url: "https://spa.example.test/about"\n---\n\n# About\n',
            )
            self.assertEqual(renderer.fetch.call_count, 2)

    def test_browser_allows_same_host_requests_on_other_ports(self) -> None:
        renderer = _JavaScriptRenderer(("http", "localhost", 4200), timeout=30)
        same_host_route = Mock()
        same_host_route.request.url = "http://localhost:8080/api/v1/plans"
        other_host_route = Mock()
        other_host_route.request.url = "http://api.example.test/v1/plans"

        renderer._route_request(same_host_route)
        renderer._route_request(other_host_route)

        same_host_route.continue_.assert_called_once_with()
        other_host_route.abort.assert_called_once_with()

    def test_browser_allows_site_subdomains(self) -> None:
        renderer = _JavaScriptRenderer(("https", "www.example.test", 443), timeout=30)

        self.assertTrue(renderer._request_allowed("https://example.test/app.js"))
        self.assertTrue(renderer._request_allowed("https://api.example.test/v1/plans"))
        self.assertFalse(renderer._request_allowed("http://api.example.test/v1/plans"))
        self.assertFalse(renderer._request_allowed("https://badexample.test/x.js"))
        self.assertFalse(renderer._request_allowed("https://cdn.other.test/x.js"))

    def test_browser_allows_configured_hosts(self) -> None:
        renderer = _JavaScriptRenderer(
            ("https", "docs.example.test", 443),
            timeout=30,
            allowed_hosts=("api.other.test", "*.cdn.test"),
        )

        self.assertTrue(renderer._request_allowed("https://api.other.test/v1"))
        self.assertTrue(renderer._request_allowed("https://eu.cdn.test/x.js"))
        self.assertFalse(renderer._request_allowed("https://cdn.test/x.js"))
        self.assertFalse(renderer._request_allowed("https://www.other.test/"))

    def test_browser_allow_all_hosts_blocks_private_addresses(self) -> None:
        renderer = _JavaScriptRenderer(
            ("https", "docs.example.test", 443), timeout=30, allow_all_hosts=True
        )
        addresses = {
            "cdn.other.test": "93.184.216.34",
            "internal.other.test": "10.0.0.5",
            "metadata.other.test": "169.254.169.254",
            "localhost": "127.0.0.1",
            "127.0.0.1": "127.0.0.1",
        }

        def getaddrinfo(host: str, *_: object, **__: object) -> list[tuple]:
            return [(None, None, None, "", (addresses[host], 0))]

        with patch("kachex_sdk.website.socket.getaddrinfo", side_effect=getaddrinfo):
            self.assertTrue(renderer._request_allowed("https://cdn.other.test/x.js"))
            self.assertTrue(renderer._request_allowed("http://cdn.other.test/x.js"))
            self.assertFalse(renderer._request_allowed("https://internal.other.test/"))
            self.assertFalse(renderer._request_allowed("http://metadata.other.test/"))
            self.assertFalse(renderer._request_allowed("http://localhost:8080/"))
            self.assertFalse(renderer._request_allowed("http://127.0.0.1/"))
            self.assertFalse(renderer._request_allowed("ftp://cdn.other.test/x"))

    def test_rejects_invalid_allowed_hosts(self) -> None:
        for pattern in ("", "*", "https://api.example.test", "api.*.test", "*.10.0.0.1"):
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(WebsiteIndexError, "Invalid allowed host"):
                    index_website("https://example.test/", allowed_hosts=(pattern,))

    def test_browser_waits_for_pending_requests_and_settles_again(self) -> None:
        renderer = _JavaScriptRenderer(("http", "localhost", 4200), timeout=30)
        renderer._page = Mock()
        request_url = "http://localhost:8080/api/v1/plans"
        started_delayed_request = False

        def wait_for_timeout(timeout_ms: int) -> None:
            nonlocal started_delayed_request
            if timeout_ms == 500 and not started_delayed_request:
                renderer._pending_requests[request_url] = 1
                started_delayed_request = True
            elif timeout_ms < 500:
                renderer._pending_requests.clear()

        renderer._page.wait_for_timeout.side_effect = wait_for_timeout

        renderer._wait_for_requests(30_000)

        self.assertEqual(
            renderer._page.wait_for_timeout.call_args_list,
            [call(500), call(50), call(500)],
        )


class HtmlMarkdownTests(TestCase):
    def _content(self, body: str) -> str:
        return parse_html_page(f"<html><body><main>{body}</main></body></html>",
                               "https://x.test/").content

    def test_renders_tables(self) -> None:
        self.assertEqual(
            self._content(
                "<table><thead><tr><th>Plan</th><th>Price</th></tr></thead>"
                "<tbody><tr><td>Pro</td><td>€5 | month</td></tr>"
                "<tr><td colspan=2>Contact us</td></tr></tbody></table>"
            ),
            "| Plan | Price |\n| --- | --- |\n| Pro | €5 \\| month |\n| Contact us |  |",
        )

    def test_renders_nested_lists_and_task_items(self) -> None:
        self.assertEqual(
            self._content(
                "<ol start=3><li>One<ul><li>Child</li></ul></li>"
                "<li><input type=checkbox checked> Done</li></ol>"
            ),
            "3. One\n   - Child\n4. [x] Done",
        )

    def test_renders_code_language_and_drops_widget_chrome(self) -> None:
        self.assertEqual(
            self._content(
                '<div><span>python</span><button>Copy</button></div>'
                '<pre><code class="language-python">print("a")\n</code></pre>'
            ),
            '```python\nprint("a")\n```',
        )

    def test_renders_admonitions(self) -> None:
        self.assertEqual(
            self._content(
                '<div class="admonition warning"><p class="admonition-title">Careful</p>'
                "<p>Back up first.</p></div>"
            ),
            "> [!WARNING]\n> **Careful**\n>\n> Back up first.",
        )

    def test_strips_heading_permalinks_and_hidden_chrome(self) -> None:
        self.assertEqual(
            self._content(
                '<a class="skip-link" href="#main">Skip</a>'
                '<h2 id="x">Setup <a class="headerlink" href="#x">¶</a></h2>'
                "<h3><button>Toggle section</button></h3>"
                '<div class="cookie-banner">Accept</div><p>Text</p>'
            ),
            "## Setup\n\n### Toggle section\n\nText",
        )

    def test_html_fragment_markdown_keeps_all_regions(self) -> None:
        self.assertEqual(
            html_fragment_markdown("<nav><a href='/a'>A</a></nav><p>B</p>", "https://x.test/"),
            "[A](<https://x.test/a>)\n\nB",
        )


class WebsiteCommandTests(TestCase):
    def test_website_command_does_not_load_kachex_settings(self) -> None:
        result = WebsiteIndexResult(1, 0, (), 1, False)
        with (
            patch.object(
                sys,
                "argv",
                ["kachex", "index-website", "https://docs.example.test", "--output", "site"],
            ),
            patch.dict(os.environ, {}, clear=True),
            patch("kachex_sdk.__main__.index_website", return_value=result) as index,
            patch("kachex_sdk.__main__.kachexSettings.load") as load_settings,
            patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            from kachex_sdk.__main__ import main

            main()

        index.assert_called_once()
        load_settings.assert_not_called()
        self.assertIn("indexed=1", stdout.getvalue())
