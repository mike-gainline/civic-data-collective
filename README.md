# Civic Data Collective

Government transparency tool that scrapes Massachusetts procurement and
legislative data and publishes it as open, structured datasets.

Website: [civicdatacollective.org](https://civicdatacollective.org)
(static site on Firebase Hosting).

Two active data pipelines:

- **COMMBUYS** — procurement bids and statewide contracts (EOHLC focus,
  Org ID 1076)
- **MA Legislature** — bill data from the 194th General Court (2025–2026
  session)

See `CLAUDE.md` for detailed conventions and gotchas, `CHANGELOG.md` for
the full feature inventory, `HANDOFF.md` for current state-of-play, and
`TODO.md` for the task list.

## Setup

Requires Python 3.10+ (currently Homebrew `python@3.14`, pinned). The
scheduled jobs also need the `aws` CLI on `PATH` for the S3 sync.

```bash
git clone <this repo>
cd civic-data-collective

python3 -m venv .venv
source .venv/bin/activate

pip install --upgrade pip
pip install requests beautifulsoup4 pdfplumber openpyxl python-docx boto3 numpy xlrd
```

No secrets are required for scraping — COMMBUYS Open Bids/MBPO pages and
malegislature.gov are public. AWS credentials (`aws sso login --profile
housing-prototype` or `AWS_PROFILE=<profile>`) are only needed for the S3
sync / Bedrock / RAG steps.

## Running locally

```bash
source .venv/bin/activate

# Run the daily COMMBUYS workflow manually (discover -> poll -> scrape ->
# extract -> rebuild RAG corpus -> S3 sync)
./commbuys_daily.sh
./commbuys_daily.sh --full-sync    # weekly variant: full doc sync too

# Poll open bids for changes (tiered by staleness)
python3 commbuys_poll.py --tier 2

# Scrape MA Legislature incrementally (skips known bills)
python3 maleg_scraper.py --append --no-pdf

# Rebuild the RAG corpus end-to-end
./run_rag_rebuild.sh

# Sync the public site to S3 (requires `aws sso login` first)
./deploy_site.sh
```

## Scheduling

All pipelines run automatically via **launchd** (not cron) — plists live
in `~/Library/LaunchAgents/org.civicdatacollective.*.plist`:

| Label | Schedule | Runs |
|---|---|---|
| `commbuys-daily` | Mon–Sat 7:00am | `commbuys_daily.sh` |
| `commbuys-fullsync` | Sun 7:00am | `commbuys_daily.sh --full-sync` |
| `commbuys-poll-tier2` | Mon 8:30am | `commbuys_poll.py --tier 2` |
| `maleg-weekly` | Sun 9:00am | `maleg_scraper.py --append --no-pdf` |

Logs: one per job in `~/Library/Logs/civic-data-collective/` (`commbuys-daily.log`,
`commbuys-fullsync.log`, `commbuys-poll-tier2.log`, `maleg_cron.log`). They rotate at
5 MB (keeps 4) via `~/bin/job-heartbeat.sh`, which also records last-run/last-success;
check with `~/bin/job-status.sh`. A daily 10:00 check (`job-stale-check.sh`) alerts on
overdue or failed jobs.

**Important — this project lives on an external volume.** As of macOS 26,
launchd background agents need explicit **Full Disk Access** to reach an
external volume; without it, jobs fail silently or with `Operation not
permitted`. Grant Full Disk Access (System Settings → Privacy & Security →
Full Disk Access) to both:
- `/bin/bash` (used by `commbuys-daily` / `commbuys-fullsync`)
- the real Python binary behind the venv (used by all four jobs). Find it
  with `.venv/bin/python3 -c "import sys; print(sys._base_executable)"`.
  With Homebrew Python, also add the `Resources/Python.app` next to it.
  Re-grant after any Python upgrade, because the path includes the
  version number.

Check job status and last run:

```bash
launchctl list | grep civicdatacollective     # "-" in PID column = not running now
tail -f ~/Library/Logs/civic-data-collective/commbuys-daily.log
tail -f ~/Library/Logs/civic-data-collective/maleg_cron.log
```

## Repo layout

```
commbuys_*.py           COMMBUYS scraper, discovery, polling, MBPO scraper
maleg_scraper.py         MA Legislature scraper
init_db.py / maleg_init_db.py   SQLite schema management
prepare_rag_corpus.py, embed_corpus.py, upload_corpus.py   RAG pipeline (Bedrock)
query_rag.py, rag_app.py         RAG query interface
sync_to_s3.py, download_from_s3.py                        S3 sync
deploy_site.sh                                            Publish site/ to Firebase
site/                     Static public website (HTML/CSS)
aws/                      Infrastructure lifecycle scripts + RAG Lambda stack
data/                     Scraped CSVs/DBs (mostly gitignored, regenerable)
docs/                     Design docs, session logs, plans
tests/                    Ad hoc scraper test scripts
```

## Data stores

SQLite is the primary data store: `data/commbuys.db`, `data/maleg.db`.
Both are gitignored and regenerable via `init_db.py` / `maleg_init_db.py`
from the scraped CSVs.

## Guardrails

This repo is **public**. Never commit secrets, API keys, real credentials,
staff contact info, or internal-only deliberative content. See the
Guardrails section in `CLAUDE.md` for the full policy, including the
COMMBUYS (5s) and malegislature.gov (2s) rate-limit floors — never remove
these delays.
