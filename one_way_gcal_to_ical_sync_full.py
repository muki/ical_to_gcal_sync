from __future__ import print_function

import logging
import sys
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests
from icalendar import Calendar, Event
from dateutil.parser import parse as parse_datetime

from auth import auth_with_calendar_api

config = {}
config_path = os.environ.get("CONFIG_PATH", "config.py")
exec(Path(config_path).read_text(), config)

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)
if config.get("LOGFILE", None):
    handler = logging.FileHandler(filename=config["LOGFILE"], mode="a")
else:
    handler = logging.StreamHandler(sys.stderr)
handler.setFormatter(logging.Formatter("%(asctime)s|[%(levelname)s] %(message)s"))
logger.addHandler(handler)

# fields copied verbatim from the Google Calendar event to the VEVENT
COPIED_FIELDS = ("summary", "description", "location")


def get_gcal_events(calendar_id, service, from_time=None, to_time=None):
    """Retrieves events from a Google Calendar, handling pagination.

    Returns a list of event dicts.
    """
    logger.debug("Retrieving Google Calendar events")

    events_result = (
        service.events()
        .list(
            calendarId=calendar_id,
            timeMin=from_time,
            timeMax=to_time,
            singleEvents=True,
            orderBy="startTime",
            showDeleted=False,
        )
        .execute()
    )

    gcal_events = events_result.get("items", [])
    if "nextPageToken" not in events_result:
        logger.info(
            "> Found {:d} events in Google Calendar (single page)".format(
                len(gcal_events)
            )
        )
        return gcal_events

    while "nextPageToken" in events_result:
        token = events_result["nextPageToken"]
        events_result = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=from_time,
                pageToken=token,
                singleEvents=True,
                orderBy="startTime",
                showDeleted=False,
            )
            .execute()
        )
        new_events = events_result.get("items", [])
        gcal_events.extend(new_events)
        logger.debug(
            "> Found {:d} events on new page, {:d} total".format(
                len(new_events), len(gcal_events)
            )
        )

    logger.info(
        "> Found {:d} events in Google Calendar (multi page)".format(len(gcal_events))
    )
    return gcal_events


def get_caldav_events(caldav_url, auth):
    """Fetches the current events from a CalDAV calendar URL.

    Radicale returns the full calendar as iCal when GET'd.
    Returns a dict of {uid: VEVENT component}.
    """
    resp = requests.get(
        caldav_url, auth=auth, verify=config.get("ICAL_FEED_VERIFY_SSL_CERT", True)
    )
    resp.raise_for_status()

    cal = Calendar.from_ical(resp.content)
    events = {}
    for component in cal.walk("VEVENT"):
        uid = str(component.get("uid", ""))
        if uid:
            events[uid] = component

    logger.info("> Found {:d} existing events in CalDAV calendar".format(len(events)))
    return events


def put_caldav_event(caldav_url, uid, vevent_ical, auth):
    """PUTs a single VEVENT to the CalDAV calendar."""
    event_url = caldav_url.rstrip("/") + "/" + uid + ".ics"
    resp = requests.put(
        event_url,
        data=vevent_ical,
        auth=auth,
        headers={"Content-Type": "text/calendar; charset=utf-8"},
        verify=config.get("ICAL_FEED_VERIFY_SSL_CERT", True),
    )
    resp.raise_for_status()


def delete_caldav_event(caldav_url, uid, auth):
    """DELETEs a single VEVENT from the CalDAV calendar."""
    event_url = caldav_url.rstrip("/") + "/" + uid + ".ics"
    resp = requests.delete(
        event_url,
        auth=auth,
        verify=config.get("ICAL_FEED_VERIFY_SSL_CERT", True),
    )
    resp.raise_for_status()


def gcal_event_to_ical_bytes(gcal_event):
    """Converts a Google Calendar event dict to iCal bytes (a full VCALENDAR).

    Unlike one_way_gcal_to_ical_sync.py, the event details (summary, description,
    location) are copied across as-is rather than being anonymised.
    """
    cal = Calendar()
    cal.add("prodid", "-//one_way_gcal_to_ical_sync_full//EN")
    cal.add("version", "2.0")

    vevent = Event()
    uid = gcal_event["id"]
    vevent.add("uid", uid)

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

    status_map = {
        "confirmed": "CONFIRMED",
        "tentative": "TENTATIVE",
        "cancelled": "CANCELLED",
    }
    status = gcal_event.get("status", "confirmed")
    if status in status_map:
        vevent.add("status", status_map[status])

    cal.add_component(vevent)
    return cal.to_ical()


