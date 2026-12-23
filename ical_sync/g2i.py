#!/usr/bin/env python3
"""One-way sync: Google Calendar -> CalDAV.

Two modes, selected by config key:

- ``anonymize`` (GCAL_FEEDS): mirror native primary events only, skipping
  "Busy" events, with a fixed placeholder summary (AUDIT §7 Q4: the
  Busy-skip is intentional).
- ``full`` (GCAL_FULL_FEEDS): verbatim copy of summary/description/location.

Entry point for the directions formerly in ``one_way_gcal_to_ical_sync.py``
and ``one_way_gcal_to_ical_sync_full.py``.
"""

from __future__ import print_function

import sys
import time
from datetime import datetime, timedelta, timezone

import requests
from dateutil.parser import parse as parse_datetime
from icalendar import Calendar, Event

from .caldav import delete_caldav_event, get_caldav_events, put_caldav_event
from .common import DEFAULT_TIMEDELTA_DAYS, load_config, setup_logging
from .gcal import auth_with_calendar_api, get_gcal_events
from .status import DEFAULT_STATUS_PATH, FeedStats, exit_code_for, ping, summary_line, write_status

# fields copied verbatim from the GCal event in "full" mode
COPIED_FIELDS = ("summary", "description", "location")

STATUS_MAP = {
    "confirmed": "CONFIRMED",
    "tentative": "TENTATIVE",
    "cancelled": "CANCELLED",
}

# Deletion policy for the g2i direction, set via the GCAL_DELETE_MODE config
# key (top-level, like DELETE_MODE for i2g):
#   "window" (default) - the mirror always equals the fetched GCal window:
#       mirrored UIDs outside [today - PAST_DAYS_TO_SYNC, today +
#       ICAL_DAYS_TO_SYNC] are deleted on each run (the pre-flag behaviour).
#   "never" - never delete from the CalDAV mirror; it accumulates history.
GCAL_DELETE_MODES = ("window", "never")


def caldav_uids_to_delete(caldav_events, gcal_event_ids, delete_mode):
    """UIDs in the CalDAV mirror that ``delete_mode`` says to delete.

    Raises ValueError on an unknown mode.
    """
    if delete_mode == "never":
        return []
    if delete_mode != "window":
        raise ValueError(
            "GCAL_DELETE_MODE must be one of %s, got %r"
            % (", ".join(GCAL_DELETE_MODES), delete_mode)
        )
    return [uid for uid in caldav_events if uid not in gcal_event_ids]


def gcal_event_to_ical_bytes(gcal_event, mode, prodid):
    """Convert a Google Calendar event dict to iCal bytes (a full VCALENDAR).

    ``mode`` is ``"anonymize"`` (fixed placeholder summary) or ``"full"``
    (copy summary/description/location as-is).
    """
    cal = Calendar()
    cal.add("prodid", "-//" + prodid + "//EN")
    cal.add("version", "2.0")

    vevent = Event()
    vevent.add("uid", gcal_event["id"])

    if mode == "anonymize":
        vevent.add("summary", "DJND stuff")
    else:
        for field in COPIED_FIELDS:
            value = gcal_event.get(field, "")
            if value:
                vevent.add(field, value)

    start = gcal_event["start"]
    end = gcal_event["end"]
    if "dateTime" in start:
        vevent.add("dtstart", parse_datetime(start["dateTime"]))
        vevent.add("dtend", parse_datetime(end["dateTime"]))
    else:
        vevent.add("dtstart", datetime.strptime(start["date"], "%Y-%m-%d").date())
        vevent.add("dtend", datetime.strptime(end["date"], "%Y-%m-%d").date())

    status = gcal_event.get("status", "confirmed")
    if status in STATUS_MAP:
        vevent.add("status", STATUS_MAP[status])

    cal.add_component(vevent)
    return cal.to_ical()


def events_differ(gcal_event, caldav_vevent, mode):
    """True if the GCal event differs from the stored CalDAV VEVENT.

    Compares times always; text fields in ``full`` mode (the anonymized
    mirror overwrites them with constants anyway).
    """
    start = gcal_event["start"]
    end = gcal_event["end"]

    if "dateTime" in start:
        if parse_datetime(start["dateTime"]) != caldav_vevent.decoded("dtstart", None):
            return True
        if parse_datetime(end["dateTime"]) != caldav_vevent.decoded("dtend", None):
            return True
    else:
        if datetime.strptime(start["date"], "%Y-%m-%d").date() != caldav_vevent.decoded(
            "dtstart", None
        ):
            return True
        if datetime.strptime(end["date"], "%Y-%m-%d").date() != caldav_vevent.decoded(
            "dtend", None
        ):
            return True

    if mode == "full":
        for field in COPIED_FIELDS:
            if gcal_event.get(field, "") != str(caldav_vevent.get(field, "")):
                return True

    return False


