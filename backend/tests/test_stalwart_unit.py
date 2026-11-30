"""Stalwart administration helpers, with the server replaced by a small fake."""

from __future__ import annotations

from typing import Any

import pytest

from ailabox import stalwart
from ailabox.jmap.client import JmapError


class FakeServer:
    """Just enough of x:SystemSettings, x:Domain and x:DkimSignature."""

    def __init__(self, default: str | None, domains: dict[str, str]) -> None:
        self.settings: dict[str, Any] = {"defaultHostname": "", "defaultDomainId": default}
        self.domains = domains  # id -> name
        self.updates: list[dict[str, Any]] = []
        self.reloads = 0

    async def setting(self, jmap: object, name: str) -> Any:
        return self.settings.get(name)

    async def get_all(self, jmap: object, obj: str, properties: list[str] | None = None) -> Any:
        if obj == "Domain":
            return [{"id": i, "name": n} for i, n in self.domains.items()]
        return []

    async def set(self, jmap: object, obj: str, args: dict[str, Any]) -> dict[str, Any]:
        if obj == "SystemSettings":
            patch = args["update"]["singleton"]
            merged = {**self.settings, **patch}
            if merged["defaultDomainId"] not in self.domains:
                raise JmapError("validationFailed", "", "x:SystemSettings/set")
            self.settings = merged
            self.updates.append(patch)
        elif obj == "Action":
            self.reloads += 1
        elif obj == "Domain":
            for i in args.get("destroy", []):
                del self.domains[i]
        return {}


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    fake = FakeServer(default="gone", domains={"a": "a.example", "b": "b.example"})
    monkeypatch.setattr(stalwart, "_system_setting", fake.setting)
    monkeypatch.setattr(stalwart, "_get_all", fake.get_all)
    monkeypatch.setattr(stalwart, "_set", fake.set)
    return fake


async def test_hostname_repairs_a_missing_default_domain(server: FakeServer) -> None:
    await stalwart.set_server_hostname(None, "mx.a.example", default_domain_id="b")  # type: ignore[arg-type]
    assert server.settings == {"defaultHostname": "mx.a.example", "defaultDomainId": "b"}
    assert server.reloads == 1  # so the running server uses the name
    # A valid default is left alone.
    await stalwart.set_server_hostname(None, "mx.b.example")  # type: ignore[arg-type]
    assert server.updates[-1] == {"defaultHostname": "mx.b.example"}


async def test_hostname_without_any_domain(server: FakeServer) -> None:
    server.domains.clear()
    with pytest.raises(JmapError) as e:
        await stalwart.set_server_hostname(None, "mx.example.com")  # type: ignore[arg-type]
    assert e.value.type == "noDomain"


async def test_deleting_the_default_domain_moves_the_default(server: FakeServer) -> None:
    server.settings["defaultDomainId"] = "a"
    await stalwart.delete_domain(None, "a")  # type: ignore[arg-type]
    assert server.domains == {"b": "b.example"}
    assert server.settings["defaultDomainId"] == "b"
    await stalwart.delete_domain(None, "b")  # type: ignore[arg-type]
    assert server.domains == {}


class FakeCertServer:
    """Just enough of x:DnsServer, x:AcmeProvider, x:Domain and x:Certificate."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, dict[str, Any]]] = {
            "Domain": {"d1": {"id": "d1", "name": "example.org",
                             "certificateManagement": {"@type": "Manual"}}},
            "DnsServer": {}, "AcmeProvider": {}, "Task": {},
            "Certificate": {"c1": {"id": "c1", "subjectAlternativeNames": ["*.example.org", "example.org"],
                                   "issuer": "Test CA", "notValidAfter": "2027-01-01T00:00:00Z"},
                            "c2": {"id": "c2", "subjectAlternativeNames": ["other.example"]}},
        }  # fmt: skip
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def get_all(self, jmap: object, obj: str, properties: list[str] | None = None) -> Any:
        return list(self.objects[obj].values())

    async def set(self, jmap: object, obj: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((obj, args))
        created = {}
        for key, value in (args.get("create") or {}).items():
            new_id = f"{obj}-{len(self.objects[obj]) + 1}"
            self.objects[obj][new_id] = {"id": new_id, **value}
            created[key] = {"id": new_id}
        for oid, patch in (args.get("update") or {}).items():
            self.objects[obj][oid].update(patch)
        return {"created": created}


async def test_certificates_touch_nothing_but_the_challenge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeCertServer()
    monkeypatch.setattr(stalwart, "_get_all", fake.get_all)
    monkeypatch.setattr(stalwart, "_set", fake.set)
    status = await stalwart.certificate_status(None, "d1")  # type: ignore[arg-type]
    assert not status.automatic and not status.has_token
    assert [c.names for c in status.certificates] == [["*.example.org", "example.org"]]
    with pytest.raises(JmapError):  # no token yet
        await stalwart.enable_certificates(None, "d1", None, "me@example.org")  # type: ignore[arg-type]

    await stalwart.enable_certificates(None, "d1", "token-1", "me@example.org")  # type: ignore[arg-type]
    domain = fake.objects["Domain"]["d1"]
    published = {k for k, on in domain["dnsManagement"]["publishRecords"].items() if on}
    assert published == {"tlsRpt"}  # never MX, SPF, DMARC...
    assert domain["certificateManagement"]["@type"] == "Automatic"
    (provider,) = fake.objects["AcmeProvider"].values()
    assert provider["challengeType"] == "Dns01" and provider["contact"] == {"me@example.org": True}
    assert "staging" not in provider["directory"]
    # Again, keeping the saved token: nothing new is created.
    await stalwart.enable_certificates(None, "d1", None, "me@example.org")  # type: ignore[arg-type]
    assert len(fake.objects["DnsServer"]) == 1 and len(fake.objects["AcmeProvider"]) == 1
    status = await stalwart.certificate_status(None, "d1")  # type: ignore[arg-type]
    assert status.automatic and status.has_token

    # A failed order is reported, with a hint for the usual token mistake.
    fake.objects["Task"]["t1"] = {"id": "t1", "@type": "AcmeRenewal", "domainId": "d1",
                                   "status": {"@type": "Retry", "due": "2026-01-01T00:05:00Z",
                                              "failureReason": "Invalid format for Authorization header"}}  # fmt: skip
    status = await stalwart.certificate_status(None, "d1")  # type: ignore[arg-type]
    assert status.problem is not None and "API Token" in status.problem
    assert status.next_try == "2026-01-01T00:05:00Z"

    await stalwart.disable_certificates(None, "d1")  # type: ignore[arg-type]
    assert fake.objects["Domain"]["d1"]["certificateManagement"] == {"@type": "Manual"}
