"""Writing mail: identities, uploads, drafts, sending, sending later, and undoing a send."""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, UploadFile, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select

from neutron.api.v1.mail import Address, Jmap, Linked, WritePrincipal, linked_account
from neutron.auth.sessions import DB
from neutron.db import engine as db_engine
from neutron.db.models import Account, Mailbox, Message, ScheduledSend, utcnow
from neutron.jmap.client import CORE, MAIL, SUBMISSION, JmapClient, JmapError
from neutron.mail.compose import Outgoing, Part, Recipient, email_object, sanitize_outgoing
from neutron.mail.service import MailError, blob_url, role_mailbox
from neutron.pgp import core as pgp
from neutron.pgp.store import keys_for, load_keyring, pgp_settings
from neutron.smime import core as smime
from neutron.smime.store import certs_for, load_store
from neutron.sync.engine import EMAIL_PROPERTIES, AccountSync, email_row

router = APIRouter(tags=["compose"])

SUBMIT_USING = (CORE, MAIL, SUBMISSION)
MAX_UPLOAD = 25 * 1024 * 1024
MAX_DELAY = 30 * 24 * 3600  # Stalwart's maxDelayedSend
MIN_SEND_LATER = timedelta(minutes=1)
# Deliberately simple: one @, no spaces, a dot in the domain. Stalwart validates further.
EMAIL_RE = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")


# --- models ----------------------------------------------------------------------------


class IdentityOut(BaseModel):
    id: str
    name: str
    email: str
    html_signature: str


class IdentityPatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    html_signature: str | None = Field(default=None, max_length=20000)


class UploadOut(BaseModel):
    blob_id: str
    name: str
    type: str
    size: int


