# HANDOFF — Civic Data Collective

**Last session:** 2026-11-29 (migration from Mac mini to Mac Studio)

## Current state

All 4 launchd scheduled jobs are healthy. Chain of issues this covers,
oldest first:

1. **3-month silent outage (2026-04-24 to 2026-07-19):** macOS Full Disk
   Access requirement change for launchd agents on the external volume,
   plus an independently missing `.venv`. Both fixed — see the "launchd +
   external volume requires Full Disk Access" gotcha in `CLAUDE.md`.
2. **RAG corpus upload had no failure gate:** an expired AWS SSO session
   mid-embed on 2026-07-20 nearly uploaded a mostly-zero-vector corpus to
   production. Fixed: `embed_corpus.py` now exits nonzero above a 2%
   failure rate, and `commbuys_daily.sh` actually checks that exit code
   before uploading (it wasn't checking anything before — the exit code
   was silently swallowed by `| tee`).
3. **Tracked scraper-output CSVs with real PII:** `data/*.csv`, `data/*.html`,
   `maleg_bills.csv`, `tests/test_results.csv` were tracked in git since
   the initial commit despite CLAUDE.md's own guardrail against it.
   Untracked going forward (2026-07-20); history intentionally left alone
   for now — see the TODO.md item for that open question.
4. **`commbuys-daily`/`commbuys-fullsync` failed 3 days straight
   (2026-07-21 to 07-23):** same root cause as #2 but hitting Step 5's S3
   sync instead, and with no error handling at all — an expired SSO
   session threw an unhandled traceback and crashed the whole script
   under `set -euo pipefail`. Two-part fix, both done 2026-07-23:
   - `sync_to_s3.py` failures now log a warning and let the rest of the
     script finish, instead of aborting it.
   - The actual auth gap is fixed: `commbuys-daily`/`commbuys-fullsync`
     now authenticate via a dedicated IAM user (`AWS_PROFILE=civic-data-automation`),
     not the interactive SSO profile — see the new CLAUDE.md gotcha and
     `docs/AWS_AUTOMATION_CREDENTIALS_PLAN.md`. Tested end-to-end: both
     S3 sync and Bedrock embedding confirmed working with the new
     credential, zero interactive login needed.
5. **Moved to a new machine (2026-11-29):** the external drive moved from
   the Mac mini to a Mac Studio, so repo paths are unchanged. Rebuilt
   `.venv` on Homebrew Python 3.14 (pinned), installed the `aws` CLI,
   recreated the 4 LaunchAgents (same labels and schedules), granted Full
   Disk Access, and moved the automation AWS key out of
   `~/.aws/credentials` into 1Password (see the CLAUDE.md gotcha). All 4
   jobs test-ran successfully via `launchctl kickstart`.

## Last action

Migrated the scheduled pipeline to the Mac Studio. Test results:
- `commbuys-daily` and `commbuys-fullsync` scraped cleanly and synced to
  S3 using the 1Password-sourced key.
- `maleg-weekly` ran cleanly (no new bills).
- `commbuys-poll-tier2` checked 318 bids and logged 974 changes. That's a
  one-time backfill, because tier-2 had never actually run on the mini.
  Its exit code 1 means "changes found", not an error.

A new access key was issued for `civic-data-collective-automation`; the
mini's old key is still active.

## Next intended step

1. Watch the first unattended runs (Mon 2026-11-30: daily at 07:00,
   tier-2 at 08:30) in `~/commbuys_cron.log`.
2. The mini's 4 LaunchAgents are disabled (done 2026-11-29). Still to do:
   deactivate and delete the mini's old access key on
   `civic-data-collective-automation` (the one without the `mac-studio`
   tag) once its "last used" date stops changing.
3. Possible cleanup: the daily data-only sync re-uploads ~711 MB
   (`chunks.jsonl`, `embeddings.npy`, `chunk_meta.json`) on every run,
   even when nothing changed. This predates the migration.
4. Still open from before: decide whether the historical git snapshot of
   scraper-output CSVs (with real PII) needs purging from history.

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
- Two separate AWS credential paths: your interactive `housing-prototype`
  SSO profile for anything you run by hand, and the `civic-data-automation`
  IAM user (long-lived access key, fetched at run time from 1Password via
  `credential_process`) for the two AWS-touching scheduled jobs.
  Don't merge these — the whole point is that scheduled jobs can't wait on
  an interactive SSO login.
- This repo is public; secrets never land in commits.
