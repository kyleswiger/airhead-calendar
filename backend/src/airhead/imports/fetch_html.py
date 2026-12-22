"""A web page as the text a reader would see, plus the links it offers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

MAX_TEXT_CHARS = 60_000
MAX_LINKS = 300
MAX_ALL_LINKS_CHARS = 40_000
MAX_LINK_CHARS = 2000
MAX_LINK_TEXT_CHARS = 120
# Parsing time, not memory: a page this long is a data dump, not a calendar page.
MAX_MARKUP_CHARS = 3_000_000

_SKIPPED = {"script", "style", "noscript", "template", "svg"}
_BLOCKS = re.compile(
    r"address|article|aside|blockquote|br|d[dlt]|details|div|fieldset|figcaption|figure|footer|"
    r"form|h[1-6]|header|hr|li|main|nav|[ou]l|option|p|pre|section|summary|table|tbody|tfoot|"
    r"thead|title|tr"
)
_CELLS = {"td", "th"}
_EMBEDS = {"iframe": "src", "embed": "src", "object": "data"}


@dataclass(frozen=True, slots=True)
class Link:
    text: str
    url: str


@dataclass(slots=True)
class PageText:
    text: str
    links: list[Link] = field(default_factory=list)
    truncated: bool = False


def read_html(data: bytes, *, base_url: str, content_type: str = "") -> PageText:
    markup = _decode(data, content_type)
    parser = _Reader(base_url)
    broken = False
    try:
        parser.feed(markup[:MAX_MARKUP_CHARS])
        parser.close()
    except (AssertionError, ValueError):
        # `html.parser` gives up on some malformed declarations. What came before is good.
        broken = True
    parser.end_link()
    text = _tidy("".join(parser.parts))
    found = list(parser.links.values())
    links, size = [], 0
    for link in found[:MAX_LINKS]:
        size += len(link.text) + len(link.url)
        if size > MAX_ALL_LINKS_CHARS:
            break
        links.append(link)
    return PageText(
        text=text[:MAX_TEXT_CHARS],
        links=links,
        truncated=broken
        or len(markup) > MAX_MARKUP_CHARS
        or len(text) > MAX_TEXT_CHARS
        or len(links) < len(found),
    )


def decode_text(data: bytes, content_type: str = "") -> str:
    match = re.search(r"charset=[\"']?([\w-]+)", content_type, re.I)
    for encoding in (match.group(1) if match else "", "utf-8-sig"):
        try:
            return data.decode(encoding or "utf-8-sig")
        except (LookupError, UnicodeError):
            continue
    return data.decode("cp1252", errors="replace")


def _decode(data: bytes, content_type: str) -> str:
    if "charset" not in content_type.lower():
        meta = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", data[:4096], re.I)
        if meta:
            content_type = f"charset={meta.group(1).decode('ascii', 'replace')}"
    return decode_text(data, content_type)


def _tidy(text: str) -> str:
    lines = (" ".join(line.split()).strip("| ") for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


class _Reader(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: dict[str, Link] = {}
        self._base = base_url
        self._skipping = 0
        self._href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED:
            self._skipping += 1
            return
        values = {name: value or "" for name, value in attrs}
        if tag == "base" and values.get("href"):
            self._base = urljoin(self._base, values["href"])
        elif tag in ("a", "area"):
            self.end_link()
            self._href = values.get("href") or None
            self._link_text = [values.get("title") or values.get("alt") or ""]
            if tag == "area":
                self.end_link()
        elif tag == "img" and self._href and values.get("alt"):
            self._link_text.append(f" {values['alt']} ")
        elif tag in _EMBEDS:
            # Schools embed their Google calendar rather than link to it.
            self._add(values.get(_EMBEDS[tag], ""), f"embedded: {values.get('title', '')}")
        if tag in _CELLS and not self._skipping:
            self.parts.append(" | ")
        self._break(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag in _SKIPPED:
            self._skipping = max(self._skipping - 1, 0)

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED:
            self._skipping = max(self._skipping - 1, 0)
            return
        if tag == "a":
            self.end_link()
        self._break(tag)

    def handle_data(self, data: str) -> None:
        if self._skipping:
            return
        # Line breaks in the source are layout of the markup, not of the page.
        text = re.sub(r"\s+", " ", data)
        self.parts.append(text)
        if self._href:
            self._link_text.append(text)

    def end_link(self) -> None:
        if self._href:
            title, *inner = self._link_text
            self._add(self._href, "".join(inner).strip() or title)
        self._href = None

    def _add(self, href: str, text: str) -> None:
        if self._skipping or not href:
            return
        try:
            url = urljoin(self._base, href.strip()).partition("#")[0]
            parts = urlsplit(url)
            usable = parts.scheme == "https" and parts.hostname and "@" not in parts.netloc
        except ValueError:
            return
        if not usable or len(url) > MAX_LINK_CHARS or any(c.isspace() for c in url):
            return
        label = " ".join(text.split())[:MAX_LINK_TEXT_CHARS]
        # The same target often appears twice, once around an icon with no text.
        if url not in self.links or not self.links[url].text:
            self.links[url] = Link(label, url)

    def _break(self, tag: str) -> None:
        if not self._skipping and _BLOCKS.fullmatch(tag):
            self.parts.append("\n")
