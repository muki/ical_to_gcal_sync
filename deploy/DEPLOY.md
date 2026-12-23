# DEPLOY.md — fresh install on the Raspberry Pi

The old deployment (three cron jobs from `/home/pi/code/ical_to_gcal_sync`)
was declared ripe for deletion and torn down; this installs the `ical_sync`
package fresh. The old venv, cron entries and logs must be gone before you
start. See `deploy/NOTES.md` for what the old deployment was.

## What runs where

| Job | Direction | Trigger |
|---|---|---|
| `python -m ical_sync i2g` | Radicale feeds → GCal `primary` (anonymised) | timer, 15 min |
| `python -m ical_sync g2i` | GCal `primary` → Radicale `muki/djnd/` (anonymised mirror, skips "Busy" — intentional) | timer, 15 min |
| `python -m ical_sync g2i_full` | GCal `primary` → Radicale `muki/djnd-full/` (verbatim copy) | timer, 15 min |

Logs go to the systemd journal (`journalctl -u ical-sync-i2g` etc.); no log
files to rotate. `status.json` in the repo directory holds the per-feed run
summary; exit code is nonzero when any feed had errors.

Deletion policy: the g2i mirror tracks a rolling window by default
(`GCAL_DELETE_MODE = 'window'`) — events that fall outside the synced time
range are pruned on each run. Set `GCAL_DELETE_MODE = 'never'` in config.py to
let the mirror accumulate history instead. The i2g direction never deletes
(`DELETE_MODE = 'never'`); flipping it to `'feed-only'` against `primary`
would erase your real calendar, so it stays opt-in (AUDIT F6.3).

## One-time install (on the Pi)

```sh
# 1. code + venv
cd /home/pi/code
git clone <this repo> ical_to_gcal_sync   # or git pull if re-deploying
cd ical_to_gcal_sync
python3 -m venv /home/pi/.venvs/ical_to_gcal_sync
/home/pi/.venvs/ical_to_gcal_sync/bin/pip install -r requirements.txt

# 2. config (no secrets in here)
cp config.py.example config.py
$EDITOR config.py        # feeds, days, EVENT_PREPROCESSOR, etc.

# 3. secrets — env file, chmod 600, never inline
cp deploy/env.example .env
chmod 600 .env
$EDITOR .env             # rotated Radicale password, PING_URL

# 4. systemd units + timers
sudo cp deploy/systemd/* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ical-sync-i2g.timer ical-sync-g2i.timer ical-sync-g2i-full.timer
```

## OAuth (once, anywhere with a terminal)

The Google token cannot be created fully unattended, but with the console
flow (`OAUTH_CONSOLE = True`, the default) the machine running the job needs
no browser at all — you open the printed URL on any device (phone, laptop),
approve, and paste the redirect URL back:

```sh
# set REAUTH = True in config.py for this one interactive run
python -m ical_sync i2g
# prints an auth URL -> open it on any device -> approve ->
# paste the full redirect URL (even a failed-to-load localhost page) back
# writes ical_to_gcal_sync_credentials.json
```

Do this directly on the Pi if convenient — no need to copy credentials
between machines. Set `REAUTH = False` again afterwards. Refresh tokens last
long-term but can be revoked; when a run starts logging `Credentials need
manually approved!` you repeat this step.

The jobs **fail fast** when credentials are missing/expired and no TTY is
attached — they will not hang on a browser redirect from cron/systemd
(AUDIT F1). Set `REAUTH = True` in config.py only for interactive use.

## Radicale

- Server `https://radicale.muki.fyi`, user `muki`; calendars `personal`,
  `inz`, `togetherness` (sources), `djnd`, `djnd-full` (mirrors).
- The Radicale password was leaked in the old `syncme.sh` — **rotate it
  before this install** ([USER] item, AUDIT F2).
- A 507 (Insufficient Storage) or any CalDAV error is a hard failure: the
  feed's errors counter goes up, the job exits nonzero, no dead-man ping
  fires, and Uptime Kuma alerts on the missed ping.

## Monitoring

- Uptime Kuma push monitor: create one, put its URL in `.env` as
  `PING_URL`. It only gets pinged after a fully clean run of *every* feed in
  that job; missed ping = something broke.
- `cat status.json` on the Pi shows last run per feed: counts, errors,
  duration, git rev, timestamp.
- `status.html` next to it is a static page regenerated on every run —
  serve the repo directory read-only (or copy both files anywhere) and
  point a browser at it. No app, no deps; a "Run now" button is
  deliberately not included (read-only first, AUDIT P3.2).
- `make status` from a checkout does the same over ssh.

## Packaging (pipx / docker)

The package installs cleanly and ships console scripts
(`ical-sync`, `ical-sync-i2g`, `ical-sync-g2i`, `ical-sync-g2i-full`):

```sh
pipx install .            # or: python -m venv .venv && .venv/bin/pip install .
ical-sync-i2g
```

Or containers, for hosts without a venv:

```sh
docker build -f Dockerfile.ical-sync -t ical-sync .
docker compose -f docker-compose.ical-sync.yaml up -d   # 3 jobs, 15-min loops
```

`config.py`, `.env` and the Google JSON files are mounted read-only, never
baked into the image. Note: the image build itself was not verified in
development (no docker daemon on the dev host); the pip path was.

## Operations

```sh
make deploy    # ssh + git pull + pip install + daemon-reload + timer restart
make status    # last-run summaries from the Pi
```

Both assume `PI_HOST` (see Makefile). Neither was executed against the Pi
during development; dry-run locally first.