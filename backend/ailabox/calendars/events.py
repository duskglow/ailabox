"""Calendar events: JSCalendar (RFC 8984) to Ailabox's fields, and back, and repeats.

Stalwart stores events as JSCalendar objects but doesn't expand repeating events into
occurrences, so Ailabox does it here with dateutil. A repeating event's occurrences
follow its own time zone, so a 9:00 meeting in Lisbon stays at 9:00 there across
daylight-saving changes. An event without a time zone ("floating", like most all-day
events) happens at the same wall-clock time wherever the viewer is.

Editing writes only the properties whose values changed, so details Ailabox doesn't
edit (alerts, attachments, a repeat rule it can't show) stay as they were.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil import rrule

Frequency = Literal["daily", "weekly", "monthly", "yearly"]
Status = Literal["needs-action", "accepted", "tentative", "declined", "delegated"]

DAYS = ["mo", "tu", "we", "th", "fr", "sa", "su"]
_RRULE_DAYS = [rrule.MO, rrule.TU, rrule.WE, rrule.TH, rrule.FR, rrule.SA, rrule.SU]
_FREQ: dict[str, Literal[0, 1, 2, 3, 4, 5, 6]] = {
    "yearly": rrule.YEARLY,
    "monthly": rrule.MONTHLY,
    "weekly": rrule.WEEKLY,
    "daily": rrule.DAILY,
    "hourly": rrule.HOURLY,
    # Minutely and secondly repeats aren't expanded (calendar apps don't make them, and
    # they're a way to make expansion run forever); such an event shows once.
}
MAX_OCCURRENCES = 2000  # per event and request; a guard against runaway rules
# Steps through a rule from its start, per event and request. Invitations are untrusted
# input: an hourly rule from 1970 is about half a million steps to reach today.
MAX_STEPS = 200_000

_DURATION_RE = re.compile(
    r"^(?P<sign>[-+])?P(?:(?P<w>\d+)W)?(?:(?P<d>\d+)D)?"
    r"(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


# --- small conversions -------------------------------------------------------------


def parse_duration(value: Any) -> timedelta:
    """An ISO 8601 duration as JSCalendar writes it (P1D, PT1H30M, P1W)."""
    m = _DURATION_RE.match(str(value or "PT0S").strip().upper())
    if not m:
        return timedelta(0)
    d = timedelta(
        weeks=int(m["w"] or 0),
        days=int(m["d"] or 0),
        hours=int(m["h"] or 0),
        minutes=int(m["m"] or 0),
        seconds=float(m["s"] or 0),
    )
    return -d if m["sign"] == "-" else d


def format_duration(d: timedelta) -> str:
    if d <= timedelta(0):
        return "PT0S"
    days, rest = d.days, int(d.total_seconds()) - d.days * 86400
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    out = "P" + (f"{days}D" if days else "")
    time = (f"{hours}H" if hours else "") + (f"{minutes}M" if minutes else "")
    time += f"{seconds}S" if seconds else ""
    return out + ("T" + time if time else "") if (days or time) else "PT0S"


def parse_local(value: Any) -> datetime:
    """A JSCalendar LocalDateTime (no offset). A trailing Z or offset is dropped."""
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1]
    dt = datetime.fromisoformat(text)
    return dt.replace(tzinfo=None, microsecond=0)


def local_key(dt: datetime) -> str:
    """The LocalDateTime string JSCalendar uses for recurrence ids."""
    return dt.replace(microsecond=0).isoformat()


def zone(name: Any, fallback: ZoneInfo) -> ZoneInfo:
    if not name:
        return fallback
    if str(name).upper() in ("UTC", "ETC/UTC", "Z", "GMT"):
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError):
        return fallback


def valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def apply_patch(obj: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Apply a JSCalendar PatchObject (keys are JSON pointer paths) to a copy."""
    out = copy.deepcopy(obj)
    for path, value in patch.items():
        keys = [k.replace("~1", "/").replace("~0", "~") for k in path.lstrip("/").split("/")]
        target = out
        for k in keys[:-1]:
            nxt = target.get(k)
            if not isinstance(nxt, dict):
                nxt = {}
                target[k] = nxt
            target = nxt
        if value is None:
            target.pop(keys[-1], None)
        else:
            target[keys[-1]] = copy.deepcopy(value)
    return out


# --- repeats -----------------------------------------------------------------------


@dataclass
class Recurrence:
    frequency: Frequency
    interval: int = 1
    count: int | None = None
    until: date | None = None  # last day it can happen on, in the event's time zone
    by_day: list[str] = field(default_factory=list)  # weekly: "mo".."su"
    custom: bool = False  # a rule Ailabox can't show fully; kept unless changed


