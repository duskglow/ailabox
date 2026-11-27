"""Calendar: the linked mailbox's calendars, events and invitations.

Calendars live in Stalwart (JMAP for Calendars), so phone and desktop apps see the same
events over CalDAV. Stalwart sends and receives invitations (iTIP over email): saving an
event with guests emails them, and an answer updates the organizer's copy. Neutron
expands repeating events itself (neutron/calendars/events.py).
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select

from neutron.api.v1.compose import _identities
from neutron.api.v1.mail import Jmap, Linked, WritePrincipal, _own_message, linked_account
from neutron.auth.sessions import DB
from neutron.calendars.events import (
    DAYS,
    Fields,
    Frequency,
    Occurrence,
    Recurrence,
    address_of,
    event_patch,
    fields,
    find_me,
    new_event,
    occurrence_patch,
    occurrences,
    organizer_address,
    parse_local,
    participants_for,
    valid_zone,
    zone,
)
from neutron.db.models import Account, Contact
from neutron.jmap.client import (
    CALENDARS,
    CALENDARS_PARSE,
    CORE,
    MAIL,
    JmapClient,
    JmapError,
)

router = APIRouter(tags=["calendar"])

USING = (CORE, CALENDARS)
PAGE = 256
MAX_RANGE = timedelta(days=100)
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
RSVP = Literal["accepted", "tentative", "declined"]


# --- models ----------------------------------------------------------------------------


class CalendarOut(BaseModel):
    id: str
    name: str
    color: str | None
    is_default: bool
    is_visible: bool
    may_write: bool


class CalendarIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    color: str | None = Field(default=None, description="#rrggbb")

    @field_validator("color")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        if v is not None and not COLOR_RE.match(v):
            raise ValueError("Use a #rrggbb color.")
        return v


class CalendarPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    color: str | None = None
    is_visible: bool | None = None

    @field_validator("color")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        if v is not None and not COLOR_RE.match(v):
            raise ValueError("Use a #rrggbb color.")
        return v


class RecurrenceIO(BaseModel):
    frequency: Frequency
    interval: int = Field(default=1, ge=1, le=999)
    count: int | None = Field(default=None, ge=1, le=9999)
    until: date | None = None
    by_day: list[str] = Field(default_factory=list, description="Weekly: mo, tu, ... su.")
    custom: bool = Field(
        default=False,
        description="A rule Neutron can't show fully. Send it back unchanged to keep it.",
    )

    @field_validator("by_day")
    @classmethod
    def _days(cls, v: list[str]) -> list[str]:
        if any(d not in DAYS for d in v):
            raise ValueError("Days are mo, tu, we, th, fr, sa, su.")
        return v

    def to_recurrence(self) -> Recurrence:
        return Recurrence(
            frequency=self.frequency,
            interval=self.interval,
            count=self.count,
            until=None if self.count else self.until,
            by_day=list(self.by_day),
            custom=self.custom,
        )


class Guest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    name: str = Field(default="", max_length=200)
    status: str = "needs-action"
    organizer: bool = False


class EventIn(BaseModel):
    calendar_id: str | None = Field(default=None, description="Default: the default calendar.")
    title: str = Field(default="", max_length=500)
    description: str = Field(default="", max_length=20000)
    location: str = Field(default="", max_length=500)
    all_day: bool = False
    start: datetime = Field(description="Local date and time, without an offset.")
    end: datetime = Field(description="Local; for all-day events, the day after the last day.")
    time_zone: str | None = Field(
        default=None, description="IANA name. Leave out for all-day events."
    )
    recurrence: RecurrenceIO | None = None
    guests: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="Email addresses to invite. Changing guests sends invitations or "
        "cancellations by email.",
    )

    @model_validator(mode="after")
    def _check(self) -> EventIn:
        self.start = self.start.replace(tzinfo=None, microsecond=0)
        self.end = self.end.replace(tzinfo=None, microsecond=0)
        if self.end < self.start:
            raise ValueError("The event ends before it starts.")
        if self.time_zone and not valid_zone(self.time_zone):
            raise ValueError("Unknown time zone.")
        if not self.all_day and not self.time_zone:
            raise ValueError("Give a time zone for an event with a time.")
        self.guests = [g.strip() for g in self.guests if g.strip()]
        if any(not re.match(r"^[^@\s<>]+@[^@\s<>]+$", g) for g in self.guests):
            raise ValueError("A guest isn't an email address.")
        return self

    def to_fields(self) -> Fields:
        return Fields(
            title=self.title.strip(),
            description=self.description.strip(),
            location=self.location.strip(),
            all_day=self.all_day,
            start=self.start,
            end=self.end,
            time_zone=None if self.all_day else self.time_zone,
            recurrence=self.recurrence.to_recurrence() if self.recurrence else None,
        )


class EventInstance(BaseModel):
    id: str = Field(description="The event's JMAP id.")
    occurrence: str | None = Field(
        description="For a repeating event, which occurrence (its recurrence id)."
    )
    calendar_ids: list[str]
    title: str
    location: str
    all_day: bool
    start: datetime = Field(description="UTC. For all-day events, see start_date.")
    end: datetime
    start_date: date | None = Field(description="All-day events: the first day.")
    end_date: date | None = Field(description="All-day events: the day after the last day.")
    recurring: bool
    my_status: str | None = Field(description="My answer, if I'm a guest.")
    has_guests: bool


class EventOut(BaseModel):
    id: str
    occurrence: str | None
    calendar_ids: list[str]
    title: str
    description: str
    location: str
    all_day: bool
    start: datetime = Field(description="Local, in time_zone (or floating).")
    end: datetime
    time_zone: str | None
    recurrence: RecurrenceIO | None
    guests: list[Guest]
    organizer: str = Field(description="Organizer's address; empty without guests.")
    is_organizer: bool = Field(description="True if I organise it (or it has no guests).")
    my_status: str | None
    utc_start: datetime
    utc_end: datetime


class RsvpIn(BaseModel):
    status: RSVP


class InvitationOut(BaseModel):
    method: str = Field(description="request, cancel, reply, publish, ...")
    uid: str
    title: str
    location: str
    all_day: bool
    start: datetime = Field(description="UTC")
    end: datetime
    time_zone: str | None
    recurring: bool
    organizer: str
    organizer_name: str
    replies: list[Guest] = Field(description="For a reply: the guests' answers in it.")
    event_id: str | None = Field(description="The event in my calendar, if it's there.")
    my_status: str | None
    can_respond: bool


# --- helpers -----------------------------------------------------------------------------


def _jmap_error(e: JmapError) -> HTTPException:
    return HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"The mail server said: {e}")


async def _call(jmap: JmapClient, account: Account, method: str, args: dict[str, Any]) -> Any:
    try:
        return await jmap.call(method, {"accountId": account.jmap_account_id, **args}, USING)
    except JmapError as e:
        raise _jmap_error(e) from e


async def _set(jmap: JmapClient, account: Account, args: dict[str, Any], what: str) -> Any:
    result = await _call(jmap, account, f"{what}/set", args)
    problems = {**(result.get("notCreated") or {}), **(result.get("notUpdated") or {})}
    problems.update(result.get("notDestroyed") or {})
    if problems:
        problem = next(iter(problems.values()))
        if problem.get("type") == "notFound":
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not found.")
        reason = problem.get("description") or problem.get("type")
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, detail=f"The mail server refused it: {reason}"
        )
    return result


async def _my_addresses(jmap: JmapClient, account: Account) -> set[str]:
    assert account.jmap_account_id
    mine = {(account.email_address or "").lower()}
    try:
        mine.update(i["email"].lower() for i in await _identities(jmap, account.jmap_account_id))
    except JmapError:
        pass
    mine.discard("")
    return mine


async def _calendars(jmap: JmapClient, account: Account) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (await _call(jmap, account, "Calendar/get", {"ids": None}))[
        "list"
    ]
    return items


async def _default_calendar(jmap: JmapClient, account: Account) -> str:
    cals = await _calendars(jmap, account)
    if not cals:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="The mailbox has no calendar.")
    return str(next((c for c in cals if c.get("isDefault")), cals[0])["id"])


async def _event(jmap: JmapClient, account: Account, event_id: str) -> dict[str, Any]:
    result = await _call(jmap, account, "CalendarEvent/get", {"ids": [event_id]})
    if not result.get("list"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such event.")
    event: dict[str, Any] = result["list"][0]
    return event


def _occurrence_of(event: dict[str, Any], occurrence: str, viewer: ZoneInfo) -> Occurrence:
    try:
        rid = parse_local(occurrence)
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Bad occurrence.") from e
    tz = zone(event.get("timeZone"), viewer)
    at = rid.replace(tzinfo=tz)
    for occ in occurrences(event, at - timedelta(days=400), at + timedelta(days=400), viewer):
        if occ.recurrence_id == occurrence:
            return occ
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such occurrence.")


def _guests(event: dict[str, Any]) -> list[Guest]:
    organizer = organizer_address(event).lower()
    out = []
    for p in (event.get("participants") or {}).values():
        if not isinstance(p, dict) or not address_of(p):
            continue
        out.append(
            Guest(
                email=address_of(p),
                name=str(p.get("name") or ""),
                status=str(p.get("participationStatus") or "needs-action"),
                organizer=address_of(p).lower() == organizer,
            )
        )
    out.sort(key=lambda g: (not g.organizer, g.email.lower()))
    return out


def _my_status(event: dict[str, Any], mine: set[str]) -> str | None:
    if not event.get("participants") or organizer_address(event).lower() in mine:
        return None
    key = find_me(event, mine)
    if key is None:
        return None
    return str(event["participants"][key].get("participationStatus") or "needs-action")


def _is_organizer(event: dict[str, Any], mine: set[str]) -> bool:
    return not event.get("participants") or organizer_address(event).lower() in mine


def _recurrence_io(event: dict[str, Any]) -> RecurrenceIO | None:
    r = fields(event).recurrence
    if r is None:
        return None
    return RecurrenceIO(
        frequency=r.frequency,
        interval=r.interval,
        count=r.count,
        until=r.until,
        by_day=r.by_day,
        custom=r.custom,
    )


def _out(
    event: dict[str, Any], mine: set[str], viewer: ZoneInfo, occ: Occurrence | None = None
) -> EventOut:
    shown = occ.event if occ else event
    f = fields(shown)
    tz = zone(shown.get("timeZone"), viewer)
    return EventOut(
        id=event["id"],
        occurrence=occ.recurrence_id if occ else None,
        calendar_ids=sorted(k for k, on in (event.get("calendarIds") or {}).items() if on),
        title=f.title,
        description=f.description,
        location=f.location,
        all_day=f.all_day,
        start=f.start,
        end=f.end,
        time_zone=f.time_zone,
        recurrence=_recurrence_io(event),
        guests=_guests(shown),
        organizer=organizer_address(event) if event.get("participants") else "",
        is_organizer=_is_organizer(event, mine),
        my_status=_my_status(shown, mine),
        utc_start=f.start.replace(tzinfo=tz).astimezone(UTC),
        utc_end=f.end.replace(tzinfo=tz).astimezone(UTC),
    )


def _instance(occ: Occurrence, master: dict[str, Any], mine: set[str]) -> EventInstance:
    e = occ.event
    f = fields(e)
    return EventInstance(
        id=master["id"],
        occurrence=occ.recurrence_id,
        calendar_ids=sorted(k for k, on in (master.get("calendarIds") or {}).items() if on),
        title=f.title,
        location=f.location,
        all_day=occ.all_day,
        start=occ.start.astimezone(UTC),
        end=occ.end.astimezone(UTC),
        start_date=occ.local_start.date() if occ.all_day else None,
        end_date=occ.local_end.date() if occ.all_day else None,
        recurring=occ.recurrence_id is not None,
        my_status=_my_status(e, mine),
        has_guests=bool(e.get("participants")),
    )


def _viewer(tz: str) -> ZoneInfo:
    if not valid_zone(tz):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Unknown time zone.")
    return ZoneInfo(tz)


def _schedule(event: dict[str, Any], mine: set[str]) -> bool:
    """Send scheduling messages (invitations, updates, cancellations)? Only as organizer."""
    return bool(event.get("participants")) and organizer_address(event).lower() in mine


# --- calendars ---------------------------------------------------------------------------


def _calendar_out(c: dict[str, Any]) -> CalendarOut:
    rights = c.get("myRights") or {}
    return CalendarOut(
        id=c["id"],
        name=c.get("name") or "Calendar",
        color=c.get("color"),
        is_default=bool(c.get("isDefault")),
        is_visible=c.get("isVisible", True) is not False,
        may_write=bool(rights.get("mayWriteAll", True)),
    )


@router.get("/calendars", response_model=list[CalendarOut])
async def list_calendars(account: Linked, jmap: Jmap) -> list[CalendarOut]:
    cals = await _calendars(jmap, account)
    cals.sort(key=lambda c: (not c.get("isDefault"), c.get("sortOrder") or 0, c.get("name") or ""))
    return [_calendar_out(c) for c in cals]


@router.post("/calendars", response_model=CalendarOut, status_code=status.HTTP_201_CREATED)
async def create_calendar(
    body: CalendarIn, principal: WritePrincipal, db: DB, jmap: Jmap
) -> CalendarOut:
    account = await linked_account(principal, db)
    new = {"name": body.name.strip(), "isVisible": True, "isSubscribed": True}
    if body.color:
        new["color"] = body.color
    result = await _set(jmap, account, {"create": {"c": new}}, "Calendar")
    made = result["created"]["c"]["id"]
    cal = next(c for c in await _calendars(jmap, account) if c["id"] == made)
    return _calendar_out(cal)


@router.patch("/calendars/{calendar_id}", response_model=CalendarOut)
async def update_calendar(
    calendar_id: str, body: CalendarPatch, principal: WritePrincipal, db: DB, jmap: Jmap
) -> CalendarOut:
    account = await linked_account(principal, db)
    patch: dict[str, Any] = {}
    if body.name is not None:
        patch["name"] = body.name.strip()
    if body.color is not None:
        patch["color"] = body.color
    if body.is_visible is not None:
        patch["isVisible"] = body.is_visible
    if patch:
        await _set(jmap, account, {"update": {calendar_id: patch}}, "Calendar")
    cal = next((c for c in await _calendars(jmap, account) if c["id"] == calendar_id), None)
    if cal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such calendar.")
    return _calendar_out(cal)


@router.delete("/calendars/{calendar_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_calendar(calendar_id: str, principal: WritePrincipal, db: DB, jmap: Jmap) -> None:
    """Delete a calendar and its events. The default calendar can't be deleted."""
    account = await linked_account(principal, db)
    cal = next((c for c in await _calendars(jmap, account) if c["id"] == calendar_id), None)
    if cal is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such calendar.")
    if cal.get("isDefault"):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="The default calendar stays.")
    await _set(jmap, account, {"destroy": [calendar_id], "onDestroyRemoveEvents": True}, "Calendar")


