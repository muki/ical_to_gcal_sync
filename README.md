# ical_to_gcal_sync

One-way calendar sync between iCal/CalDAV feeds and Google Calendar, in three
jobs: feed→Google (anonymised), Google→feed (anonymised mirror), and
Google→feed (verbatim copy). This is a fork of
[andrewramsay/ical_to_gcal_sync](https://github.com/andrewramsay/ical_to_gcal_sync)
(LICENSE retained); the original upstream script is kept unmodified under
`reference/` and the fork's design history is in `AUDIT.md`.

Why not just subscribe to the iCal URL in Google Calendar? GCal refreshes
subscribed feeds glacially slowly (typically 1–2 days) and offers no way to
trigger a manual refresh, so events added to a feed can sit unsynced for days.
These jobs poll the feeds on a timer instead. The Google→feed directions exist
for the opposite reason: to expose a calendar somewhere *without* its details
(the mirror keeps only titles-as-placeholder, times, and status).

## What runs

| Job | Direction | Effect |
|---|---|---|
| `python -m ical_sync i2g` | iCal feeds → GCal | events copied in, titles replaced by the feed's `anonymize.summary` (e.g. "Busy") |
| `python -m ical_sync g2i` | GCal → CalDAV | anonymised mirror; events titled "Busy" are skipped (intentional) |
| `python -m ical_sync g2i_full` | GCal → CalDAV | verbatim copy, for destinations allowed to see everything |

All three are one-way by design: no two-way editing, no calendar creation, no
cloud hosting — a self-hosted bridge. Each job processes its configured feeds
independently and exits nonzero if any feed errored.

## Quickstart

Requires Python 3.10+.

```sh
git clone <this repo> && cd ical_to_gcal_sync
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt        # or: pipx install .

cp config.py.example config.py         # feeds, windows, deletion policy — all commented
cp deploy/env.example .env && chmod 600 .env   # secrets: ICAL_FEED_USER/PASS, PING_URL
$EDITOR .env config.py
```

Then run a job once interactively to trigger Google OAuth (console flow: the
printed URL can be opened on *any* device — phone included — and the redirect
URL pasted back; no browser on the sync machine needed):

```sh
python -m ical_sync i2g
```

The jobs fail fast with a loud message when credentials are missing or expired
and no TTY is attached, so they never hang on a browser redirect from cron or
systemd. Set `REAUTH = True` in config.py only for interactive runs.

## Configuration

`config.py.example` is the reference; every key is documented inline. The
important ones:

- `ICAL_FEEDS` / `GCAL_FEEDS` / `GCAL_FULL_FEEDS` — per-direction feed lists.
  Each iCal feed entry can carry an `anonymize` dict (`{'summary': 'Busy',
  'strip': ['description', 'location']}`) so anonymisation is data, not code.
- `ICAL_DAYS_TO_SYNC` / `PAST_DAYS_TO_SYNC` — how far ahead/back each run
  looks. Events outside the window are untouched (and in the g2i mirror are
  pruned — see below).
- `DELETE_MODE` (i2g) and `GCAL_DELETE_MODE` (g2i) — deletion policy. Defaults
  are conservative: i2g never deletes (`'never'`); the g2i mirror prunes on a
  rolling window (`'window'`), set `'never'` to accumulate history instead.
- `EVENT_PREPROCESSOR` — optional per-event keep/skip (and rewrite) hook,
  applied after the anonymise rules.
- `PING_URL` — dead-man switch: GET'd after each fully clean run
  (Uptime Kuma push monitor / healthchecks.io compatible); no-op when unset.
- `CONFIG_PATH` env var points the jobs at an alternate config file.

## Running it periodically

`deploy/DEPLOY.md` covers a fresh Raspberry Pi install: systemd services +
15-minute timers, env file, OAuth, Radicale setup, monitoring. Short version:

```sh
sudo cp deploy/systemd/* /etc/systemd/system/
sudo systemctl enable --now ical-sync-i2g.timer ical-sync-g2i.timer ical-sync-g2i-full.timer
```

Each run appends a per-feed summary (`added/updated/deleted/errors`, duration,
git rev) to `status.json` and regenerates `status.html` next to it — a static
read-only health page. `make status` prints the last run from the Pi over ssh;
`make deploy` pulls and restarts the timers. Containers work too:
`docker compose -f docker-compose.ical-sync.yaml up -d`.

## Repo layout

```
ical_sync/          the package: shared gcal/caldav/config/status modules,
                    thin per-direction entry points (run_g2i.py etc.)
deploy/             systemd units + timers, env template, DEPLOY.md,
                    NOTES.md (history of the old cron deployment)
reference/          upstream's original two-hop script, kept for reference
tests/              unit tests for the pure functions (diff, id creation, ...)
```

## History

`AUDIT.md` is the full review artifact: what was wrong with the original
deployment (dead OAuth for 13 days, a leaked password in a wrapper script,
no-op API churn, unbounded recurrence scans), the phased improvement plan, and
which commits closed each item.