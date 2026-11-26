"""Building outgoing messages, without a server."""

from __future__ import annotations

from neutron.mail.compose import Outgoing, Part, Recipient, email_object, html_to_text


def _msg(**kw: object) -> Outgoing:
    base: dict[str, object] = {
        "sender": Recipient("me@example.com", "Me"),
        "to": [Recipient("you@example.org")],
        "cc": [],
        "bcc": [],
        "subject": "Hi",
        "html": "<p>Hello</p>",
    }
    base.update(kw)
    return Outgoing(**base)  # type: ignore[arg-type]


def test_plain_alternative_only() -> None:
    e = email_object(_msg(), "drafts", draft=True)
    assert e["bodyStructure"]["type"] == "multipart/alternative"
    assert e["keywords"] == {"$seen": True, "$draft": True}
    assert "cc" not in e and "bcc" not in e
    assert e["bodyValues"]["text"]["value"] == "Hello\n"


def test_inline_images_and_files_nest_correctly() -> None:
    e = email_object(
        _msg(
            html='<p>x</p><img src="cid:a@x">',
            attachments=[
                Part("b1", "a.png", "image/png", "a@x"),
                Part("b2", "unused.png", "image/png", "zzz"),  # cid not referenced: a file
                Part("b3", "doc.pdf", "application/pdf"),
            ],
        ),
        "sent",
        draft=False,
    )
    mixed = e["bodyStructure"]
    assert mixed["type"] == "multipart/mixed"
    related = mixed["subParts"][0]
    assert related["type"] == "multipart/related"
    assert related["subParts"][0]["type"] == "multipart/alternative"
    assert related["subParts"][1]["cid"] == "a@x"
    assert [p["name"] for p in mixed["subParts"][1:]] == ["unused.png", "doc.pdf"]
    assert all(p["disposition"] == "attachment" for p in mixed["subParts"][1:])
    assert "$draft" not in e["keywords"]


def test_outgoing_html_is_cleaned() -> None:
    e = email_object(
        _msg(html='<p onclick="x()">a</p><script>y()</script><form></form>'), "d", True
    )
    html = e["bodyValues"]["html"]["value"]
    assert "onclick" not in html and "<script" not in html and "<form" not in html


def test_html_to_text_quotes_and_links() -> None:
    text = html_to_text(
        '<p>See <a href="https://x.example/a">the doc</a>.</p>'
        "<ul><li>one</li><li>two</li></ul>"
        "<blockquote><p>Lunch?</p><blockquote><p>older</p></blockquote></blockquote><p>Bye</p>"
    )
    assert "See the doc (https://x.example/a)." in text
    assert "- one\n- two" in text
    assert "> Lunch?" in text and "> > older" in text
    assert text.rstrip().endswith("Bye")


def test_html_to_text_skips_invisible_content() -> None:
    text = html_to_text(
        "<html><head><title>T</title><style>.a{color:red}</style></head>"
        "<body><script>x()</script><p>Visible</p></body></html>"
    )
    assert text.strip() == "Visible"
