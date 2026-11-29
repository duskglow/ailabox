"""S/MIME certificates in the database."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from cryptography import x509
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox import keys
from ailabox.db.models import SmimeCert
from ailabox.smime import core

log = logging.getLogger(__name__)


def key_context(account_id: uuid.UUID, fingerprint: str) -> str:
    return f"smime-key:{account_id}:{fingerprint}"


def usable(row: SmimeCert, now: datetime | None = None) -> bool:
    return row.not_after > (now or datetime.now(UTC))


async def load_store(db: AsyncSession, account_id: uuid.UUID) -> core.CertStore:
    store = core.CertStore()
    rows = (await db.scalars(select(SmimeCert).where(SmimeCert.account_id == account_id))).all()
    for row in rows:
        try:
            (cert, *_) = core.read_certs(row.cert.encode())
        except core.SmimeError:
            log.warning("Account %s: unreadable certificate %s", account_id, row.fingerprint)
            continue
        store.known[row.fingerprint] = cert
        if row.trusted or row.own:
            store.trusted.add(row.fingerprint)
        if row.own and row.key:
            try:
                key = core.load_key(keys.decrypt(row.key, key_context(account_id, row.fingerprint)))
            except ValueError:
                log.warning("Account %s: can't unlock key for %s", account_id, row.fingerprint)
                continue
            chain = core.read_certs(row.chain.encode()) if row.chain else []
            store.own.append(core.OwnCert(cert, key, chain, list(row.emails), row.fingerprint))
    return store


async def save_cert(
    db: AsyncSession,
    account_id: uuid.UUID,
    cert: x509.Certificate,
    *,
    source: str,
    trusted: bool,
    key: Any = None,
    chain: list[x509.Certificate] | None = None,
    bind_to: str | None = None,
) -> SmimeCert:
    """Add or update a certificate. A private key makes it mine.

    ``bind_to``: a certificate kept from someone's signed mail is only used for the address
    that mail came from, whatever other addresses it lists.
    """
    info = core.cert_info(cert)
    row = await db.scalar(
        select(SmimeCert).where(
            SmimeCert.account_id == account_id, SmimeCert.fingerprint == info.fingerprint
        )
    )
    if row is None:
        row = SmimeCert(
            account_id=account_id,
            fingerprint=info.fingerprint,
            own=False,
            trusted=False,
            source=source,
        )
        db.add(row)
    if bind_to is None or row.own or row.trusted or trusted:
        row.emails = info.emails
    else:
        row.emails = sorted({*(row.emails or []), bind_to.lower()})
    row.subject = info.subject
    row.issuer = info.issuer
    row.not_after = info.not_after
    row.can_encrypt = info.can_encrypt
    row.cert = core.pem(cert)
    row.trusted = row.trusted or trusted
    if key is not None:
        row.own = True
        row.trusted = True
        row.source = source
        row.key = keys.encrypt(core.key_pem(key), key_context(account_id, info.fingerprint))
        row.chain = "".join(core.pem(c) for c in chain or []) or None
    elif not row.own and row.source != "imported":
        row.source = source
    await db.flush()
    return row


async def certs_for(
    db: AsyncSession, account_id: uuid.UUID, emails: list[str]
) -> dict[str, SmimeCert | None]:
    """The best certificate to encrypt to, for each address."""
    wanted = [e.lower() for e in emails]
    rows = (
        await db.scalars(
            select(SmimeCert).where(
                SmimeCert.account_id == account_id, SmimeCert.emails.overlap(wanted)
            )
        )
    ).all()
    out: dict[str, SmimeCert | None] = {}
    for email in wanted:
        candidates = [r for r in rows if email in r.emails and usable(r) and r.can_encrypt]
        candidates.sort(key=lambda r: (not r.own, not r.trusted, -r.not_after.timestamp()))
        out[email] = candidates[0] if candidates else None
    return out


async def remember_signer(
    db: AsyncSession, account_id: uuid.UUID, cert_der: bytes, sender: str
) -> None:
    """Keep the certificate a sender signed with, so I can encrypt to them."""
    try:
        cert = x509.load_der_x509_certificate(cert_der)
    except ValueError:
        return
    if sender.lower() not in core.cert_emails(cert):
        return
    await save_cert(db, account_id, cert, source="message", trusted=False, bind_to=sender.lower())
