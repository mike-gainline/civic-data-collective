# HANDOFF — Civic Data Collective

**Last session:** 2026-07-23 (AWS automation credentials)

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

## Last action

Implemented `docs/AWS_AUTOMATION_CREDENTIALS_PLAN.md`: created IAM user
`civic-data-collective-automation` scoped to exactly the RAG corpus S3
bucket + Titan embeddings model, generated an access key, stored it as
the `civic-data-automation` profile in `~/.aws/credentials`, pointed the
two AWS-dependent plists at it, and confirmed both S3 sync and Bedrock
embedding work with zero interactive login.

## Next intended step

Watch the next few days of `commbuys-daily`/`commbuys-fullsync` runs to
confirm the SSO-expiry failures are actually gone (not just today's
manual test). Then the open item from TODO.md: decide whether the
historical git snapshot of scraper-output CSVs (with real PII) needs to
be purged from history, or left as-is.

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
  IAM user (long-lived access key) for the two AWS-touching scheduled jobs.
  Don't merge these — the whole point is that scheduled jobs can't wait on
  an interactive SSO login.
- This repo is public; secrets never land in commits.
