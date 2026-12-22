"""Shared infrastructure: config loading, logging, event conversion, diffing,
run status reporting.

Everything in here is deliberately free of side effects at import time: the
entry points call ``load_config`` and ``setup_logging`` explicitly.
"""

from __future__ import print_function

import logging
import os
import re
import string
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import arrow
from dateutil.tz import gettz

DEFAULT_TIMEDELTA_DAYS = 365

MANDATORY_CONFIGS = {
    "i2g": ["CREDENTIAL_PATH", "ICAL_FEEDS", "APPLICATION_NAME"],
    "g2i": ["CREDENTIAL_PATH", "GCAL_FEEDS", "APPLICATION_NAME"],
    "g2i_full": ["CREDENTIAL_PATH", "GCAL_FULL_FEEDS", "APPLICATION_NAME"],
}


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


def load_config(job, path=None):
    """Load the Python config file for ``job`` and validate mandatory keys.

    Exits with code 1 when a mandatory key is missing or still a
    ``<placeholder>``.
    """
    config_path = path or os.environ.get("CONFIG_PATH", "config.py")
    config = {}
    exec(Path(config_path).read_text(), config)

    for mandatory in MANDATORY_CONFIGS[job]:
        value = config.get(mandatory)
        if not value or (isinstance(value, str) and value[0] == "<"):
            print(
                "Must specify a non-blank value for %s in the config file" % mandatory,
                file=sys.stderr,
            )
            sys.exit(1)
    return config


# ---------------------------------------------------------------------------
# logging
# ---------------------------------------------------------------------------


def setup_logging(config, name="ical_sync"):
    """Configure and return the package logger.

    Level comes from ``LOG_LEVEL`` (default INFO); DEBUG in production was
    pure noise (AUDIT F8). When ``LOGFILE`` is set, output goes to a
    rotating file (5 x 10 MB by default, tunable via ``LOG_MAX_BYTES`` /
    ``LOG_BACKUP_COUNT``); otherwise to stderr, as cron captures it.
    """
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, str(config.get("LOG_LEVEL", "INFO")).upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    fmt = logging.Formatter("%(asctime)s|[%(levelname)s] %(message)s")
    logfile = config.get("LOGFILE", None)
    if logfile:
        handler = RotatingFileHandler(
            filename=logfile,
            maxBytes=int(config.get("LOG_MAX_BYTES", 10 * 1024 * 1024)),
            backupCount=int(config.get("LOG_BACKUP_COUNT", 5)),
        )
    else:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(fmt)
    logger.addHandler(handler)
    return logger


# ---------------------------------------------------------------------------
# git revision
# ---------------------------------------------------------------------------


def git_rev():
    """Short git sha of the checkout, or ``"unknown"`` when not in a repo."""
    try:
        import subprocess

        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        )
        if out.returncode == 0:
            return out.stdout.strip()
    except Exception:
        pass
    return "unknown"


# ---------------------------------------------------------------------------
# pure helpers: ids, time conversion, event conversion
# ---------------------------------------------------------------------------

# Characters allowed in GCal event IDs: base32hex, RFC 2938 section 3.1.2.
_GCAL_ID_ALLOWED = string.ascii_lowercase[:22] + string.digits


def create_id(uid, begintime, endtime, prefix=""):
    """Convert an ical UID + begin/end times to a valid GCal event ID.

    Deterministic, so repeated syncs of the same event are idempotent.
    """
    return (
        prefix
        + re.sub("[^{}]".format(_GCAL_ID_ALLOWED), "", str(uid).lower())
        + str(arrow.get(begintime).int_timestamp)
        + str(arrow.get(endtime).int_timestamp)
    )


def get_gcal_datetime(py_datetime, gcal_timezone):
    py_datetime = py_datetime.astimezone(gettz(gcal_timezone))
    return {
        "dateTime": py_datetime.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "timeZone": gcal_timezone,
    }


def get_gcal_date(py_datetime):
    return {"date": py_datetime.strftime("%Y-%m-%d")}


def create_gcal_event_from_ical_event(ical_event, ical_id, feed, gcal_timezone, source_title):
    """Convert an icalevents Event into a GCal event body dict.

    All previously implicit globals (ical_id, feed, gcal_cal) are explicit
    parameters now (AUDIT F6.1). File-based feeds get no fake source URL
    (F6.5); ``source.url`` is only set for real feed URLs.
    """
    gcal_event = {
        "id": ical_id,
        "summary": ical_event.summary,
        "description": ical_event.description,
        "location": ical_event.location,
    }

    source = {"title": source_title}
    if not feed.get("files"):
        source["url"] = feed["source"]
    gcal_event["source"] = source

    # no time specified in iCal -> treat as all-day event
    delta = ical_event.end - ical_event.start
    if delta.days >= 1:
        gcal_event["start"] = get_gcal_date(ical_event.start)
        if ical_event.end is not None:
            gcal_event["end"] = get_gcal_date(ical_event.end)
    else:
        gcal_event["start"] = get_gcal_datetime(ical_event.start, gcal_timezone)
        if ical_event.end is not None:
            gcal_event["end"] = get_gcal_datetime(ical_event.end, gcal_timezone)

    return gcal_event


# ---------------------------------------------------------------------------
# anonymisation rules (data, not code — AUDIT P3.1)
# ---------------------------------------------------------------------------


def apply_anonymize(ev, rules):
    """Apply a feed's ``anonymize`` rules to an icalevents event in place.

    ``rules`` is a dict from the feed config, e.g.::

        {"summary": "Busy", "strip": ["description", "location"]}

    - ``summary``: replacement text (``None`` keeps the original).
    - ``strip``: text fields blanked to ``""``.

    Applied right after collection so the diff, the insert and the update
    paths all see the anonymised event (no real data leaks on updates).
    """
    if not rules:
        return
    summary = rules.get("summary")
    if summary is not None:
        ev.summary = summary
    for field in rules.get("strip", ()):
        if hasattr(ev, field):
            setattr(ev, field, "")


# ---------------------------------------------------------------------------
# diffing (i2g direction)
# ---------------------------------------------------------------------------


def diff_gcal_vs_ical(gcal_event, ical_event):
    """Return the list of change descriptions between a GCal event and its
    iCal source event (empty list == up to date).

    Field comparison is normalized first: GCal omits empty description and
    location fields from responses, so ``None``, ``""`` and a missing key
    must all compare equal (AUDIT F3 / F6.2 — the old ``and``-based checks
    missed changed values entirely and produced ~235k no-op updates).
    """
    changes = []

    gcal_begin = arrow.get(
        gcal_event["start"].get("dateTime", gcal_event["start"].get("date"))
    )
    gcal_end = arrow.get(
        gcal_event["end"].get("dateTime", gcal_event["end"].get("date"))
    )
    if gcal_begin != ical_event.start or gcal_end != ical_event.end:
        changes.append("start/end times")

    if gcal_event.get("summary", None) != ical_event.summary:
        changes.append("titles")

    if (gcal_event.get("location") or "") != (ical_event.location or ""):
        changes.append("locations")

    if (gcal_event.get("description") or "") != (ical_event.description or ""):
        changes.append("descriptions")

    return changes