class RecipientIn(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(default="", max_length=200)

    @field_validator("email")
    @classmethod
    def _valid(cls, v: str) -> str:
        v = v.strip()
        if not EMAIL_RE.match(v):
            raise ValueError(f"'{v}' is not a valid email address")
        return v


class AttachmentIn(BaseModel):
    blob_id: str = Field(max_length=200)
    name: str = Field(max_length=255)
    type: str = Field(max_length=200)
    cid: str | None = Field(default=None, max_length=200)


class ComposeIn(BaseModel):
    identity_id: str
    to: list[RecipientIn] = Field(default_factory=list, max_length=500)
    cc: list[RecipientIn] = Field(default_factory=list, max_length=500)
    bcc: list[RecipientIn] = Field(default_factory=list, max_length=500)
    subject: str = Field(default="", max_length=998)
    html: str = Field(default="", max_length=5_000_000)
    attachments: list[AttachmentIn] = Field(default_factory=list, max_length=100)
    reply_to_message_id: uuid.UUID | None = Field(
        default=None, description="The message being replied to (sets threading headers)."
    )
    draft_id: uuid.UUID | None = Field(
        default=None, description="The draft this replaces; it's deleted once saved or sent."
    )


class SendIn(ComposeIn):
    sign: bool | None = Field(
        default=None,
        description="Sign with my OpenPGP key. Leave out to follow the sign-by-default setting.",
    )
    encrypt: bool = Field(
        default=False,
        description="Encrypt to every recipient (each needs a key or certificate) and to me.",
    )
    method: Literal["openpgp", "smime"] = Field(
        default="openpgp", description="How to sign and encrypt: OpenPGP or S/MIME."
    )
    delay_seconds: int = Field(
        default=0,
        ge=0,
        le=MAX_DELAY,
        description="Hold the message this long before sending (the undo window).",
    )
    send_at: datetime | None = Field(
        default=None,
        description=(
            "Send later: hold the message until this time (at most 30 days ahead). It waits "
            "in the Scheduled folder and can be cancelled until then. Overrides delay_seconds."
        ),
    )


class DraftOut(BaseModel):
    draft_id: uuid.UUID


class DraftDetail(BaseModel):
    draft_id: uuid.UUID
    identity_id: str | None
    to: list[Address]
    cc: list[Address]
    bcc: list[Address]
    subject: str
    html: str
    attachments: list[AttachmentIn]
    reply_to_message_id: uuid.UUID | None


class SendOut(BaseModel):
    submission_id: str
    message_id: uuid.UUID
    send_at: datetime | None


class CancelOut(BaseModel):
    draft_id: uuid.UUID


# --- helpers ---------------------------------------------------------------------------


def _jmap_error(e: JmapError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Mail server error: {e}")


async def _identities(jmap: JmapClient, jmap_account: str) -> list[dict[str, Any]]:
    result = await jmap.call("Identity/get", {"accountId": jmap_account, "ids": None}, SUBMIT_USING)
    items: list[dict[str, Any]] = result.get("list", [])
    return items


async def _role(db: DB, account: Account, role: str) -> str:
    jmap_id = await db.scalar(
        select(Mailbox.jmap_id).where(Mailbox.account_id == account.id, Mailbox.role == role)
    )
    if not jmap_id:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"The mailbox has no {role} folder.")
    return jmap_id


async def _index(
    db: DB, jmap: JmapClient, account: Account, jmap_ids: list[str]
) -> dict[str, uuid.UUID]:
    """Index these emails now (rather than waiting for the worker); return their ids."""
    assert account.jmap_account_id
    got = await jmap.call(
        "Email/get",
        {"accountId": account.jmap_account_id, "ids": jmap_ids, "properties": EMAIL_PROPERTIES},
    )
    rows = [email_row(e, account.id) for e in got.get("list", [])]
    if rows:
        syncer = AccountSync(jmap, db_engine.session_factory(), account.id, account.jmap_account_id)
        await syncer._upsert_emails(db, rows)
        await db.commit()
    found = await db.execute(
        select(Message.jmap_id, Message.id).where(
            Message.account_id == account.id, Message.jmap_id.in_(jmap_ids)
        )
    )
    return {j: i for j, i in found.all()}


async def _outgoing(
    db: DB, jmap: JmapClient, account: Account, body: ComposeIn
) -> tuple[Outgoing, dict[str, Any]]:
    assert account.jmap_account_id
    identity = next(
        (
            i
            for i in await _identities(jmap, account.jmap_account_id)
            if i["id"] == body.identity_id
        ),
        None,
    )
    if identity is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Unknown sender identity."
        )
    in_reply_to: list[str] = []
    references: list[str] = []
    if body.reply_to_message_id:
        original = await db.get(Message, body.reply_to_message_id)
        if original is None or original.account_id != account.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Original message not found.")
        if original.message_id_header:
            in_reply_to = [original.message_id_header]
            references = [*original.references, original.message_id_header][-30:]
    msg = Outgoing(
        sender=Recipient(identity["email"], identity.get("name") or ""),
        to=[Recipient(r.email, r.name) for r in body.to],
        cc=[Recipient(r.email, r.name) for r in body.cc],
        bcc=[Recipient(r.email, r.name) for r in body.bcc],
        subject=body.subject,
        html=body.html,
        reply_to=[
            Recipient(r["email"], r.get("name") or "") for r in identity.get("replyTo") or []
        ],
        attachments=[Part(a.blob_id, a.name, a.type, a.cid) for a in body.attachments],
        in_reply_to=in_reply_to,
        references=references,
    )
    if pgp_settings(account).autocrypt:
        own = (await keys_for(db, account.id, [identity["email"]])).get(identity["email"].lower())
        if own is not None and own.own:
            cert = pgp.cert_from_text(own.public)
            msg.headers["Autocrypt"] = pgp.autocrypt_header(identity["email"].lower(), cert)
    return msg, identity


