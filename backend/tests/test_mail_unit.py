"""Mail parsing, sanitising, URL signing and the image proxy, without a database."""

from __future__ import annotations

import uuid

import httpx
import pytest

from ailabox import keys
from ailabox.mail import proxy
from ailabox.mail.html import sanitize, text_to_html
from ailabox.sync.engine import email_row

ACCOUNT = uuid.UUID("00000000-0000-0000-0000-000000000001")


def test_email_row_maps_jmap_fields() -> None:
    row = email_row(
        {
            "id": "e1",
            "threadId": "t1",
            "blobId": "b1",
            "mailboxIds": {"a": True, "x": False},
            "keywords": {"$seen": True, "$Flagged": True, "custom": True},
            "messageId": ["m1@example.com"],
            "inReplyTo": ["m0@example.com"],
            "from": [{"name": "Ann", "email": "ann@example.com"}],
            "to": [{"name": None, "email": "bob@example.org"}],
            "subject": "Hello",
            "receivedAt": "2026-11-20T10:00:00Z",
            "sentAt": "2026-11-20T11:00:00+01:00",
            "size": 1234,
            "preview": "Hi Bob",
            "hasAttachment": True,
            "header:List-Id:asText": "Example list <list.example.com>",
        },
        ACCOUNT,
    )
    assert row["mailbox_ids"] == ["a"]
    assert row["is_seen"] and row["is_flagged"] and not row["is_draft"]
    assert row["keywords"] == ["$Flagged", "$seen", "custom"]
    assert row["to"] == [{"name": "", "email": "bob@example.org"}]
    assert row["cc"] == []
    assert row["list_id"] == "list.example.com"
    assert row["received_at"].isoformat() == "2026-11-20T10:00:00+00:00"
    assert row["message_id_header"] == "m1@example.com"


def test_email_row_defaults_thread_to_self() -> None:
    row = email_row({"id": "e2", "receivedAt": "2026-11-20T10:00:00Z"}, ACCOUNT)
    assert row["thread_jmap_id"] == "e2"
    assert row["subject"] == "" and row["from_"] == []


HOSTILE = """<html><head><title>t</title><style>a > b { background: url(https://t.example/x) }</style></head>
<body onload="x()"><script>alert(1)</script>
<p style="background:url('https://t.example/p.gif');color:red">Hi</p>
<img src="https://t.example/pixel.gif"><img src="cid:logo@x"><img src="data:image/svg+xml;base64,AA">
<a href="javascript:alert(1)">bad</a><a href="https://ok.example/">ok</a>
<form action="https://phish.example/"><input name="pw"></form><iframe src="https://x.example/"></iframe>
<svg onload="alert(1)"></svg><object data="x"></object><meta http-equiv="refresh" content="0;url=https://x">
</body></html>"""


def test_sanitize_removes_active_content() -> None:
    r = sanitize(HOSTILE, lambda cid: f"/inline/{cid}", None)
    low = r.html.lower()
    for bad in ("<script", "onload", "javascript:", "<form", "<input", "<iframe", "<svg",
                "<object", "<meta", "t.example", "<title"):  # fmt: skip
        assert bad not in low, bad
    assert 'src="/inline/logo@x"' in r.html
    assert "a > b" in r.html  # CSS in <style> survives unescaped
    assert 'href="https://ok.example/"' in r.html
    assert 'target="_blank"' in r.html and "noopener" in r.html
    assert r.remote_images == 1 and r.blocked_images == ["https://t.example/pixel.gif"]


def test_sanitize_proxies_remote_images_when_asked() -> None:
    r = sanitize(HOSTILE, lambda cid: None, lambda u: "/proxy?u=" + u)
    assert 'src="/proxy?u=https://t.example/pixel.gif"' in r.html
    assert "cid:" not in r.html


def test_text_to_html_escapes_and_links() -> None:
    out = text_to_html("<b>hi</b>\nsee https://example.com/a?b=1")
    assert "&lt;b&gt;" in out
    assert '<a href="https://example.com/a?b=1"' in out