_SIMPLE_RULE_KEYS = {"@type", "frequency", "interval", "count", "until", "byDay", "rscale", "skip"}


def recurrence_of(event: dict[str, Any]) -> Recurrence | None:
    rules = event.get("recurrenceRules") or []
    if not rules:
        return None
    rule = rules[0]
    freq = rule.get("frequency")
    simple = freq in ("daily", "weekly", "monthly", "yearly") and len(rules) == 1
    simple = simple and not event.get("excludedRecurrenceRules")
    simple = simple and set(rule) <= _SIMPLE_RULE_KEYS
    by_day = []
    for d in rule.get("byDay") or []:
        if d.get("nthOfPeriod") or freq != "weekly":
            simple = False
        if d.get("day") in DAYS:
            by_day.append(d["day"])
    until = None
    if rule.get("until"):
        try:
            until = parse_local(rule["until"]).date()
        except ValueError:
            simple = False
    return Recurrence(
        frequency=freq if freq in ("daily", "weekly", "monthly", "yearly") else "daily",
        interval=max(1, int(rule.get("interval") or 1)),
        count=int(rule["count"]) if rule.get("count") else None,
        until=until,
        by_day=by_day,
        custom=not simple,
    )


def rule_of(r: Recurrence) -> dict[str, Any]:
    rule: dict[str, Any] = {"@type": "RecurrenceRule", "frequency": r.frequency}
    if r.interval > 1:
        rule["interval"] = r.interval
    if r.count:
        rule["count"] = r.count
    elif r.until:
        rule["until"] = f"{r.until.isoformat()}T23:59:59"
    if r.frequency == "weekly" and r.by_day:
        rule["byDay"] = [{"@type": "NDay", "day": d} for d in DAYS if d in r.by_day]
    return rule


def _nday(value: dict[str, Any]) -> rrule.weekday | None:
    day = value.get("day")
    if day not in DAYS:
        return None
    wd = _RRULE_DAYS[DAYS.index(day)]
    nth = value.get("nthOfPeriod")
    return wd(int(nth)) if nth else wd


def _to_rrule(rule: dict[str, Any], dtstart: datetime) -> rrule.rrule | None:
    """The rule as a dateutil rrule, or None if it can't be used (a malformed rule in one
    invitation mustn't break the calendar)."""
    try:
        return _make_rrule(rule, dtstart)
    except (TypeError, ValueError, KeyError, OverflowError):
        return None


def _bounded(r: rrule.rrule, lo: datetime, hi: datetime) -> list[datetime]:
    """The rule's dates from lo to hi, stepping through it from its start at most
    ``MAX_STEPS`` times."""
    out: list[datetime] = []
    for n, dt in enumerate(r):
        if n >= MAX_STEPS or dt > hi or len(out) >= MAX_OCCURRENCES:
            break
        if dt >= lo:
            out.append(dt)
    return out


def _make_rrule(rule: dict[str, Any], dtstart: datetime) -> rrule.rrule | None:
    freq = _FREQ.get(str(rule.get("frequency")))
    if freq is None:
        return None
    kw: dict[str, Any] = {"dtstart": dtstart, "interval": max(1, int(rule.get("interval") or 1))}
    if rule.get("count"):
        kw["count"] = int(rule["count"])
    elif rule.get("until"):
        kw["until"] = parse_local(rule["until"])
    if rule.get("firstDayOfWeek") in DAYS:
        kw["wkst"] = DAYS.index(rule["firstDayOfWeek"])
    days = [d for d in (_nday(v) for v in rule.get("byDay") or []) if d is not None]
    if days:
        kw["byweekday"] = days
    simple_lists = {
        "byMonthDay": "bymonthday",
        "byYearDay": "byyearday",
        "byWeekNo": "byweekno",
        "byHour": "byhour",
        "byMinute": "byminute",
        "bySecond": "bysecond",
        "bySetPosition": "bysetpos",
    }
    for key, arg in simple_lists.items():
        if rule.get(key):
            kw[arg] = [int(v) for v in rule[key]]
    if rule.get("byMonth"):
        # Leap months ("5L") only exist in other calendar scales; skip them.
        months = [int(m) for m in rule["byMonth"] if str(m).isdigit()]
        if months:
            kw["bymonth"] = months
    try:
        return rrule.rrule(freq, **kw)
    except ValueError:
        return None