async def _protected_email(
    db: DB,
    jmap: JmapClient,
    account: Account,
    msg: Outgoing,
    sender: str,
    drafts: str,
    recipients: list[str],
    *,
    sign: bool,
    sign_required: bool,
    encrypt: bool,
    method: str = "openpgp",
) -> str | None:
    """Build the message, then sign and/or encrypt it (PGP/MIME or S/MIME). Returns its
    id, or None when nothing needs doing (signing by default without a key)."""
    assert account.jmap_account_id
    smime_mode = method == "smime"
    what = "certificate" if smime_mode else "key"
    signer: Any
    if smime_mode:
        store = await load_store(db, account.id)
        signer = store.signer_for(sender) if sign else None
    else:
        keyring = await load_keyring(db, account.id)
        signer = keyring.signer_for(sender) if sign else None
    if sign and signer is None:
        if sign_required:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"You have no {what} for {sender} to sign with. Add one in Settings → "
                "Encryption.",
            )
        if not encrypt:
            return None
    certs: list[Any] = []
    if encrypt:
        found: dict[str, Any] = (
            await certs_for(db, account.id, [*recipients, sender])
            if smime_mode
            else await keys_for(db, account.id, [*recipients, sender])
        )
        missing = [e for e in recipients if found.get(e) is None]
        if missing:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"No encryption {what} for " + ", ".join(missing) + ".",
            )
        if found.get(sender) is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Add a {what} for {sender} first, so you can read your own copy.",
            )
        unique = {row.fingerprint: row for row in found.values() if row is not None}
        certs = [
            smime.read_certs(row.cert.encode())[0] if smime_mode else pgp.cert_from_text(row.public)
            for row in unique.values()
        ]
    # The mail server builds the message (attachments, inline images, encodings) ...
    try:
        made = await jmap.call(
            "Email/set",
            {
                "accountId": account.jmap_account_id,
                "create": {"m": email_object(msg, drafts, draft=True)},
            },
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    created = (made.get("created") or {}).get("m")
    if not created:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, detail="Not sent: the mail server refused the message."
        )
    # ... then its exact bytes are signed or encrypted, and stored in its place.
    try:
        resp = await jmap.download(account.jmap_account_id, created["blobId"])
        try:
            raw = await resp.aread()
        finally:
            await resp.aclose()
        sealed = (
            smime.protect(raw, signer, certs) if smime_mode else pgp.protect(raw, signer, certs)
        )
        blob = await jmap.upload(account.jmap_account_id, sealed, "message/rfc822")
        imported = await jmap.call(
            "Email/import",
            {
                "accountId": account.jmap_account_id,
                "emails": {
                    "p": {
                        "blobId": blob["blobId"],
                        "mailboxIds": {drafts: True},
                        "keywords": {"$seen": True, "$draft": True},
                    }
                },
            },
        )
    except (JmapError, pgp.PgpError, smime.SmimeError, ValueError) as e:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Not sent: {e}") from e
    finally:
        try:
            await jmap.call(
                "Email/set", {"accountId": account.jmap_account_id, "destroy": [created["id"]]}
            )
        except JmapError:
            pass
    new = (imported.get("created") or {}).get("p")
    if not new:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail="Not sent: the mail server refused the protected message.",
        )
    return str(new["id"])


async def _destroy_draft(
    db: DB, jmap: JmapClient, account: Account, draft_id: uuid.UUID | None
) -> list[str]:
    if draft_id is None:
        return []
    draft = await db.get(Message, draft_id)
    if draft is None or draft.account_id != account.id or not draft.is_draft:
        return []
    return [draft.jmap_id]


# --- identities ------------------------------------------------------------------------


@router.get("/identities", response_model=list[IdentityOut])
async def list_identities(account: Linked, jmap: Jmap) -> list[IdentityOut]:
    """Addresses this account can send from."""
    assert account.jmap_account_id
    try:
        items = await _identities(jmap, account.jmap_account_id)
    except JmapError as e:
        raise _jmap_error(e) from e
    primary = (account.email_address or "").lower()
    items.sort(key=lambda i: (i["email"].lower() != primary, i["email"].lower()))
    return [
        IdentityOut(
            id=i["id"],
            # Stalwart names new identities after the account; show that as no name.
            name="" if i.get("name") in (None, "", account.email_address) else i["name"],
            email=i["email"],
            html_signature=i.get("htmlSignature") or "",
        )
        for i in items
    ]


