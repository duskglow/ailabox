"""Unit tests: DNS zone parsing and comparison, alias names."""

from __future__ import annotations

from neutron.api.v1.addresses import LOCAL_RE, random_local_part
from neutron.mail.dns import Record, _compare, parse_zone, placeholder_host

ZONE = """v1-ed25519-20261126._domainkey.example.test. IN TXT "v=DKIM1; k=ed25519; h=sha256; p=AbC="
v1-rsa-20261126._domainkey.example.test. IN TXT (
    "v=DKIM1; k=rsa; h=sha256; p=MIIBIjAN"
    "BgkqhkiG9w0B"
)
example.test. IN TXT "v=spf1 mx -all"
example.test. IN MX 10 mail.example.test.
_dmarc.example.test. IN TXT "v=DMARC1; p=reject; rua=mailto:postmaster@example.test"
_imaps._tcp.example.test. IN SRV 0 1 993 mail.example.test.
mta-sts.example.test. IN CNAME mail.example.test.
_smtp._tls.example.test. IN TXT "v=TLSRPTv1; rua=mailto:postmaster@example.test"
"""


def test_parse_zone() -> None:
    records = parse_zone(ZONE)
    by = {(r.name, r.type): r for r in records}
    rsa = by[("v1-rsa-20261126._domainkey.example.test", "TXT")]
    assert rsa.value == "v=DKIM1; k=rsa; h=sha256; p=MIIBIjANBgkqhkiG9w0B"
    assert rsa.need == "required"
    assert by[("example.test", "MX")].value == "10 mail.example.test"
    assert by[("example.test", "TXT")].purpose.startswith("SPF")
    assert by[("_dmarc.example.test", "TXT")].need == "required"
    assert by[("mta-sts.example.test", "CNAME")].need == "recommended"
    assert by[("_smtp._tls.example.test", "TXT")].need == "recommended"
    assert by[("_imaps._tcp.example.test", "SRV")].need == "optional"
    assert [r.need for r in records] == sorted(
        (r.need for r in records), key=["required", "recommended", "optional"].index
    )
    assert not placeholder_host(records)
    assert placeholder_host(parse_zone("example.test. IN MX 10 9cf079439700.\n"))


def _rec(name: str, rtype: str, value: str) -> Record:
    return Record(name=name, type=rtype, value=value, purpose="", need="required")


def test_compare() -> None:
    spf = _rec("example.test", "TXT", "v=spf1 mx -all")
    assert _compare(spf, ["v=spf1 mx -all"]) == "ok"
    assert _compare(spf, ["v=spf1 include:other.example ~all", "google-site=x"]) == "different"
    assert _compare(spf, ["google-site=x"]) == "missing"
    assert _compare(spf, []) == "missing"
    dkim = _rec("s._domainkey.example.test", "TXT", "v=DKIM1; k=rsa; p=ABC")
    assert _compare(dkim, ["v=DKIM1;k=rsa;p=ABC"]) == "ok"
    assert _compare(dkim, ["v=DKIM1; p=ABC"]) == "ok", "same key, different tags"
    assert _compare(dkim, ["v=DKIM1; k=rsa; p=XYZ"]) == "different"
    mx = _rec("example.test", "MX", "10 mail.example.test")
    assert _compare(mx, ["20 Mail.Example.Test"]) == "ok"
    assert _compare(mx, ["10 other.example"]) == "different"
    srv = _rec("_imaps._tcp.example.test", "SRV", "0 1 993 mail.example.test")
    assert _compare(srv, ["5 0 993 mail.example.test"]) == "ok"
    assert _compare(srv, ["0 1 143 mail.example.test"]) == "different"
    cname = _rec("mta-sts.example.test", "CNAME", "mail.example.test")
    assert _compare(cname, ["mail.example.test"]) == "ok"


def test_random_local_part() -> None:
    a = random_local_part("Acme Shop, Inc.")
    assert a.startswith("acme-shop-inc.") and LOCAL_RE.match(a)
    b = random_local_part(None)
    assert len(b) == 10 and LOCAL_RE.match(b)
    assert random_local_part("!!!") != random_local_part("!!!")
    assert not LOCAL_RE.match("a+b") and not LOCAL_RE.match(".a") and not LOCAL_RE.match("a.")