def test_signing() -> None:
    keys._cache = b"test-key"
    sig = keys.sign("img", "acct", "https://x")
    assert keys.verify(sig, "img", "acct", "https://x")
    assert not keys.verify(sig, "img", "other", "https://x")


@pytest.mark.parametrize(
    "ip,public",
    [
        ("127.0.0.1", False),
        ("10.1.2.3", False),
        ("172.20.0.5", False),
        ("192.168.1.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("::1", False),
        ("fd00::1", False),
        ("::ffff:127.0.0.1", False),
        ("224.0.0.1", False),
        ("93.184.215.14", True),
        ("2606:4700::1111", True),
    ],
)
def test_proxy_address_policy(ip: str, public: bool) -> None:
    assert proxy._is_public(ip) is public


async def test_proxy_refuses_internal_and_non_images() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
        if request.url.path == "/html":
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<p>")
        if request.url.path == "/svg":
            return httpx.Response(200, headers={"content-type": "image/svg+xml"}, content=b"<svg/>")
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"PNG")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    public = "http://93.184.215.14"
    assert (await proxy.fetch_image(f"{public}/ok.png", client)).content == b"PNG"
    for path in ("/redirect", "/html", "/svg"):
        with pytest.raises(proxy.ProxyError):
            await proxy.fetch_image(public + path, client)
    for url in ("http://127.0.0.1/x.png", "http://[::1]/x.png", "file:///etc/passwd",
                "http://user:pw@93.184.215.14/x.png"):  # fmt: skip
        with pytest.raises(proxy.ProxyError):
            await proxy.fetch_image(url, client)
    await client.aclose()


def test_odd_dates_dont_stop_sync() -> None:
    from datetime import UTC, datetime

    from ailabox.sync.engine import _when

    assert _when("2026-01-02T03:04:05Z") == datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    # A malformed Date header can give impossible times; they roll over.
    assert _when("2009-07-14T12:60:00Z") == datetime(2009, 7, 14, 13, 0, tzinfo=UTC)
    assert _when("2009-07-14T23:59:60+02:00") == datetime(2009, 7, 14, 22, 0, tzinfo=UTC)
    assert _when("2009-02-30T10:00:00Z") is None  # no such day
    assert _when("garbage") is None
    assert _when(None) is None


def test_hostile_headers_are_stored_safely() -> None:
    import uuid

    from ailabox.sync.engine import MAX_ADDRESSES, MAX_IDS, email_row, email_rows

    account = uuid.uuid4()
    nasty = {
        "id": "e1",
        "subject": "Hi\x00there \ud800" + "x" * 5000,
        "from": [{"name": "Eve\x00", "email": "eve@example.com"}],
        "to": [{"name": "", "email": f"r{i}@example.com"} for i in range(5000)],
        "messageId": ["<a\x00b@example.com>"],
        "references": [f"<{i}@example.com>" for i in range(10_000)],
        "keywords": {"$seen": True, "odd\x00": True},
        "preview": "p" * 10_000,
        "size": "huge",
        "receivedAt": "2009-07-14T12:60:00Z",
    }
    row = email_row(nasty, account)
    for value in (row["subject"], row["from_"][0]["name"], row["message_id_header"]):
        assert "\x00" not in value
        value.encode("utf-8")  # no unpaired surrogates left
    assert row["subject"].startswith("Hithere ") and len(row["subject"]) == 2000
    assert len(row["to"]) == MAX_ADDRESSES and len(row["references"]) == MAX_IDS
    assert len(row["preview"]) == 512 and row["size"] == 0
    assert row["is_seen"] and row["received_at"].hour == 13

    # A message that can't be read at all is left out, and the rest still come through.
    rows = email_rows([{"subject": "no id"}, {"id": "e2", "subject": "fine"}], account)
    assert [r["jmap_id"] for r in rows] == ["e2"]
