"""First-run state: whether an administrator exists, and the one-time setup token."""

from __future__ import annotations

import logging

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from ailabox.auth.crypto import hash_password, hash_token, new_token, tokens_equal
from ailabox.config import Settings
from ailabox.db.models import Account, InstanceSetting, User, utcnow

log = logging.getLogger(__name__)

SETUP_TOKEN_KEY = "setup_token"  # noqa: S105 - a key name


async def needs_setup(db: AsyncSession) -> bool:
    return not (await db.scalar(select(exists().where(User.is_admin.is_(True)))))


async def issue_setup_token(db: AsyncSession, settings: Settings) -> str | None:
    """Make sure a setup token is available while setup is pending.

    Returns the plaintext token if one was generated (the caller logs or prints it),
    or None if setup is complete or the token comes from configuration.
    """
    if not await needs_setup(db):
        return None
    if settings.security.setup_token.get_secret_value():
        return None
    token = new_token(18)
    row = await db.get(InstanceSetting, SETUP_TOKEN_KEY)
    value: dict[str, object] = {"hash": hash_token(token), "issued_at": utcnow().isoformat()}
    if row is None:
        db.add(InstanceSetting(key=SETUP_TOKEN_KEY, value=value))
    else:
        row.value = value
    await db.commit()
    return token


async def check_setup_token(db: AsyncSession, settings: Settings, token: str) -> bool:
    configured = settings.security.setup_token.get_secret_value()
    if configured:
        return tokens_equal(configured, token)
    row = await db.get(InstanceSetting, SETUP_TOKEN_KEY)
    if row is None:
        return False
    return tokens_equal(str(row.value.get("hash", "")), hash_token(token))


async def create_user(
    db: AsyncSession,
    username: str,
    password: str,
    *,
    is_admin: bool,
    account_name: str | None = None,
    must_change_password: bool = False,
) -> User:
    """A person and their own (not yet linked) account. Flushes; the caller commits."""
    account = Account(name=account_name or username)
    db.add(account)
    await db.flush()
    user = User(
        account_id=account.id,
        username=username,
        password_hash=hash_password(password),
        is_admin=is_admin,
        totp_enabled=False,
        must_change_password=must_change_password,
    )
    db.add(user)
    await db.flush()
    return user


async def create_admin(
    db: AsyncSession, username: str, password: str, account_name: str | None = None
) -> User:
    """The first administrator: also uses up the setup token."""
    user = await create_user(db, username, password, is_admin=True, account_name=account_name)
    token_row = await db.get(InstanceSetting, SETUP_TOKEN_KEY)
    if token_row is not None:
        await db.delete(token_row)
    await db.flush()
    return user
