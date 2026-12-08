"""Days: Day View's cards, one per day, from the stored records (see ailabox/dayview.py)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ailabox import dayview
from ailabox.api.v1.mail import Linked
from ailabox.auth.sessions import DB

router = APIRouter(prefix="/days", tags=["days"])


class DayRef(BaseModel):
    message_id: uuid.UUID
    thread_id: str
    subject: str
    sender: str
    received_at: datetime


class DayLine(BaseModel):
    text: str = Field(description="What it says: the record's one line, else the subject.")
    label: str = Field(description="What it's about (an account, a device), if anything.")
    detail: str = Field(description="A reading, or a conversation's first ask.")
    sender: str
    urgency: str | None
    deadline: date | None
    state: str | None = Field(description="firing or resolved, for alerts.")
    trust: str | None = Field(description="trusted, unknown or suspicious.")
    received_at: datetime | None = Field(description="The latest message behind the line.")
    refs: list[DayRef] = Field(description="The messages behind the line, oldest first.")


class DaySection(BaseModel):
    key: str
    title: str
    emoji: str
    lines: list[DayLine]


class DayCard(BaseModel):
    day: date
    sections: list[DaySection]
    footer: str = Field(description="Counted from records, never from a model's output.")
    total: int
    counts: dict[str, int] = Field(
        description="Messages per record status (missing: no record yet)."
    )
    footer_refs: dict[str, list[DayRef]] = Field(
        description="The messages behind each footer count (scam, spam, unclassified, "
        "unread, missing)."
    )


class DaysOut(BaseModel):
    cards: list[DayCard]
    earlier: date | None = Field(description="Pass as `before` for earlier days; null: none.")


@router.get("", response_model=DaysOut)
async def days(
    account: Linked,
    db: DB,
    tz: str = Query("UTC", max_length=64, description="The browser's time zone."),
    before: date | None = Query(None, description="Days before this one; default from today."),
    count: int = Query(7, ge=1, le=dayview.MAX_COUNT),
) -> DaysOut:
    """Day cards, newest first, as far back as records go (30 days)."""
    wanted, earlier = dayview.window(tz, before, count)
    made = await dayview.cards(db, account.id, tz, wanted)
    return DaysOut(
        cards=[DayCard.model_validate(c, from_attributes=True) for c in made],
        earlier=earlier,
    )