# --- events ------------------------------------------------------------------------------


async def _events_between(
    jmap: JmapClient, account: Account, start: datetime, end: datetime
) -> list[dict[str, Any]]:
    """Events (masters) that may have an occurrence in the range, with a day's margin."""
    flt = {
        "after": (start - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "before": (end + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    ids: list[str] = []
    while True:
        page = await _call(
            jmap,
            account,
            "CalendarEvent/query",
            {"filter": flt, "position": len(ids), "limit": PAGE},
        )
        ids.extend(page.get("ids") or [])
        if not page.get("ids") or len(page["ids"]) < PAGE:
            break
    events: list[dict[str, Any]] = []
    for i in range(0, len(ids), PAGE):
        got = await _call(jmap, account, "CalendarEvent/get", {"ids": ids[i : i + PAGE]})
        events.extend(got.get("list") or [])
    return events


@router.get("/calendar/events", response_model=list[EventInstance])
async def list_events(
    account: Linked,
    jmap: Jmap,
    start: Annotated[datetime, Query(description="Range start (with an offset, or UTC).")],
    end: Annotated[datetime, Query(description="Range end, exclusive.")],
    tz: Annotated[str, Query(description="Viewer's IANA time zone, for floating events.")] = "UTC",
) -> list[EventInstance]:
    """Event occurrences in a range (up to 100 days), repeats expanded, in start order."""
    viewer = _viewer(tz)
    start = start if start.tzinfo else start.replace(tzinfo=UTC)
    end = end if end.tzinfo else end.replace(tzinfo=UTC)
    if end <= start or end - start > MAX_RANGE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Ask for up to 100 days at a time."
        )
    mine = await _my_addresses(jmap, account)
    out: list[EventInstance] = []
    for event in await _events_between(jmap, account, start, end):
        for occ in occurrences(event, start, end, viewer):
            out.append(_instance(occ, event, mine))
    out.sort(key=lambda i: (i.start, not i.all_day, i.title))
    return out


@router.get("/calendar/events/{event_id}", response_model=EventOut)
async def get_event(
    event_id: str,
    account: Linked,
    jmap: Jmap,
    occurrence: Annotated[str | None, Query()] = None,
    tz: str = "UTC",
) -> EventOut:
    """An event; with ``occurrence``, that occurrence of a repeating event."""
    viewer = _viewer(tz)
    event = await _event(jmap, account, event_id)
    occ = _occurrence_of(event, occurrence, viewer) if occurrence else None
    return _out(event, await _my_addresses(jmap, account), viewer, occ)


async def _guest_names(db: DB, account: Account, guests: list[str]) -> list[tuple[str, str]]:
    """Guests with names from my contacts, where I have them."""
    if not guests:
        return []
    lowered = [g.lower() for g in guests]
    rows = (
        await db.execute(
            select(Contact.name, func.unnest(Contact.emails).label("e")).where(
                Contact.account_id == account.id
            )
        )
    ).all()
    names = {r.e.lower(): r.name for r in rows if r.e and r.e.lower() in lowered}
    return [(g, names.get(g.lower(), "")) for g in guests]


async def _organizer(account: Account, jmap: JmapClient) -> tuple[str, str]:
    assert account.jmap_account_id
    address = account.email_address or ""
    name = ""
    try:
        for i in await _identities(jmap, account.jmap_account_id):
            if i["email"].lower() == address.lower() and i.get("name") not in (None, address):
                name = i["name"]
    except JmapError:
        pass
    if not address:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="The mailbox has no address.")
    return address, name


@router.post("/calendar/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(
    body: EventIn, principal: WritePrincipal, db: DB, jmap: Jmap, tz: str = "UTC"
) -> EventOut:
    """Add an event. With guests, Stalwart emails them an invitation."""
    account = await linked_account(principal, db)
    viewer = _viewer(tz)
    calendar = body.calendar_id or await _default_calendar(jmap, account)
    event = new_event(body.to_fields(), calendar)
    if body.guests:
        address, name = await _organizer(account, jmap)
        event["participants"] = participants_for(
            address, name, await _guest_names(db, account, body.guests)
        )
    result = await _set(
        jmap,
        account,
        {"create": {"e": event}, "sendSchedulingMessages": bool(body.guests)},
        "CalendarEvent",
    )
    made = await _event(jmap, account, result["created"]["e"]["id"])
    return _out(made, await _my_addresses(jmap, account), viewer)


def _guest_patch(
    event: dict[str, Any], guests: list[tuple[str, str]], organizer: tuple[str, str]
) -> dict[str, Any] | None:
    """New participants for a changed guest list, keeping existing entries and answers."""
    current = {
        address_of(p).lower(): (str(k), p)
        for k, p in (event.get("participants") or {}).items()
        if isinstance(p, dict)
    }
    org = organizer[0].lower()
    wanted = {g.lower(): (g, n) for g, n in guests if g.lower() != org}
    if {a for a in current if a != org} == set(wanted):
        return None
    if not wanted:
        return {"participants": None}
    if not current:
        return {"participants": participants_for(organizer[0], organizer[1], guests)}
    people = {k: p for a, (k, p) in current.items() if a == org or a in wanted}
    if org not in current:
        people["o"] = participants_for(organizer[0], organizer[1], [])["o"]
    n = 0
    for address, (g, name) in wanted.items():
        if address in current:
            continue
        n += 1
        while f"g{n}" in people:
            n += 1
        people[f"g{n}"] = participants_for(organizer[0], "", [(g, name)])["a1"]
    return {"participants": people}


@router.put("/calendar/events/{event_id}", response_model=EventOut)
async def update_event(
    event_id: str,
    body: EventIn,
    principal: WritePrincipal,
    db: DB,
    jmap: Jmap,
    occurrence: Annotated[
        str | None, Query(description="Change only this occurrence of a repeating event.")
    ] = None,
    tz: str = "UTC",
) -> EventOut:
    """Save an event. Only changed fields are written; guests get an update."""
    account = await linked_account(principal, db)
    viewer = _viewer(tz)
    mine = await _my_addresses(jmap, account)
    event = await _event(jmap, account, event_id)
    if not _is_organizer(event, mine):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Only the organizer can change this event."
        )
    if occurrence:
        occ = _occurrence_of(event, occurrence, viewer)
        override = occurrence_patch(occ.event, body.to_fields())
        if override:
            overrides = dict(event.get("recurrenceOverrides") or {})
            overrides[occurrence] = {**(overrides.get(occurrence) or {}), **override}
            await _set(
                jmap,
                account,
                {
                    "update": {event_id: {"recurrenceOverrides": overrides}},
                    "sendSchedulingMessages": _schedule(event, mine),
                },
                "CalendarEvent",
            )
        event = await _event(jmap, account, event_id)
        return _out(event, mine, viewer, _occurrence_of(event, occurrence, viewer))
    patch = event_patch(event, body.to_fields())
    if body.calendar_id and not (event.get("calendarIds") or {}).get(body.calendar_id):
        patch["calendarIds"] = {body.calendar_id: True}
    guests = None
    if body.guests or event.get("participants"):
        organizer = (
            (organizer_address(event), "")
            if event.get("participants")
            else await _organizer(account, jmap)
        )
        guests = _guest_patch(event, await _guest_names(db, account, body.guests), organizer)
        if guests:
            patch.update(guests)
    if patch:
        # Guests (old and new) hear about changes; an event without guests sends nothing.
        send = _schedule(event, mine) or bool(guests)
        await _set(
            jmap,
            account,
            {"update": {event_id: patch}, "sendSchedulingMessages": send},
            "CalendarEvent",
        )
    return _out(await _event(jmap, account, event_id), mine, viewer)


