"""Delete all events from a CalDAV calendar URL.

Usage:
    python clear_caldav_calendar.py [--force] [<caldav_url>]

Runs in dry-run mode by default. Pass --force to actually delete events.

The CalDAV URL can also be omitted if config.py defines a single GCAL_FEEDS
destination — it will be used automatically.
"""

import sys
import os
import time
from pathlib import Path

import requests
from icalendar import Calendar

config = {}
config_path = os.environ.get("CONFIG_PATH", "config.py")
exec(Path(config_path).read_text(), config)

auth = (config.get("ICAL_FEED_USER"), config.get("ICAL_FEED_PASS"))
verify_ssl = config.get("ICAL_FEED_VERIFY_SSL_CERT", True)
sleep_time = config.get("API_SLEEP_TIME", 0.1)


def get_all_events(caldav_url):
    resp = requests.get(caldav_url, auth=auth, verify=verify_ssl)
    resp.raise_for_status()
    cal = Calendar.from_ical(resp.content)
    return [
        (str(c.get("uid")), str(c.get("summary", "<unnamed>")))
        for c in cal.walk("VEVENT")
        if c.get("uid")
    ]


def delete_event(caldav_url, uid):
    url = caldav_url.rstrip("/") + "/" + uid + ".ics"
    resp = requests.delete(url, auth=auth, verify=verify_ssl)
    resp.raise_for_status()


if __name__ == "__main__":
    args = sys.argv[1:]
    force = "--force" in args
    args = [a for a in args if a != "--force"]

    if args:
        caldav_url = args[0]
    else:
        feeds = config.get("GCAL_FEEDS", [])
        if len(feeds) == 1:
            caldav_url = feeds[0]["destination"]
        else:
            print("Usage: python clear_caldav_calendar.py [--force] [<caldav_url>]")
            sys.exit(1)

    if not force:
        print("DRY RUN — pass --force to actually delete events.")

    print(f"Fetching events from {caldav_url} ...")
    events = get_all_events(caldav_url)
    print(f"Found {len(events)} events.")

    for uid, summary in events:
        if not force:
            print(f"  Would delete '{summary}' ({uid})")
        else:
            try:
                delete_event(caldav_url, uid)
                print(f"  Deleted '{summary}' ({uid})")
                time.sleep(sleep_time)
            except requests.HTTPError as e:
                print(f"  Failed to delete '{summary}' ({uid}): {e}", file=sys.stderr)

    if not force:
        print(
            f"Dry run complete. {len(events)} events would be deleted. Pass --force to delete."
        )
    else:
        print(f"Done. {len(events)} events deleted.")
