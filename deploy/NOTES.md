# Deployment notes (extracted from the old Pi snapshot)

Source: `remote/` — a snapshot of `/home/pi/code/ical_to_gcal_sync` on the
Raspberry Pi, pulled 2026-12-22 and since deleted from the working tree
(secrets + 209 MB of logs; see AUDIT.md F2). The snapshot is gone from the
repo, so this file is the surviving record of deployment intent.

## Old layout (as found)

- Path: `/home/pi/code/ical_to_gcal_sync` on the Raspberry Pi ("the Pi").
- Venv: `/home/pi/.venvs/ical_to_gcal_sync` (not captured; the deployed
  `requirements.txt` in the snapshot is preserved in git history at
  `remote/requirements.txt` was never committed — see "Pin versions" below).
- Code: identical to this repo's HEAD for `auth.py`,
  `one_way_ical_to_gcal_sync.py`, `one_way_gcal_to_ical_sync.py`,
  `one_way_gcal_to_ical_sync_full.py`. Local `ical_to_gcal_sync.py` was a
  newer revision (upstream reformat) that was never deployed.
- One shared Google credential file (`ical_to_gcal_sync_credentials.json`)
  and one OAuth client secret for all three jobs — single point of failure.

## Crontab (intent; the crontab itself was never captured)

Three jobs, each every 15 minutes, invoked `syncme.sh`-style from the repo
directory, with stderr appended to `crontab_<job>.log`:

| Log file | Command | Direction | Notes |
|---|---|---|---|
| `crontab_i2g.log` (121 MB) | `python one_way_ical_to_gcal_sync.py` | Radicale feeds → GCal primary | anonymised to "Busy" via `EVENT_PREPROCESSOR` |
| `crontab_g2i.log` (46 MB) | `python one_way_gcal_to_ical_sync.py` | GCal primary → `radicale.muki.fyi/muki/djnd/` | anonymised ("DJND stuff"), skips "Busy" events (intentional, AUDIT §7 Q4) |
| `crontab_g2if.log` (46 MB) | `python one_way_gcal_to_ical_sync_full.py` | GCal primary → `radicale.muki.fyi/muki/djnd-full/` | verbatim copy |

The deployed `syncme.sh` invoked the i2g job as:

```sh
ICAL_FEED_USER='…' ICAL_FEED_PASS='…' python one_way_ical_to_gcal_sync.py
```

with the Radicale credentials inline (leaked; password must be rotated —
AUDIT F2 / [USER] item 2). The new deployment must pass these via a
`chmod 600` env file (systemd `EnvironmentFile=`), never inline.

## Radicale endpoints (from the deployed config.py)

- Server: `https://radicale.muki.fyi` (user `muki`)
- iCal→GCal sources: `…/muki/personal/`, `…/muki/inz/`, `…/muki/togetherness/`
  → destination `primary`
- GCal→iCal targets: `…/muki/djnd/` (anonymised mirror) and
  `…/muki/djnd-full/` (verbatim copy)

The deployed config read `ICAL_FEED_USER`/`ICAL_FEED_PASS` from the
environment and exited if unset (the deployed code already had the TODO fix).

## Config deltas vs local (deployed `remote/config.py`)

- `LOGFILE = None` locally it pointed at a log file; cron captured stderr.
- `GCAL_FULL_FEEDS` used the real `djnd-full` URL where the local
  `config.py.example` has a `<SOMETHING_ELSE>` placeholder.
- `ICAL_DAYS_TO_SYNC = 30`, `PAST_DAYS_TO_SYNC = 0`,
  `RESTORE_DELETED_EVENTS = True`, `EVENT_ID_PREFIX = "v0"`.
- Deletion of events absent from the feed: commented out with a TODO.

## Operational history worth keeping

- All three jobs were dead from 2026-12-09 04:00 (`Credentials need manually
  approved!` — token file vanished; AUDIT F1). The deployment is not being
  repaired; the fresh install follows DEPLOY.md once P1 code lands.
- 518× `507 Insufficient Storage` from Radicale around 2026-12-08 18:15
  (F9): treat 507 as a hard, alertable failure in the new code.
- The i2g job produced ~235k no-op "descriptions" updates (F3): fixed by
  normalizing empty/missing description before diffing in the new code.

## Pin versions

The Pi's venv `pip freeze` was not captured before the audit. The snapshot's
`requirements.txt` (deployed pins: urllib3 2.3.0, requests 2.32.3,
protobuf 4.21.8, google-api-python-client 2.65.0, icalevents 0.2.1,
icalendar 6.1.3) is the best available record of what actually ran; the
fresh install pins a modern set in `requirements.txt` and notes this
divergence (AUDIT P1 [USER] item: regenerate from the Pi venv before it is
deleted, else pin fresh — pinning fresh was chosen).