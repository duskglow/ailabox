"""Importing: labelling a message whose id the mail server changed (it moved it to another
conversation), and remembering failures to try again. The mail server is faked."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from tests.test_stalwart_integration import PASSWORD

pytestmark = [pytest.mark.db]


class FakeJmap:
    def __init__(self, gone: set[str]) -> None:
        self.gone = gone
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call(self, method: str, args: dict[str, Any], using: Any = None) -> dict[str, Any]:
        self.calls.append((method, args))
        if method == "Email/set":
            ids = list(args["update"])
            return {
                "updated": {i: None for i in ids if i not in self.gone},
                "notUpdated": {i: {"type": "notFound"} for i in ids if i in self.gone},
            }
        if method == "Email/query":
            return {"ids": []}
        raise AssertionError(method)


async def test_labels_follow_changed_ids(app_client: AsyncClient) -> None:
    from ailabox.db import engine as db_engine
    from ailabox.db.models import Account, ImportJob, ImportSeen, Message
    from ailabox.importer.engine import Importer
    from ailabox.importer.folders import plan_folder
    from ailabox.importer.sources import Header

    r = await app_client.post(
        "/api/v1/setup/admin",
        json={"setup_token": "test-setup-token", "username": "admin", "password": PASSWORD},
    )
    assert r.status_code == 201
    sessions = db_engine.session_factory()
    async with sessions() as db:
        account = await db.scalar(select(Account))
        assert account is not None
        account.jmap_account_id = "acct"
        job = ImportJob(account_id=account.id, name="Invented", kind="imap", source={})
        db.add(job)
        # Imported earlier as "old-a"; the mail server has since renamed it "new-a".
        db.add(ImportSeen(account_id=account.id, key="mid:a@example.com", email_jmap_id="old-a"))
        db.add(ImportSeen(account_id=account.id, key="mid:b@example.com", email_jmap_id="old-b"))
        db.add(
            Message(
                id=uuid.uuid4(),
                account_id=account.id,
                jmap_id="new-a",
                thread_jmap_id="t",
                blob_id="b",
                mailbox_ids=["in"],
                keywords=[],
                subject="Invented",
                from_=[],
                to=[],
                cc=[],
                bcc=[],
                reply_to=[],
                received_at=datetime.now(UTC),
                message_id_header="a@example.com",
            )
        )
        await db.commit()
        account_id, job_id = account.id, job.id

    jmap = FakeJmap(gone={"old-a", "old-b"})
    importer = Importer(jmap, sessions, job_id)  # type: ignore[arg-type]
    importer.account_id, importer.jmap_account = account_id, "acct"
    headers = [
        Header(
            uid=7, flags=set(), received=None, size=100, message_id="<A@example.com>", deleted=False
        ),
        Header(
            uid=8, flags=set(), received=None, size=100, message_id="<b@example.com>", deleted=False
        ),
    ]
    async with sessions() as db:
        stats, failed = await importer._batch(
            db,
            None,
            plan_folder("Labels/Work", set(), "/"),
            headers,
            "work",
            None,  # type: ignore[arg-type]
        )
        await db.commit()
    # a: found again by its Message-ID and labelled; b: gone for good, kept for a retry.
    assert (stats["linked"], stats["failed"]) == (1, 1)
    assert failed == [8]
    assert [list(args["update"]) for m, args in jmap.calls if m == "Email/set"] == [
        ["old-a", "old-b"],
        ["new-a"],
    ]
    async with sessions() as db:
        seen = await db.get(ImportSeen, (account_id, "mid:a@example.com"))
        assert seen is not None and seen.email_jmap_id == "new-a"
        job_row = await db.get(ImportJob, job_id)
        assert job_row is not None and "notFound" in job_row.problems[-1]["error"]
        assert job_row.problems[-1]["uid"] == 8
