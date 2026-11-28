"""Relay helpers that need no servers: SPF merging and the sign-in check's errors."""

from __future__ import annotations

import socket

import pytest

from ailabox.mail import dns
from ailabox.mail.relay import RelayCheckError, check_relay


def _spf(value: str) -> dns.Record:
    return dns.Record(name="example.com", type="TXT", value=value, purpose="", need="required")


def test_add_spf_goes_before_all() -> None:
    records = [_spf("v=spf1 mx -all"), _spf("v=DMARC1; p=quarantine")]
    dns.add_spf(records, "include:spf.relay.example")
    assert records[0].value == "v=spf1 mx include:spf.relay.example -all"
    assert records[1].value == "v=DMARC1; p=quarantine"
    dns.add_spf(records, "include:spf.relay.example")  # already there
    assert records[0].value == "v=spf1 mx include:spf.relay.example -all"


def test_add_spf_without_all_and_without_relay() -> None:
    records = [_spf("v=spf1 mx")]
    dns.add_spf(records, "ip4:192.0.2.0/24")
    assert records[0].value == "v=spf1 mx ip4:192.0.2.0/24"
    dns.add_spf(records, "")
    assert records[0].value == "v=spf1 mx ip4:192.0.2.0/24"


async def test_check_unknown_host() -> None:
    with pytest.raises(RelayCheckError, match="Can't find"):
        await check_relay("relay.invalid", 587, False, "user", "pw")


async def test_check_nothing_listening() -> None:
    with socket.socket() as s:  # a port that was free a moment ago
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(RelayCheckError, match="Couldn't connect"):
        await check_relay("127.0.0.1", port, False, "user", "pw")
