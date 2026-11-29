"""OpenPGP keys: mine (for signing and reading encrypted mail) and other people's.

My secret keys stay on the server, encrypted with the instance secret, so Ailabox can
decrypt and sign for me in the browser and on any device. Other people's public keys
come from imports, their mail (Autocrypt headers) or their domain's Web Key Directory.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from ailabox import keys
from ailabox.api.v1.compose import _identities
from ailabox.api.v1.mail import Jmap, Linked, WritePrincipal, linked_account
from ailabox.auth.crypto import verify_password
from ailabox.auth.sessions import DB, SessionPrincipal
from ailabox.db.models import Account, PgpKey
from ailabox.jmap.client import JmapClient, JmapError
from ailabox.mail.proxy import fetch_wkd
from ailabox.pgp import core
from ailabox.pgp.store import keys_for, pgp_settings, save_key, secret_context, usable

router = APIRouter(tags=["encryption"])

MAX_KEY_TEXT = 1_000_000


class KeyOut(BaseModel):
    fingerprint: str
    own: bool
    emails: list[str]
    user_ids: list[str]
    source: str = Field(description="generated, imported, autocrypt or wkd")
    created_at: datetime
    expires_at: datetime | None
    expired: bool
    prefer_encrypt: bool = Field(description="Autocrypt: the owner asked for encrypted mail.")


class KeyList(BaseModel):
    own: list[KeyOut]
    others: list[KeyOut]


class GenerateIn(BaseModel):
    email: str = Field(max_length=320, description="One of your addresses.")


class ImportIn(BaseModel):
    key: str = Field(min_length=1, max_length=MAX_KEY_TEXT, description="Armored key(s).")
    passphrase: str | None = Field(default=None, max_length=1000)


class LookupIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class RecipientKey(BaseModel):
    email: str
    fingerprint: str | None
    source: str | None
    prefer_encrypt: bool


class PgpSettings(BaseModel):
    sign_by_default: bool = Field(description="Sign outgoing mail unless switched off.")
    autocrypt: bool = Field(
        description="Attach my public key to outgoing mail (Autocrypt), so people can "
        "write to me encrypted."
    )


class ExportIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024, description="Your Ailabox password.")


def _out(row: PgpKey) -> KeyOut:
    return KeyOut(
        fingerprint=row.fingerprint,
        own=row.own,
        emails=row.emails,
        user_ids=row.user_ids,
        source=row.source,
        created_at=row.created_at,
        expires_at=row.expires_at,
        expired=not usable(row),
        prefer_encrypt=row.prefer_encrypt,
    )


async def _my_addresses(jmap: JmapClient, account: Account) -> dict[str, str]:
    """My sending addresses (lower-case) and their display names."""
    assert account.jmap_account_id
    out = {(account.email_address or "").lower(): ""}
    try:
        for i in await _identities(jmap, account.jmap_account_id):
            name = i.get("name") or ""
            out[i["email"].lower()] = "" if name == i["email"] else name
    except JmapError:
        pass
    out.pop("", None)
    return out


async def _row(db: DB, account: Account, fingerprint: str) -> PgpKey:
    row = await db.scalar(
        select(PgpKey).where(
            PgpKey.account_id == account.id, PgpKey.fingerprint == fingerprint.lower()
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such key.")
    return row


@router.get("/pgp/keys", response_model=KeyList)
async def list_keys(account: Linked, db: DB) -> KeyList:
    rows = (
        await db.scalars(
            select(PgpKey)
            .where(PgpKey.account_id == account.id)
            .order_by(PgpKey.own.desc(), PgpKey.emails, PgpKey.created_at.desc())
        )
    ).all()
    return KeyList(
        own=[_out(r) for r in rows if r.own], others=[_out(r) for r in rows if not r.own]
    )


@router.post("/pgp/keys/generate", response_model=KeyOut, status_code=status.HTTP_201_CREATED)
async def generate_key(body: GenerateIn, principal: WritePrincipal, db: DB, jmap: Jmap) -> KeyOut:
    """Make a new key for one of my addresses."""
    account = await linked_account(principal, db)
    mine = await _my_addresses(jmap, account)
    email = body.email.strip().lower()
    if email not in mine:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="That isn't one of your addresses."
        )
    tsk = core.generate(mine[email], email)
    row = await save_key(db, account.id, core.public_part(tsk), source="generated", tsk=tsk)
    await db.commit()
    await db.refresh(row)
    return _out(row)


@router.post("/pgp/keys/import", response_model=list[KeyOut])
async def import_keys(
    body: ImportIn, principal: WritePrincipal, db: DB, jmap: Jmap
) -> list[KeyOut]:
    """Add keys. A secret key for one of my addresses becomes mine; anything else is
    kept as someone else's public key."""
    account = await linked_account(principal, db)
    data = body.key.encode()
    rows: list[PgpKey] = []
    try:
        if b"PRIVATE KEY BLOCK" in data:
            tsk = core.read_secret(data, body.passphrase or None)
            public = core.public_part(tsk)
            mine = await _my_addresses(jmap, account)
            if not set(core.key_info(public).emails) & set(mine):
                raise core.PgpError(
                    "This secret key isn't for one of your addresses, so it can't be yours here."
                )
            rows.append(
                await save_key(
                    db,
                    account.id,
                    public,
                    source="imported",
                    tsk=tsk,
                    passphrase=body.passphrase or None,
                )
            )
        else:
            for cert in core.read_public(data):
                rows.append(await save_key(db, account.id, cert, source="imported"))
    except core.PgpError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    await db.commit()
    for r in rows:
        await db.refresh(r)
    return [_out(r) for r in rows]