@router.delete("/calendar/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_event(
    event_id: str,
    principal: WritePrincipal,
    db: DB,
    jmap: Jmap,
    occurrence: Annotated[str | None, Query(description="Remove only this occurrence.")] = None,
) -> None:
    """Delete an event, or one occurrence. As organizer, guests get a cancellation."""
    account = await linked_account(principal, db)
    mine = await _my_addresses(jmap, account)
    event = await _event(jmap, account, event_id)
    send = _schedule(event, mine)
    if occurrence:
        overrides = dict(event.get("recurrenceOverrides") or {})
        overrides[occurrence] = {"excluded": True}
        args: dict[str, Any] = {"update": {event_id: {"recurrenceOverrides": overrides}}}
    else:
        args = {"destroy": [event_id]}
    await _set(jmap, account, {**args, "sendSchedulingMessages": send}, "CalendarEvent")


@router.post("/calendar/events/{event_id}/rsvp", response_model=EventOut)
async def rsvp(
    event_id: str, body: RsvpIn, principal: WritePrincipal, db: DB, jmap: Jmap, tz: str = "UTC"
) -> EventOut:
    """Answer an invitation. The organizer is told by email."""
    account = await linked_account(principal, db)
    viewer = _viewer(tz)
    mine = await _my_addresses(jmap, account)
    event = await _event(jmap, account, event_id)
    key = find_me(event, mine)
    if key is None or _is_organizer(event, mine):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="You're not a guest of this event.")
    await _set(
        jmap,
        account,
        {
            "update": {event_id: {f"participants/{key}/participationStatus": body.status}},
            "sendSchedulingMessages": True,
        },
        "CalendarEvent",
    )
    return _out(await _event(jmap, account, event_id), mine, viewer)


