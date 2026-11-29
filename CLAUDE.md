# Civic Data Collective — Massachusetts Transparency Platform

<!--
  Profile references: at session start, read the baseline profile and
  conventions BEFORE taking any action. See ~/claude-profiles/TEMPLATE.md
  for rationale.
-->

## Profile references

- Baseline: `~/claude-profiles/profiles/civic-applab.md`
- Session logging: `~/claude-profiles/conventions/session-logging.md`
- Git workflow: `~/claude-profiles/conventions/git-workflow.md`
- AWS rules: `~/claude-profiles/conventions/aws-cost-control.md`
- Convention files: `~/claude-profiles/conventions/convention-files.md`

## What this is

Government transparency tool that scrapes Massachusetts procurement and
legislative data and publishes it as open, structured datasets. Two active
data pipelines:

1. **COMMBUYS** — procurement bids and statewide contracts (EOHLC focus,
   Org ID 1076)
2. **MA Legislature** — bill data from the 194th General Court (2025–2026
   session)

Long-term goal: plain-language queries across procurement, spending, and
legislative data — eventually cross-referencing the legislation that
authorizes spending with the contracts that execute it.

Website: **civicdatacollective.org** (hosted on AWS S3 + CloudFront,
us-east-1).

**This repo is public.** Never commit secrets, API keys, real credentials,
or internal-only information. See Guardrails below.

See `CHANGELOG.md` for what's been built, `HANDOFF.md` for current
state-of-play, and `TODO.md` for the task list.

## Stack deltas

- **Python 3.10+** is the language. The code uses `str | None` hints,
  which crash on 3.9. Currently Homebrew `python@3.14`, **pinned**; see
  the Full Disk Access gotcha before upgrading. No Node, no compiled
  backends. Scrapers use `requests` + `beautifulsoup4`; document parsing
  uses `pdfplumber`, `openpyxl`, `python-docx`.
- **SQLite** is the primary data store (`data/commbuys.db`, `data/maleg.db`).
  DynamoDB migration is deferred; no PostgreSQL.
- **AI/RAG pipeline** uses AWS Bedrock (Titan Embeddings v1 + Llama 3.1 8B).
  Corpus lives in S3.
- **Website is static HTML/CSS** deployed to S3 + CloudFront. No dynamic
  backend.

## Running locally

```bash
# Activate the venv
source .venv/bin/activate

# Run the daily pipeline manually (normally runs via launchd at 7am)
./commbuys_daily.sh

# Scrape MA Legislature incrementally (skips known bills)
python maleg_scraper.py --append

# Rebuild the RAG corpus end-to-end
./run_rag_rebuild.sh

# Sync the public site to S3 (requires `aws sso login` first)
./sync_site_to_s3.sh
```

See `README.md` for full setup.

## COMMBUYS — key facts

- **Bid detail URL:** `/bso/external/bidDetail.sda?docId={BID_ID}&external=true&parentUrl=bid`
- **MBPO detail URL:** `/bso/external/purchaseorder/poSummary.sdo?docId={PO_ID}&releaseNbr=0&parentUrl=contract`
- **Open bids (public):** `/bso/view/search/external/advancedSearchBid.xhtml?openBids=true`
- **Authentication:** Advanced search requires auth; Open Bids and MBPO pages
  do not.
- **robots.txt:** Only blocks `/craft` — all `/bso/` paths are allowed.
- **Rate limit:** 5-second minimum delay between requests. Use
  `get_with_retry()` with exponential backoff.
- **EOHLC has ≤25 open bids at any time** — no pagination needed for this
  org.

## MA Legislature — key facts

- **Site:** malegislature.gov — server-rendered ASP.NET MVC, no JavaScript
  required.
- **Session:** 194th General Court (2025–2026). URL prefix: `/Bills/194/`.
- **Bill ranges:** House H1–H5335, Senate S1–S3044 (gaps exist; scan
  top-down).
- **robots.txt:** Wide open — everything allowed.
- **Auth:** None required — all bill pages are public GET.
- **Rate limit:** None observed; scraper uses 2-second courtesy delay.
- **Sponsor field quirk:** Older bills use `Sponsor:` label; newer bills use
  `Presenters:` — both map to the `sponsor` column.
- **Blank titles are expected** on committee resolves/orders (e.g. H5331,
  S3041) — not a bug.
