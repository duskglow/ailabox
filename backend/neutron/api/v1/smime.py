"""S/MIME certificates: mine (imported with their private key) and other people's.

S/MIME certificates come from a certificate authority, so Neutron doesn't make them.
Import yours as a PKCS #12 file (.p12 or .pfx). Other people's arrive with their signed
mail, or can be imported from a certificate file.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from neutron.api.v1.mail import Jmap, Linked, WritePrincipal, linked_account
from neutron.api.v1.pgp import _my_addresses
from neutron.auth.sessions import DB
from neutron.db.models import Account, SmimeCert
from neutron.smime import core
from neutron.smime.store import certs_for, save_cert, usable

router = APIRouter(tags=["encryption"])

MAX_FILE = 256 * 1024


class CertOut(BaseModel):
    fingerprint: str = Field(description="SHA-256, hex.")
    own: bool
    trusted: bool = Field(description="Trusted directly (mine, or imported by me).")
    emails: list[str]
    subject: str
    issuer: str
    not_after: datetime
    expired: bool
    can_encrypt: bool
    source: str = Field(description="imported, or message (from their signed mail)")
    created_at: datetime


class CertList(BaseModel):
    own: list[CertOut]
    others: list[CertOut]


class RecipientCert(BaseModel):
    email: str
    fingerprint: str | None


def _out(row: SmimeCert) -> CertOut:
    return CertOut(
        fingerprint=row.fingerprint,
        own=row.own,
        trusted=row.trusted,
        emails=row.emails,
        subject=row.subject,
        issuer=row.issuer,
        not_after=row.not_after,
        expired=not usable(row),
        can_encrypt=row.can_encrypt,
        source=row.source,
        created_at=row.created_at,
    )


async def _row(db: DB, account: Account, fingerprint: str) -> SmimeCert:
    row = await db.scalar(
        select(SmimeCert).where(
            SmimeCert.account_id == account.id, SmimeCert.fingerprint == fingerprint.lower()
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such certificate.")
    return row


@router.get("/smime/certs", response_model=CertList)
async def list_certs(account: Linked, db: DB) -> CertList:
    rows = (
        await db.scalars(
            select(SmimeCert)
            .where(SmimeCert.account_id == account.id)
            .order_by(SmimeCert.own.desc(), SmimeCert.emails, SmimeCert.not_after.desc())
        )
    ).all()
    return CertList(
        own=[_out(r) for r in rows if r.own], others=[_out(r) for r in rows if not r.own]
    )


@router.post("/smime/certs/import", response_model=list[CertOut])
async def import_cert(
    file: UploadFile,
    principal: WritePrincipal,
    db: DB,
    jmap: Jmap,
    password: Annotated[str, Form(max_length=1000)] = "",
) -> list[CertOut]:
    """A .p12/.pfx file (my certificate and key) or a certificate file (someone else's)."""
    account = await linked_account(principal, db)
    data = await file.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="The file is too big.")
    name = (file.filename or "").lower()
    rows: list[SmimeCert] = []
    try:
        if name.endswith((".p12", ".pfx")) or password:
            key, cert, chain = core.load_p12(data, password or None)
            info = core.cert_info(cert)
            mine = await _my_addresses(jmap, account)
            if not set(info.emails) & set(mine):
                raise core.SmimeError(
                    "This certificate isn't for one of your addresses ("
                    + ", ".join(info.emails or [info.subject])
                    + ")."
                )
            rows.append(
                await save_cert(
                    db, account.id, cert, source="imported", trusted=True, key=key, chain=chain
                )
            )
        else:
            for cert in core.read_certs(data):
                rows.append(await save_cert(db, account.id, cert, source="imported", trusted=True))
    except core.SmimeError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e)) from e
    await db.commit()
    for r in rows:
        await db.refresh(r)
    return [_out(r) for r in rows]


@router.get("/smime/recipients", response_model=list[RecipientCert])
async def recipient_certs(
    account: Linked, db: DB, email: Annotated[list[str], Query(max_length=500)]
) -> list[RecipientCert]:
    """Which addresses I can encrypt to with S/MIME."""
    found = await certs_for(db, account.id, email)
    return [
        RecipientCert(email=e, fingerprint=row.fingerprint if row else None)
        for e, row in found.items()
    ]


@router.get(
    "/smime/certs/{fingerprint}",
    response_class=Response,
    responses={200: {"content": {"application/pkix-cert": {}}}},
)
async def export_cert(fingerprint: str, account: Linked, db: DB) -> Response:
    """Download a certificate (PEM), to give to someone who wants to encrypt to me."""
    row = await _row(db, account, fingerprint)
    return Response(
        row.cert,
        media_type="application/x-pem-file",
        headers={"Content-Disposition": f'attachment; filename="{row.fingerprint[:16]}.pem"'},
    )


@router.delete("/smime/certs/{fingerprint}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_cert(fingerprint: str, principal: WritePrincipal, db: DB) -> None:
    """Remove a certificate. Removing mine means mail encrypted to it can't be read here."""
    account = await linked_account(principal, db)
    row = await _row(db, account, fingerprint)
    await db.execute(delete(SmimeCert).where(SmimeCert.id == row.id))
    await db.commit()