# --- invitations in mail -----------------------------------------------------------------


def _calendar_part(structure: dict[str, Any] | None) -> dict[str, Any] | None:
    if not structure:
        return None
    ctype = (structure.get("type") or "").lower()
    name = (structure.get("name") or "").lower()
    if structure.get("blobId") and (
        ctype in ("text/calendar", "application/ics") or name.endswith(".ics")
    ):
        return structure
    for sub in structure.get("subParts") or []:
        found = _calendar_part(sub)
        if found:
            return found
    return None


async def _invitation_source(
    db: DB, jmap: JmapClient, account: Account, message_id: uuid.UUID
) -> tuple[str, list[dict[str, Any]]]:
    """The invitation's method and its parsed events, from the message's calendar part."""
    m = await _own_message(db, account, message_id)
    assert account.jmap_account_id
    try:
        got = await jmap.call(
            "Email/get",
            {
                "accountId": account.jmap_account_id,
                "ids": [m.jmap_id],
                "properties": ["bodyStructure"],
                "bodyProperties": ["type", "blobId", "name", "subParts"],
            },
            (CORE, MAIL),
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    part = _calendar_part((got.get("list") or [{}])[0].get("bodyStructure"))
    if part is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No invitation in this message.")
    method = "publish"
    try:
        resp = await jmap.download(account.jmap_account_id, part["blobId"])
        try:
            raw = (await resp.aread())[:2_000_000].decode("utf-8", "replace")
        finally:
            await resp.aclose()
        found = re.search(r"^METHOD:([A-Za-z-]+)", raw, re.MULTILINE)
        if found:
            method = found.group(1).lower()
        parsed = await jmap.call(
            "CalendarEvent/parse",
            {"accountId": account.jmap_account_id, "blobIds": [part["blobId"]]},
            (CORE, CALENDARS, CALENDARS_PARSE),
        )
    except JmapError as e:
        raise _jmap_error(e) from e
    events = [
        e
        for e in ((parsed.get("parsed") or {}).get(part["blobId"]) or [])
        if isinstance(e, dict) and e.get("@type", "Event") == "Event"
    ]
    if not events:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="The invitation can't be read.")
    return method, events


