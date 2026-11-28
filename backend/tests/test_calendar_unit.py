"""Calendar events: durations, repeats across time zones, overrides, patches."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from ailabox.calendars.events import (
    Fields,
    Recurrence,
    apply_patch,
    event_patch,
    fields,
    find_me,
    format_duration,
    new_event,
    occurrence_patch,
    occurrences,
    parse_duration,
    participants_for,
    recurrence_of,
)

UTC_ZONE = ZoneInfo("UTC")


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_durations() -> None:
    assert parse_duration("PT1H30M") == timedelta(hours=1, minutes=30)
    assert parse_duration("P1D") == timedelta(days=1)
    assert parse_duration("P1W") == timedelta(weeks=1)
    assert parse_duration("P1DT2H") == timedelta(days=1, hours=2)
    assert parse_duration("nonsense") == timedelta(0)
    for d in (timedelta(hours=1), timedelta(days=2, minutes=5), timedelta(0)):
        assert parse_duration(format_duration(d)) == d
    assert format_duration(timedelta(days=1)) == "P1D"


WEEKLY = {
    "@type": "Event",
    "id": "e1",
    "title": "Standup",
    "start": "2027-03-22T09:00:00",
    "timeZone": "Europe/Lisbon",
    "duration": "PT30M",
    "recurrenceRules": [{"@type": "RecurrenceRule", "frequency": "weekly", "count": 3}],
}


def test_weekly_keeps_local_time_across_daylight_saving() -> None:
    occ = occurrences(WEEKLY, _utc(2027, 3, 1), _utc(2027, 5, 1), UTC_ZONE)
    # Lisbon moves to summer time on 28 March: 09:00 local is 09:00Z, then 08:00Z.
    assert [o.start for o in occ] == [
        _utc(2027, 3, 22, 9),
        _utc(2027, 3, 29, 8),
        _utc(2027, 4, 5, 8),
    ]
    assert [o.recurrence_id for o in occ] == [
        "2027-03-22T09:00:00",
        "2027-03-29T09:00:00",
        "2027-04-05T09:00:00",
    ]
    assert all(o.end - o.start == timedelta(minutes=30) for o in occ)


def test_range_limits_and_never_ending_rules() -> None:
    forever = {**WEEKLY, "recurrenceRules": [{"frequency": "daily"}]}
    occ = occurrences(forever, _utc(2030, 1, 1), _utc(2030, 1, 8), UTC_ZONE)
    assert len(occ) == 7 and occ[0].start == _utc(2030, 1, 1, 9)
    assert occurrences(WEEKLY, _utc(2027, 1, 1), _utc(2027, 2, 1), UTC_ZONE) == []


def test_overrides_exclude_move_and_add() -> None:
    event = {
        **WEEKLY,
        "recurrenceOverrides": {
            "2027-03-29T09:00:00": {"excluded": True},
            "2027-04-05T09:00:00": {"title": "Moved", "start": "2027-04-05T11:00:00"},
            "2027-04-20T10:00:00": {},  # an extra date
        },
    }
    occ = occurrences(event, _utc(2027, 3, 1), _utc(2027, 5, 1), UTC_ZONE)
    assert [(o.recurrence_id, o.event["title"], o.start) for o in occ] == [
        ("2027-03-22T09:00:00", "Standup", _utc(2027, 3, 22, 9)),
        ("2027-04-05T09:00:00", "Moved", _utc(2027, 4, 5, 10)),
        ("2027-04-20T10:00:00", "Standup", _utc(2027, 4, 20, 9)),
    ]


def test_override_without_new_start_stays_at_its_occurrence() -> None:
    event = {**WEEKLY, "recurrenceOverrides": {"2027-04-05T09:00:00": {"title": "Retro"}}}
    occ = occurrences(event, _utc(2027, 4, 1), _utc(2027, 4, 10), UTC_ZONE)
    assert [(o.event["title"], o.start) for o in occ] == [("Retro", _utc(2027, 4, 5, 8))]


def test_floating_all_day_follows_the_viewer() -> None:
    event = {
        "@type": "Event",
        "id": "d",
        "start": "2027-01-10T00:00:00",
        "duration": "P1D",
        "showWithoutTime": True,
        "title": "Holiday",
    }
    ny = ZoneInfo("America/New_York")
    occ = occurrences(event, _utc(2027, 1, 1), _utc(2027, 2, 1), ny)
    assert len(occ) == 1 and occ[0].all_day
    assert occ[0].local_start.date() == date(2027, 1, 10)
    assert occ[0].start == datetime(2027, 1, 10, tzinfo=ny)


def test_monthly_nth_weekday_is_custom_but_expands() -> None:
    event = {
        **WEEKLY,
        "recurrenceRules": [
            {"frequency": "monthly", "byDay": [{"day": "tu", "nthOfPeriod": 2}], "count": 2}
        ],
    }
    r = recurrence_of(event)
    assert r is not None and r.custom
    occ = occurrences(event, _utc(2027, 3, 1), _utc(2027, 6, 1), UTC_ZONE)
    # Starts 22 March (always an occurrence), then the 2nd Tuesdays: 13 April, 11 May.
    assert [o.local_start.date() for o in occ] == [
        date(2027, 3, 22),
        date(2027, 4, 13),
        date(2027, 5, 11),
    ]


def test_fields_and_minimal_patches() -> None:
    f = fields(WEEKLY)
    assert (f.title, f.start, f.end, f.time_zone) == (
        "Standup",
        datetime(2027, 3, 22, 9),
        datetime(2027, 3, 22, 9, 30),
        "Europe/Lisbon",
    )
    assert f.recurrence == Recurrence(frequency="weekly", count=3)
    assert event_patch(WEEKLY, fields(WEEKLY)) == {}
    f.location = "Room 2"
    f.end = datetime(2027, 3, 22, 10)
    assert event_patch(WEEKLY, f) == {
        "locations": {"l1": {"@type": "Location", "name": "Room 2"}},
        "duration": "PT1H",
    }


def test_custom_rule_survives_a_save() -> None:
    event = {**WEEKLY, "recurrenceRules": [{"frequency": "monthly", "byMonthDay": [-1]}]}
    f = fields(event)
    assert f.recurrence is not None and f.recurrence.custom
    f.title = "Month end"
    assert event_patch(event, f) == {"title": "Month end"}


def test_all_day_event_and_switching() -> None:
    f = Fields(title="Trip", all_day=True, start=datetime(2027, 6, 1), end=datetime(2027, 6, 4))
    e = new_event(f, "cal")
    assert (e["start"], e["duration"], e["showWithoutTime"]) == ("2027-06-01T00:00:00", "P3D", True)
    assert "timeZone" not in e
    timed = Fields(
        title="Trip",
        start=datetime(2027, 6, 1, 9),
        end=datetime(2027, 6, 1, 10),
        time_zone="Europe/Paris",
    )
    patch = event_patch({**e, "id": "x"}, timed)
    assert patch["showWithoutTime"] is None and patch["timeZone"] == "Europe/Paris"
    assert patch["start"] == "2027-06-01T09:00:00" and patch["duration"] == "PT1H"


def test_occurrence_patch_only_changes_that_occurrence() -> None:
    occ = occurrences(WEEKLY, _utc(2027, 3, 29), _utc(2027, 3, 30), UTC_ZONE)[0]
    f = fields(occ.event)
    f.title = "Moved"
    f.start, f.end = datetime(2027, 3, 29, 11), datetime(2027, 3, 29, 11, 30)
    f.recurrence = None  # ignored for one occurrence
    assert occurrence_patch(occ.event, f) == {
        "title": "Moved",
        "start": "2027-03-29T11:00:00",
        "duration": "PT30M",
    }


def test_participants() -> None:
    people = participants_for(
        "me@example.com", "Me", [("ann@example.com", "Ann"), ("ME@example.com", "")]
    )
    assert set(people) == {"o", "a1"}  # the organizer isn't invited twice
    assert people["o"]["roles"] == {"owner": True, "attendee": True}
    assert people["a1"]["participationStatus"] == "needs-action"
    assert find_me({"participants": people}, {"ann@example.com"}) == "a1"
    assert (
        apply_patch({"participants": people}, {"participants/a1/participationStatus": "accepted"})[
            "participants"
        ]["a1"]["participationStatus"]
        == "accepted"
    )