@router.patch("/identities/{identity_id}", response_model=IdentityOut)
async def update_identity(
    identity_id: str, body: IdentityPatch, principal: WritePrincipal, db: DB, jmap: Jmap
) -> IdentityOut:
    """Set the display name or signature used when sending from an address."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    patch: dict[str, Any] = {}
    if body.name is not None:
        patch["name"] = body.name.strip()
    if body.html_signature is not None:
        patch["htmlSignature"] = sanitize_outgoing(body.html_signature)
    try:
        if patch:
            result = await jmap.call(
                "Identity/set",
                {"accountId": account.jmap_account_id, "update": {identity_id: patch}},
                SUBMIT_USING,
            )
            if identity_id in (result.get("notUpdated") or {}):
                raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Identity not found.")
        items = await _identities(jmap, account.jmap_account_id)
    except JmapError as e:
        raise _jmap_error(e) from e
    i = next((x for x in items if x["id"] == identity_id), None)
    if i is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Identity not found.")
    return IdentityOut(
        id=i["id"],
        name=i.get("name") or "",
        email=i["email"],
        html_signature=i.get("htmlSignature") or "",
    )


# --- uploads and suggestions -----------------------------------------------------------


@router.post("/uploads", response_model=UploadOut, status_code=status.HTTP_201_CREATED)
async def upload(file: UploadFile, principal: WritePrincipal, db: DB, jmap: Jmap) -> UploadOut:
    """Upload an attachment or inline image. Use the returned blob_id when sending."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Attachments are limited to 25 MB."
        )
    ctype = (file.content_type or "application/octet-stream").split(";")[0].strip()
    try:
        result = await jmap.upload(account.jmap_account_id, data, ctype)
    except Exception as e:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, detail="Upload to the mail server failed."
        ) from e
    name = (file.filename or "attachment").replace("/", "_").replace("\\", "_")[:255]
    return UploadOut(
        blob_id=result["blobId"], name=name, type=ctype, size=int(result.get("size", len(data)))
    )


# --- drafts ----------------------------------------------------------------------------