async def _by_uid(jmap: JmapClient, account: Account, uid: str) -> dict[str, Any] | None:
    found = await _call(jmap, account, "CalendarEvent/query", {"filter": {"uid": uid}})
    if not found.get("ids"):
        return None
    got = await _call(jmap, account, "CalendarEvent/get", {"ids": found["ids"][:1]})
    event: dict[str, Any] | None = (got.get("list") or [None])[0]
    return event


async def _invitation(
    db: DB, jmap: JmapClient, account: Account, message_id: uuid.UUID
) -> tuple[InvitationOut, dict[str, Any]]:
    method, events = await _invitation_source(db, jmap, account, message_id)
    master = next((e for e in events if not e.get("recurrenceId")), events[0])
    mine = await _my_addresses(jmap, account)
    uid = str(master.get("uid") or "")
    mine_event = await _by_uid(jmap, account, uid) if uid else None
    f = fields(master)
    tz = zone(master.get("timeZone"), ZoneInfo("UTC"))
    organizer = organizer_address(master)
    org_name = next(
        (
            str(p.get("name") or "")
            for p in (master.get("participants") or {}).values()
            if isinstance(p, dict) and address_of(p).lower() == organizer.lower()
        ),
        "",
    )
    shown = mine_event or master
    my_status = _my_status(shown, mine)
    return (
        InvitationOut(
            method=method,
            uid=uid,
            title=f.title,
            location=f.location,
            all_day=f.all_day,
            start=f.start.replace(tzinfo=tz).astimezone(UTC),
            end=f.end.replace(tzinfo=tz).astimezone(UTC),
            time_zone=f.time_zone,
            recurring=bool(master.get("recurrenceRules")),
            organizer=organizer,
            organizer_name=org_name,
            replies=_guests(master) if method == "reply" else [],
            event_id=mine_event["id"] if mine_event else None,
            my_status=my_status,
            can_respond=method == "request"
            and find_me(master, mine) is not None
            and organizer.lower() not in mine,
        ),
        master,
    )