@router.post("/pgp/keys/lookup", response_model=KeyOut | None)
async def lookup_key(body: LookupIn, principal: WritePrincipal, db: DB) -> KeyOut | None:
    """Ask the address's own domain for its key (Web Key Directory) and keep it if found."""
    account = await linked_account(principal, db)
    email = body.email.strip().lower()
    data = await fetch_wkd(email)
    if not data:
        return None
    try:
        certs = [c for c in core.read_public(data) if email in core.key_info(c).emails]
    except core.PgpError:
        return None
    if not certs:
        return None
    row = await save_key(db, account.id, certs[0], source="wkd", bind_to=email)
    await db.commit()
    await db.refresh(row)
    return _out(row)


@router.get("/pgp/recipients", response_model=list[RecipientKey])
async def recipient_keys(
    account: Linked, db: DB, email: Annotated[list[str], Query(max_length=500)]
) -> list[RecipientKey]:
    """Which addresses I can encrypt to, and with which key."""
    found = await keys_for(db, account.id, email)
    return [
        RecipientKey(
            email=e,
            fingerprint=row.fingerprint if row else None,
            source=("mine" if row.own else row.source) if row else None,
            prefer_encrypt=bool(row and row.prefer_encrypt),
        )
        for e, row in found.items()
    ]


@router.get(
    "/pgp/keys/{fingerprint}/public",
    response_class=Response,
    responses={200: {"content": {"application/pgp-keys": {}}}},
)
async def export_public(fingerprint: str, account: Linked, db: DB) -> Response:
    row = await _row(db, account, fingerprint)
    return Response(
        row.public,
        media_type="application/pgp-keys",
        headers={"Content-Disposition": f'attachment; filename="{row.fingerprint[-16:]}.asc"'},
    )


@router.post(
    "/pgp/keys/{fingerprint}/secret",
    response_class=Response,
    responses={200: {"content": {"application/pgp-keys": {}}}},
)
async def export_secret(
    fingerprint: str, body: ExportIn, principal: SessionPrincipal, db: DB
) -> Response:
    """Download my secret key, to use it in another app. Needs my password again."""
    account = await db.get(Account, principal.account_id)
    if account is None or not verify_password(principal.user.password_hash, body.password):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Wrong password.")
    row = await _row(db, account, fingerprint)
    if not row.own or not row.secret:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="That isn't one of your keys.")
    armored = keys.decrypt(row.secret, secret_context(account.id, row.fingerprint))
    return Response(
        armored,
        media_type="application/pgp-keys",
        headers={
            "Content-Disposition": f'attachment; filename="{row.fingerprint[-16:]}-secret.asc"',
            "Cache-Control": "no-store",
        },
    )


@router.delete("/pgp/keys/{fingerprint}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_key(fingerprint: str, principal: WritePrincipal, db: DB) -> None:
    """Remove a key. Removing one of mine means mail encrypted to it can't be read here."""
    account = await linked_account(principal, db)
    row = await _row(db, account, fingerprint)
    await db.execute(delete(PgpKey).where(PgpKey.id == row.id))
    await db.commit()


@router.get("/pgp/settings", response_model=PgpSettings)
async def get_settings(account: Linked) -> PgpSettings:
    p = pgp_settings(account)
    return PgpSettings(sign_by_default=p.sign_by_default, autocrypt=p.autocrypt)


@router.put("/pgp/settings", response_model=PgpSettings)
async def put_settings(body: PgpSettings, principal: WritePrincipal, db: DB) -> PgpSettings:
    account = await linked_account(principal, db)
    account.preferences = {**(account.preferences or {}), "pgp": body.model_dump()}
    await db.commit()
    return body
