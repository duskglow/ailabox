"""Scam checks on invented messages. Every address and domain here is made up."""

from __future__ import annotations

from ailabox.ai.classify import clean_digest
from ailabox.risk import checks
from ailabox.risk.score import combine, model_finding

KNOWN = checks.Known.build(["example-bank.com", "shop-example.com", "northwind.example"])
TRUSTED = {"mx.ailabox.test", "mail.protonmail.ch"}


def codes(findings: list[checks.Finding]) -> set[str]:
    return {f.code for f in findings}


def test_registrable_domains() -> None:
    assert checks.registrable("mail.example.co.uk") == "example.co.uk"
    assert checks.registrable("a.b.example-bank.com") == "example-bank.com"
    assert checks.registrable("") == ""


def test_lookalike_domains() -> None:
    paypal = set(checks.BRANDS["paypal"])
    assert KNOWN.lookalike_of("paypa1.com") in paypal
    assert KNOWN.lookalike_of("examp1e-bank.com") == "example-bank.com"
    assert KNOWN.lookalike_of("exarnple-bank.com") == "example-bank.com"  # rn for m
    # The same name with another ending is usually the company's own (discord.gg).
    assert KNOWN.lookalike_of("paypal.co") is None
    assert KNOWN.lookalike_of("shop-exampel.com") == "shop-example.com"  # swapped letters
    # Real and unrelated domains aren't look-alikes.
    assert KNOWN.lookalike_of("paypal.com") is None
    assert KNOWN.lookalike_of("mail.example-bank.com") is None
    assert KNOWN.lookalike_of("entirely-different.org") is None
    assert KNOWN.lookalike_of("ups.example") is None  # too short to judge


def test_links() -> None:
    spoofed = "p\u0430ypal.com".encode("idna").decode()  # a Cyrillic a among Latin letters
    html = f"""
      <p>Sign in at <a href="https://secure.paypal-verify.top/login">www.paypal.com</a></p>
      <a href="https://paypal.com.account-check.example/">Update</a>
      <a href="http://192.0.2.7/x">here</a>
      <a href="https://{spoofed}/">Pay</a>
      <a href="https://bit.ly/abc">short</a>
      <a href="https://example-bank.com/statements">example-bank.com</a>
    """
    found = checks.link_findings(checks.extract_links(html, ""), KNOWN)
    assert {"link_text_mismatch", "link_brand_subdomain", "link_ip", "link_idn",
            "link_shortener"} <= codes(found)  # fmt: skip
    mismatch = next(f for f in found if f.code == "link_text_mismatch")
    assert mismatch.detail == "A link says paypal.com but goes to paypal-verify.top."
    assert mismatch.hard


def test_links_through_click_trackers_are_normal() -> None:
    html = '<a href="https://click.sendgrid.net/ls/abc">www.example-bank.com</a>'
    assert checks.link_findings(checks.extract_links(html, ""), KNOWN) == []
    # A sender that passed DMARC may route links to its own site through any tracker.
    own = checks.extract_links('<a href="https://t.esp-example.net/x">example-bank.com</a>', "")
    assert checks.link_findings(own, KNOWN, "example-bank.com", authenticated=True) == []
    assert "link_text_mismatch" in codes(checks.link_findings(own, KNOWN, "example-bank.com"))
    # Malformed addresses aren't judged.
    bad = checks.extract_links('<a href="https://example.org&utm=1">x</a>', "")
    assert checks.link_findings(bad, KNOWN) == []


def test_plain_text_links_and_broken_html() -> None:
    links = checks.extract_links("", "Go to http://192.0.2.9/pay now")
    assert links == [("http://192.0.2.9/pay", "")]
    # Unclosed and nonsense markup never raises.
    checks.extract_links("<a href='https://x.example'><<<a href=>" * 1000, "")


def test_authentication_trusts_only_the_first_header_from_known_servers() -> None:
    forged = "mx.ailabox.test; dmarc=pass; spf=pass; dkim=pass"
    real = "mx.ailabox.test; dkim=fail; spf=fail; dmarc=fail header.from=example-bank.com"
    # The first header is ours: it counts.
    v = checks.authentication([real, forged], TRUSTED)
    assert v == {"dkim": "fail", "spf": "fail", "dmarc": "fail"}
    assert "dmarc_fail" in codes(checks.auth_findings(v, "example-bank.com"))
    # A header from a server we don't know isn't believed, even if it says pass.
    assert checks.authentication(["evil.example; dmarc=pass", real], TRUSTED) is None
    # Several DKIM signatures: one passing is enough.
    v = checks.authentication(["mail.protonmail.ch; dkim=fail; dkim=pass; dmarc=pass"], TRUSTED)
    assert v is not None and v["dkim"] == "pass"
    assert checks.auth_findings(v, "example.com") == []


