"""Turn fetched bytes into something a program can use.

Ratchet's ladder ends at `Result.body`. This is the thin step after it, so the
common case -- "give me the title, the readable text and the links" -- is one
call instead of a second library. It is stdlib-only on purpose: the ladder has
no required dependencies and neither does the step after it.

It does not try to out-extract trafilatura or selectolax. When either is
installed, hand them `body` and keep the `json_ld` and `links` from here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

from .sources import parse_json_ld

# Content that is never "the page" to a reader.
_SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head"})
# Tags that end a line of text, so words from adjacent blocks do not fuse.
_BLOCK = frozenset({
    "p", "div", "section", "article", "li", "ul", "ol", "br", "tr", "table",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "footer", "main", "blockquote",
    "pre", "form", "nav", "aside", "figure", "figcaption", "dt", "dd",
})


@dataclass
class Page:
    url: str
    title: str = ""
    text: str = ""
    links: list[str] = field(default_factory=list)
    canonical: str | None = None
    meta: dict[str, str] = field(default_factory=dict)
    json_ld: list[dict[str, Any]] = field(default_factory=list)

    def same_site_links(self) -> list[str]:
        """Links on this page's own host, which is what a crawl follows."""
        host = urlsplit(self.url).netloc.lower()
        return [u for u in self.links if urlsplit(u).netloc.lower() == host]


class _Reader(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.title_parts: list[str] = []
        self.chunks: list[str] = []
        self.links: list[str] = []
        self.canonical: str | None = None
        self.meta: dict[str, str] = {}
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or "").lower()
            if key and "content" in a:
                self.meta.setdefault(key, a["content"])
        elif tag == "link" and "canonical" in a.get("rel", "").lower().split():
            if a.get("href"):
                self.canonical = urljoin(self.base, a["href"])
        elif tag == "a" and a.get("href"):
            href = a["href"].strip()
            if not href.lower().startswith(("javascript:", "mailto:", "tel:", "#")):
                self.links.append(urldefrag(urljoin(self.base, href))[0])
        if tag in _SKIP:
            self._skip_depth += 1
        elif tag in _BLOCK:
            self.chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in _SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in _BLOCK:
            self.chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        elif not self._skip_depth:
            self.chunks.append(data)


def _tidy(chunks: list[str]) -> str:
    lines = (" ".join(line.split()) for line in "".join(chunks).split("\n"))
    return "\n".join(line for line in lines if line)


_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)
_MD_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(\s*<?([^)\s>]+)")
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_H1 = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.M)


def is_markdown(content_type: str | None) -> bool:
    return "text/markdown" in (content_type or "").lower()


def _extract_markdown(md: str, url: str) -> Page:
    """What a `text/markdown` response gives: front matter, headings, links.

    Sites that answer `Accept: text/markdown` hand back the page already
    reduced, so there is no markup to strip -- only the title to find and the
    links to resolve.
    """
    meta: dict[str, str] = {}
    body = md or ""
    front = _FRONT.match(body)
    if front:
        for line in front.group(1).splitlines():
            key, sep, val = line.partition(":")
            if sep and key.strip() and val.strip():
                meta.setdefault(key.strip().lower(), val.strip().strip("\"'"))
        body = body[front.end():]
    h1 = _H1.search(body)
    title = meta.get("title") or (h1.group(1) if h1 else "")
    seen: set[str] = set()
    links: list[str] = []
    for raw in _MD_LINK.findall(body):
        if raw.lower().startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        full = urldefrag(urljoin(url, raw))[0]
        if urlsplit(full).scheme in ("http", "https") and full not in seen:
            seen.add(full)
            links.append(full)
    text = "\n".join(
        line.strip() for line in _MD_IMAGE.sub("", body).splitlines() if line.strip())
    return Page(url=url, title=title, text=text, links=links, meta=meta)


def extract(html: str, url: str, content_type: str | None = None) -> Page:
    """Parse a body fetched from `url`. Never raises on malformed markup.

    Pass the response's `content_type` and a markdown body is read as markdown
    instead of being treated as a very plain HTML page.
    """
    if is_markdown(content_type):
        return _extract_markdown(html, url)
    reader = _Reader(url)
    try:
        reader.feed(html or "")
        reader.close()
    except Exception:
        # html.parser is forgiving, but a crawl must survive the one page that
        # is not. Keep whatever was read before it gave up.
        pass
    seen: set[str] = set()
    links = [u for u in reader.links if not (u in seen or seen.add(u))]
    return Page(
        url=url,
        title=" ".join("".join(reader.title_parts).split()),
        text=_tidy(reader.chunks),
        links=[u for u in links if urlsplit(u).scheme in ("http", "https")],
        canonical=reader.canonical,
        meta=reader.meta,
        json_ld=parse_json_ld(html),
    )


__all__ = ["Page", "extract", "is_markdown"]
