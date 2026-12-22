"""Tests for the pure functions: ids, event conversion, diff normalization.

These are the parts with real logic and real bugs (AUDIT F3/F6.1/F6.2).
"""

from datetime import datetime, timedelta, timezone

from ical_sync.common import (
    apply_anonymize,
    create_gcal_event_from_ical_event,
    create_id,
    diff_gcal_vs_ical,
    get_gcal_date,
    get_gcal_datetime,
)


class FakeEvent:
    """Stand-in for icalevents.icalparser.Event."""

    def __init__(self, summary=None, description=None, location=None,
                 start=None, end=None, uid="test-uid"):
        self.summary = summary
        self.description = description
        self.location = location
        self.start = start
        self.end = end
        self.uid = uid


def make_ical_event(**kwargs):
    start = kwargs.pop("start", datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc))
    end = kwargs.pop("end", start + timedelta(hours=1))
    return FakeEvent(start=start, end=end, **kwargs)


def gcal_event(start_dt, end_dt, **fields):
    """A GCal event dict shaped like an API response."""
    ev = {
        "id": "abc123",
        "start": {"dateTime": start_dt.isoformat(), "timeZone": "UTC"},
        "end": {"dateTime": end_dt.isoformat(), "timeZone": "UTC"},
    }
    ev.update(fields)
    return ev


# ---------------------------------------------------------------------------
# create_id
# ---------------------------------------------------------------------------


def test_create_id_is_deterministic_and_strips_invalid_chars():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    a = create_id("UID-123!", start, end)
    b = create_id("uid-123!", start, end)
    assert a == b
    # only base32hex chars survive
    assert all(c in "abcdefghijklmnopqrstuvwxyz0123456789" for c in a)
    # includes both timestamps
    import arrow
    assert str(arrow.get(start).int_timestamp) in a
    assert str(arrow.get(end).int_timestamp) in a


def test_create_id_prefix():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    assert create_id("u", start, end, prefix="v0").startswith("v0")


def test_create_id_different_times_differ():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    other_end = start + timedelta(hours=2)
    assert create_id("u", start, end) != create_id("u", start, other_end)


# ---------------------------------------------------------------------------
# event conversion
# ---------------------------------------------------------------------------


def test_create_gcal_event_timed_uses_datetime():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ev = make_ical_event(summary="Meeting", description="d", location="L",
                         start=start, end=end)
    out = create_gcal_event_from_ical_event(
        ev, "theid", {"source": "https://example.com/feed.ics", "files": False},
        "Europe/Berlin", "title",
    )
    assert out["id"] == "theid"
    assert out["summary"] == "Meeting"
    assert "dateTime" in out["start"]
    assert out["start"]["timeZone"] == "Europe/Berlin"
    assert out["source"] == {"title": "title", "url": "https://example.com/feed.ics"}


def test_create_gcal_event_all_day_uses_date():
    start = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    ev = make_ical_event(start=start, end=end)
    out = create_gcal_event_from_ical_event(
        ev, "theid", {"source": "/tmp/ics", "files": True}, "UTC", "title",
    )
    assert out["start"] == {"date": "2026-12-22"}
    assert out["end"] == {"date": "2026-12-23"}


def test_create_gcal_event_file_feed_has_no_url():
    """F6.5: file sources get no fake URL."""
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    ev = make_ical_event(start=start, end=start + timedelta(hours=1))
    out = create_gcal_event_from_ical_event(
        ev, "theid", {"source": "/tmp/ics", "files": True}, "UTC", "title",
    )
    assert "url" not in out["source"]


# ---------------------------------------------------------------------------
# diff normalization (F3 / F6.2)
# ---------------------------------------------------------------------------


def test_diff_empty_description_missing_key_is_not_a_change():
    """The 235k-no-op-updates bug: GCal omits empty description fields."""
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ical = make_ical_event(summary="Busy", description="", location="",
                           start=start, end=end)
    gcal = {
        "id": "x",
        "summary": "Busy",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
        # no "description" or "location" keys at all
    }
    assert diff_gcal_vs_ical(gcal, ical) == []


def test_diff_none_description_equals_empty():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ical = make_ical_event(summary="Busy", description=None, location=None,
                           start=start, end=end)
    gcal = {
        "id": "x", "summary": "Busy", "description": "", "location": "",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    assert diff_gcal_vs_ical(gcal, ical) == []


def test_diff_detects_changed_location():
    """F6.2: the old `and` check missed a changed location with unchanged presence."""
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ical = make_ical_event(summary="S", location="New place", start=start, end=end)
    gcal = {
        "id": "x", "summary": "S", "location": "Old place",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    assert diff_gcal_vs_ical(gcal, ical) == ["locations"]


def test_diff_detects_changed_description():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ical = make_ical_event(summary="S", description="new text", start=start, end=end)
    gcal = {
        "id": "x", "summary": "S", "description": "old text",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    assert diff_gcal_vs_ical(gcal, ical) == ["descriptions"]


def test_diff_detects_time_change():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ical = make_ical_event(summary="S", start=start + timedelta(hours=1), end=end + timedelta(hours=1))
    gcal = {
        "id": "x", "summary": "S",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    assert diff_gcal_vs_ical(gcal, ical) == ["start/end times"]


def test_diff_detects_title_change():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ical = make_ical_event(summary="New title", start=start, end=end)
    gcal = {
        "id": "x", "summary": "Old title",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    assert diff_gcal_vs_ical(gcal, ical) == ["titles"]


def test_diff_missing_summary_in_gcal():
    """GCal may omit summary for unnamed events."""
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    ical = make_ical_event(summary=None, start=start, end=end)
    gcal = {
        "id": "x",
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    assert diff_gcal_vs_ical(gcal, ical) == []


# ---------------------------------------------------------------------------
# data-driven anonymisation (P3.1)
# ---------------------------------------------------------------------------


def test_apply_anonymize_replaces_summary_and_strips():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    ev = make_ical_event(summary="Secret meeting", description="notes",
                         location="HQ", start=start, end=start + timedelta(hours=1))
    apply_anonymize(ev, {"summary": "Busy", "strip": ["description", "location"]})
    assert ev.summary == "Busy"
    assert ev.description == ""
    assert ev.location == ""


def test_apply_anonymize_no_rules_is_noop():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    ev = make_ical_event(summary="Keep", description="d", start=start,
                         end=start + timedelta(hours=1))
    apply_anonymize(ev, None)
    apply_anonymize(ev, {})
    assert ev.summary == "Keep"
    assert ev.description == "d"


def test_apply_anonymize_summary_none_keeps_title():
    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    ev = make_ical_event(summary="Keep", start=start, end=start + timedelta(hours=1))
    apply_anonymize(ev, {"summary": None, "strip": ["location"]})
    assert ev.summary == "Keep"


# ---------------------------------------------------------------------------
# time helpers
# ---------------------------------------------------------------------------


def test_get_gcal_date_format():
    assert get_gcal_date(datetime(2026, 12, 22, 13, 45, tzinfo=timezone.utc)) == {
        "date": "2026-12-22"
    }


def test_get_gcal_datetime_converts_timezone():
    out = get_gcal_datetime(datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc), "UTC")
    assert out["dateTime"].startswith("2026-12-22T10:00:00")
    assert out["timeZone"] == "UTC"