#!/usr/bin/env python3
"""One-way sync: iCal feeds -> Google Calendar.

Events are anonymised on the way in via the config's ``EVENT_PREPROCESSOR``.
Entry point for the direction formerly in ``one_way_ical_to_gcal_sync.py``.
"""

from __future__ import print_function

import sys
import time
from datetime import datetime, timedelta, timezone

import googleapiclient
import urllib3
from urllib3.exceptions import InsecureRequestWarning
from icalevents.icalevents import events

from .common import (
    DEFAULT_TIMEDELTA_DAYS,
    apply_anonymize,
    create_gcal_event_from_ical_event,
    create_id,
    diff_gcal_vs_ical,
    get_gcal_date,
    get_gcal_datetime,
    load_config,
    setup_logging,
)
from .gcal import auth_with_calendar_api, get_gcal_calendar, get_gcal_events
from .status import DEFAULT_STATUS_PATH, FeedStats, exit_code_for, ping, summary_line, write_status


def get_current_events_from_files(path, logger):
    """Retrieve events from a directory of *.ics files.

    Returns the parsed list of events, or None on error.
    """
    from glob import glob
    from os.path import join

    event_ics = glob(join(path, "*.ics"))
    logger.debug("> Found {} local .ics files in {}".format(len(event_ics), join(path, "*.ics")))

    if not event_ics:
        return None

    cal = get_current_events(feed_url_or_path=event_ics[0], files=True, logger=logger)
    if cal is None:
        return None
    logger.debug("> Found {} events from first file".format(len(cal)))
    for ics in event_ics[1:]:
        logger.debug("> Loading file {}".format(ics))
        evt = get_current_events(feed_url_or_path=ics, files=True, logger=logger)
        if evt is None:
            return None
        cal.extend(evt)
    return cal


def get_current_events(feed_url_or_path, files, config, logger):
    """Retrieve events from an iCal feed (URL) or a single .ics file.

    Returns the parsed list of events, or None on error.
    """
    events_end = datetime.now()
    days = config.get("ICAL_DAYS_TO_SYNC", 0)
    events_end += timedelta(days=days if days else DEFAULT_TIMEDELTA_DAYS)

    try:
        if files:
            return events(file=feed_url_or_path, end=events_end)

        headers = {}
        if config.get("ICAL_FEED_USER") and config.get("ICAL_FEED_PASS"):
            headers = urllib3.make_headers(
                basic_auth="{}:{}".format(config["ICAL_FEED_USER"], config["ICAL_FEED_PASS"])
            )

        if not config.get("ICAL_FEED_VERIFY_SSL_CERT", True):
            urllib3.disable_warnings(InsecureRequestWarning)
            http = urllib3.PoolManager(cert_reqs="CERT_NONE", headers=headers)
        else:
            http = urllib3.PoolManager(headers=headers)

        return events(
            feed_url_or_path,
            start=datetime.now() - timedelta(days=config.get("PAST_DAYS_TO_SYNC", 0)),
            end=events_end,
            http=http,
        )
    except Exception as e:
        logger.error("> Error retrieving iCal data ({})".format(e))
        return None


def collect_ical_events(feed, config, logger):
    """Fetch and preprocess one feed's events into a {gcal_id: event} dict."""
    if feed["files"]:
        logger.info("> Retrieving events from local folder")
        ical_cal = get_current_events_from_files(feed["source"], logger)
    else:
        logger.info("> Retrieving events from iCal feed")
        ical_cal = get_current_events(feed["source"], files=False, config=config, logger=logger)

    if ical_cal is None:
        return None

    ical_events = {}
    for ev in ical_cal:
        # explicitly set any events with no timezone to use UTC (icalevents
        # doesn't seem to do this automatically like ics.py)
        if ev.start.tzinfo is None:
            ev.start = ev.start.replace(tzinfo=timezone.utc)
        if ev.end is not None and ev.end.tzinfo is None:
            ev.end = ev.end.replace(tzinfo=timezone.utc)

        # data-driven anonymisation (AUDIT P3.1): rules live in the feed
        # config, applied before diffing so updates can't leak real data
        apply_anonymize(ev, feed.get("anonymize"))

        try:
            if "EVENT_PREPROCESSOR" in config:
                keep = config["EVENT_PREPROCESSOR"](ev)
                if not keep:
                    logger.debug(
                        "Skipping event %s - EVENT_PREPROCESSOR returned false" % str(ev)
                    )
                    continue
        except Exception as ex:
            logger.error("Error processing entry (%s, %s) - leaving as-is" % (str(ev), str(ex)))

        ical_id = create_id(
            ev.uid, ev.start, ev.end, config.get("EVENT_ID_PREFIX", "")
        )
        ical_events[ical_id] = ev

    logger.debug("> Collected {:d} iCal events".format(len(ical_events)))
    return ical_events