@router.get("/messages/{message_id}/invitation", response_model=InvitationOut)
async def get_invitation(
    message_id: uuid.UUID, account: Linked, db: DB, jmap: Jmap, response: Response
) -> InvitationOut:
    """The calendar invitation (or reply, or cancellation) in a message."""
    response.headers["Cache-Control"] = "private, no-store"
    return (await _invitation(db, jmap, account, message_id))[0]


@router.post("/messages/{message_id}/invitation/add", response_model=InvitationOut)
async def add_invitation(
    message_id: uuid.UUID, principal: WritePrincipal, db: DB, jmap: Jmap
) -> InvitationOut:
    """Put an invitation's event in my default calendar (without answering it yet)."""
    account = await linked_account(principal, db)
    invitation, master = await _invitation(db, jmap, account, message_id)
    if invitation.event_id:
        return invitation
    if invitation.method not in ("request", "publish"):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This isn't an invitation.")
    calendar = await _default_calendar(jmap, account)
    event = {
        k: v for k, v in master.items() if k not in ("id", "calendarIds", "method", "isOrigin")
    }
    event["calendarIds"] = {calendar: True}
    await _set(jmap, account, {"create": {"e": event}}, "CalendarEvent")
    return (await _invitation(db, jmap, account, message_id))[0]