@dataclass
class Occurrence:
    recurrence_id: str | None  # None for an event that doesn't repeat
    event: dict[str, Any]  # the event with this occurrence's overrides applied
    start: datetime  # aware
    end: datetime  # aware
    all_day: bool
    local_start: datetime  # naive, in the event's own time zone (or floating)
    local_end: datetime


def _occurrence(rid: str | None, props: dict[str, Any], viewer: ZoneInfo) -> Occurrence | None:
    try:
        local_start = parse_local(props["start"])
    except (KeyError, ValueError):
        return None
    local_end = local_start + parse_duration(props.get("duration"))
    tz = zone(props.get("timeZone"), viewer)
    return Occurrence(
        recurrence_id=rid,
        event=props,
        start=local_start.replace(tzinfo=tz),
        end=local_end.replace(tzinfo=tz),
        all_day=bool(props.get("showWithoutTime")),
        local_start=local_start,
        local_end=local_end,
    )


def occurrences(
    event: dict[str, Any], start: datetime, end: datetime, viewer: ZoneInfo
) -> list[Occurrence]:
    """The event's occurrences that overlap [start, end) (aware datetimes)."""
    if event.get("@type", "Event") != "Event":
        return []
    rules = event.get("recurrenceRules") or []
    overrides: dict[str, Any] = event.get("recurrenceOverrides") or {}
    if not rules and not overrides:
        one = _occurrence(None, event, viewer)
        return [one] if one and one.end > start and one.start < end else []
    try:
        base = parse_local(event["start"])
    except (KeyError, ValueError):
        return []
    tz = zone(event.get("timeZone"), viewer)
    length = parse_duration(event.get("duration"))
    # Candidate recurrence ids, in local time, with a margin for zones and length.
    lo = start.astimezone(tz).replace(tzinfo=None) - length - timedelta(days=1)
    hi = end.astimezone(tz).replace(tzinfo=None) + timedelta(days=1)
    ids: set[datetime] = set()
    if lo <= base <= hi:
        ids.add(base)  # the start is always an occurrence
    excluded: set[datetime] = set()
    for rule in rules:
        r = _to_rrule(rule, base)
        if r is None:
            continue
        ids.update(_bounded(r, lo, hi))
    for rule in event.get("excludedRecurrenceRules") or []:
        r = _to_rrule(rule, base)
        if r is not None:
            excluded.update(_bounded(r, lo, hi))
    patches: dict[datetime, dict[str, Any]] = {}
    for key, patch in overrides.items():
        try:
            rid = parse_local(key)
        except ValueError:
            continue
        if (patch or {}).get("excluded"):
            excluded.add(rid)
        else:
            patches[rid] = patch or {}
            ids.add(rid)  # an added date, or an occurrence that may have moved
    master = {k: v for k, v in event.items() if k not in ("recurrenceOverrides",)}
    out: list[Occurrence] = []
    for rid in sorted(ids - excluded):
        # RFC 8984: an override patches the master as it is at that occurrence.
        props = {**master, "start": local_key(rid)}
        if rid in patches:
            props = apply_patch(props, patches[rid])
        props["recurrenceId"] = local_key(rid)
        occ = _occurrence(local_key(rid), props, viewer)
        if occ and occ.end > start and occ.start < end:
            out.append(occ)
        if len(out) >= MAX_OCCURRENCES:
            break
    return out


# --- fields Ailabox edits ------------------------------------------------------------


@dataclass
class Fields:
    title: str = ""
    description: str = ""
    location: str = ""
    all_day: bool = False
    start: datetime = field(default_factory=lambda: datetime(2000, 1, 1))  # naive local
    end: datetime = field(default_factory=lambda: datetime(2000, 1, 1, 1))  # naive local
    time_zone: str | None = None
    recurrence: Recurrence | None = None


def _first(values: Any, key: str) -> str:
    if not isinstance(values, dict):
        return ""
    for v in values.values():
        if isinstance(v, dict) and str(v.get(key) or "").strip():
            return str(v[key]).strip()
    return ""


def fields(event: dict[str, Any]) -> Fields:
    start = parse_local(event.get("start") or "2000-01-01T00:00:00")
    all_day = bool(event.get("showWithoutTime"))
    return Fields(
        title=str(event.get("title") or ""),
        description=str(event.get("description") or ""),
        location=_first(event.get("locations"), "name"),
        all_day=all_day,
        start=start,
        end=start + parse_duration(event.get("duration")),
        time_zone=None if all_day else (event.get("timeZone") or None),
        recurrence=recurrence_of(event),
    )


