"""Convert HTML pages into readable Markdown, separating page content from site layout."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_BLOCK_TAGS = frozenset({
    "address", "article", "aside", "blockquote", "body", "caption", "center", "dd",
    "details", "dir", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer",
    "form", "header", "hgroup", "hr", "html", "li", "main", "menu", "nav", "ol", "p",
    "pre", "search", "section", "summary", "table", "tbody", "td", "tfoot", "th",
    "thead", "tr", "ul",
}) | _HEADING_TAGS
_SKIPPED_TAGS = frozenset({
    "audio", "button", "canvas", "dialog", "embed", "head", "iframe", "input", "math",
    "noscript", "object", "option", "script", "select", "style", "svg", "template",
    "textarea", "title", "video",
})
_CLOSES_PARAGRAPH = (_BLOCK_TAGS - {"body", "html", "caption", "td", "th", "tr", "tbody",
                                    "thead", "tfoot", "summary"})
_PARAGRAPH_SCOPE = frozenset({"button", "caption", "html", "object", "table", "td",
                              "template", "th"})

_CHROME_PARTS = frozenset({"clipboard", "consent", "cookie", "cookies", "gdpr", "toc"})
_CHROME_PHRASES = (
    "copy-button", "screen-reader", "skip-link", "skip-to", "skiplink", "sr-only",
    "table-of-contents", "visually-hidden", "visuallyhidden",
)
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)
_PERMALINK_TEXT = frozenset({"", "#", "¶", "§", "🔗", "link"})

_ADMONITION_PARTS = frozenset({"admonition", "admonitionblock", "alert", "callout", "notice"})
_ADMONITION_KINDS = {
    "note": "NOTE", "info": "NOTE", "abstract": "NOTE", "summary": "NOTE",
    "tip": "TIP", "hint": "TIP", "success": "TIP",
    "important": "IMPORTANT",
    "warning": "WARNING", "attention": "WARNING",
    "caution": "CAUTION", "danger": "CAUTION", "error": "CAUTION", "bug": "CAUTION",
}
_CODE_LANGUAGE = re.compile(r"^(?:language|lang|highlight-source|highlight)-([\w+#.-]+)$")
_IGNORED_CODE_LANGUAGES = frozenset({"default", "none", "plain", "plaintext", "text"})
_LINE_NUMBER_PARTS = frozenset({"gutter", "lineno", "linenos", "linenumber", "linenumbers"})
_LIST_BLOCK = re.compile(r"^(?:[-*+] |\d+\. )")
_LINK_TOKEN = re.compile(r"\[(?:[^\[\]]|\[[^\]]*\])*\]\(<[^<>]+>\)")
_LINK_RUN = re.compile(rf"(?:{_LINK_TOKEN.pattern}\s*)+")
_FENCE_LANGUAGE = re.compile(r"(?:`{3,}|~{3,})([\w+#.-]+)\n")


class Element:
    """HTML element in a lightweight document tree."""

    __slots__ = ("tag", "attrs", "children", "parent", "_contains_block")

    def __init__(self, tag: str, attrs: dict[str, str], parent: Element | None) -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Element | str] = []
        self.parent = parent
        self._contains_block: bool | None = None

    def get(self, name: str) -> str:
        return self.attrs.get(name, "")

    def elements(self) -> list[Element]:
        return [child for child in self.children if isinstance(child, Element)]

    def class_tokens(self) -> list[str]:
        values = f"{self.get('class')} {self.get('id')}".lower().split()
        return values

    def iter(self):
        yield self
        for child in self.elements():
            yield from child.iter()

    def has_ancestor(self, tags: set[str] | frozenset[str]) -> bool:
        node = self.parent
        while node is not None:
            if node.tag in tags:
                return True
            node = node.parent
        return False

    def text(self) -> str:
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag not in _SKIPPED_TAGS:
                parts.append(child.text())
        return "".join(parts)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Element("#document", {}, None)
        self._stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._close_implied(tag)
        parent = self._stack[-1]
        element = Element(tag, {name: value or "" for name, value in attrs}, parent)
        parent.children.append(element)
        if tag not in _VOID_TAGS:
            self._stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self._stack[-1].children.append(data)

    def _close_implied(self, tag: str) -> None:
        if tag in _CLOSES_PARAGRAPH:
            self._close_within({"p"}, _PARAGRAPH_SCOPE)
        if tag == "li":
            self._close_within({"li"}, {"ul", "ol", "menu", "dir"})
        elif tag in {"dt", "dd"}:
            self._close_within({"dt", "dd"}, {"dl"})
        elif tag in {"thead", "tbody", "tfoot"}:
            self._close_within({"thead", "tbody", "tfoot"}, {"table"})
        elif tag == "tr":
            self._close_within({"tr"}, {"table", "thead", "tbody", "tfoot"})
        elif tag in {"td", "th"}:
            self._close_within({"td", "th"}, {"tr", "table"})

    def _close_within(self, tags: set[str], boundaries: set[str] | frozenset[str]) -> None:
        for index in range(len(self._stack) - 1, 0, -1):
            current = self._stack[index].tag
            if current in tags:
                del self._stack[index:]
                return
            if current in boundaries:
                return


@dataclass
class HtmlPage:
    """Markdown content and metadata extracted from one HTML page."""

    title: str = ""
    description: str = ""
    language: str = ""
    canonical_url: str | None = None
    markdown_url: str | None = None
    links: list[str] = field(default_factory=list)
    content: str = ""
    header: str = ""
    navigation: str = ""
    footer: str = ""


def parse_html_page(html: str, url: str) -> HtmlPage:
    """Split an HTML page into main content, layout regions, metadata, and links."""
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    root = builder.root

    page = HtmlPage()
    base_url = url
    og_title = ""
    for element in root.iter():
        tag = element.tag
        if tag == "base" and element.get("href") and base_url == url:
            base_url = urljoin(url, element.get("href"))
        elif tag == "html" and not page.language:
            page.language = element.get("lang").strip()
        elif tag == "title" and not page.title and not element.has_ancestor({"svg"}):
            page.title = _collapse(element.text()).strip()
        elif tag == "meta":
            name = (element.get("name") or element.get("property")).lower()
            content = _collapse(element.get("content")).strip()
            if name in {"description", "og:description"} and not page.description:
                page.description = content
            elif name == "og:title":
                og_title = content
        elif tag == "link":
            rel = element.get("rel").lower().split()
            href = element.get("href").strip()
            media_type = element.get("type").lower()
            if not href:
                continue
            if "canonical" in rel and page.canonical_url is None:
                page.canonical_url = urljoin(base_url, href)
            elif "alternate" in rel and media_type in {"text/markdown", "text/x-markdown"}:
                page.markdown_url = page.markdown_url or urljoin(base_url, href)
        if tag in {"a", "area"} and element.get("href").strip():
            page.links.append(urljoin(base_url, element.get("href").strip()))
    page.title = page.title or og_title

    body = next((element for element in root.iter() if element.tag == "body"), root)
    headers: list[Element] = []
    navigations: list[Element] = []
    footers: list[Element] = []
    _collect_layout(body, headers, navigations, footers)
    content_root = _content_root(body)
    if content_root is not None and content_root is not body:
        # App shells often wrap sidebars in <main>; keep them as site navigation.
        navigations.extend(
            element for element in _outermost(content_root, _is_navigation)
            if not _is_page_navigation(element)
        )

    layout_renderer = _Renderer(base_url, set(), drop_navigation=False)
    page.header = _join_regions(layout_renderer, headers)
    page.navigation = _join_regions(layout_renderer, navigations)
    page.footer = _join_regions(layout_renderer, footers)

    excluded = {id(element) for element in headers + navigations + footers}
    renderer = _Renderer(base_url, excluded, drop_navigation=True)
    content = renderer.render(content_root) if content_root is not None else ""
    if not content and content_root is not body:
        content = renderer.render(body)
    if page.title and not renderer.saw_h1:
        content = f"# {page.title}\n\n{content}" if content else f"# {page.title}"
    page.content = content
    return page


def html_fragment_markdown(html: str, base_url: str) -> str:
    """Convert an HTML fragment to Markdown without splitting out site layout."""
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return _Renderer(base_url, set(), drop_navigation=False).render(builder.root)


def markdown_links(markdown: str, base_url: str) -> list[str]:
    """Return absolute link targets found in Markdown text."""
    links = []
    for match in re.finditer(r"\]\(\s*<?([^)\s>]+)>?", markdown):
        links.append(urljoin(base_url, match.group(1)))
    for match in re.finditer(r"<(https?://[^>\s]+)>", markdown):
        links.append(match.group(1))
    return links


_INLINE_LINK = re.compile(r"(\]\(\s*)(<[^<>\n]*>|[^\s()<>]+(?:\([^\s()]*\)[^\s()<>]*)*)")
_REFERENCE_LINK = re.compile(r"^(\s{0,3}\[[^\]\n]+\]:\s*)(<[^<>\n]*>|\S+)")
_FENCE = re.compile(r"\s*(`{3,}|~{3,})")


def absolute_markdown_links(markdown: str, base_url: str) -> str:
    """Resolve relative link and image targets in Markdown text against the page URL."""

    def replace(match: re.Match[str]) -> str:
        target = match.group(2)
        if target.startswith("<"):
            target = target[1:-1]
        if not target.strip() or target.startswith("#"):
            return match.group(0)
        absolute = markdown_url(base_url, target)
        return match.group(1) + absolute if absolute else match.group(0)

    lines = []
    fence: str | None = None
    for line in markdown.split("\n"):
        marker = _FENCE.match(line)
        if fence is None and marker:
            fence = marker.group(1)
        elif fence is not None and marker and marker.group(1)[0] == fence[0] \
                and len(marker.group(1)) >= len(fence) and not line.strip().strip(fence[0]):
            fence = None
        elif fence is None:
            line = _REFERENCE_LINK.sub(replace, _INLINE_LINK.sub(replace, line))
        lines.append(line)
    return "\n".join(lines)


def markdown_url(base_url: str, href: str) -> str:
    """Return an absolute Markdown link target, or an empty string for unsafe schemes."""
    target = urljoin(base_url, href.strip())
    if urlsplit(target).scheme.lower() not in {"http", "https", "mailto", "tel"}:
        return ""
    return "<" + quote(target, safe=URL_SAFE_CHARACTERS) + ">"


URL_SAFE_CHARACTERS = ":/?#[]@!$&'()*+,;=%"


def _is_main(element: Element) -> bool:
    return element.tag == "main" or element.get("role") == "main"


def _is_header(element: Element) -> bool:
    return element.tag == "header" or element.get("role") == "banner"


def _is_footer(element: Element) -> bool:
    return element.tag == "footer" or element.get("role") == "contentinfo"


def _is_navigation(element: Element) -> bool:
    return element.tag == "nav" or element.get("role") == "navigation"


def _is_page_navigation(element: Element) -> bool:
    """Return whether a nav only relates to the current page (pagination, breadcrumbs)."""
    label = f"{' '.join(element.class_tokens())} {element.get('aria-label').lower()}"
    return any(word in label for word in ("pagination", "breadcrumb", "pager"))


def _collect_layout(
    node: Element,
    headers: list[Element],
    navigations: list[Element],
    footers: list[Element],
) -> None:
    for child in node.elements():
        if _is_main(child) or child.tag == "article" or child.tag in _SKIPPED_TAGS:
            continue
        if _is_header(child):
            headers.append(child)
        elif _is_footer(child):
            footers.append(child)
        elif _is_navigation(child) or child.tag == "aside":
            # Sidebars outside the main content are site navigation in practice.
            navigations.append(child)
        else:
            _collect_layout(child, headers, navigations, footers)


def _content_root(body: Element) -> Element | None:
    mains = _outermost(body, _is_main)
    visible_mains = [main for main in mains if not _is_hidden(main)]
    if visible_mains:
        return visible_mains[0]
    articles = _outermost(body, lambda element: element.tag == "article")
    if len(articles) == 1:
        return articles[0]
    return body


def _outermost(node: Element, predicate) -> list[Element]:
    matches = []
    for child in node.elements():
        if child.tag in _SKIPPED_TAGS:
            continue
        if predicate(child):
            matches.append(child)
        else:
            matches.extend(_outermost(child, predicate))
    return matches


def _join_regions(renderer: _Renderer, regions: list[Element]) -> str:
    rendered = (renderer.render(region) for region in regions)
    return "\n\n".join(text for text in rendered if text)


def _is_hidden(element: Element) -> bool:
    return "hidden" in element.attrs or bool(_HIDDEN_STYLE.search(element.get("style")))


def _is_chrome(element: Element) -> bool:
    for token in element.class_tokens():
        if any(phrase in token for phrase in _CHROME_PHRASES):
            return True
        if _CHROME_PARTS.intersection(re.split(r"[-_]", token)):
            return True
    return False


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _indent_after_first(text: str, indent: str) -> str:
    lines = text.split("\n")
    return "\n".join(
        [lines[0]] + [f"{indent}{line}" if line.strip() else "" for line in lines[1:]]
    )


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line.strip() else ">" for line in text.split("\n"))


def _code_span(text: str) -> str:
    if not text:
        return ""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    padding = " " if longest else ""
    return f"{fence}{padding}{text}{padding}{fence}"


def _drop_code_labels(blocks: list[str]) -> list[str]:
    """Drop language captions that code widgets render above a code block."""
    kept = []
    for index, block in enumerate(blocks):
        following = blocks[index + 1] if index + 1 < len(blocks) else ""
        match = _FENCE_LANGUAGE.match(following)
        if match and block.strip().lower() == match.group(1).lower():
            continue
        kept.append(block)
    return kept


def _escape_label(label: str) -> str:
    if "](" in label:
        return label
    return label.replace("[", r"\[").replace("]", r"\]")


def _tidy(markdown: str) -> str:
    lines: list[str] = []
    fence: str | None = None
    blank = False
    for line in markdown.split("\n"):
        marker = re.match(r"\s*(`{3,}|~{3,})", line)
        if fence is not None:
            lines.append(line)
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence) \
                    and not line.strip().strip(fence[0]):
                fence = None
            continue
        if marker:
            fence = marker.group(1)
        line = line.rstrip()
        if not line:
            if not blank and lines:
                lines.append("")
            blank = True
            continue
        blank = False
        lines.append(line)
    return "\n".join(lines).strip("\n")


class _Renderer:
    def __init__(self, base_url: str, excluded: set[int], *, drop_navigation: bool) -> None:
        self.base_url = base_url
        self.excluded = excluded
        self.drop_navigation = drop_navigation
        self.saw_h1 = False
        self._plain_depth = 0
        self._in_heading = False

    def render(self, node: Element) -> str:
        return _tidy("\n\n".join(self._blocks(node)))

    def _skipped(self, element: Element) -> bool:
        if id(element) in self.excluded:
            return True
        if element.tag in _SKIPPED_TAGS and not (self._in_heading and element.tag == "button"):
            # Collapsible sections often put their heading text in a toggle button.
            return True
        if _is_hidden(element) or _is_chrome(element):
            return True
        if element.get("aria-hidden") == "true" and not self._is_block(element):
            return True
        return self.drop_navigation and _is_navigation(element)

    def _is_block(self, element: Element) -> bool:
        if element.tag in _BLOCK_TAGS:
            return True
        if element._contains_block is None:
            element._contains_block = any(
                child.tag not in _SKIPPED_TAGS and self._is_block(child)
                for child in element.elements()
            )
        return element._contains_block

    def _blocks(self, node: Element) -> list[str]:
        blocks: list[str] = []
        inline: list[str] = []

        def flush() -> None:
            text = self._finish_inline("".join(inline))
            inline.clear()
            if not text:
                return
            if _LINK_RUN.fullmatch(text):
                links = _LINK_TOKEN.findall(text)
                if len(links) > 1:
                    text = "\n".join(f"- {link}" for link in links)
            blocks.append(text)

        for child in node.children:
            if isinstance(child, str):
                inline.append(_collapse(child))
            elif self._skipped(child):
                continue
            elif self._is_block(child) and child.tag != "a":
                flush()
                block = self._block(child)
                if block.strip():
                    blocks.append(block)
            elif child.tag == "a" and self._is_block(child):
                flush()
                block = self._finish_inline(self._link(child))
                if block:
                    blocks.append(block)
            else:
                inline.append(self._inline(child))
        flush()
        return _drop_code_labels(blocks)

    def _container(self, node: Element) -> str:
        return "\n\n".join(self._blocks(node))

    @staticmethod
    def _finish_inline(text: str) -> str:
        return re.sub(r" *\n *", "\n", text).strip()

    def _block(self, element: Element) -> str:
        tag = element.tag
        kind = self._admonition_kind(element)
        if kind:
            return self._admonition(element, kind)
        if tag in _HEADING_TAGS:
            return self._heading(element)
        if tag == "p":
            return self._finish_inline(self._inline_children(element))
        if tag in {"ul", "ol", "menu", "dir"}:
            return self._list(element)
        if tag == "pre":
            return self._code_block(element)
        if tag == "blockquote" or (tag == "aside" and self.drop_navigation):
            content = self._container(element)
            return _quote(content) if content else ""
        if tag == "table":
            return self._table(element)
        if tag == "dl":
            return self._definition_list(element)
        if tag == "hr":
            return "---"
        if tag in {"figcaption", "caption"}:
            text = self._finish_inline(self._inline_children(element))
            return f"*{text}*" if text else ""
        if tag == "summary":
            text = self._finish_inline(self._plain_inline(element))
            return f"**{text}**" if text else ""
        if tag == "li":
            content = self._container(element)
            return _indent_after_first(f"- {content}", "  ") if content else ""
        return self._container(element)

    def _heading(self, element: Element) -> str:
        level = int(element.tag[1])
        self._in_heading = True
        try:
            text = self._finish_inline(self._plain_inline(element))
        finally:
            self._in_heading = False
        text = _collapse(text).strip(" #¶§🔗")
        if not text:
            return ""
        if level == 1:
            self.saw_h1 = True
        return f"{'#' * level} {text}"

    def _plain_inline(self, element: Element) -> str:
        self._plain_depth += 1
        try:
            return self._inline_children(element)
        finally:
            self._plain_depth -= 1

    def _inline_children(self, element: Element) -> str:
        parts: list[str] = []
        for child in element.children:
            if isinstance(child, str):
                parts.append(_collapse(child))
            elif self._skipped(child):
                continue
            elif self._is_block(child) and child.tag != "a":
                parts.append(f" {self._inline_children(child)} ")
            else:
                parts.append(self._inline(child))
        return "".join(parts)

    def _inline(self, element: Element) -> str:
        tag = element.tag
        if tag == "br":
            return "\n"
        if tag == "img":
            return self._image(element)
        if tag == "a":
            return self._link(element)
        if tag in {"code", "kbd", "samp", "tt"}:
            text = _collapse(element.text()).strip()
            return text if self._plain_depth else _code_span(text)
        if tag in {"strong", "b"}:
            return self._wrap("**", self._inline_children(element))
        if tag in {"em", "i"}:
            return self._wrap("*", self._inline_children(element))
        if tag in {"del", "s", "strike"}:
            return self._wrap("~~", self._inline_children(element))
        if tag == "q":
            return f"“{self._inline_children(element)}”"
        return self._inline_children(element)

    def _wrap(self, marker: str, inner: str) -> str:
        stripped = inner.strip()
        if not stripped or self._plain_depth:
            return inner
        lead = inner[: len(inner) - len(inner.lstrip())]
        trail = inner[len(inner.rstrip()):]
        return f"{lead}{marker}{stripped}{marker}{trail}"

    def _link(self, element: Element) -> str:
        href = element.get("href").strip()
        label = self._inline_children(element)
        if self._in_heading and (
            href.startswith("#")
            and (label.strip() in _PERMALINK_TEXT or self._is_permalink(element))
        ):
            return ""
        if not href or href.startswith("#") or self._plain_depth:
            return label
        target = markdown_url(self.base_url, href)
        if not target:
            return label
        stripped = _collapse(label).strip()
        if not stripped:
            stripped = _collapse(element.get("aria-label") or element.get("title")).strip()
            if not stripped:
                return ""
        lead = " " if label[:1].isspace() else ""
        trail = " " if label[-1:].isspace() else ""
        return f"{lead}[{_escape_label(stripped)}]({target}){trail}"

    @staticmethod
    def _is_permalink(element: Element) -> bool:
        return any(
            part in {"anchor", "permalink", "headerlink", "hash-link", "heading-link"}
            for part in element.class_tokens()
        )

    def _image(self, element: Element) -> str:
        if element.get("width") in {"0", "1"} or element.get("height") in {"0", "1"}:
            return ""
        source = element.get("src").strip()
        if not source or source.startswith("data:"):
            source = (
                element.get("data-src")
                or element.get("data-lazy-src")
                or element.get("data-original")
                or (element.get("srcset") or element.get("data-srcset")).split(",")[0].split(" ")[0]
            ).strip()
        alt = _collapse(element.get("alt")).strip()
        target = markdown_url(self.base_url, source) if source else ""
        if not target or self._plain_depth:
            return alt
        return f"![{_escape_label(alt)}]({target})"

    def _list(self, element: Element) -> str:
        ordered = element.tag == "ol"
        start = element.get("start").strip()
        number = int(start) if start.isdigit() else 1
        items: list[str] = []
        indent = ""
        for child in element.elements():
            if self._skipped(child):
                continue
            if child.tag in {"ul", "ol"} and items:
                # Invalid but common markup: a nested list placed directly in the parent list.
                nested = self._list(child)
                if nested:
                    items[-1] += "\n" + "\n".join(
                        f"{indent}{line}" if line.strip() else "" for line in nested.split("\n")
                    )
                continue
            marker = f"{number}. " if ordered else "- "
            body = self._list_item(child)
            if not body:
                continue
            number += 1
            indent = " " * len(marker)
            items.append(_indent_after_first(marker + body, indent))
        return "\n".join(items)

    def _list_item(self, item: Element) -> str:
        blocks = self._blocks(item)
        if not blocks:
            return ""
        result = blocks[0]
        for block in blocks[1:]:
            result += ("\n" if _LIST_BLOCK.match(block) else "\n\n") + block
        checkbox = self._checkbox(item)
        return f"{checkbox}{result}" if checkbox else result

    @staticmethod
    def _checkbox(item: Element) -> str:
        candidates = item.elements()[:2]
        for candidate in list(candidates):
            candidates.extend(candidate.elements()[:1])
        for candidate in candidates:
            if candidate.tag == "input" and candidate.get("type").lower() == "checkbox":
                return "[x] " if "checked" in candidate.attrs else "[ ] "
        return ""

    def _code_block(self, element: Element) -> str:
        text = self._code_text(element)
        if text.startswith("\n"):
            text = text[1:]
        text = text.rstrip()
        if not text:
            return ""
        longest = max((len(run) for run in re.findall(r"`{3,}", text)), default=0)
        fence = "`" * max(3, longest + 1)
        return f"{fence}{self._code_language(element)}\n{text}\n{fence}"

    def _code_text(self, element: Element) -> str:
        parts: list[str] = []
        for child in element.children:
            if isinstance(child, str):
                parts.append(child)
                continue
            if child.tag in _SKIPPED_TAGS or _is_chrome(child):
                continue
            if _LINE_NUMBER_PARTS.intersection(
                part for token in child.class_tokens() for part in re.split(r"[-_]", token)
            ):
                continue
            if child.tag == "br":
                parts.append("\n")
                continue
            parts.append(self._code_text(child))
            if child.tag in {"div", "p", "tr"} and parts and not parts[-1].endswith("\n"):
                parts.append("\n")
        return "".join(parts)

    @staticmethod
    def _code_language(element: Element) -> str:
        candidates = [element] + [child for child in element.elements() if child.tag == "code"][:1]
        ancestor = element.parent
        for _ in range(2):
            if ancestor is None:
                break
            candidates.append(ancestor)
            ancestor = ancestor.parent
        for candidate in candidates:
            for attribute in ("data-lang", "data-language"):
                value = candidate.get(attribute).strip().lower()
                if re.fullmatch(r"[\w+#.-]+", value) and value not in _IGNORED_CODE_LANGUAGES:
                    return value
            for token in candidate.get("class").lower().split():
                match = _CODE_LANGUAGE.match(token)
                if match and match.group(1) not in _IGNORED_CODE_LANGUAGES:
                    return match.group(1)
        return ""

    def _table(self, element: Element) -> str:
        rows = self._table_rows(element)
        caption = next((child for child in element.elements() if child.tag == "caption"), None)
        widths = [
            len([cell for cell in row.elements() if cell.tag in {"td", "th"}]) for row in rows
        ]
        is_layout = (
            not rows
            or element.get("role") in {"presentation", "none"}
            or max(widths, default=0) <= 1
            or any(descendant.tag == "table" for descendant in list(element.iter())[1:])
        )
        if is_layout:
            return self._container(element)

        grid: list[list[str]] = []
        for row in rows:
            cells: list[str] = []
            for cell in row.elements():
                if cell.tag not in {"td", "th"} or self._skipped(cell):
                    continue
                span = cell.get("colspan").strip()
                cells.append(self._cell(cell))
                cells.extend([""] * (min(int(span), 50) - 1 if span.isdigit() and int(span) > 1 else 0))
            if cells:
                grid.append(cells)
        if not grid:
            return ""
        width = max(len(cells) for cells in grid)
        lines = []
        for index, cells in enumerate(grid):
            padded = cells + [""] * (width - len(cells))
            lines.append("| " + " | ".join(padded) + " |")
            if index == 0:
                lines.append("|" + " --- |" * width)
        table = "\n".join(lines)
        if caption is not None:
            title = self._finish_inline(self._inline_children(caption))
            if title:
                table = f"**{title}**\n\n{table}"
        return table

    def _table_rows(self, table: Element) -> list[Element]:
        rows: list[Element] = []
        for child in table.elements():
            if child.tag == "tr":
                rows.append(child)
            elif child.tag in {"thead", "tbody", "tfoot"}:
                rows.extend(row for row in child.elements() if row.tag == "tr")
        return rows

    def _cell(self, cell: Element) -> str:
        text = "<br>".join(self._blocks(cell))
        return text.replace("\n", "<br>").replace("|", r"\|").strip()

    def _definition_list(self, element: Element) -> str:
        groups: list[list[str]] = []
        current: list[str] = []
        has_definition = False
        children = []
        for child in element.elements():
            children.extend(child.elements() if child.tag == "div" else [child])
        for child in children:
            if self._skipped(child):
                continue
            if child.tag == "dt":
                if has_definition and current:
                    groups.append(current)
                    current, has_definition = [], False
                term = self._finish_inline(self._plain_inline(child))
                if term:
                    current.append(f"**{term}**")
            elif child.tag == "dd":
                definition = self._container(child)
                if definition:
                    current.append(_indent_after_first(f": {definition}", "  "))
                    has_definition = True
        if current:
            groups.append(current)
        return "\n\n".join("\n".join(group) for group in groups)

    def _admonition_kind(self, element: Element) -> str:
        if element.tag not in {"aside", "blockquote", "details", "div", "section"}:
            return ""
        parts = [part for token in element.class_tokens() for part in re.split(r"[-_]", token)]
        kinds = [_ADMONITION_KINDS[part] for part in parts if part in _ADMONITION_KINDS]
        is_box = (
            bool(_ADMONITION_PARTS.intersection(parts))
            or element.get("role") == "note"
            or (element.tag in {"aside", "details"} and bool(kinds))
        )
        if not is_box:
            return ""
        return kinds[0] if kinds else "NOTE"

    def _admonition(self, element: Element, kind: str) -> str:
        title_element = self._admonition_title(element)
        title = ""
        if title_element is not None:
            title = _collapse(self._finish_inline(self._plain_inline(title_element))).strip()
            self.excluded.add(id(title_element))
        try:
            body = self._container(element)
        finally:
            if title_element is not None:
                self.excluded.discard(id(title_element))
        aliases = {kind.lower()} | {
            name for name, value in _ADMONITION_KINDS.items() if value == kind
        }
        if title and title.lower().rstrip(":") not in aliases:
            body = f"**{title}**\n\n{body}" if body else f"**{title}**"
        return _quote(f"[!{kind}]\n{body}" if body else f"[!{kind}]")

    @staticmethod
    def _admonition_title(element: Element) -> Element | None:
        level = element.elements()
        for _ in range(2):
            for child in level:
                if child.tag == "summary":
                    return child
                if any("title" in token or "heading" in token for token in child.class_tokens()):
                    return child
            level = [grandchild for child in level for grandchild in child.elements()]
        return None
