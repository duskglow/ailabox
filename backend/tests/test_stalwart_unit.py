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
