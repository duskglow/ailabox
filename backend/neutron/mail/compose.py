"""Build outgoing messages as JMAP Email objects."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

import nh3

from neutron.mail.html import GENERIC_ATTRIBUTES, TAG_ATTRIBUTES, TAGS

# Outgoing HTML comes from our own composer, but it's cleaned anyway so a bug or a
# pasted page can't put scripts or forms into mail we send.
_OUT_URL_SCHEMES = {"http", "https", "mailto", "tel", "cid"}


def sanitize_outgoing(html: str) -> str:
    return nh3.clean(
        html,
        tags=TAGS - {"style"},
        attributes={"*": GENERIC_ATTRIBUTES, **TAG_ATTRIBUTES},
        url_schemes=_OUT_URL_SCHEMES,
        link_rel="noopener noreferrer",
        strip_comments=True,
    )


_QUOTE_IN = "\x00quote-in"
_QUOTE_OUT = "\x00quote-out"


class _TextExtractor(HTMLParser):
    BLOCK = frozenset(
        {"p", "div", "br", "li", "ul", "ol", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}
        | {"blockquote", "pre", "hr"}
    )

    HIDDEN = frozenset({"style", "script", "head", "title", "template", "noscript"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.hidden = 0  # inside <style>, <script>, ...: not visible text
        self.href: str | None = None
        self.link_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.HIDDEN:
            self.hidden += 1
            return
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag == "blockquote":
            self.out.append(f"{_QUOTE_IN}\n")
        elif tag == "li":
            self.out.append("- ")
        elif tag == "a":
            self.href = dict(attrs).get("href")
            self.link_text = []

    def handle_endtag(self, tag: str) -> None:
        if tag in self.HIDDEN:
            self.hidden = max(0, self.hidden - 1)
            return
        if tag == "blockquote":
            self.out.append(f"\n{_QUOTE_OUT}\n")
        if tag == "a" and self.href is not None:
            text = "".join(self.link_text).strip()
            if self.href.startswith(("http://", "https://")) and self.href != text:
                self.out.append(f" ({self.href})")
            self.href = None
        if tag in self.BLOCK and tag != "li":
            self.out.append("\n")
        elif tag in ("td", "th"):
            self.out.append(" ")  # keep table cells apart

    def handle_data(self, data: str) -> None:
        if self.hidden:
            return
        if self.href is not None:
            self.link_text.append(data)
        self.out.append(re.sub(r"\s+", " ", data))

    def text(self) -> str:
        depth = 0
        lines: list[str] = []
        for raw in "".join(self.out).split("\n"):
            line = raw.strip()
            if line == _QUOTE_IN:
                depth += 1
                continue
            if line == _QUOTE_OUT:
                while lines and lines[-1].strip("> ") == "":
                    lines.pop()  # no empty quoted lines at the end of a quote
                depth = max(0, depth - 1)
                lines.append("> " * depth)
                continue
            if line == "" and lines and lines[-1].strip("> ") == "":
                continue  # collapse runs of blank lines
            lines.append(("> " * depth + line).rstrip())
        return "\n".join(lines).strip() + "\n"


def html_to_text(html: str) -> str:
    """A readable plain-text alternative for an HTML body."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return parser.text()


@dataclass
class Recipient:
    email: str
    name: str = ""

    def jmap(self) -> dict[str, str]:
        return {"email": self.email, "name": self.name} if self.name else {"email": self.email}


@dataclass
class Part:
    blob_id: str
    name: str
    type: str
    cid: str | None = None  # set for inline images referenced from the HTML


@dataclass
class Outgoing:
    sender: Recipient
    to: list[Recipient]
    cc: list[Recipient]
    bcc: list[Recipient]
    subject: str
    html: str
    reply_to: list[Recipient] = field(default_factory=list)
    attachments: list[Part] = field(default_factory=list)
    in_reply_to: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    # Extra header fields, already folded (e.g. Autocrypt).
    headers: dict[str, str] = field(default_factory=dict)


def body_structure(msg: Outgoing) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (bodyStructure, bodyValues) for a JMAP Email/set create.

    Structure, from the outside in, using only the layers needed:
    multipart/mixed (file attachments) > multipart/related (inline images) >
    multipart/alternative (text/plain + text/html).
    """
    html = sanitize_outgoing(msg.html)
    values = {"text": {"value": html_to_text(html)}, "html": {"value": html}}
    body: dict[str, Any] = {
        "type": "multipart/alternative",
        "subParts": [
            {"partId": "text", "type": "text/plain"},
            {"partId": "html", "type": "text/html"},
        ],
    }
    referenced = set(re.findall(r'src="cid:([^"]+)"', html))
    inline = [a for a in msg.attachments if a.cid and a.cid in referenced]
    files = [a for a in msg.attachments if a not in inline]
    if inline:
        body = {
            "type": "multipart/related",
            "subParts": [body]
            + [
                {
                    "blobId": a.blob_id,
                    "type": a.type,
                    "name": a.name,
                    "disposition": "inline",
                    "cid": a.cid,
                }
                for a in inline
            ],
        }
    if files:
        body = {
            "type": "multipart/mixed",
            "subParts": [body]
            + [
                {"blobId": a.blob_id, "type": a.type, "name": a.name, "disposition": "attachment"}
                for a in files
            ],
        }
    return body, values


def email_object(msg: Outgoing, mailbox_id: str, draft: bool) -> dict[str, Any]:
    body, values = body_structure(msg)
    email: dict[str, Any] = {
        "mailboxIds": {mailbox_id: True},
        "keywords": {"$seen": True, **({"$draft": True} if draft else {})},
        "from": [msg.sender.jmap()],
        "to": [r.jmap() for r in msg.to],
        "subject": msg.subject,
        "bodyStructure": body,
        "bodyValues": values,
    }
    if msg.cc:
        email["cc"] = [r.jmap() for r in msg.cc]
    if msg.bcc:
        email["bcc"] = [r.jmap() for r in msg.bcc]
    if msg.reply_to:
        email["replyTo"] = [r.jmap() for r in msg.reply_to]
    if msg.in_reply_to:
        email["inReplyTo"] = msg.in_reply_to
    if msg.references:
        email["references"] = msg.references
    for name, value in msg.headers.items():
        email[f"header:{name}:asRaw"] = value
    return email
