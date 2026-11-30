"""Similar-mail voting and one-click unsubscribe, without a server."""

from __future__ import annotations

import uuid

import httpx
import pytest

from ailabox.ai.classify import similar_mail_vote
from ailabox.mail import proxy

SHOP, TRAVEL, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def test_close_unanimous_neighbours_are_confident() -> None:
    votes = similar_mail_vote(
        [(0.2, [SHOP], "Order 1"), (0.25, [SHOP], "Order 2"), (0.28, [SHOP], "Order 3")],
        {SHOP, TRAVEL},
    )
    assert votes[SHOP][0] == pytest.approx(1.0)
    assert votes[SHOP][1] == "Order 1"


def test_split_votes_and_far_neighbours_lower_confidence() -> None:
    split = similar_mail_vote(
        [(0.2, [SHOP], "a"), (0.2, [TRAVEL], "b"), (0.2, [SHOP], "c")], {SHOP, TRAVEL}
    )
    assert split[SHOP][0] == pytest.approx(2 / 3, abs=0.01)
    assert split[TRAVEL][0] == pytest.approx(1 / 3, abs=0.01)
    far = similar_mail_vote([(0.45, [SHOP], "a"), (0.46, [SHOP], "b")], {SHOP})
    assert far[SHOP][0] < 0.3  # unanimous, but nothing is really close
    assert similar_mail_vote([(0.6, [SHOP], "a")], {SHOP}) == {}


def test_ineligible_labels_are_ignored_but_still_dilute() -> None:
    votes = similar_mail_vote([(0.2, [SHOP], "a"), (0.2, [OTHER], "b")], {SHOP})
    assert OTHER not in votes
    assert votes[SHOP][0] == pytest.approx(0.5)


async def test_one_click_unsubscribe_posts_and_checks_addresses() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/bounce":
            return httpx.Response(302, headers={"location": "https://127.0.0.1/admin"})
        return httpx.Response(200)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    public = "https://93.184.215.14"
    assert await proxy.one_click_unsubscribe(f"{public}/u?id=1", client) == 200
    assert seen[0].method == "POST" and seen[0].content == b"List-Unsubscribe=One-Click"
    with pytest.raises(proxy.ProxyError):
        await proxy.one_click_unsubscribe(f"{public}/bounce", client)  # redirect inward
    with pytest.raises(proxy.ProxyError):
        await proxy.one_click_unsubscribe("http://93.184.215.14/u", client)  # not https
    with pytest.raises(proxy.ProxyError):
        await proxy.one_click_unsubscribe("https://10.0.0.5/u", client)
    await client.aclose()


def test_no_reply_addresses() -> None:
    from ailabox.ai.classify import is_no_reply

    for a in [
        "noreply@x.example",
        "no-reply@notify.example",
        "no_reply@x.example",
        "donotreply@x.example",
        "do-not-reply@x.example",
        "no-reply-aws@x.example",
    ]:
        assert is_no_reply(a), a
    for a in ["jo@example.com", "nora.reply@example.com", "support@x.example"]:
        assert not is_no_reply(a), a


def test_what_never_needs_you() -> None:
    from ailabox.ai.classify import needs_you

    yes = {"kind": "account", "needs_reply": True, "needs_action": True}
    # A real account problem from a no-reply address: an action, not a reply.
    assert needs_you(yes, "no-reply@notify.example", None, None) == (False, True)
    assert needs_you(yes, "jo@example.com", None, None) == (True, True)
    # Marketing and surveys never need you, whatever the model says otherwise.
    for kind in ("marketing", "survey", "newsletter"):
        assert needs_you({**yes, "kind": kind}, "jo@example.com", None, None) == (False, False)
    # Nor do senders you've filed away, or that Senders says are marketing.
    assert needs_you(yes, "jo@example.com", None, "low") == (False, False)
    assert needs_you(yes, "jo@example.com", "marketing", None) == (False, False)
    assert needs_you(yes, "jo@example.com", "personal", "keep") == (True, True)
    # Nor does mail the scam checks doubt.
    assert needs_you(yes, "jo@example.com", None, None, "ok") == (True, True)
    for level in ("suspicious", "scam"):
        assert needs_you(yes, "jo@example.com", None, None, level) == (False, False)
