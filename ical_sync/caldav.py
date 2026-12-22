"""CalDAV access: fetching, PUT and DELETE of single VEVENTs."""

from __future__ import print_function

import requests
from icalendar import Calendar


def _verify(config):
    return config.get("ICAL_FEED_VERIFY_SSL_CERT", True)


def get_caldav_events(caldav_url, auth, config, logger):
    """Fetch the current events from a CalDAV calendar URL.

    Radicale returns the full calendar as iCal when GET'd.
    Returns a dict of {uid: VEVENT component}.

    Any HTTP error (including 507 Insufficient Storage) propagates as
    requests.HTTPError — a hard, alertable failure (AUDIT F9 / Q5).
    """
    resp = requests.get(caldav_url, auth=auth, verify=_verify(config))
    resp.raise_for_status()

    cal = Calendar.from_ical(resp.content)
    events = {}
    for component in cal.walk("VEVENT"):
        uid = str(component.get("uid", ""))
        if uid:
            events[uid] = component

    logger.info("> Found {:d} existing events in CalDAV calendar".format(len(events)))
    return events


def put_caldav_event(caldav_url, uid, vevent_ical, auth, config):
    """PUT a single VEVENT to the CalDAV calendar."""
    event_url = caldav_url.rstrip("/") + "/" + uid + ".ics"
    resp = requests.put(
        event_url,
        data=vevent_ical,
        auth=auth,
        headers={"Content-Type": "text/calendar; charset=utf-8"},
        verify=_verify(config),
    )
    resp.raise_for_status()


def delete_caldav_event(caldav_url, uid, auth, config):
    """DELETE a single VEVENT from the CalDAV calendar."""
    event_url = caldav_url.rstrip("/") + "/" + uid + ".ics"
    resp = requests.delete(event_url, auth=auth, verify=_verify(config))
    resp.raise_for_status()