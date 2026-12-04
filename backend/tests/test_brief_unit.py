"""Checking the model's Today summary before it's shown. No database."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from ailabox.brief import Item, validate


def item(n: int) -> Item:
    return Item(
        id=uuid.UUID(int=n), thread_id=f"t{n}", subject="Subject", from_name="Sender",
        from_email="sender@example.org", received_at=datetime(2026, 3, 1, tzinfo=UTC),
        digest="A note.", note=None, tags=[], flagged=False, seen=False, risk_level="ok",
        risk_reasons=[],
    )  # fmt: skip


def text(paragraphs: list[dict]) -> list[list[str]]:  # type: ignore[type-arg]
    return [[s["text"] for s in p["sentences"]] for p in paragraphs]


def test_note_numbers_are_taken_out_of_the_text() -> None:
    numbered = [item(n) for n in range(1, 6)]
    answer = {"paragraphs": [{"sentences": [
        {"text": "Example Power wants the bill paid by Friday (ref 3).", "refs": [3]},
        {"text": "Jo asks about dinner (refs 1, 2) and Al writes too [4].", "refs": [1, 2, 4]},
        {"text": "Bo sends photos (notes 2 and 5), and more.", "refs": [2, 5]},
        {"text": "Train delayed by (about) 20 minutes.", "refs": [1]},
        {"text": "Acme offers in message 5 a 60% discount.", "refs": [5]},
        {"text": "Example Cloud declines access in messages 2 and 4 (message 3).",
         "refs": [2, 3, 4]},
        {"text": "Bo shares a message 2 days late.", "refs": [2]},
    ]}]}  # fmt: skip
    assert text(validate(answer, numbered)) == [[
        "Example Power wants the bill paid by Friday.",
        "Jo asks about dinner and Al writes too.",
        "Bo sends photos, and more.",
        "Train delayed by (about) 20 minutes.",
        "Acme offers a 60% discount.",
        "Example Cloud declines access.",
        "Bo shares a message 2 days late.",
    ]]  # fmt: skip
    # The references themselves still come from refs.
    assert validate(answer, numbered)[0]["sentences"][0]["refs"] == [
        {"id": str(uuid.UUID(int=3)), "thread_id": "t3"}
    ]


def test_still_waiting_needs_mail_from_earlier_days() -> None:
    numbered = [item(1), item(2)]
    answer = {"paragraphs": [
        {"sentences": [{"text": "Jo asks about dinner.", "refs": [1]}]},
        {"sentences": [{"text": "Still waiting on you: Jo's dinner question.", "refs": [1]}]},
    ]}  # fmt: skip
    # Nothing carried over from earlier days: the paragraph only repeats today's mail.
    assert text(validate(answer, numbered)) == [["Jo asks about dinner."]]
    # One note carried over: the paragraph stays.
    assert len(validate(answer, numbered, carried=1)) == 2
