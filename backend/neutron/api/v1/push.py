"""Notifications: devices (browsers and installed apps) that get Web Push for new mail."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from neutron.api.v1.mail import Linked, WritePrincipal, linked_account
from neutron.auth.sessions import DB, AppSettings
from neutron.db.models import PushSubscription
from neutron.push import notify, webpush

router = APIRouter(tags=["notifications"])


class PushKey(BaseModel):
    public_key: str = Field(description="VAPID application server key (base64url).")


class SubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=20, max_length=200)
    auth: str = Field(min_length=8, max_length=100)


class SubscriptionIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    keys: SubscriptionKeys
    label: str = Field(default="", max_length=200, description="e.g. Firefox on Android")


class SubscriptionOut(BaseModel):
    id: uuid.UUID
    label: str
    endpoint_host: str
    created_at: datetime
    last_sent_at: datetime | None


class Unsubscribe(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)


class PushSettings(BaseModel):
    details: bool = Field(
        description='Show the sender and subject. Off: just "New mail", also on the lock screen.'
    )


class TestResult(BaseModel):
    sent: int
    failed: int


def _out(s: PushSubscription) -> SubscriptionOut:
    from urllib.parse import urlsplit

    return SubscriptionOut(
        id=s.id,
        label=s.label or "This browser",
        endpoint_host=urlsplit(s.endpoint).hostname or "",
        created_at=s.created_at,
        last_sent_at=s.last_sent_at,
    )


@router.get("/push/key", response_model=PushKey)
async def push_key(account: Linked, db: DB) -> PushKey:
    """The key to subscribe with (pushManager.subscribe's applicationServerKey)."""
    return PushKey(public_key=(await webpush.load_vapid(db)).public_key)


@router.get("/push/subscriptions", response_model=list[SubscriptionOut])
async def list_subscriptions(account: Linked, db: DB) -> list[SubscriptionOut]:
    rows = await db.scalars(
        select(PushSubscription)
        .where(PushSubscription.account_id == account.id)
        .order_by(PushSubscription.created_at)
    )
    return [_out(r) for r in rows]


@router.post("/push/subscriptions", response_model=SubscriptionOut)
async def subscribe(body: SubscriptionIn, principal: WritePrincipal, db: DB) -> SubscriptionOut:
    """Turn on notifications for this browser."""
    account = await linked_account(principal, db)
    if not body.endpoint.startswith("https://"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Not a push endpoint.")
    row = await db.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == body.endpoint)
    )
    if row is None:
        row = PushSubscription(endpoint=body.endpoint, account_id=account.id, failures=0)
        db.add(row)
    row.account_id = account.id  # a browser that signs in to another account moves with it
    row.p256dh = body.keys.p256dh
    row.auth = body.keys.auth
    row.label = body.label.strip()[:200]
    row.failures = 0
    await db.commit()
    await db.refresh(row)
    return _out(row)


@router.post("/push/unsubscribe", status_code=status.HTTP_204_NO_CONTENT)
async def unsubscribe(body: Unsubscribe, principal: WritePrincipal, db: DB) -> None:
    """Turn off notifications for this browser."""
    account = await linked_account(principal, db)
    await db.execute(
        delete(PushSubscription).where(
            PushSubscription.account_id == account.id, PushSubscription.endpoint == body.endpoint
        )
    )
    await db.commit()


@router.delete("/push/subscriptions/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_subscription(
    subscription_id: uuid.UUID, principal: WritePrincipal, db: DB
) -> None:
    """Stop notifying a device."""
    account = await linked_account(principal, db)
    await db.execute(
        delete(PushSubscription).where(
            PushSubscription.account_id == account.id, PushSubscription.id == subscription_id
        )
    )
    await db.commit()


@router.post("/push/test", response_model=TestResult)
async def test_push(principal: WritePrincipal, db: DB, settings: AppSettings) -> TestResult:
    """Send a test notification to every device."""
    account = await linked_account(principal, db)
    sent, failed = await notify.deliver(
        db,
        settings,
        account.id,
        {"title": "Neutron", "body": "Notifications are working.", "test": True},
    )
    return TestResult(sent=sent, failed=failed)


@router.get("/push/settings", response_model=PushSettings)
async def get_push_settings(account: Linked) -> PushSettings:
    return PushSettings(details=notify.push_settings(account).details)


@router.put("/push/settings", response_model=PushSettings)
async def put_push_settings(body: PushSettings, principal: WritePrincipal, db: DB) -> PushSettings:
    account = await linked_account(principal, db)
    account.preferences = {**(account.preferences or {}), "push": body.model_dump()}
    await db.commit()
    return body
