# HANDOFF — Civic Data Collective

**Last session:** 2026-07-19 (scheduled job recovery)

## Current state

All 4 launchd scheduled jobs (`commbuys-daily`, `commbuys-fullsync`,
`commbuys-poll-tier2`, `maleg-weekly`) had been silently failing since
**2026-04-24** (~3 months) due to a macOS Full Disk Access requirement
change for launchd agents accessing the external volume, compounded by a
missing `.venv` (cause unknown — not explained by git history) that
independently broke the two Python-based jobs. Both root causes are now
fixed: user granted FDA to `/bin/bash` and the venv's `python3.14`; `.venv`
was recreated and dependencies reinstalled. See the "launchd + external
volume requires Full Disk Access" gotcha in `CLAUDE.md` for the full
diagnosis and fix. `README.md` was also created (didn't exist before,
despite being referenced by CLAUDE.md/HANDOFF.md).

`maleg-weekly` confirmed clean (4 new bills scraped). `commbuys-daily` and
`commbuys-poll-tier2` were kicked off manually to catch up on the 3-month
backlog — check `~/commbuys_cron.log` for how that catch-up run landed
(real content changes were detected on multiple bids, e.g. attachment
removals / date changes, which is expected after a long gap, not a bug).
`commbuys-fullsync` had not yet been run as of end of session — run it
manually once `commbuys-daily`'s catch-up finishes (don't run both
concurrently, they hit the same SQLite DB).

## Last action

Diagnosed and fixed the 3-month scheduled-job outage described above;
created `README.md`; updated the stale Full-Disk-Access note in `CLAUDE.md`.

## Next intended step

Confirm `commbuys-fullsync` runs clean, then see `TODO.md`.

## Mental model

- Two independent pipelines (COMMBUYS, MA Legislature) with separate
  SQLite databases and separate scrapers.
- Scraper outputs in `data/` are gitignored — regenerable from scrapes.
- RAG pipeline is a downstream consumer of both — not tightly coupled.
- Scheduling is via launchd (not cron) — 4 agents covering COMMBUYS daily
  scrape, COMMBUYS weekly full-sync, COMMBUYS tier-2 polling, and MA
  Legislature weekly incremental scrape. See the Scheduling section in
  `README.md` for labels/schedules.
- launchd background agents need per-binary Full Disk Access to reach the
  external volume — this isn't a one-time setup step, it can silently
  regress across macOS updates with no alerting. Worth periodically
  spot-checking `launchctl list | grep civicdatacollective` and the cron
  logs, since a silent failure here has no other signal.
- All AWS resources tagged `Project=civic-data-collective,
  Environment=dev, ManagedBy=claude-code`.
- This repo is public; secrets never land in commits.
