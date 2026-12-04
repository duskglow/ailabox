"""Reading text in pictures (ailabox/risk/ocr.py). The invoice picture is invented."""

from __future__ import annotations

from pathlib import Path

import pytest

from ailabox.risk import checks, ocr
from ailabox.risk.score import combine

PICTURE = Path(__file__).parent / "fixtures" / "fake-invoice.png"


def attachment(name: str, kind: str, size: int = 50_000) -> dict[str, object]:
    return {"name": name, "type": kind, "size": size, "blobId": f"b-{name}"}


def test_which_pictures_are_read() -> None:
    pictures = [
        attachment("INVOICE.jpg", "image/jpeg"),
        attachment("spacer.gif", "image/gif", size=40),  # too small to hold text
        attachment("huge.png", "image/png", size=50 * 1024 * 1024),  # too big
        attachment("terms.pdf", "application/pdf"),
        *(attachment(f"p{i}.png", "image/png") for i in range(5)),
    ]
    chosen = ocr.wanted("", pictures)
    assert [a["name"] for a in chosen] == ["INVOICE.jpg", "p0.png", "p1.png"]
    # A message with text of its own is read the normal way.
    assert ocr.wanted("word " * 200, pictures) == []


@pytest.mark.skipif(not ocr.available(), reason="tesseract isn't installed")
async def test_reads_a_fake_invoice_and_the_checks_catch_it() -> None:
    text = await ocr.read_image(PICTURE.read_bytes(), "eng")
    assert "PayPal" in text and "555-0142" in text
    found = checks.commerce_findings("icloud.com", text, checks.Known.build([]), True, "US")
    assert {f.code for f in found} == {"freemail_commerce", "callback_scam"}
    assert combine([*found, checks.Finding("image_only", 20, "picture")]).level == "scam"


@pytest.mark.skipif(not ocr.available(), reason="tesseract isn't installed")
async def test_garbage_is_no_text_rather_than_an_error() -> None:
    assert (await ocr.read_image(b"\x89PNG\r\n\x1a\nnot really", "eng")).strip() == ""