def _properties(f: Fields) -> dict[str, Any]:
    """The JSCalendar properties for these fields; None removes one."""
    start = f.start.replace(hour=0, minute=0, second=0) if f.all_day else f.start
    end = max(f.end, start)
    if f.all_day:
        end = max(end.replace(hour=0, minute=0, second=0), start + timedelta(days=1))
    return {
        "title": f.title,
        "description": f.description or None,
        "locations": ({"l1": {"@type": "Location", "name": f.location}} if f.location else None),
        "start": local_key(start),
        "duration": format_duration(end - start),
        "timeZone": None if f.all_day else f.time_zone,
        "showWithoutTime": True if f.all_day else None,
        "recurrenceRules": [rule_of(f.recurrence)] if f.recurrence else None,
    }


# Which properties each field writes, for patches.
_FIELD_PROPERTIES = {
    "title": ("title",),
    "description": ("description",),
    "location": ("locations",),
    "all_day": ("start", "duration", "timeZone", "showWithoutTime"),
    "start": ("start", "duration"),
    "end": ("duration",),
    "time_zone": ("timeZone",),
    "recurrence": ("recurrenceRules",),
}


def new_event(f: Fields, calendar_id: str) -> dict[str, Any]:
    event: dict[str, Any] = {"@type": "Event", "calendarIds": {calendar_id: True}}
    event.update({k: v for k, v in _properties(f).items() if v is not None})
    return event


def event_patch(event: dict[str, Any], f: Fields) -> dict[str, Any]:
    """A CalendarEvent/set patch for the fields that changed.

    A custom repeat rule sent back unchanged is left alone.
    """
    current = fields(event)
    if f.recurrence and f.recurrence.custom:
        f.recurrence = current.recurrence  # can't be edited here; keep the original
    wanted = _properties(f)
    patch: dict[str, Any] = {}
    for attr, props in _FIELD_PROPERTIES.items():
        if getattr(current, attr) != getattr(f, attr):
            for p in props:
                patch[p] = wanted[p]
    return patch


def occurrence_patch(occurrence: dict[str, Any], f: Fields) -> dict[str, Any]:
    """The override for one occurrence of a repeating event: only what differs.

    The time zone, all-day setting and repeat belong to the whole series.
    """
    current = fields(occurrence)
    f.all_day, f.time_zone, f.recurrence = current.all_day, current.time_zone, current.recurrence
    wanted = _properties(f)
    patch: dict[str, Any] = {}
    for attr in ("title", "description", "location", "start", "end"):
        if getattr(current, attr) != getattr(f, attr):
            for p in _FIELD_PROPERTIES[attr]:
                patch[p] = wanted[p]  # None removes it for this occurrence only
    return patch


# --- people ------------------------------------------------------------------------


def mailto(address: str) -> str:
    return f"mailto:{address}"


def address_of(participant: dict[str, Any]) -> str:
    """A participant's email address, from calendarAddress (mailto:) or email."""
    value = str(participant.get("calendarAddress") or "")
    if value.lower().startswith("mailto:"):
        return value[7:].strip()
    return str(participant.get("email") or "").strip()


def find_me(event: dict[str, Any], mine: set[str]) -> str | None:
    """The key of my participant entry (an attendee with one of my addresses)."""
    for key, p in (event.get("participants") or {}).items():
        if isinstance(p, dict) and address_of(p).lower() in mine:
            return str(key)
    return None


def organizer_address(event: dict[str, Any]) -> str:
    value = str(event.get("organizerCalendarAddress") or "")
    if value.lower().startswith("mailto:"):
        return value[7:]
    for p in (event.get("participants") or {}).values():
        if isinstance(p, dict) and (p.get("roles") or {}).get("owner"):
            return address_of(p)
    return ""


def participants_for(
    organizer: str, organizer_name: str, attendees: list[tuple[str, str]]
) -> dict[str, Any]:
    """Participants for an event I organise: me (accepted) and each attendee."""
    people: dict[str, Any] = {
        "o": {
            "@type": "Participant",
            "name": organizer_name or organizer,
            "calendarAddress": mailto(organizer),
            "roles": {"owner": True, "attendee": True},
            "participationStatus": "accepted",
        }
    }
    for i, (address, name) in enumerate(attendees):
        if address.lower() == organizer.lower():
            continue
        entry: dict[str, Any] = {
            "@type": "Participant",
            "calendarAddress": mailto(address),
            "roles": {"attendee": True},
            "participationStatus": "needs-action",
            "expectReply": True,
        }
        if name:
            entry["name"] = name
        people[f"a{i + 1}"] = entry
    return people


def utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC)