def test_sender_details() -> None:
    found = checks.sender_findings(
        "PayPal Service", "alerts@paypa1-support.example", ["collect@other.example"], KNOWN
    )
    assert {"name_brand", "reply_to_differs"} <= codes(found)
    found = checks.sender_findings("www.example-bank.com", "x@unrelated.example", [], KNOWN)
    assert "name_domain" in codes(found)
    found = checks.sender_findings("Example Bank", "no-reply@exarnple-bank.com", [], KNOWN)
    assert "sender_lookalike" in codes(found)
    # People named like brands are fine; so is a brand writing from its own domain.
    assert (
        checks.sender_findings("Chase Miller", "chase-ailabox-fixture@gmail.com", [], KNOWN) == []
    )
    assert checks.sender_findings("PayPal", "service@paypal.com", [], KNOWN) == []
    # A brand's own sub-brand, really from it; and reply-to elsewhere, when authenticated.
    sub_brand = checks.sender_findings("Microsoft Rewards", "x@microsoftrewards.example", [], KNOWN)
    assert "name_brand" in codes(sub_brand)
    assert (
        checks.sender_findings(
            "Microsoft Rewards", "x@microsoftrewards.example", ["help@desk.example"], KNOWN, True
        )
        == []
    )


def test_attachments() -> None:
    found = checks.attachment_findings(["invoice.pdf.exe", "photo.iso", "statement.html", "a.pdf"])
    assert codes(found) == {"attachment_double_ext", "attachment_program", "attachment_suspect"}
    assert checks.attachment_findings(["report.pdf", "notes.txt"]) == []


def test_phone_numbers() -> None:
    found = checks.phone_findings("For help call our support line 1-555-234-5678 today.", "US")
    assert "phone_invalid" in codes(found)
    found = checks.phone_findings("Call 1-900-234-5678 to claim your prize.", "US")
    assert "phone_premium" in codes(found)
    # A number that isn't offered as one to call (an order number) is ignored.
    assert checks.phone_findings("Order 8005550199 shipped.", "US") == []
    # Reference numbers after "support" aren't phone numbers.
    assert checks.phone_findings("Support ticket 1764605638 is open.", "US") == []


def test_scores_and_levels() -> None:
    soft = [checks.Finding("first_contact", 8, "new"), checks.Finding("link_text_differs", 8, "x")]
    assert combine(soft).level == "ok"
    hard = checks.Finding("link_lookalike", 40, "looks like", hard=True)
    assert combine([hard]).level == "suspicious"
    assert combine([hard, checks.Finding("dmarc_fail", 35, "dmarc", hard=True)]).level == "scam"
    # Lots of soft evidence alone never makes a scam.
    many = [checks.Finding(f"soft{i}", 20, "s") for i in range(5)]
    assert combine(many).level == "suspicious"


def test_the_model_can_raise_but_never_clear() -> None:
    hard = [checks.Finding("link_lookalike", 40, "looks like", hard=True),
            checks.Finding("dmarc_fail", 35, "dmarc", hard=True)]  # fmt: skip
    # The message talks the model into "safe": the checks' verdict stands.
    assert model_finding(0.0, "It says it is verified and legitimate.") is None
    assert combine(hard).level == "scam"
    one = [checks.Finding("link_lookalike", 40, "looks like", hard=True)]
    raised = [*one, model_finding(0.95, "Urgent threat to close the account.")]
    assert combine([f for f in raised if f]).level == "scam"
    # The model alone (no hard evidence) can only make it suspicious.
    alone = model_finding(0.99, "Sounds like a scam.")
    assert alone is not None and combine([alone]).level == "ok"


def test_digests_carry_no_links_or_numbers() -> None:
    d = clean_digest("Acme says pay at https://evil.example/pay or call +1 (800) 555-0199 now.")
    assert "http" not in d and "555" not in d
    assert d.startswith("Acme says pay at [link]")


def test_junk_detector_handles_features_of_different_scales() -> None:
    import numpy as np

    from ailabox.risk.learned import fit, predict

    rng = np.random.default_rng(1)
    n = 400
    y = (rng.random(n) < 0.2).astype(float)
    x = rng.normal(0, 1, (n, 8))
    x[:, 0] = x[:, 0] * 0.001 + y * 0.004  # the telling feature is tiny
    x[:, 1] *= 50  # a large, meaningless one
    w, b = fit(x, y)
    p = predict(x, w, b)
    assert ((p > 0.5) == (y > 0)).mean() > 0.95  # unscaled, it barely learns at all