- **Nav h2s to skip:** "MyLegislature", "Search the Legislature", "Site
  Information & Links", "Similar Bills", "Bill History", "FY YYYY Budget"
  appear on every page and must be excluded from title parsing. Keep
  `NAV_H2S` in `parse_bill_page()` up to date if the site adds more.
- **Bill history is inline** on the main page — one GET captures everything.

## Statewide Contracts (SWC) context

Statewide Contracts are pre-negotiated agreements managed by OSD
(Operational Services Division, Org ID 1080) that any eligible Massachusetts
public entity can use. They live in COMMBUYS as Master Blanket Purchase
Orders (MBPOs). ~96 active contract numbers (ITS60, FAC120, TRD01, etc.)
across 19 categories. ~1,944 active MBPO records (one per vendor per
contract). Mostly issued by OSD (1,884 of 1,944). Each MBPO links back to
the originating bid and quote. MBPO pages are publicly accessible via plain
HTTP GET.

Reference docs (public):
- Category crosswalk: mass.gov/doc/statewide-contract-category-crosswalk/download
- Contract User Guides: mass.gov/info-details/find-a-statewide-contract-user-guide
- SWC Index (.xlsb): mass.gov/doc/statewide-contract-index/download

## Gotchas

- **CTHRU query performance:** the CTHRU Socrata API (dataset `pegc-naaa`)
  has 47M rows. Do NOT use `upper(encumbrance_id)` in WHERE — it forces a
  full table scan and times out. Plain `encumbrance_id like '%ITS60%'` uses
  the index and returns in <1s. SWC contract numbers are embedded mid-string
  in `encumbrance_id`.
- **Scheduler log path:** `commbuys_daily.sh` logs go to `~/commbuys_cron.log`.
  Scheduling is via launchd LaunchAgents (not cron) — plists live in
  `~/Library/LaunchAgents/org.civicdatacollective.*.plist`.
- **launchd + external volume requires Full Disk Access (as of macOS 26):**
  launchd agents that read/exec files on the external volume
  (`/Volumes/Gainline-EXT`) are blocked by the kernel Sandbox/System Policy
  unless the *specific binary* has Full Disk Access
  (System Settings → Privacy & Security → Full Disk Access). This isn't
  optional and isn't project-specific — it broke silently for ~3 months
  (2026-04-24 to 2026-07-19) with no alerting. Grant it to:
  - `/bin/bash` (used by `commbuys-daily` / `commbuys-fullsync`)
  - the *real* Python binary behind the venv symlink (used by all four
    jobs). Find it with
    `.venv/bin/python3 -c "import sys; print(sys._base_executable)"`.
    With Homebrew Python, also grant the `Resources/Python.app` in the
    same `Python.framework/Versions/3.14/` folder.
  The Homebrew path contains the patch version, so **every Python upgrade
  needs Full Disk Access re-granted**. That's why `python@3.14` is pinned.
  To upgrade: `brew unpin python@3.14` → `brew upgrade python@3.14` →
  `brew pin python@3.14` → re-grant Full Disk Access → kickstart a job and
  check its log.
  Symptom for bash-based jobs: `Operation not permitted` / `getcwd: cannot
  access parent directories` in `~/commbuys_cron.log`. Symptom for
  Python-based jobs: **total silence** in the log (the interpreter can't
  even be spawned, so nothing gets written) and `launchctl list` shows a
  nonzero last-exit-status with no PID. Check both `launchctl list | grep
  civicdatacollective` (a `-` in the PID column means not currently
  running) and the log tails, not just one or the other.
- **AWS credentials for scheduled jobs are a dedicated IAM user, not your
  SSO login:** `commbuys-daily` and `commbuys-fullsync` authenticate as
  `AWS_PROFILE=civic-data-automation` (set in those two plists'
  `EnvironmentVariables`), a long-lived access key for the IAM user
  `civic-data-collective-automation`, scoped to exactly the
  `civic-data-rag-corpus-*` S3 bucket and the `amazon.titan-embed-text-v2:0`
  Bedrock model — nothing else. **Since 2026-11-29 the key isn't stored on
  disk.** `~/.aws/config` gives the profile a `credential_process` that
  runs `~/bin/aws-creds-from-1password.sh` (outside the repo). That script
  fetches the key from 1Password through a read-only 1Password service
  account, whose token is kept in the macOS login Keychain. Consequences:
  the Mac must be logged in for the AWS steps to work (the Keychain has to
  be unlocked), and the 1Password plan in use allows service accounts
  only 1,000 requests/day across the whole account (these jobs use
  ~10/day). There is no `~/.aws/credentials` file. This exists because AWS
  SSO sessions can't be refreshed by a headless launchd job; the
  `housing-prototype` SSO profile expiring caused
  `sync_to_s3.py`/`embed_corpus.py` to fail 3 days straight
  (2026-07-21 to 2026-07-23) before this was set up on 2026-07-23. Your
  own interactive `housing-prototype` SSO profile is unaffected — still
  used for manual work (`sync_site_to_s3.sh`, `aws/rag-stack/deploy.sh`,
  ad hoc CLI commands). See `docs/AWS_AUTOMATION_CREDENTIALS_PLAN.md` for
  the full rationale and exact IAM policy. `commbuys-poll-tier2` and
  `maleg-weekly` don't touch AWS and still need no credentials at all.
