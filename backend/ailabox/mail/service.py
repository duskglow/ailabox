"""Mail operations that go through Stalwart: reading bodies and changing messages."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ailabox import keys
from ailabox.db.models import Mailbox, Message
from ailabox.jmap.client import JmapClient, JmapError
from ailabox.mail.html import sanitize, text_to_html
from ailabox.sync.engine import EMAIL_PROPERTIES, AccountSync, email_rows

MAX_BODY_BYTES = 4 * 1024 * 1024
ACTION_CHUNK = 250  # messages per JMAP request

Action = Literal[
    "read", "unread", "flag", "unflag", "archive", "inbox", "trash", "spam", "not_spam",
    "add_label", "remove_label", "move",
]  # fmt: skip
# Moves used by snooze (ailabox/mail/later.py) and by the scam checks for mail from your
# own systems (ailabox/risk/scorer.py); not offered by the actions endpoint.
InternalAction = Literal["snooze", "unsnooze", "out_of_junk"]

# Folders Ailabox creates when they're first needed: role -> name.
CREATABLE = {"archive": "Archive", "snoozed": "Snoozed", "scheduled": "Scheduled"}


class MailError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Attachment:
    blob_id: str
    name: str
    type: str
    size: int
    cid: str | None
    inline: bool


@dataclass
class MessageBody:
    html: str
    has_html: bool
    remote_images: int
    attachments: list[Attachment]
    headers: dict[str, str]
    has_invitation: bool = False  # a calendar part (text/calendar or .ics)
    protected: bool = False  # looks signed or encrypted (OpenPGP); see ailabox/pgp/reading


def blob_url(message_id: uuid.UUID, blob_id: str, name: str, download: bool = False) -> str:
    url = f"/api/v1/messages/{message_id}/blobs/{quote(blob_id, safe='')}?name={quote(name)}"
    return url + ("&download=1" if download else "")


def proxy_url(account_id: uuid.UUID, url: str) -> str:
    sig = keys.sign("img", str(account_id), url)
    return f"/api/v1/proxy/image?u={quote(url, safe='')}&s={sig}"


async def fetch_body(
    jmap: JmapClient, message: Message, jmap_account_id: str, load_remote: bool
) -> MessageBody:
    result = await jmap.call(
        "Email/get",
        {
            "accountId": jmap_account_id,
            "ids": [message.jmap_id],
            "properties": [
                "htmlBody",
                "textBody",
                "attachments",
                "bodyValues",
                "headers",
                "bodyStructure",
            ],
            "bodyProperties": [
                "partId",
                "blobId",
                "size",
                "name",
                "type",
                "charset",
                "disposition",
                "cid",
                "subParts",
            ],
            "fetchHTMLBodyValues": True,
            "maxBodyValueBytes": MAX_BODY_BYTES,
        },
    )
    if not result.get("list"):
        raise MailError("Message no longer exists.", 404)
    email = result["list"][0]
    values: dict[str, Any] = email.get("bodyValues") or {}

    attachments = [
        Attachment(
            blob_id=a["blobId"],
            name=a.get("name") or "attachment",
            type=a.get("type") or "application/octet-stream",
            size=int(a.get("size") or 0),
            cid=(a.get("cid") or "").strip("<>") or None,
            inline=(a.get("disposition") or "").lower() == "inline",
        )
        for a in email.get("attachments") or []
        if a.get("blobId")
    ]
    by_cid = {a.cid: a for a in attachments if a.cid}

    def cid_url(cid: str) -> str | None:
        a = by_cid.get(cid)
        return blob_url(message.id, a.blob_id, a.name) if a else None

    html_parts = email.get("htmlBody") or []
    has_html = any((p.get("type") or "").lower() == "text/html" for p in html_parts)
    parts = html_parts if has_html else (email.get("textBody") or [])
    chunks: list[str] = []
    for p in parts:
        part_id = p.get("partId")
        ptype = (p.get("type") or "").lower()
        if part_id and part_id in values:
            body = values[part_id].get("value") or ""
            chunks.append(body if ptype == "text/html" else text_to_html(body))
        elif ptype.startswith("image/") and p.get("blobId"):
            chunks.append(f'<img src="cid:{(p.get("cid") or "").strip("<>")}">')

    proxy = (lambda u: proxy_url(message.account_id, u)) if load_remote else None
    # Off the event loop: a large or hostile message mustn't hold up other requests.
    clean = await asyncio.to_thread(sanitize, "\n".join(chunks), cid_url, proxy)

    wanted = {"list-unsubscribe", "list-unsubscribe-post", "authentication-results"}
    headers = {
        h["name"].lower(): h.get("value", "").strip()
        for h in email.get("headers") or []
        if h.get("name", "").lower() in wanted
    }
    referenced = set(by_cid) if has_html else set()
    return MessageBody(
        html=clean.html,
        has_html=has_html,
        remote_images=clean.remote_images,
        attachments=[a for a in attachments if not (a.cid and a.cid in referenced)],
        headers=headers,
        has_invitation=_has_calendar(email.get("bodyStructure")),
        protected=looks_protected(email),
    )


def looks_protected(email: dict[str, Any]) -> bool:
    """From Email/get bodyStructure and bodyValues: worth checking for OpenPGP?"""
    top = ((email.get("bodyStructure") or {}).get("type") or "").lower()
    if top in (
        "multipart/encrypted",
        "multipart/signed",
        "application/pkcs7-mime",
        "application/x-pkcs7-mime",
    ):
        return True
    values = email.get("bodyValues") or {}
    return any("-----BEGIN PGP " in str(v.get("value") or "") for v in values.values())


def _has_calendar(part: dict[str, Any] | None) -> bool:
    if not part:
        return False
    ctype = (part.get("type") or "").lower()
    if ctype in ("text/calendar", "application/ics") or (part.get("name") or "").lower().endswith(
        ".ics"
    ):
        return True
    return any(_has_calendar(p) for p in part.get("subParts") or [])


async def message_blob_ids(jmap: JmapClient, message: Message, jmap_account_id: str) -> set[str]:
    """Blob ids that belong to this message (its parts and attachments)."""
    result = await jmap.call(
        "Email/get",
        {
            "accountId": jmap_account_id,
            "ids": [message.jmap_id],
            "properties": ["blobId", "attachments", "htmlBody", "textBody"],
        },
    )
    if not result.get("list"):
        return set()
    email = result["list"][0]
    ids = {email.get("blobId", "")}
    for key in ("attachments", "htmlBody", "textBody"):
        ids.update(p.get("blobId", "") for p in email.get(key) or [])
    ids.discard("")
    return ids


# --- actions ---------------------------------------------------------------------------


async def role_mailbox(
    db: AsyncSession, jmap: JmapClient, account_id: uuid.UUID, jmap_account_id: str, role: str
) -> str:
    """The JMAP id of the mailbox with this role. Creates Archive, Snoozed or Scheduled."""
    jmap_id = await db.scalar(
        select(Mailbox.jmap_id).where(Mailbox.account_id == account_id, Mailbox.role == role)
    )
    if jmap_id:
        return jmap_id
    name = CREATABLE.get(role)
    if name is None:
        raise MailError(f"This mailbox has no {role} folder.", 409)
    created = await jmap.call(
        "Mailbox/set",
        {"accountId": jmap_account_id, "create": {"a": {"name": name, "role": role}}},
    )
    made = (created.get("created") or {}).get("a")
    if not made:
        problem = (created.get("notCreated") or {}).get("a") or {}
        raise MailError(
            f"Could not create the {name} folder: {problem.get('description') or problem}", 502
        )
    # Record it now so later lookups in this request find it; sync fills in the rest.
    db.add(Mailbox(account_id=account_id, jmap_id=made["id"], name=name, role=role))
    await db.flush()
    new_id: str = made["id"]
    return new_id


async def apply_action(
    db: AsyncSession,
    sessionmaker: async_sessionmaker[AsyncSession],
    jmap: JmapClient,
    account_id: uuid.UUID,
    jmap_account_id: str,
    messages: list[Message],
    action: Action | InternalAction,
    mailbox_id: uuid.UUID | None = None,
) -> int:
    """Apply an action through JMAP, then refresh those rows in the index."""
    if not messages:
        return 0

    target: str | None = None
    if action in ("add_label", "remove_label", "move"):
        if mailbox_id is None:
            raise MailError("mailbox_id is required for this action.", 422)
        mb = await db.get(Mailbox, mailbox_id)
        if mb is None or mb.account_id != account_id:
            raise MailError("Label not found.", 404)
        target = mb.jmap_id

    roles: dict[str, str] = {}

    async def role(name: str) -> str:
        if name not in roles:
            roles[name] = await role_mailbox(db, jmap, account_id, jmap_account_id, name)
        return roles[name]

    inbox = await role("inbox")
    outgoing: set[str] = set()
    if action == "snooze":
        outgoing = set(
            await db.scalars(
                select(Mailbox.jmap_id).where(
                    Mailbox.account_id == account_id, Mailbox.role.in_(("sent", "drafts"))
                )
            )
        )
    patches: dict[str, dict[str, Any]] = {}
    for m in messages:
        p: dict[str, Any] = {}
        if action == "read":
            p["keywords/$seen"] = True
        elif action == "unread":
            p["keywords/$seen"] = None
        elif action == "flag":
            p["keywords/$flagged"] = True
        elif action == "unflag":
            p["keywords/$flagged"] = None
        elif action == "archive":
            archive = await role("archive")
            p[f"mailboxIds/{inbox}"] = None
            p[f"mailboxIds/{archive}"] = True
        elif action in ("inbox", "not_spam"):
            p["mailboxIds"] = {inbox: True}
        elif action == "trash":
            trash = await role("trash")
            p["mailboxIds"] = {trash: True}
        elif action == "spam":
            junk = await role("junk")
            p["mailboxIds"] = {junk: True}
            p["keywords/$junk"] = True
            p["keywords/$notjunk"] = None
        elif action == "add_label":
            p[f"mailboxIds/{target}"] = True
        elif action == "remove_label":
            p[f"mailboxIds/{target}"] = None
            if set(m.mailbox_ids) <= {target}:
                # A message must stay in at least one mailbox; removing its last
                # label archives it.
                archive = await role("archive")
                p[f"mailboxIds/{archive}"] = True
        elif action == "move":
            p["mailboxIds"] = {target: True}
        elif action == "snooze":
            if set(m.mailbox_ids) <= outgoing:
                continue  # your own sent mail and drafts stay where they are
            snoozed = await role("snoozed")
            p[f"mailboxIds/{inbox}"] = None
            p[f"mailboxIds/{snoozed}"] = True
        elif action == "unsnooze":
            snoozed = await role("snoozed")
            if snoozed not in m.mailbox_ids:
                continue
            p[f"mailboxIds/{snoozed}"] = None
            p[f"mailboxIds/{inbox}"] = True
        elif action == "out_of_junk":
            # Like not_spam, but labels stay: only Junk is swapped for the inbox.
            try:
                junk = await role("junk")
            except MailError:
                junk = ""  # no Junk folder: only the keyword can say junk
            if junk and junk in m.mailbox_ids:
                p[f"mailboxIds/{junk}"] = None
                p[f"mailboxIds/{inbox}"] = True
            elif "$junk" not in (m.keywords or []):
                continue
            p["keywords/$junk"] = None
            p["keywords/$notjunk"] = True
        if action == "not_spam":
            p["keywords/$junk"] = None
            p["keywords/$notjunk"] = True
        patches[m.jmap_id] = p

    if not patches:
        return 0
    # Servers cap objects per request; send large selections in chunks.
    failed: dict[str, Any] = {}
    items = list(patches.items())
    for i in range(0, len(items), ACTION_CHUNK):
        result = await jmap.call(
            "Email/set",
            {"accountId": jmap_account_id, "update": dict(items[i : i + ACTION_CHUNK])},
        )
        failed.update(result.get("notUpdated") or {})
    if failed and len(failed) == len(patches):
        first = next(iter(failed.values()))
        raise MailError(
            f"Stalwart refused the change: {first.get('description') or first.get('type')}", 502
        )

    # Refresh the changed rows now, rather than waiting for the worker.
    syncer = AccountSync(jmap, sessionmaker, account_id, jmap_account_id)
    ids = list(patches)
    for i in range(0, len(ids), ACTION_CHUNK):
        got = await jmap.call(
            "Email/get",
            {
                "accountId": jmap_account_id,
                "ids": ids[i : i + ACTION_CHUNK],
                "properties": EMAIL_PROPERTIES,
            },
        )
        rows = email_rows(got.get("list", []), account_id)
        if rows:
            await syncer._upsert_emails(db, rows)
    await db.commit()
    await syncer.sync_mailboxes()  # unread counts changed too
    await syncer._notify(["Email", "Mailbox"])  # refresh other open windows
    return len(patches) - len(failed)


async def link_check(jmap: JmapClient, jmap_account_id: str) -> None:
    try:
        await jmap.call("Mailbox/get", {"accountId": jmap_account_id, "ids": []})
    except JmapError as e:
        raise MailError(f"Ailabox can't access that mailbox: {e}", 502) from e
