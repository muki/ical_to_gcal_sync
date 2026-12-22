"""Run summary + status file.

After each run every feed logs one summary line and appends its counts to a
small ``status.json``, so "did it run, what did it do" is one ``cat`` away
(AUDIT F8 / P1). Exit code is nonzero when any feed recorded errors.
"""

from __future__ import print_function

import json
import os
import tempfile
import time
from datetime import datetime, timezone

from .common import git_rev

DEFAULT_STATUS_PATH = "status.json"


class FeedStats:
    """Counters for one feed's run."""

    def __init__(self):
        self.added = 0
        self.updated = 0
        self.deleted = 0
        self.errors = 0
        self.started = time.monotonic()

    @property
    def duration(self):
        return time.monotonic() - self.started

    def record(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, getattr(self, key) + value)


def summary_line(job, feed_source, stats):
    return (
        "job={} feed={} added={} updated={} deleted={} errors={} "
        "duration={:.1f}s rev={}".format(
            job,
            feed_source,
            stats.added,
            stats.updated,
            stats.deleted,
            stats.errors,
            stats.duration,
            git_rev(),
        )
    )


FEED_KEYS = ("job", "added", "updated", "deleted", "errors", "duration_s", "finished")

_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ical_sync status</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; max-width: 60rem; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ text-align: left; padding: .4rem .8rem; border-bottom: 1px solid #ccc; }}
tr.errors td {{ background: #fdd; }}
h1 {{ font-size: 1.4rem; }}
.meta {{ color: #666; font-size: .9rem; }}
</style>
</head>
<body>
<h1>ical_sync status</h1>
<p class="meta">last updated {updated}</p>
<table>
<tr><th>feed</th><th>job</th><th>added</th><th>updated</th><th>deleted</th><th>errors</th><th>duration</th><th>finished</th></tr>
{rows}
</table>
</body>
</html>
"""


def render_status_html(status):
    """Render the status dict as a static HTML page (AUDIT P3.2).

    Regenerated on every run; serve the directory read-only (nginx, caddy,
    or ``python -m http.server``). Control actions ("Run now") are
    deliberately not here — read-only first.
    """
    rows = []
    for feed in sorted(status):
        if feed.startswith("_"):
            continue
        entry = status[feed]
        cls = ' class="errors"' if entry.get("errors", 0) else ""
        cells = "".join(
            "<td>{}</td>".format(entry.get(key, "")) for key in FEED_KEYS[1:]
        )
        rows.append(
            "<tr{cls}><td>{feed}</td><td>{job}</td>{cells}</tr>".format(
                cls=cls, feed=feed, job=entry.get("job", ""), cells=cells
            )
        )
    return _HTML_TEMPLATE.format(
        updated=status.get("_updated", "unknown"), rows="\n".join(rows) or '<tr><td colspan="8">no runs recorded yet</td></tr>'
    )


def write_status(status_path, entries):
    """Atomically merge ``entries`` (dict feed_source -> summary dict) into
    the status file, keeping other feeds' entries. Also regenerates the
    static ``status.html`` next to it."""
    status = {}
    if os.path.exists(status_path):
        try:
            with open(status_path) as f:
                status = json.load(f)
        except (ValueError, OSError):
            status = {}

    for feed_source, entry in entries.items():
        status[feed_source] = entry

    status["_updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    directory = os.path.dirname(os.path.abspath(status_path))
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".status-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(status, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, status_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

    html_path = os.path.splitext(status_path)[0] + ".html"
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".status-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(render_status_html(status))
        os.replace(tmp, html_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def exit_code_for(entries):
    return 1 if any(e.get("errors", 0) > 0 for e in entries.values()) else 0


def ping(config, logger):
    """Dead-man switch: GET ``PING_URL`` after a successful run (Uptime Kuma
    push monitor / healthchecks.io compatible). No-op when unset. A ping
    failure is logged but never fails the sync."""
    url = os.environ.get("PING_URL") or config.get("PING_URL")
    if not url:
        return
    try:
        import requests

        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        logger.debug("> Dead-man ping ok (%s)" % url)
    except Exception as e:  # never fail the sync over the ping
        logger.warning("> Dead-man ping failed: %s" % e)