def sync_feed(feed, service, config, logger, mode):
    """Sync one GCal calendar to its CalDAV destination. Returns FeedStats."""
    stats = FeedStats()
    sleep_time = config.get("API_SLEEP_TIME", 0.1)
    caldav_auth = (config.get("ICAL_FEED_USER"), config.get("ICAL_FEED_PASS"))
    prodid = "ical_sync_g2i" if mode == "anonymize" else "ical_sync_g2i_full"

    logger.info("> Processing source calendar %s" % feed["source"])

    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    days_ahead = config.get("ICAL_DAYS_TO_SYNC", 0) or DEFAULT_TIMEDELTA_DAYS
    gcal_events = get_gcal_events(
        calendar_id=feed["source"],
        service=service,
        logger=logger,
        from_time=(today - timedelta(days=config.get("PAST_DAYS_TO_SYNC", 0))).isoformat(),
        to_time=(today + timedelta(days=days_ahead)).isoformat(),
        show_deleted=False,
    )

    if mode == "anonymize":
        # The mirror reflects native primary events only (AUDIT §7 Q4).
        gcal_events = [ev for ev in gcal_events if ev.get("summary") != "Busy"]

    caldav_url = feed["destination"]
    try:
        caldav_events = get_caldav_events(caldav_url, caldav_auth, config, logger)
    except requests.HTTPError as e:
        # 507 and any CalDAV error are hard, alertable failures (Q5)
        logger.error("> Failed to fetch CalDAV calendar %s: %s" % (caldav_url, e))
        stats.errors += 1
        return stats

    gcal_event_ids = {ev["id"] for ev in gcal_events}

    # delete CalDAV events no longer in GCal, per GCAL_DELETE_MODE
    delete_mode = config.get("GCAL_DELETE_MODE", "window")
    for uid in caldav_uids_to_delete(caldav_events, gcal_event_ids, delete_mode):
        logger.info(
            '> Deleting event "%s" from CalDAV'
            % caldav_events[uid].get("summary", "<unnamed>")
        )
        try:
            delete_caldav_event(caldav_url, uid, caldav_auth, config)
            stats.deleted += 1
            time.sleep(sleep_time)
        except requests.HTTPError as e:
            logger.error("> Failed to delete %s: %s" % (uid, e))
            stats.errors += 1

    # add or update GCal events in CalDAV
    for gcal_event in gcal_events:
        uid = gcal_event["id"]
        summary = gcal_event.get("summary", "<unnamed>")

        if uid not in caldav_events:
            logger.info('> Adding event "%s" to CalDAV' % summary)
            action = "add"
        elif events_differ(gcal_event, caldav_events[uid], mode):
            logger.info('> Updating event "%s" in CalDAV' % summary)
            action = "update"
        else:
            logger.debug('> Event "%s" unchanged, skipping' % summary)
            continue

        try:
            put_caldav_event(
                caldav_url,
                uid,
                gcal_event_to_ical_bytes(gcal_event, mode, prodid),
                caldav_auth,
                config,
            )
            if action == "add":
                stats.added += 1
            else:
                stats.updated += 1
            time.sleep(sleep_time)
        except requests.HTTPError as e:
            logger.error("> Failed to %s %s: %s" % (action, uid, e))
            stats.errors += 1

    return stats


def main(force_full=None):
    """Run the g2i direction. ``force_full`` None = auto-detect from config
    (full mode when GCAL_FULL_FEEDS is set); True/False pins the mode so the
    console-script entry points don't cross over when both feed lists exist."""
    config = load_config("g2i")
    logger = setup_logging(config)

    if force_full is None:
        force_full = bool(config.get("GCAL_FULL_FEEDS"))
    full_mode = force_full
    mode = "full" if full_mode else "anonymize"
    feeds_key = "GCAL_FULL_FEEDS" if full_mode else "GCAL_FEEDS"

    for feed in config.get(feeds_key, []):
        if str(feed.get("destination", "")).startswith("<"):
            logger.error(
                "%s still contains a placeholder destination (%s)"
                % (feeds_key, feed["destination"])
            )
            sys.exit(1)

    delete_mode = config.get("GCAL_DELETE_MODE", "window")
    if delete_mode not in GCAL_DELETE_MODES:
        print(
            "GCAL_DELETE_MODE must be one of %s, got %r"
            % (", ".join(GCAL_DELETE_MODES), delete_mode),
            file=sys.stderr,
        )
        sys.exit(1)

    logger.debug("> Loading credentials")
    service = auth_with_calendar_api(config, logger)

    entries = {}
    for feed in config.get(feeds_key, []):
        stats = sync_feed(feed, service, config, logger, mode)
        line = summary_line("i2g_full" if full_mode else "g2i", feed["source"], stats)
        logger.info(line)
        entries[feed["source"]] = {
            "job": "i2g_full" if full_mode else "g2i",
            "added": stats.added,
            "updated": stats.updated,
            "deleted": stats.deleted,
            "errors": stats.errors,
            "duration_s": round(stats.duration, 1),
            "finished": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    write_status(config.get("STATUS_PATH", DEFAULT_STATUS_PATH), entries)
    code = exit_code_for(entries)
    if code == 0:
        ping(config, logger)
    sys.exit(code)


if __name__ == "__main__":
    main()