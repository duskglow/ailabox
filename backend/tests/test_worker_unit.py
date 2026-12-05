"""The worker stops syncing mailboxes that are gone or changed (ailabox/sync/worker.py)."""

from __future__ import annotations

import uuid

from ailabox.sync.worker import stale


def test_stale_accounts() -> None:
    kept, removed, relinked, new = (uuid.uuid4() for _ in range(4))
    running = {kept: "a", removed: "b", relinked: "c"}
    wanted = {kept: "a", relinked: "d", new: "e"}
    assert sorted(stale(running, wanted)) == sorted([removed, relinked])
    assert stale({}, wanted) == []
