"""Tests for the g2i deletion-policy flag (GCAL_DELETE_MODE).

"window" (default): the mirror always equals the fetched GCal window -
mirrored UIDs outside the window are deleted (the pre-flag behaviour).
"never": nothing is ever deleted from the CalDAV mirror; it accumulates.
An unknown value is a hard config error, not a silent fallback.
"""

import logging

import pytest
from icalendar import Event as ICalEvent

from ical_sync import g2i
from ical_sync.g2i import caldav_uids_to_delete

LOGGER = logging.getLogger("test_g2i")


def gcal_event(uid, summary="Event"):
    """A GCal event dict shaped like an API response."""
    return {
        "id": uid,
        "summary": summary,
        "start": {"dateTime": "2026-12-23T10:00:00+00:00"},
        "end": {"dateTime": "2026-12-23T11:00:00+00:00"},
        "status": "confirmed",
    }


def caldav_vevent(uid, summary="Old event"):
    ev = ICalEvent()
    ev.add("uid", uid)
    ev.add("summary", summary)
    return ev


# ---------------------------------------------------------------------------
# caldav_uids_to_delete (pure decision)
# ---------------------------------------------------------------------------


def test_window_mode_prunes_uids_outside_fetched_window():
    caldav = {"a": caldav_vevent("a"), "b": caldav_vevent("b"), "c": caldav_vevent("c")}
    assert sorted(caldav_uids_to_delete(caldav, {"a"}, "window")) == ["b", "c"]


def test_never_mode_deletes_nothing():
    caldav = {"a": caldav_vevent("a"), "b": caldav_vevent("b")}
    assert caldav_uids_to_delete(caldav, {"a"}, "never") == []


def test_unknown_mode_raises_value_error():
    with pytest.raises(ValueError):
        caldav_uids_to_delete({}, set(), "bogus")


# ---------------------------------------------------------------------------
# sync_feed wiring (all network calls faked)
# ---------------------------------------------------------------------------


def run_sync_feed(monkeypatch, config, gcal_events, caldav_events):
    """Run sync_feed once with every network call faked.

    Returns (stats, calls) where calls records the uids passed to
    delete_caldav_event and put_caldav_event.
    """
    calls = {"deleted": [], "put": []}

    monkeypatch.setattr(g2i, "get_gcal_events", lambda **kw: gcal_events)
    monkeypatch.setattr(g2i, "get_caldav_events", lambda *a, **kw: caldav_events)
    monkeypatch.setattr(
        g2i, "delete_caldav_event", lambda url, uid, *a, **kw: calls["deleted"].append(uid)
    )
    monkeypatch.setattr(
        g2i, "put_caldav_event", lambda url, uid, *a, **kw: calls["put"].append(uid)
    )

    feed = {"source": "primary", "destination": "https://caldav.example.org/u/cal/"}
    stats = g2i.sync_feed(feed, service=None, config=config, logger=LOGGER, mode="anonymize")
    return stats, calls


def test_sync_feed_default_mode_deletes_stale_uids(monkeypatch):
    """No GCAL_DELETE_MODE in config -> window pruning (backwards compatible)."""
    stats, calls = run_sync_feed(
        monkeypatch, {"API_SLEEP_TIME": 0}, [], {"stale": caldav_vevent("stale")}
    )
    assert calls["deleted"] == ["stale"]
    assert calls["put"] == []
    assert stats.deleted == 1
    assert stats.errors == 0


def test_sync_feed_never_mode_keeps_stale_and_adds_window_events(monkeypatch):
    config = {"API_SLEEP_TIME": 0, "GCAL_DELETE_MODE": "never"}
    stats, calls = run_sync_feed(
        monkeypatch, config, [gcal_event("fresh")], {"stale": caldav_vevent("stale")}
    )
    assert calls["deleted"] == []
    assert stats.deleted == 0
    assert calls["put"] == ["fresh"]
    assert stats.added == 1


def test_sync_feed_window_mode_deletes_stale_and_adds_fresh(monkeypatch):
    config = {"API_SLEEP_TIME": 0, "GCAL_DELETE_MODE": "window"}
    stats, calls = run_sync_feed(
        monkeypatch, config, [gcal_event("fresh")], {"stale": caldav_vevent("stale")}
    )
    assert calls["deleted"] == ["stale"]
    assert calls["put"] == ["fresh"]
    assert (stats.deleted, stats.added) == (1, 1)


# ---------------------------------------------------------------------------
# main(): invalid flag is a loud, early config error
# ---------------------------------------------------------------------------


def test_main_rejects_invalid_delete_mode(monkeypatch, tmp_path, capsys):
    config_file = tmp_path / "config.py"
    config_file.write_text(
        "CREDENTIAL_PATH = 'creds.json'\n"
        "GCAL_FEEDS = [{'source': 'primary', "
        "'destination': 'https://caldav.example.org/u/cal/'}]\n"
        "APPLICATION_NAME = 'test'\n"
        "GCAL_DELETE_MODE = 'bogus'\n"
    )
    monkeypatch.setenv("CONFIG_PATH", str(config_file))

    with pytest.raises(SystemExit) as exc:
        g2i.main()

    assert exc.value.code == 1
    # fails on the flag itself, before it ever tries to load credentials
    assert "GCAL_DELETE_MODE" in capsys.readouterr().err