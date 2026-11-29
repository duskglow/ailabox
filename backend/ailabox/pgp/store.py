"""OpenPGP keys in the database: loading a keyring, saving keys, Autocrypt collection."""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox import keys
from ailabox.db.models import Account, PgpKey
from ailabox.pgp import core
from ailabox.safe import clean

log = logging.getLogger(__name__)

AUTOCRYPT_HEADER = "header:Autocrypt:asText"


@dataclass
class PgpPrefs:
    sign_by_default: bool = False
    autocrypt: bool = True  # attach my public key to outgoing mail


def pgp_settings(account: Account) -> PgpPrefs:
    stored = (account.preferences or {}).get("pgp") or {}
    known = {k: bool(v) for k, v in stored.items() if k in asdict(PgpPrefs())}
    return PgpPrefs(**known)


def secret_context(account_id: uuid.UUID, fingerprint: str) -> str:
    return f"pgp-secret:{account_id}:{fingerprint}"


def usable(row: PgpKey, now: datetime | None = None) -> bool:
    now = now or datetime.now(UTC)
    return row.expires_at is None or row.expires_at > now


async def load_keyring(db: AsyncSession, account_id: uuid.UUID) -> core.Keyring:
    """My secret keys (unlocked) and every public key I hold."""
    ring = core.Keyring()
    rows = (await db.scalars(select(PgpKey).where(PgpKey.account_id == account_id))).all()
    for row in sorted(rows, key=lambda r: r.created_at, reverse=True):
        try:
            ring.add_cert(core.cert_from_text(row.public), list(row.emails))
            ring.spec.public.append((row.public, list(row.emails)))
        except Exception:
            log.warning("Account %s: unreadable key %s", account_id, row.fingerprint)
            continue
        if row.own and row.secret:
            context = secret_context(account_id, row.fingerprint)
            try:
                tsk = core.tsk_from_text(keys.decrypt(row.secret, context))
                phrase = keys.decrypt(row.passphrase, context) if row.passphrase else None
            except ValueError:
                log.warning(
                    "Account %s: can't unlock key %s (secret key changed?)",
                    account_id,
                    row.fingerprint,
                )
                continue
            ring.own.append(core.OwnKey(tsk, phrase, list(row.emails), row.fingerprint))
            ring.spec.own.append(
                (core.armor_secret(tsk), phrase, list(row.emails), row.fingerprint)
            )
    return ring


async def save_key(
    db: AsyncSession,
    account_id: uuid.UUID,
    cert: Any,
    *,
    source: str,
    tsk: Any = None,
    passphrase: str | None = None,
    bind_to: str | None = None,
) -> PgpKey:
    """Add or update a key. A secret key makes it mine; a public copy never demotes it.

    ``bind_to``: a key learned from mail (Autocrypt) or looked up for an address (WKD) is
    only trusted for that address, whatever other addresses its user IDs claim. Keys you
    generate or import are trusted for all of theirs.
    """
    info = core.key_info(cert)
    row = await db.scalar(
        select(PgpKey).where(
            PgpKey.account_id == account_id, PgpKey.fingerprint == info.fingerprint
        )
    )
    if row is None:
        row = PgpKey(
            account_id=account_id,
            fingerprint=info.fingerprint,
            own=False,
            source=source,
            emails=[],
            user_ids=[],
            public="",
        )
        db.add(row)
    if bind_to is None or row.own or row.source == "imported":
        row.emails = info.emails
    else:
        row.emails = sorted({*(row.emails or []), bind_to.lower()})
    row.user_ids = [clean(u, 500) for u in info.user_ids][:50]
    row.expires_at = info.expires_at
    if tsk is not None:
        context = secret_context(account_id, info.fingerprint)
        row.own = True
        row.secret = keys.encrypt(core.armor_secret(tsk), context)
        row.passphrase = keys.encrypt(passphrase, context) if passphrase else None
        row.source = source
        row.public = core.armor_public(core.public_part(tsk))
    elif not row.own:
        row.public = core.armor_public(cert)
        if row.source != "imported":  # a deliberate import outranks Autocrypt or WKD
            row.source = source
    await db.flush()
    return row


async def keys_for(
    db: AsyncSession, account_id: uuid.UUID, emails: list[str]
) -> dict[str, PgpKey | None]:
    """The best usable key for each address: mine, then imported, then the newest."""
    wanted = [e.lower() for e in emails]
    rows = (
        await db.scalars(
            select(PgpKey).where(PgpKey.account_id == account_id, PgpKey.emails.overlap(wanted))
        )
    ).all()
    rank = {"generated": 0, "imported": 1, "wkd": 2, "autocrypt": 3}
    out: dict[str, PgpKey | None] = {}
    for email in wanted:
        candidates = [r for r in rows if email in r.emails and usable(r)]
        candidates.sort(
            key=lambda r: (
                not r.own,
                rank.get(r.source, 9),
                -(r.seen_at or r.created_at).timestamp(),
            )
        )
        out[email] = candidates[0] if candidates else None
    return out


async def collect_autocrypt(
    db: AsyncSession, account_id: uuid.UUID, emails: list[dict[str, Any]]
) -> int:
    """Learn senders' keys from Autocrypt headers in newly arrived mail."""
    if not any(e.get(AUTOCRYPT_HEADER) for e in emails):
        return 0
    own_rows = await db.scalars(
        select(PgpKey.emails).where(PgpKey.account_id == account_id, PgpKey.own.is_(True))
    )
    mine = {address for emails_ in own_rows for address in emails_}
    learned = 0
    for e in emails:
        value = e.get(AUTOCRYPT_HEADER)
        sender = ((e.get("from") or [{}])[0].get("email") or "").lower()
        if not value or not sender or sender in mine:
            continue
        found = core.parse_autocrypt(str(value))
        if found is None or found.address != sender:
            continue  # the spec requires addr to match From
        when = _when(e.get("receivedAt"))
        try:
            # A savepoint each: a key the database refuses must not spoil the sync.
            async with db.begin_nested():
                row = await save_key(db, account_id, found.cert, source="autocrypt", bind_to=sender)
        except Exception:
            log.exception("Account %s: can't keep an Autocrypt key from %s", account_id, sender)
            continue
        if row.own:
            continue
        if row.seen_at is None or (when and when > row.seen_at):
            row.seen_at = when
            row.prefer_encrypt = found.prefer_encrypt
        # Autocrypt replaces earlier Autocrypt keys for the address.
        await db.execute(
            delete(PgpKey).where(
                PgpKey.account_id == account_id,
                PgpKey.source == "autocrypt",
                PgpKey.own.is_(False),
                PgpKey.emails.contains([sender]),
                PgpKey.fingerprint != row.fingerprint,
            )
        )
        learned += 1
    return learned


def _when(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