@router.post("/drafts", response_model=DraftOut)
async def save_draft(body: ComposeIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> DraftOut:
    """Save a draft. Pass draft_id to replace the previous version."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    msg, _ = await _outgoing(db, jmap, account, body)
    drafts = await _role(db, account, "drafts")
    old = await _destroy_draft(db, jmap, account, body.draft_id)
    try:
        result = await jmap.call(
            "Email/set",
            {
                "accountId": account.jmap_account_id,
                "create": {"d": email_object(msg, drafts, draft=True)},
                "destroy": old,
            },
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    created = (result.get("created") or {}).get("d")
    if not created:
        problem = (result.get("notCreated") or {}).get("d") or {}
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not save the draft: {problem.get('description') or problem.get('type')}",
        )
    if old:
        await db.execute(
            delete(Message).where(Message.account_id == account.id, Message.jmap_id.in_(old))
        )
    ids = await _index(db, jmap, account, [created["id"]])
    return DraftOut(draft_id=ids[created["id"]])


@router.get("/drafts/{draft_id}", response_model=DraftDetail)
async def get_draft(draft_id: uuid.UUID, account: Linked, db: DB, jmap: Jmap) -> DraftDetail:
    """A draft in a form the composer can edit."""
    draft = await db.get(Message, draft_id)
    if draft is None or draft.account_id != account.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Draft not found.")
    assert account.jmap_account_id
    try:
        result = await jmap.call(
            "Email/get",
            {
                "accountId": account.jmap_account_id,
                "ids": [draft.jmap_id],
                "properties": ["from", "htmlBody", "textBody", "attachments", "bodyValues", "bcc"],
                "fetchHTMLBodyValues": True,
            },
        )
        identities = await _identities(jmap, account.jmap_account_id)
    except JmapError as e:
        raise _jmap_error(e) from e
    if not result.get("list"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Draft not found.")
    email = result["list"][0]
    values = email.get("bodyValues") or {}
    html = "".join(
        values.get(p.get("partId", ""), {}).get("value", "")
        for p in email.get("htmlBody") or []
        if (p.get("type") or "").lower() == "text/html"
    )
    attachments = [
        AttachmentIn(
            blob_id=a["blobId"],
            name=a.get("name") or "attachment",
            type=a.get("type") or "application/octet-stream",
            cid=(a.get("cid") or "").strip("<>") or None,
        )
        for a in email.get("attachments") or []
    ]
    # Show inline images in the editor; the composer turns these back into cid: links.
    for a in attachments:
        if a.cid:
            html = html.replace(
                f'src="cid:{a.cid}"',
                f'src="{blob_url(draft.id, a.blob_id, a.name)}" data-cid="{a.cid}"',
            )
    sender = ((email.get("from") or [{}])[0].get("email") or "").lower()
    identity = next((i["id"] for i in identities if i["email"].lower() == sender), None)
    reply_to: uuid.UUID | None = None
    if draft.in_reply_to:
        reply_to = await db.scalar(
            select(Message.id).where(
                Message.account_id == account.id,
                Message.message_id_header == draft.in_reply_to[0],
            )
        )
    return DraftDetail(
        draft_id=draft.id,
        identity_id=identity,
        to=draft.to,
        cc=draft.cc,
        bcc=draft.bcc,
        subject=draft.subject,
        html=sanitize_outgoing(html) if not any(a.cid for a in attachments) else html,
        attachments=attachments,
        reply_to_message_id=reply_to,
    )


@router.delete("/drafts/{draft_id}", status_code=status.HTTP_204_NO_CONTENT)
async def discard_draft(draft_id: uuid.UUID, principal: WritePrincipal, db: DB, jmap: Jmap) -> None:
    account = await linked_account(principal, db)
    old = await _destroy_draft(db, jmap, account, draft_id)
    if not old:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Draft not found.")
    try:
        await jmap.call("Email/set", {"accountId": account.jmap_account_id, "destroy": old})
    except JmapError as e:
        raise _jmap_error(e) from e
    await db.execute(
        delete(Message).where(Message.account_id == account.id, Message.jmap_id.in_(old))
    )
    await db.commit()


# --- sending ---------------------------------------------------------------------------


@router.post("/send", response_model=SendOut)
async def send(body: SendIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> SendOut:
    """Send a message, optionally held for ``delay_seconds`` so it can be cancelled."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    recipients = list(dict.fromkeys(r.email.lower() for r in (*body.to, *body.cc, *body.bcc)))
    if not recipients:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Add at least one recipient."
        )
    msg, identity = await _outgoing(db, jmap, account, body)
    drafts = await _role(db, account, "drafts")
    sent = await _role(db, account, "sent")
    destination = sent
    params: dict[str, str] | None = None
    if body.send_at is not None:
        at = body.send_at if body.send_at.tzinfo else body.send_at.replace(tzinfo=UTC)
        now = utcnow()
        if at < now + MIN_SEND_LATER:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Pick a time in the future."
            )
        if at > now + timedelta(seconds=MAX_DELAY):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Messages can be scheduled up to 30 days ahead.",
            )
        try:
            destination = await role_mailbox(
                db, jmap, account.id, account.jmap_account_id, "scheduled"
            )
        except MailError as e:
            raise HTTPException(e.status, detail=str(e)) from e
        await db.commit()
        params = {"HOLDUNTIL": at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    elif body.delay_seconds:
        params = {"HOLDFOR": str(body.delay_seconds)}
    old = await _destroy_draft(db, jmap, account, body.draft_id)
    sign = body.sign if body.sign is not None else pgp_settings(account).sign_by_default
    protected_id = None
    if sign or body.encrypt:
        protected_id = await _protected_email(
            db,
            jmap,
            account,
            msg,
            identity["email"].lower(),
            drafts,
            recipients,
            sign=sign,
            sign_required=body.sign is True,
            encrypt=body.encrypt,
            method=body.method,
        )
    email_calls: list[Any] = (
        []
        if protected_id
        else [
            [
                "Email/set",
                {
                    "accountId": account.jmap_account_id,
                    "create": {"m": email_object(msg, drafts, draft=True)},
                },
                "0",
            ]
        ]
    )
    try:
        responses = await jmap.request(
            [
                *email_calls,
                [
                    "EmailSubmission/set",
                    {
                        "accountId": account.jmap_account_id,
                        "create": {
                            "s": {
                                "identityId": identity["id"],
                                "emailId": protected_id or "#m",
                                "envelope": {
                                    "mailFrom": {"email": identity["email"], "parameters": params},
                                    "rcptTo": [{"email": r} for r in recipients],
                                },
                            }
                        },
                        "onSuccessUpdateEmail": {
                            "#s": {
                                f"mailboxIds/{drafts}": None,
                                f"mailboxIds/{destination}": True,
                                "keywords/$draft": None,
                            }
                        },
                    },
                    "1",
                ],
            ],
            SUBMIT_USING,
        )
    except JmapError as e:
        if protected_id:
            await jmap.call(
                "Email/set", {"accountId": account.jmap_account_id, "destroy": [protected_id]}
            )
        raise _jmap_error(e) from e
    created_email = (
        {"id": protected_id} if protected_id else (responses[0][1].get("created") or {}).get("m")
    )
    submission = next(
        ((r[1].get("created") or {}).get("s") for r in responses if r[0] == "EmailSubmission/set"),
        None,
    )
    if not created_email or not submission:
        problems = [
            r[1].get("notCreated") or r[1]
            for r in responses
            if r[0] in ("error",) or r[1].get("notCreated")
        ]
        if created_email:  # don't leave a half-sent draft behind
            await jmap.call(
                "Email/set",
                {"accountId": account.jmap_account_id, "destroy": [created_email["id"]]},
            )
        detail = next(
            (
                p.get("description")
                for x in problems
                for p in (x.values() if isinstance(x, dict) else [])
                if isinstance(p, dict) and p.get("description")
            ),
            "the mail server refused the message",
        )
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Not sent: {detail}")
    if old:
        try:
            await jmap.call("Email/set", {"accountId": account.jmap_account_id, "destroy": old})
        except JmapError:
            pass  # the draft stays; harmless
        await db.execute(
            delete(Message).where(Message.account_id == account.id, Message.jmap_id.in_(old))
        )
    ids = await _index(db, jmap, account, [created_email["id"]])
    raw_at = submission.get("sendAt")
    send_at = datetime.fromisoformat(raw_at.replace("Z", "+00:00")) if raw_at else None
    if body.send_at is not None:
        thread = await db.scalar(
            select(Message.thread_jmap_id).where(Message.id == ids[created_email["id"]])
        )
        db.add(
            ScheduledSend(
                account_id=account.id,
                submission_id=submission["id"],
                email_jmap_id=created_email["id"],
                thread_jmap_id=thread or "",
                send_at=send_at or body.send_at,
            )
        )
        await db.commit()
    return SendOut(
        submission_id=submission["id"], message_id=ids[created_email["id"]], send_at=send_at
    )


@router.post("/send/{submission_id}/cancel", response_model=CancelOut)
async def cancel_send(
    submission_id: str, principal: WritePrincipal, db: DB, jmap: Jmap
) -> CancelOut:
    """Stop a held message from being sent and turn it back into a draft."""
    account = await linked_account(principal, db)
    assert account.jmap_account_id
    try:
        got = await jmap.call(
            "EmailSubmission/get",
            {"accountId": account.jmap_account_id, "ids": [submission_id]},
            SUBMIT_USING,
        )
        if not got.get("list"):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Nothing to cancel.")
        sub = got["list"][0]
        if sub.get("undoStatus") != "pending":
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="Too late: it has already been sent."
            )
        result = await jmap.call(
            "EmailSubmission/set",
            {
                "accountId": account.jmap_account_id,
                "update": {submission_id: {"undoStatus": "canceled"}},
            },
            SUBMIT_USING,
        )
        if submission_id in (result.get("notUpdated") or {}):
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="Too late: it has already been sent."
            )
        drafts = await _role(db, account, "drafts")
        await jmap.call(
            "Email/set",
            {
                "accountId": account.jmap_account_id,
                "update": {sub["emailId"]: {"mailboxIds": {drafts: True}, "keywords/$draft": True}},
            },
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    await db.execute(
        delete(ScheduledSend).where(
            ScheduledSend.account_id == account.id, ScheduledSend.submission_id == submission_id
        )
    )
    ids = await _index(db, jmap, account, [sub["emailId"]])
    return CancelOut(draft_id=ids[sub["emailId"]])