def sync_feed(feed, service, config, logger, dest_data):
    """Sync one iCal feed to its destination calendar. Returns FeedStats.

    ``dest_data`` carries the destination calendar's events and resource,
    fetched once per destination by ``main`` (F5: one pass per calendar).
    """
    stats = FeedStats()
    sleep_time = config.get("API_SLEEP_TIME", 0.1)
    source_title = "Imported from ical_sync i2g"

    gcal_events = dest_data["events"]
    ical_events = collect_ical_events(feed, config, logger)
    if ical_events is None:
        stats.errors += 1
        return stats

    timezone_name = dest_data["calendar"].get("timeZone", "UTC")

    logger.info("> Processing Google Calendar events...")
    gcal_event_ids = {ev["id"] for ev in gcal_events}

    delete_mode = config.get("DELETE_MODE", "never")
    for gcal_event in gcal_events:
        eid = gcal_event["id"]
        log_name = gcal_event.get("summary") or "<unnamed event>"

        if eid not in ical_events:
            if delete_mode == "feed-only":
                try:
                    if gcal_event["status"] == "cancelled":
                        continue
                    logger.info('> Deleting event "{}" from Google Calendar...'.format(log_name))
                    service.events().delete(
                        calendarId=feed["destination"], eventId=eid
                    ).execute()
                    stats.deleted += 1
                    time.sleep(sleep_time)
                except googleapiclient.errors.HttpError as e:
                    if "Gone" in str(e) or "notFound" in str(e):
                        pass  # already deleted
                    else:
                        logger.error('> Failed to delete "%s": %s' % (log_name, e))
                        stats.errors += 1
            else:
                logger.debug('> Orphaned GCal event "%s" left in place (DELETE_MODE=%s)' % (log_name, delete_mode))
            continue

        ical_event = ical_events[eid]
        changes = diff_gcal_vs_ical(gcal_event, ical_event)

        needs_undelete = (
            config.get("RESTORE_DELETED_EVENTS", False)
            and gcal_event["status"] == "cancelled"
        )
        if needs_undelete:
            changes.append("undeleted")

        if not changes:
            logger.debug('> Event "%s" unchanged, skipping' % log_name)
            continue

        logger.info('> Updating event "%s" due to changes: %s' % (log_name, ", ".join(changes)))

        delta = ical_event.end - ical_event.start
        if delta.days >= 1:
            gcal_event["start"] = get_gcal_date(ical_event.start)
            gcal_event["end"] = get_gcal_date(ical_event.end)
        else:
            gcal_event["start"] = get_gcal_datetime(ical_event.start, timezone_name)
            if ical_event.end is not None:
                gcal_event["end"] = get_gcal_datetime(ical_event.end, timezone_name)

        # if the event was deleted, the status will be 'cancelled' - this restores it
        gcal_event["status"] = "confirmed"
        gcal_event["summary"] = ical_event.summary
        gcal_event["description"] = ical_event.description
        gcal_event["location"] = ical_event.location
        source = {"title": source_title}
        if not feed.get("files"):
            source["url"] = feed["source"]
        gcal_event["source"] = source

        try:
            time.sleep(sleep_time)
            service.events().update(
                calendarId=feed["destination"], eventId=eid, body=gcal_event
            ).execute()
            stats.updated += 1
        except Exception as e:
            logger.error('> Failed to update "%s": %s' % (log_name, e))
            stats.errors += 1

    logger.info("> Processing iCal events...")
    for ical_id, ical_event in ical_events.items():
        if ical_id in gcal_event_ids:
            continue

        gcal_event = create_gcal_event_from_ical_event(
            ical_event,
            ical_id,
            feed,
            timezone_name,
            source_title,
        )
        logger.info(
            'Adding iCal event called "{}", starting {}'.format(
                ical_event.summary, gcal_event["start"]
            )
        )
        try:
            time.sleep(sleep_time)
            service.events().insert(
                calendarId=feed["destination"], body=gcal_event
            ).execute()
            stats.added += 1
        except Exception as insert_error:
            # Distinct failure paths (F6.4): a failed insert that then fails
            # as an update is two errors, not a silent success.
            logger.warning(
                "Error inserting %s: %s" % (ical_id, insert_error)
            )
            try:
                time.sleep(sleep_time)
                service.events().update(
                    calendarId=feed["destination"],
                    eventId=ical_id,
                    body=gcal_event,
                ).execute()
                stats.updated += 1
            except Exception as update_error:
                logger.error(
                    "Insert failed (%s) AND fallback update failed (%s) for %s"
                    % (insert_error, update_error, ical_id)
                )
                stats.errors += 1

    return stats


def main():
    config = load_config("i2g")
    logger = setup_logging(config)

    logger.debug("> Loading credentials")
    service = auth_with_calendar_api(config, logger)

    # One pass per destination calendar (F5): feeds sharing a destination are
    # listed once; each feed still contributes its own events.
    entries = {}
    per_destination = {}
    for feed in config.get("ICAL_FEEDS"):
        logger.info("> Processing source %s" % feed["source"])
        dest = feed["destination"]
        if dest not in per_destination:
            per_destination[dest] = {
                "events": get_gcal_events(
                    calendar_id=dest,
                    service=service,
                    logger=logger,
                    from_time=(
                        datetime.now(timezone.utc)
                        .replace(hour=0, minute=0, second=0, microsecond=0)
                        - timedelta(days=config.get("PAST_DAYS_TO_SYNC", 0))
                    ).isoformat(),
                    to_time=(
                        datetime.now(timezone.utc)
                        .replace(hour=0, minute=0, second=0, microsecond=0)
                        + timedelta(
                            days=config.get("ICAL_DAYS_TO_SYNC", 0)
                            or DEFAULT_TIMEDELTA_DAYS
                        )
                    ).isoformat(),
                    show_deleted=True,
                ),
                "calendar": get_gcal_calendar(dest, service),
            }
        dest_data = per_destination[dest]
        stats = sync_feed(
            feed, service, config, logger, dest_data=dest_data
        )
        line = summary_line("i2g", feed["source"], stats)
        logger.info(line)
        entries[feed["source"]] = {
            "job": "i2g",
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