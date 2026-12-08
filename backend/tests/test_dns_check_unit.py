"""Checking a domain's DNS records: comparison, hints, and the lookup path (no real DNS)."""

from __future__ import annotations

from typing import Any, ClassVar

import dns.resolver
import pytest

from ailabox.mail import dns as maildns
from ailabox.mail.dns import Record, _compare, _relative, check, hint


def _rec(name: str, rtype: str, value: str, **kw: Any) -> Record:
    return Record(name=name, type=rtype, value=value, purpose="", need="required", **kw)


def _checked(r: Record, found: list[str]) -> Record:
    r.found, r.status = found, _compare(r, found)
    return r


def test_relative_names() -> None:
    assert _relative("example.com", "example.com") == "@"
    assert _relative("_dmarc.example.com", "example.com") == "_dmarc"
    assert _relative("s1._domainkey.example.com", "example.com") == "s1._domainkey"
    assert _relative("mail.example.net", "example.com") == "mail.example.net"


def test_two_spf_records_are_wrong_even_if_one_matches() -> None:
    spf = _checked(
        _rec("example.com", "TXT", "v=spf1 mx -all"), ["v=spf1 mx -all", "v=spf1 a ~all"]
    )
    assert spf.status == "different"
    assert "more than one SPF" in hint(spf, "example.com")


def test_srv_target_ignores_case() -> None:
    srv = _rec("_imaps._tcp.example.com", "SRV", "0 1 993 mail.example.com")
    assert _compare(srv, ["0 1 993 Mail.Example.COM"]) == "ok"


def test_hints() -> None:
    d = "example.com"
    missing = _checked(_rec("_dmarc.example.com", "TXT", "v=DMARC1; p=reject"), [])
    assert missing.status == "missing"
    assert "named _dmarc" in hint(missing, d)
    apex = _checked(_rec("example.com", "MX", "10 mail.example.com"), [])
    assert "named @" in hint(apex, d)

    ok = _checked(_rec("example.com", "TXT", "v=spf1 mx -all"), ["v=spf1 mx -all"])
    assert ok.status == "ok" and hint(ok, d) == ""

    mx_extra = _checked(
        _rec("example.com", "MX", "10 mail.example.com"),
        ["10 mail.example.com", "20 backup.example.net"],
    )
    assert mx_extra.status == "ok"
    assert "backup.example.net" in hint(mx_extra, d)

    mx_other = _checked(_rec("example.com", "MX", "10 mail.example.com"), ["10 mx.example.net"])
    assert mx_other.status == "different" and "another server" in hint(mx_other, d)

    spf = _checked(
        _rec("example.com", "TXT", "v=spf1 mx -all"), ["v=spf1 include:x.example.net ~all"]
    )
    assert "include:" in hint(spf, d)
    dkim = _checked(_rec("s1._domainkey.example.com", "TXT", "v=DKIM1; p=AAA"), ["v=DKIM1; p=BBB"])
    assert dkim.status == "different" and "different key" in hint(dkim, d)
    dmarc = _checked(_rec("_dmarc.example.com", "TXT", "v=DMARC1; p=reject"), ["v=DMARC1; p=none"])
    assert dmarc.status == "different" and "DMARC" in hint(dmarc, d)
    cname = _checked(
        _rec("autoconfig.example.com", "CNAME", "mail.example.com"), ["other.example.net"]
    )
    assert "CNAME" in hint(cname, d)

    failed = _rec("example.com", "MX", "10 mail.example.com", status="error")
    assert "failed" in hint(failed, d)
    doubled = _rec(
        "_dmarc.example.com",
        "TXT",
        "v=DMARC1",
        status="missing",
        found_at="_dmarc.example.com.example.com",
    )
    assert "Enter the name as _dmarc" in hint(doubled, d)


class FakeAnswer(list[Any]):
    pass


class FakeTxt:
    def __init__(self, text: str) -> None:
        self.strings = [text.encode()]


class FakeMx:
    def __init__(self, preference: int, exchange: str) -> None:
        self.preference, self.exchange = preference, exchange


class FakeResolver:
    """Answers from a dict of (name, type) -> rdata list; anything else is NXDOMAIN."""

    zone: ClassVar[dict[tuple[str, str], list[Any]]] = {}

    async def resolve(self, name: str, rtype: str, lifetime: float) -> FakeAnswer:
        assert lifetime == maildns.LOOKUP_TIMEOUT
        if (name, rtype) == ("slow.example.com", "TXT"):
            raise dns.resolver.LifetimeTimeout(timeout=lifetime, errors=[])
        try:
            return FakeAnswer(self.zone[(name, rtype)])
        except KeyError:
            raise dns.resolver.NXDOMAIN from None


async def test_check_looks_up_each_record(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeResolver.zone = {
        ("example.com", "MX"): [FakeMx(10, "mail.example.com.")],
        ("example.com", "TXT"): [FakeTxt("v=spf1 mx -all"), FakeTxt("site-verification=x")],
        # Typed as the full name into a provider that adds the domain itself.
        ("_dmarc.example.com.example.com", "TXT"): [FakeTxt("v=DMARC1; p=reject")],
    }
    monkeypatch.setattr(maildns.dns.asyncresolver, "Resolver", FakeResolver)
    records = [
        _rec("example.com", "MX", "10 mail.example.com"),
        _rec("example.com", "TXT", "v=spf1 mx -all"),
        _rec("_dmarc.example.com", "TXT", "v=DMARC1; p=reject"),
        _rec("s1._domainkey.example.com", "TXT", "v=DKIM1; p=AAA"),
        _rec("slow.example.com", "TXT", "v=spf1 -all"),
    ]
    mx, spf, dmarc, dkim, slow = await check(records, "example.com")
    assert (mx.status, mx.found, mx.hint) == ("ok", ["10 mail.example.com"], "")
    assert spf.status == "ok"
    assert dmarc.status == "missing"
    assert dmarc.found_at == "_dmarc.example.com.example.com"
    assert "Enter the name as _dmarc" in dmarc.hint
    assert (dkim.status, dkim.found, dkim.found_at) == ("missing", [], "")
    assert "Add a TXT record named s1._domainkey" in dkim.hint
    assert "Add an MX record named @" in hint(
        _rec("example.com", "MX", "10 mail.example.com", status="missing"), "example.com"
    )
    assert slow.status == "error" and "LifetimeTimeout" in slow.found[0]