- **`commbuys_daily.sh` calls plain `python3`, not the venv's.** So the
  commbuys plists put `<repo>/.venv/bin` first in `PATH`. Without it,
  `python3` resolves to Apple's 3.9, which has none of the packages, and
  the job fails. The `aws` CLI (Homebrew, `/opt/homebrew/bin`) must also be
  on `PATH`: `sync_to_s3.py` shells out to `aws s3 sync`, and if `aws` is
  missing the job only logs a WARNING and quietly stops publishing.
- **MBPO distributor section parsing:** identified by
  `<td class="sectionHeader-02">`. Restrict BeautifulSoup searches to this
  class — otherwise the outer page wrapper `<td>` matches and returns the
  whole page.
- **File downloads from COMMBUYS:** two-step session pattern required —
  GET the parent page, extract the CSRF token, then POST the download
  request. Single-step downloads fail silently.
- **Data path prefix:** all CSV files moved from root to `data/`. Scripts
  that reference CSVs must use the `data/` prefix. If a script fails with
  FileNotFoundError on a `.csv`, check whether it was written before the
  move.
- **MA Legislature sponsor field:** `maleg_scraper.py` maps both `Sponsor:`
  and `Presenters:` labels to the same column. Don't "fix" this to use
  only one — newer bills use Presenters, older use Sponsor, both are
  correct for their era.

## Guardrails

- **Public repo.** All commits are world-visible. Anything committed is
  permanent in git history even if later deleted.
- **Never hardcode credentials.** Use env vars locally, AWS Secrets Manager
  for Lambda. Never print secrets to logs. `API_KEY`, `AWS_ACCESS_KEY_ID`,
  and similar variables must always be read from environment — never
  embedded in source.
- **Never remove the response-rate delays** (5s for COMMBUYS, 2s for
  malegislature.gov). Both are public sites and we're a guest.
- **Never commit scraper outputs to git** — `data/*.csv`, `data/*.db`,
  `downloads/`, `extracted_text/`, `rag_corpus/`, and `logs/` are all in
  `.gitignore`. They're regenerable; committing them bloats history and
  may include PII from real bid/contract data.
- **Never commit internal contact info, staff emails, or private
  deliberative content.** This is a public transparency project — other
  people's info doesn't belong in the code.
- **Bedrock spending cap: $5 per testing cycle.** Every Bedrock deployment
  must include a CloudWatch alarm that fires at $5 and an SNS alert. See
  `~/claude-profiles/conventions/aws-cost-control.md`.
- **Never create a NAT Gateway** without asking — one may already exist
  in the shared account.

## AI/data provenance

Every scraped row must carry its source. Records imported from COMMBUYS
include `scraped_at`, `source_url`, and (where applicable) `bid_id` or
`po_id`. When data is published — to the website, to S3, or to any future
API — provenance travels with it. The audience (public, press, researchers,
possibly lawmakers) needs to know where a number came from and when it was
captured. This is the civic-applab "flag, don't fabricate" principle.

## Key references

- `README.md` — developer onboarding
- `CHANGELOG.md` — feature inventory and what's been built
- `HANDOFF.md` — current state-of-play
- `TODO.md` — working task list
- `docs/MALEG_PLAN.md` — MA Legislature scraper plan and phase roadmap
- `docs/SWC_MBPO_PLAN.md` — statewide contract scraper plan
- `docs/POLLING_PLAN.md` — change detection design
- `docs/PROGRESS.md` — historical milestones
- `aws/deploy.sh`, `aws/teardown.sh`, `aws/pause.sh` — infrastructure
  lifecycle scripts
- `aws/rag-stack/` — RAG API deployment (Bedrock, Lambda, API Gateway)
