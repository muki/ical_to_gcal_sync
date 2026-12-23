# Audit: ical ↔ gcal sync

Date: 2026-12-22 · Scope: local repo (`muki/ical_to_gcal_sync`, fork of
[andrewramsay/ical_to_gcal_sync](https://github.com/andrewramsay/ical_to_gcal_sync))
plus a snapshot of the deployed tree (`remote/`, pulled from the Raspberry Pi at
`/home/pi/code/ical_to_gcal_sync`).

This document is the review artifact for future sessions: findings first, then a
phased improvement plan. Nothing here has been changed in code yet.

> **Decision (2026-12-22, user): the current Pi deployment is ripe for
> deletion.** Do NOT prioritize "saving" or repairing it. Plans should build the
> new version and install it fresh; the old deployment gets torn down (or left
> broken) rather than fixed in place. Consequences: F1's re-auth is not a task —
> the fix is the new code; the only urgent ops item is F2 (rotate the leaked
> Radicale password, kill the cron entries so it stops logging/hanging).
> Capturing the crontab is optional archaeology for *intent*, not a rescue.

> **Decision (2026-12-22, user): execution mode.** Ops tasks (anything touching
> the Pi, Radicale server, Google Cloud console, DNS, accounts) require the
> user's participation — the agent must not block on them overnight, and must
> not attempt them unattended. Everything else — code, config, tests, docs,
> repo hygiene, local verification — the agent should accomplish autonomously
> (user intends to let it run overnight). Tasks below are tagged **[AUTO]**
> (agent can do independently, no user input needed) or **[USER]** (needs the
> user; batch these into one list, ask once, then continue with the rest).
> The overnight run is standing approval to implement [AUTO] tasks per this
> audit's plan; it does not extend to [USER] tasks or to scope changes.

---

## 1. TL;DR

1. **🔴 All three sync jobs have been dead for 13 days.** Since 2026-12-09 04:00
   every cron run logs `Credentials need manually approved!` and exits. The Google
   OAuth credentials file is gone from the Pi; the fallback is an *interactive*
   browser flow that cannot complete headlessly. Nothing notified anyone. This is
   exactly the "opaque whether it ran" problem — and it already bit.
2. **🔴 A plaintext Radicale password lives in `syncme.sh`** (local copy, remote
   copy, and presumably the Pi's crontab). `remote/` also contains the OAuth
   client secret and is *not* gitignored — one `git add .` commits secrets and a
   216 MB of logs.
3. **🟠 The iCal→GCal job burns ~235k no-op API updates** ("Updating event
   *Busy* due to changes: descriptions") because the preprocessor's empty
   description never matches what GCal stores back. Log file: 121 MB / 1.5M lines.
4. **🟠 Local and deployed code have drifted** (different script revisions,
   different config, older `requirements.txt` with a stale urllib3). There is no
   deployment process — no crontab capture, no deploy doc, no version marker.
5. **🟠 Several real code bugs** in the tweaked scripts: a function that reads
   three variables from `__main__` scope, `and`-instead-of-`or` diff checks that
   silently miss location/description changes, and deletion logic that would wipe
   the destination calendar if re-enabled.
6. The generalization/UI idea is sound but should come *after* P0–P2: right now
   the system can't even tell you it's broken. Recommended end-state: one package,
   one config, systemd timers, a status file, and a small read-only status page
   with a "run now" button (§6).

---

## 2. What is actually deployed

Three cron jobs on the Pi (every 15 min each), run from
`/home/pi/code/ical_to_gcal_sync` via `syncme.sh`-style commands, logging to
`crontab_*.log` (stderr, since deployed `config.py` sets `LOGFILE = None`):

| Log | Script | Direction | Destination |
|---|---|---|---|
| `crontab_i2g.log` (121 MB) | `one_way_ical_to_gcal_sync.py` | Radicale feeds (`personal`, `inz`, `togetherness`) → GCal **primary**, anonymised to "Busy" | GCal |
| `crontab_g2i.log` (46 MB) | `one_way_gcal_to_ical_sync.py` | GCal primary → `radicale.muki.fyi/muki/djnd/`, anonymised ("DJND stuff"), skips "Busy" events | Radicale |
| `crontab_g2if.log` (46 MB) | `one_way_gcal_to_ical_sync_full.py` | GCal primary → `radicale.muki.fyi/muki/djnd-full/`, verbatim copy | Radicale |

```mermaid
flowchart LR
  subgraph radicale [Radicale - muki.fyi]
    p[personal/] --> i2g
    inz[inz/] --> i2g
    tog[togetherness/] --> i2g
    djnd[djnd/]
    djndf[djnd-full/]
  end
  i2g[one_way_ical_to_gcal<br/>anonymize: Busy] --> g[Google Calendar<br/>primary]
  g --> g2i[one_way_gcal_to_ical<br/>anonymize: DJND stuff<br/>skip Busy] --> djnd
  g --> g2if[one_way_gcal_to_ical_full<br/>verbatim] --> djndf
```

All three share **one** Google OAuth credential file
(`ical_to_gcal_sync_credentials.json`) and one client secret — a single point of
failure, which is what took everything down at once.

Not captured in the snapshot: the Pi's actual crontab, the venv
(`/home/pi/.venvs/ical_to_gcal_sync`), and the credentials file. The deployment
is therefore not reproducible from this repo alone.

---

## 3. Findings

Severity: 🔴 critical · 🟠 high · 🟡 medium · ⚪ low.

### 🔴 F1 — Sync outage since 2026-12-09, silent

Evidence (`remote/crontab_g2i.log`): last successful run 2026-12-08 18:15; from
2026-12-09 04:00 every run prints only:

```
[DEBUG] > Loading credentials
[INFO] Credentials need manually approved!
```

The absence of `Loading cached credentials` / `Failed to load cached credentials`
means `os.path.exists(CREDENTIAL_PATH)` is false — the token file was deleted (or
moved) around 2026-12-09 04:00. `auth.py:34-40` then falls into
`InstalledAppFlow.run_local_server()`, which on a headless Pi either hangs
waiting for a browser redirect or dies; either way no sync happens, forever, with
no alert. Two sub-problems:

- **Cause**: token file vanished; unknown why (check the Pi: shell history,
  tmpfiles/cleanup jobs, disk-full events — note the Radicale 507s below).
- **Design**: a cron job whose failure mode is "silently stop and wait for a
  human" is the core opacity problem. It also likely leaves zombie
  `run_local_server` processes stacking up every 15 min (verify on the Pi with
  `pgrep -af one_way`).

**Fix** (superseded by the decision note at top — old stack is not being saved):
the outage is not repaired; the old cron entries are killed (P0). The lesson
carries into the new code: `auth_with_calendar_api` must **fail fast with a
nonzero exit code and a loud message** when credentials can't be refreshed
non-interactively (never enter `run_local_server` from cron), plus an external
dead-man switch (§6 P2).

### 🔴 F2 — Secrets in plaintext, one `git add .` from a leak

- `syncme.sh` (local, `remote/`, and the Pi's crontab): Radicale username +
  password inline. It is gitignored locally, but `remote/` is **not** in
  `.gitignore`, and `remote/syncme.sh`, `remote/ical_to_gcal_sync_client_secret.json`
  are sitting untracked in the repo. `git status` shows `?? remote/`.
- `remote/` also holds 216 MB of cron logs.
- The Radicale password should be considered compromised-by-existence (it has
  been copied around, sits in world-readable-ish files, and appears in shell
  history on two machines). **Rotate it.**

**Fix**: move credentials to a `chmod 600` env file (e.g.
`/home/pi/.config/ical-sync/env`) sourced by cron, or systemd
`EnvironmentFile=`; add `remote/`, `*.log`, and credential JSONs to `.gitignore`;
purge `remote/` from the project dir once the audit is done.

### 🟠 F3 — 235k no-op updates: the "descriptions" churn

`remote/crontab_i2g.log` contains 234,965 lines of
`Updating event "Busy" due to changes: descriptions` since December — i.e. every
feed event, every 15 minutes. Root cause: `EVENT_PREPROCESSOR` sets
`ev.description = ""`; the diff check
(`one_way_ical_to_gcal_sync.py:398`) uses
`gcal_has_description = "description" in gcal_event`, but GCal omits empty
description fields from responses, so `"description" in event` is permanently
False and the event is permanently "different". Costs: API quota, rate-limit
risk, log bloat (121 MB), and real updates are buried in noise.

**Fix**: normalize before comparing — treat `None`, `""`, and missing key as
equal (`(gcal_event.get("description") or "") != (ical_event.description or "")`).
Same normalization for `location`. Also add `timeMax` to the i2g GCal listing (see
F5).

### 🟠 F4 — Local vs deployed drift; no deployment story

- `remote/ical_to_gcal_sync.py` ≠ local (older formatting/revision);
  `remote/requirements.txt` pins `urllib3==2.3.0`, `requests==2.32.3`,
  `protobuf==4.21.8` vs local `2.6.0 / 2.32.4 / 4.25.8` (the urllib3/requests
  bumps were dependabot security fixes upstream).
- `remote/config.py` ≠ local (`LOGFILE=None` vs a logfile; `djnd-full` vs the
  `<SOMETHING_ELSE>` placeholder; stray `###import icalevents`).
- `one_way_ical_to_gcal_sync.py.backup` and `OLD_one_way_ical_to_gcal_sync.py.backup`
  are manual "version control by copy".
- The crontab itself exists nowhere in the repo.

**Fix**: git is the deploy mechanism — `git pull` + `pip install -r
requirements.txt` on the Pi, crontab (or systemd units) committed under
`deploy/`, and a `DEPLOY.md` / `Makefile` target that records what's where.
One repo, one revision, checked on the Pi (`git rev-parse HEAD` in the status
line, §6).

### 🟠 F5 — Performance: full-calendar rescans, unbounded recurrence

Each i2g run lists **all** upcoming primary events per feed (3 feeds × ~8,600
events × ~35 pages, no `timeMax`; only the g2i script passes one). The 8,600
"upcoming" count is recurring events expanded far into the future — matching your
`notes.org` bug ("LLM4DH sestanek ... se kar naprej kopira ... čeprav smo ga
premaknili"). `ICAL_DAYS_TO_SYNC=30` bounds the *feed* side but not the GCal
side, and `singleEvents=True` expansion is unbounded by design.

**Fix**: pass `timeMax = today + ICAL_DAYS_TO_SYNC` in `get_gcal_events` for the
i2g direction; iterate feeds once per calendar instead of per feed (all three
feeds share destination `primary`); consider `recurring-ical-events` for correct
RRULE handling if the moved-meeting bug persists after the time window fix.

### 🟠 F6 — Code bugs in the tweaked scripts

1. **Scope-leaking function** — `one_way_ical_to_gcal_sync.py:215`
   `create_gcal_event_from_ical_event(ical_event)` reads `ical_id`, `feed`, and
   `gcal_cal`, none of which are parameters or module globals by design; it works
   only because the `if __name__ == "__main__"` block leaks loop variables into
   module scope. Any refactor (or calling it from elsewhere) breaks it with
   `NameError`. Make them explicit parameters.
2. **`and` should be `or`** — `ical_to_gcal_sync.py:359-365` and
   `one_way_ical_to_gcal_sync.py:394-400`:
   `locs_differ = gcal_has_location != ical_has_location and gcal_event.get("location") != ical_event.location`
   — a changed location with unchanged presence (True != True → False) is never
   detected. Same shape for `descs_differ`. (With F3's normalization these become
   one clean comparison each.)
3. **Deletion logic is a loaded gun** — in `ical_to_gcal_sync.py` (the
   non-deployed upstream variant) any GCal event whose ID isn't in the feed gets
   deleted. Pointed at `primary` that would erase your real calendar. The
   deployed script has it commented out with a TODO (`one_way_ical_to_gcal_sync.py:337-366`)
   — good instinct, bad storage. Make deletion an explicit, per-feed config
   flag (`DELETE_MODE: "never" | "feed-only"`) and/or restrict deletes to events
   whose `source.title` matches this sync's marker.
4. **Insert-failure fallback masks errors** — on insert failure the code retries
   as an update with the same ID; a 409/403 from the "bin" situation becomes a
   silent success path. Log both failures distinctly and count them.
5. **Fake URL for file sources** — `"https://events.from.ics.files.com"` is
   hardcoded nonsense metadata for `files: True` feeds. Use the actual path or
   omit `source`.
6. `auth.py:19` adds a log handler on every call to `auth_with_calendar_api`
   (duplicate handlers if ever called twice); handlers belong at import/setup.

### 🟡 F7 — Config via `exec()` of a Python file

`exec(Path(config_path).read_text(), config)` in all four scripts: arbitrary
code execution as "configuration", no schema, no validation, and the mandatory
check `config[mandatory][0] == "<"` is a stringly-typed placeholder convention.
Fine for a personal tool, but it blocks generalization (a UI that edits settings
would be editing Python source). Move to TOML/env with a small validated loader;
keep the `EVENT_PREPROCESSOR` hook as a Python entry point if wanted.

### 🟡 F8 — Observability

- DEBUG-level logging to production; no rotation (121 MB single file, cron
  appends forever).
- No run summary: nothing says "run X: N added, M updated, K deleted, J errors,
  duration". You have to grep to know what happened — the stated pain.
- No exit-code signaling: jobs "succeed" (exit 0) even when every API call
  failed (see F1: the process exited after logging one line).
- No alerting anywhere.

### 🟡 F9 — Radicale server health

`crontab_g2i.log`: 518 `507 Insufficient Storage` errors (e.g. 2026-12-08
18:15) — the Radicale host ran out of disk/quota at some point. The sync logs
the error and continues, so events silently stay stale until space frees up.
Worth checking `df` on the Radicale box and treating 507 as a hard failure worth
alerting on.

### ⚪ F10 — Repo hygiene

- Four near-duplicate scripts (~95% shared code between `ical_to_gcal_sync.py`
  and `one_way_ical_to_gcal_sync.py`); `ical_to_gcal_sync.py` appears unused in
  deployment.
- `__pycache__` holds `.cpython-311/313/314` files — dev machine Python churn;
  already gitignored, fine, but pin a runtime version.
- `notes.org` TODOs (recurring-events bug, preprocessor review, deletion review)
  are real and folded into this audit (F5, F3, F6.3).
- README documents the *upstream* tool, not your deployment; `config.py` TODOs
  (`ICAL_DAYS_TO_SYNC`, password handling) unresolved.

---

## 4. What's working well (keep)

- Deterministic event IDs (`create_id`: uid + start/end timestamps) make the
  sync idempotent and deletion-safe; the g2i direction's
  `{id}.ics` PUT-per-event is clean.
- `EVENT_PREPROCESSOR` hook is a good privacy seam (anonymise-on-ingest).
- Pagination handled correctly in all GCal listings.
- The g2i script (newest code) is the best-structured of the four: proper
  functions, per-event error handling, unchanged-event skipping.

## 5. Related prior art (web survey, 2026-12-22)

- Upstream: [andrewramsay/ical_to_gcal_sync](https://github.com/andrewramsay/ical_to_gcal_sync)
  — same architecture; your fork's changes are the g2i/full variants + tweaks.
- The "OAuth tokens expire every 7 days in Testing mode" trap is well documented
  (Google's own publishing-status docs; a 2026 writeup
  [My OAuth Tokens Kept Expiring Every 7 Days](https://justasideproject.blogspot.com/2026/08/my-oauth-tokens-kept-expiring-every-7.html)
  makes the same two points as F1: publish to Production, and *make silent
  failure loud*). Your README already covers the Production switch.
- [recurring-ical-events](https://pypi.org/project/recurring-ical-events/) —
  maintained RRULE expansion library; candidate fix for the moved-recurring-event
  bug if bounding the time window isn't enough.
- [ics-caldav-sync](https://pypi.org/project/ics-caldav-sync/) — existing
  ics↔CalDAV sync tool; not a fit for the GCal leg but worth a look before
  rewriting the Radicale side.
- No mainstream drop-in replaces the *anonymising* two-hop flow (Radicale →
  GCal "Busy" → Radicale mirror); generalizing means keeping your pipeline and
  re-hygiene-ing it, not adopting an off-the-shelf tool.

## 6. Improvement plan (for future sessions)

Phased so each phase is independently valuable and shippable. P0 is urgent.

> **Execution status — 2026-12-23.** Every **[AUTO]** item below is done on
> branch `muki`; checkboxes updated in place with the implementing commit.
> **[USER]** items: the fresh Pi install and the old-cron removal are confirmed
> done (systemd timers running, all three jobs verified; `crontab -l` clean,
> both per the user on 2026-12-23). Rotating the Radicale password and creating
> the Uptime Kuma push monitor are **not verifiable from the repo** — confirm
> on the Pi; the consolidated list at the end of this section tracks them.
> Post-audit additions not in
> this plan: OAuth console flow for headless re-auth (`72467d1`→`036d3b2`),
> `GCAL_DELETE_MODE` flag for the g2i deletion policy (`1ca0da0`), and
> config-example documentation (`ee3e9c4`, `29f5227`).

### P0 — Stop the bleeding, keep what matters (hours)

The old deployment is not being saved (see decision note at top). P0 is only:

- [x] **[USER]** Kill the three cron entries on the Pi (stops the 15-min hangs
and log growth); optionally `rm -rf /home/pi/code/ical_to_gcal_sync`
once the crontab has been skimmed for intent. **Confirmed by the user
2026-12-23** (`crontab -l` shows the entries gone).
- [ ] **[USER]** Rotate the leaked Radicale password (F2) - the new deployment
uses the rotated one; move creds to a 600-perm env file, never into
scripts. (Agent prepares the env-file template; user creates the secret.)
— *unverified 2026-12-23; the env file is in place on the Pi, but whether the
secret itself was rotated is not confirmable from the repo.*
- [x] **[AUTO]** Add `remote/`, `*.log`, `*_credentials.json` to `.gitignore`.
      Done: `668677c`.
- [x] **[AUTO]** Extract what's needed from `remote/` (crontab intent, venv
path, Radicale endpoints) into `deploy/NOTES.md`, then delete `remote/`
(user has declared the deployment ripe for deletion; this is the audit's
own extraction step). Done: `668677c` — `remote/` extracted and deleted.
- [x] No re-auth of the old stack. The OAuth fail-fast behavior (never enter
      `run_local_server` from cron) moves into the new code as a requirement
      (tracked under P1). Met by the auth fail-fast below (`0a78153`);
      interactive re-auth later moved to the console flow (`72467d1`→`036d3b2`).

### P1 — Correctness + hygiene (a session or two)

All **[AUTO]** — the open questions that touched this phase are answered (§7);
no user input needed:

- [x] **[AUTO]** Fix F6.1 (explicit parameters), F6.2 (`or` + empty-string
      normalization), F3 (churn), F6.4 (distinct error logging), F6.5
      (fake URL). Done: `0a78153`.
- [x] **[AUTO]** Collapse the three deployed scripts into one package: shared
      `gcal.py`/`caldav.py`/`config.py`, thin per-direction entry points;
      deletion behind an explicit config flag (F6.3), default `never`.
      `ical_to_gcal_sync.py` moves to `reference/` (Q2: keep for reference,
      not part of the deployable package). Done: `0a78153`.
- [x] **[AUTO]** Add `timeMax` to i2g GCal listing; single pass per destination
      calendar (F5). Done: `0a78153`.
- [x] **[AUTO]** Run summary per run: `feed=personal added=2 updated=0
      deleted=0 errors=0 duration=4.2s rev=<git sha>` logged once and appended
      to a small `status.json`; nonzero exit when errors > 0. Done: `0a78153`
      (`ical_sync/status.py`).
- [x] **[AUTO]** Log rotation (`RotatingFileHandler`); drop DEBUG in prod via
      config. Done: `0a78153`.
- [x] **[USER]** Pin Python version + regenerate `requirements.txt` from the
      Pi's actual venv (`pip freeze`) — requires reading the old Pi venv before
      it's deleted; alternatively pin a fresh version and note the divergence.
      Resolved by the "pin fresh" alternative: `cbb1328`; divergence documented
      in `deploy/NOTES.md`.
- [x] **[AUTO]** Tests for the pure functions (`create_id`,
      diff/normalization, event→ical conversion) — they're the parts with real
      logic and real bugs. Done: `0a78153` (`tests/test_common.py`).
- [x] **[AUTO]** Auth fail-fast: `auth_with_calendar_api` exits nonzero with a
      loud message when non-interactive refresh is impossible; never call
      `run_local_server` unless a TTY/`--reauth` flag is present. Done:
      `0a78153` (`ical_sync/gcal.py`).

### P2 — Deployment you can remember and share

- [x] **[AUTO]** `deploy/` in repo: systemd units + timers (systemd gives you
      `journalctl -u ical-sync-i2g`, timers, and `OnFailure=` hooks for free),
      env-file template, `DEPLOY.md` with the full setup narrative (Pi paths,
      venv, OAuth re-auth procedure, Radicale endpoints). Done: `a0e14a7`.
- [x] **[AUTO]** Dead-man switch *wiring*: after each successful run, GET a
      configurable `PING_URL` (Uptime Kuma push monitor; also compatible with
      healthchecks.io); no-op when unset. CalDAV/HTTP errors counted and
      surfaced in the run summary; 507 treated as a hard error (Q5). Done:
      `a0e14a7`.
- [ ] **[USER]** Create a Uptime Kuma push monitor (notifying Gotify) and put
      its URL in the env file. — *unverified 2026-12-23; wiring shipped in
      `a0e14a7` and no-ops while `PING_URL` is unset.*
- [x] **[AUTO]** `Makefile`/script: `make deploy` = ssh + git pull + pip install
      + restart; `make status` = last run summary from the Pi. (Written and
      locally dry-run; not executed against the Pi.) Done: `a0e14a7`.
- [x] **[USER]** Fresh install on the Pi once P1 code is merged: clone, venv,
      env file, OAuth re-auth on laptop + copy token, enable timers. First
      version is deployable here even if P3 is unfinished. **Done 2026-12-23**
      (user-reported: timers enabled, all three jobs verified; OAuth done via
      the console flow `72467d1`→`036d3b2`).

### P3 — Generalize + UI (the idea you floated)

Goal shape: other people can run their own feeds→calendar syncs, and you can
see at a glance whether it's healthy. Recommended order, cheapest first.
Building all of P3 is **[AUTO]**; only the final "share with friends" step is
**[USER]** (host it). Multi-tenant/infra topology deferred per Q3.

> **Done 2026-12-23:** items 1–3 built — `b49fdb6` (data-driven per-feed
> anonymisation rules), `ba7b49c` (static status page regenerated each run;
> static-only, no "Run now" button, per the read-only-first decision),
> `e3045a9` (pyproject/pipx console scripts + Dockerfile/compose). Item 4
> (per-user OAuth) stays deferred per Q3.

1. **Config-driven, multi-user-ready core** (from P1): per-feed config with
   anonymisation rules as data (summary template, strip fields) instead of a
   Python hook — this is what "generalize" mostly means here.
2. **Status page before control page**: a tiny read-only web page (single
   FastAPI/Flask app on the Pi, or even a static page regenerated each run)
   showing per-feed last-run time, counts, errors, git rev, plus a "Run now"
   button that shells the sync with a lock file. Read-only-first avoids building
   a settings editor you'll regret; editing config stays a git commit.
3. **Packaging**: `pipx`-installable or a small Docker image + compose file so
   friends deploy with `git clone && docker compose up` instead of your Pi's
   bespoke history.
4. Only if/when needed (deferred per Q3): per-user OAuth (each friend
   authorizes their own Google account) — that's the one piece that turns a
   personal script into a real product; scope it separately.

Anti-goal to keep stated: no two-way GCal editing, no calendar *creation*
management, no cloud hosting — the tool stays a self-hosted bridge.

### Consolidated [USER] list (batch into ONE interruption, then proceed with [AUTO] work)

1. ~~Kill the 3 cron entries on the Pi; optionally delete `/home/pi/code/ical_to_gcal_sync`.~~ — **done, user-confirmed 2026-12-23** (`crontab -l` clean)
2. Rotate the Radicale password; fill the agent-prepared env-file template with the new secret. — *unverified 2026-12-23; env file in place on the Pi, rotation itself unconfirmed*
3. ~~Answer open questions Q1–Q5~~ — **answered 2026-12-22, see §7.**
4. Create a Uptime Kuma push monitor (Gotify notification) and put its URL in the env file. — *unverified 2026-12-23; `PING_URL` wiring shipped in `a0e14a7`, no-op while unset*
5. ~~When a deployable version exists: fresh install on the Pi (DEPLOY.md walkthrough).~~ — **done 2026-12-23** (timers running, all three jobs verified)
6. (P3, later) Decide hosting/friend topology (deferred per Q3). — still open

Everything else in this plan is [AUTO] and can run unattended overnight.

## 7. Open questions — ANSWERED 2026-12-22

1. **Alerting: both dead-man ping + push.** User already runs **Uptime Kuma**
   (notifying a **Gotify** install). Decision: simplest implementation — sync
   jobs ping a **Uptime Kuma "push" monitor URL** once per successful run
   (generic HTTP GET, same wiring as a healthchecks.io dead-man); Uptime Kuma
   handles alerting via Gotify when the ping stops. No direct Gotify API call
   in the sync code. Ping URL goes in the env file; no-op when unset.
2. **`ical_to_gcal_sync.py`: keep, reference-only.** Not deleted; kept for
   reference in case deletions are ever tried, but user prefers deleting the
   few events by hand given the event transformation. It must NOT be part of
   the deployable package or default config; deletion behavior stays
   config-flagged, default `never`.
3. **Multi-user infrastructure: deferred.** Build single-user first; decide
   hosting/friend topology later. P3 proceeds without multi-tenant auth.
4. **`djnd` skipping "Busy": intentional.** The mirror is meant to reflect
   native primary events only. No behavior change; record this in DEPLOY.md
   so the next person doesn't "fix" it.
5. **Radicale 507s: user owns the box.** It will be monitored/resized by the
   user; the sync still treats 507 (and any CalDAV error) as a hard,
   alertable failure.