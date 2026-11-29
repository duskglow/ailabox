"""Sanitise message HTML for display.

Defence in depth. This removes scripts, event handlers, forms, frames and anything
else active. The web app then renders the result in a sandboxed iframe without script
permission, under a Content-Security-Policy that only allows same-origin and ``data:``
images. Remote images are removed unless the reader asks for them; they then load
through Ailabox's image proxy, so senders never see the reader's address.
"""

from __future__ import annotations

import html as html_lib
import re
from collections.abc import Callable
from dataclasses import dataclass, field

import nh3

TAGS = {
    "a", "abbr", "address", "b", "bdi", "bdo", "big", "blockquote", "br", "caption",
    "center", "cite", "code", "col", "colgroup", "dd", "del", "details", "dfn", "div",
    "dl", "dt", "em", "figcaption", "figure", "font", "footer", "h1", "h2", "h3", "h4",
    "h5", "h6", "header", "hr", "i", "img", "ins", "kbd", "li", "mark", "ol", "p", "pre",
    "q", "rp", "rt", "ruby", "s", "samp", "section", "small", "span", "strike", "strong",
    "style", "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead",
    "time", "tr", "tt", "u", "ul", "var", "wbr", "article", "aside", "main", "nav",
}  # fmt: skip

GENERIC_ATTRIBUTES = {
    "align", "bgcolor", "border", "class", "color", "dir", "face", "height", "id", "lang",
    "size", "style", "title", "valign", "width",
}  # fmt: skip

TAG_ATTRIBUTES = {
    "a": {"href", "name"},
    "img": {"src", "alt"},
    "table": {"cellpadding", "cellspacing", "summary"},
    "td": {"colspan", "rowspan", "nowrap", "headers", "scope"},
    "th": {"colspan", "rowspan", "nowrap", "headers", "scope"},
    "col": {"span"},
    "colgroup": {"span"},
    "ol": {"start", "type", "reversed"},
    "li": {"value"},
    "time": {"datetime"},
    "font": {"size", "color", "face"},
}

URL_SCHEMES = {"http", "https", "mailto", "tel", "cid", "data"}

# url(...) inside CSS can fetch remote content. The page CSP blocks it anyway; removing it
# keeps "remote images are off" true for background images too.
# Mail is hostile input, so CSS is cleaned by scanning, in time proportional to its
# length; a pattern that backtracks could be made to run for hours.
_CSS_URL_OPEN = re.compile(r"url\s*\(", re.IGNORECASE)
_CSS_EXPRESSION = re.compile(r"expression\s*\(|@import|behavior\s*:", re.IGNORECASE)
MAX_CSS = 100_000  # characters of CSS kept per style attribute or block


@dataclass
class SanitizedHtml:
    html: str
    remote_images: int = 0
    blocked_images: list[str] = field(default_factory=list)


def _clean_css(value: str) -> str:
    """CSS without url(...) (except inline data: images) or script-like constructs."""
    value = value[:MAX_CSS]
    out: list[str] = []
    pos = 0
    while True:
        m = _CSS_URL_OPEN.search(value, pos)
        if m is None:
            out.append(value[pos:])
            break
        out.append(value[pos : m.start()])
        end = value.find(")", m.end())
        if end < 0:  # unterminated: drop the rest
            out.append("none")
            break
        inner = value[m.end() : end].strip().strip("'\"").strip()
        out.append(
            value[m.start() : end + 1] if inner.lower().startswith("data:image/") else "none"
        )
        pos = end + 1
    return _CSS_EXPRESSION.sub("", "".join(out))


def sanitize(
    raw: str,
    cid_url: Callable[[str], str | None],
    proxy_url: Callable[[str], str] | None,
) -> SanitizedHtml:
    """Clean ``raw`` HTML.

    ``cid_url`` maps a ``cid:`` reference to a same-origin URL (or None to drop it).
    ``proxy_url`` rewrites remote image URLs; when None, remote images are removed.
    """
    result = SanitizedHtml(html="")

    def attribute_filter(tag: str, attr: str, value: str) -> str | None:
        if attr == "style":
            return _clean_css(value)
        if tag == "img" and attr == "src":
            v = value.strip()
            low = v.lower()
            if low.startswith("cid:"):
                return cid_url(v[4:].strip("<>"))
            if low.startswith("data:"):
                return (
                    v
                    if low.startswith("data:image/") and not low.startswith("data:image/svg")
                    else None
                )
            if low.startswith(("http://", "https://", "//")):
                result.remote_images += 1
                if proxy_url is None:
                    result.blocked_images.append(v)
                    return None
                return proxy_url("https:" + v if v.startswith("//") else v)
            return None
        if tag == "a" and attr == "href":
            v = value.strip()
            if v.lower().startswith(("cid:", "data:")):
                return None
            return v
        return value

    cleaned = nh3.clean(
        raw,
        tags=TAGS,
        clean_content_tags={"script", "noscript", "template", "title", "head"},
        attributes={"*": GENERIC_ATTRIBUTES, **TAG_ATTRIBUTES},
        attribute_filter=attribute_filter,
        url_schemes=URL_SCHEMES,
        link_rel="noopener noreferrer nofollow",
        set_tag_attribute_values={"a": {"target": "_blank"}},
        strip_comments=True,
    )
    result.html = _clean_style_blocks(cleaned)
    return result


_STYLE_OPEN = re.compile(r"<style\b", re.IGNORECASE)


def _clean_style_blocks(text: str) -> str:
    # Scanned rather than matched with one pattern, so it stays linear on hostile input.
    lower = text.lower()
    out: list[str] = []
    pos = 0
    while True:
        m = _STYLE_OPEN.search(text, pos)
        if m is None:
            out.append(text[pos:])
            break
        tag_end = text.find(">", m.end())
        close = lower.find("</style>", tag_end + 1) if tag_end >= 0 else -1
        if close < 0:  # unterminated: keep what came before
            out.append(text[pos:])
            break
        out.append(text[pos : tag_end + 1])
        out.append(_clean_css(text[tag_end + 1 : close]))
        out.append(text[close : close + len("</style>")])
        pos = close + len("</style>")
    return "".join(out)


_URL_IN_TEXT = re.compile(r"(https?://[^\s<>\"']+)")


def text_to_html(text: str) -> str:
    """Render a plain-text body as HTML: escaped, with links, line breaks kept."""
    lines = []
    for line in text.splitlines():
        linked = _URL_IN_TEXT.sub(
            r'<a href="\1" target="_blank" rel="noopener noreferrer nofollow">\1</a>',
            html_lib.escape(line),
        )
        # Quoted lines from earlier messages are dimmed.
        lines.append(f'<span class="q">{linked}</span>' if line.startswith(">") else linked)
    return '<pre class="ailabox-text">' + "\n".join(lines) + "</pre>"