def events_differ(gcal_event, caldav_vevent):
    """Returns True if the GCal event differs from the stored CalDAV VEVENT.

    Both the times and the copied text fields are compared, since this script
    syncs the real event details.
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

    for field in COPIED_FIELDS:
        if gcal_event.get(field, "") != str(caldav_vevent.get(field, "")):
            return True

    return False


if __name__ == "__main__":
    mandatory_configs = ["CREDENTIAL_PATH", "GCAL_FULL_FEEDS", "APPLICATION_NAME"]
    for mandatory in mandatory_configs:
        if not config.get(mandatory) or (
            isinstance(config[mandatory], str) and config[mandatory][0] == "<"
        ):
            logger.error(
                "Must specify a non-blank value for %s in the config file" % mandatory
            )
            sys.exit(1)

    for feed in config["GCAL_FULL_FEEDS"]:
        if feed["destination"].startswith("<"):
            logger.error(
                "GCAL_FULL_FEEDS still contains a placeholder destination (%s), set it "
                "to a CalDAV calendar other than the one used in GCAL_FEEDS"
                % feed["destination"]
            )
            sys.exit(1)

    caldav_auth = (
        config.get("ICAL_FEED_USER"),
        config.get("ICAL_FEED_PASS"),
    )

    logger.debug("> Loading credentials")
    service = auth_with_calendar_api(config)

    today = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    for feed in config.get("GCAL_FULL_FEEDS"):
        logger.info("> Processing source calendar %s" % feed["source"])

        days_ahead = config.get("ICAL_DAYS_TO_SYNC", 0) or 365
        gcal_events = get_gcal_events(
            calendar_id=feed["source"],
            service=service,
            from_time=(
                today - timedelta(days=config.get("PAST_DAYS_TO_SYNC", 0))
            ).isoformat(),
            to_time=(today + timedelta(days=days_ahead)).isoformat(),
        )

        gcal_events = [ev for ev in gcal_events if ev.get("summary") != "Busy"]

        caldav_url = feed["destination"]
        caldav_events = get_caldav_events(caldav_url, caldav_auth)

        gcal_event_ids = {ev["id"] for ev in gcal_events}

        # delete CalDAV events no longer in GCal
        for uid in list(caldav_events.keys()):
            if uid not in gcal_event_ids:
                logger.info(
                    '> Deleting event "%s" from CalDAV'
                    % caldav_events[uid].get("summary", "<unnamed>")
                )
                try:
                    delete_caldav_event(caldav_url, uid, caldav_auth)
                    time.sleep(config.get("API_SLEEP_TIME", 0.1))
                except requests.HTTPError as e:
                    logger.error("> Failed to delete %s: %s" % (uid, e))

        # add or update GCal events in CalDAV
        for gcal_event in gcal_events:
            uid = gcal_event["id"]
            summary = gcal_event.get("summary", "<unnamed>")

            if uid not in caldav_events:
                logger.info('> Adding event "%s" to CalDAV' % summary)
                try:
                    put_caldav_event(
                        caldav_url,
                        uid,
                        gcal_event_to_ical_bytes(gcal_event),
                        caldav_auth,
                    )
                    time.sleep(config.get("API_SLEEP_TIME", 0.1))
                except requests.HTTPError as e:
                    logger.error("> Failed to add %s: %s" % (uid, e))
            elif events_differ(gcal_event, caldav_events[uid]):
                logger.info('> Updating event "%s" in CalDAV' % summary)
                try:
                    put_caldav_event(
                        caldav_url,
                        uid,
                        gcal_event_to_ical_bytes(gcal_event),
                        caldav_auth,
                    )
                    time.sleep(config.get("API_SLEEP_TIME", 0.1))
                except requests.HTTPError as e:
                    logger.error("> Failed to update %s: %s" % (uid, e))
            else:
                logger.debug('> Event "%s" unchanged, skipping' % summary)

        logger.info("> Processing of source %s completed" % feed["source"])
