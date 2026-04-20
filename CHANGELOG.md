# Changelog

All notable changes to this project are documented here.
Format roughly follows [Keep a Changelog](https://keepachangelog.com/).

---

## [Unreleased]

---

## COMMBUYS pipeline

### Built

- `commbuys_scraper.py` — scrapes 25+ fields per bid, downloads attachments,
  captures vendor quotes
- `commbuys_discover.py` — finds new open bids daily without authentication;
  `--statewide` flag exports all ~1,100+ open bids via CSV (no auth); `--update-awards`
  refreshes `bid_status` and `awarded_vendors` from the export
- `commbuys_mbpo_scraper.py` — scrapes statewide contract MBPOs (35+ fields,
  vendor block, distributor list, spending data from xlsx); supports
  `--xlsx-feed`, `--contract`, `--list-contracts`, `--skip-known --append`
- Bulk MBPO scrape completed **2026-03-29** — 1,944 statewide contract records,
  ~2h 42m at 5s/request
- `parse_weekly_pdf.py` — parses manually-downloaded weekly bid count PDF
  (safety-net; superseded by `--statewide` for discovery)
- `init_db.py` — SQLite schema management; migrates CSVs into `commbuys.db`
  (tables: `bids`, `quotes`, `mbpo`, `mbpo_vendors`, `cthru_spending`,
  `bid_mbpo_xref`; views include `v_bid_to_contract`, `v_cthru_contract_summary`)
- `commbuys_poll.py` — per-bid change detection; maintains state in
  `data/commbuys_poll_state.json`; appends structured changes to
  `data/commbuys_changes.csv`; integrated into daily workflow as Step 2b
- `fetch_cthru_spending.py` — queries CTHRU Socrata API (dataset `pegc-naaa`,
  47M rows) for spending by SWC contract number; uses GROUP BY to pull
  pre-aggregated totals (FY × vendor × department)
- `check_contract_expiry.py` — flags SWC contracts expiring within N days
  (default 90); urgency tiers URGENT / MODERATE / ADVANCE NOTICE; exit code 1
  if any contracts expiring (shell-script safe)
- `sync_to_s3.py` / `download_from_s3.py` — bidirectional S3 sync for all
  data files and documents
- `commbuys_daily.sh` — automated daily workflow: discover → poll → scrape →
  extract text → rebuild RAG corpus → S3 sync; runs via cron at 7am Mon-Sat
  (data-only), 7am Sun (full sync)
- `commbuys_bid_mbpo_xref.csv` — cross-reference bids → MBPOs (1,212 rows);
  `bid_mbpo_xref` table + `v_bid_to_contract` view; 97 unique bid IDs linked
  to 68 SWC contracts
- RAG corpus pipeline: `prepare_rag_corpus.py` → `embed_corpus.py` →
  `upload_corpus.py`; corpus built and live in S3; `run_rag_rebuild.sh` chains
  the full rebuild

### Architectural decisions

- **Plain HTTP GET works for COMMBUYS** — no Cloudflare Browser Rendering needed
- **File downloads require two-step session pattern** — GET parent page,
  extract CSRF token, then POST the download request; single-step fails silently
- **COMMBUYS advanced search requires auth; Open Bids (`?openBids=true`) and
  MBPO pages do not**
- **EOHLC has ≤25 open bids at any time** — no pagination needed for this org
- **MBPO pages publicly accessible via plain GET** at
  `/bso/external/purchaseorder/poSummary.sdo`
- **MBPO distributor section identified by `<td class="sectionHeader-02">`** —
  restrict BeautifulSoup searches to this class; otherwise the outer page
  wrapper `<td>` matches and returns the whole page
- **CTHRU: do NOT use `upper(encumbrance_id)`** — forces a full table scan on
  47M rows and times out. Plain `encumbrance_id like '%ITS60%'` uses the index
  and returns in <1s
- **Cron log path is `~/commbuys_cron.log`** (not the external drive) — macOS
  Full Disk Access restrictions prevent `/usr/sbin/cron` from writing to
  external volumes
- **All CSV files moved from root to `data/`** — scripts referencing CSVs must
  use the `data/` prefix; FileNotFoundError on a `.csv` usually means the script
  predates the move

---

## MA Legislature pipeline

### Built

- `maleg_scraper.py` — scrapes MA Legislature bill pages (194th General Court);
  15 fields per bill; `--append` skips known bills; `--full` scrapes all
  ~8,400 bills with resume; `--pdfs-only` downloads PDFs for existing CSV rows;
  history changes logged to `maleg_changes.csv`
- Full bill scrape complete — **~8,400 bills** with PDFs downloaded (**~20 GB**,
  8,348 files in `downloads/maleg/`)
- `maleg_init_db.py` — creates/migrates `data/maleg.db` (tables: `bills`,
  `bill_history` normalized, `scrape_runs`; view: `v_bills_with_recent_activity`)
  — 8,364 bill rows, 40,574 bill_history rows
- `prepare_maleg_rag_corpus.py` — chunks bill metadata + PDF text →
  `rag_corpus/maleg_chunks.jsonl`; embed with
  `embed_corpus.py --corpus rag_corpus/maleg_chunks.jsonl`

### Architectural decisions

- **Sponsor field maps both `Sponsor:` and `Presenters:` labels** to the same
  `sponsor` column — newer bills switched to "Presenters"; both are correct for
  their era; do not "fix" this to use only one label
- **`NAV_H2S` set in `parse_bill_page()` must be kept current** — "MyLegislature",
  "Search the Legislature", "Site Information & Links", "Similar Bills",
  "Bill History", "FY YYYY Budget" appear on every page and must be excluded
  from title parsing
- **Bill history is inline** on the main bill page — one GET captures
  everything; no separate tab request needed
- **Blank titles are expected** on committee resolves/orders (e.g. H5331,
  S3041) — not a bug

---

## Data infrastructure

### Built

- SQLite chosen over DynamoDB for primary data store — `data/commbuys.db`
  and `data/maleg.db` are separate databases
- Bedrock Titan Embeddings v1 + Llama 3.1 8B for RAG pipeline; corpus live in S3
- CTHRU Socrata API integration via `fetch_cthru_spending.py` (dataset
  `pegc-naaa`); aggregated spending stored in `cthru_spending` table

### Architectural decisions

- **DynamoDB migration deferred** — SQLite is sufficient for current scale;
  revisit if data grows beyond single-machine size or multi-user access is needed
- **Scraper outputs are gitignored** — `data/*.csv`, `data/*.db`, `downloads/`,
  `extracted_text/`, `rag_corpus/`, `logs/` are all in `.gitignore`; they are
  regenerable and committing them would bloat history

---

## Website

### Built

- Static site at **civicdatacollective.org** (AWS S3 + CloudFront, us-east-1)
- Landing (`index.html`), about (`about.html`), data dictionary (`data.html`)
  pages updated 2026-04-02 to reflect current project state
- `site/statewide-contracts.html` — searchable/filterable SWC explorer;
  category filter, full-text search, expandable vendor lists; data file
  `site/swc_data.json` (324 KB, generated from MBPO table + crosswalk)
- `sync_site_to_s3.sh` — syncs `site/` → S3 website bucket with CloudFront
  invalidation; run after `aws sso login --profile housing-prototype`

---

## Infrastructure

### Built

- `aws/deploy.sh`, `aws/teardown.sh`, `aws/pause.sh` — lifecycle scripts for
  all AWS resources
- `aws/rag-stack/` — Bedrock + Lambda + API Gateway deployment
- All AWS resources tagged `Project=civic-data-collective, Environment=dev,
  ManagedBy=claude-code`

---

## Appendix: Project structure

```
commbuys_scraper.py          # Main scraper (25+ fields, attachments, quotes)
commbuys_discover.py         # Bid discovery (open bids, no auth needed)
commbuys_mbpo_scraper.py     # Statewide contract (MBPO) scraper
commbuys_daily.sh            # Automated daily workflow (cron: 7am Mon-Sat + Sun full)
parse_weekly_pdf.py          # Weekly PDF safety-net parser
init_db.py                   # SQLite schema + CSV migration
fetch_cthru_spending.py      # Pull spending from CTHRU Socrata API → cthru_spending table
commbuys_poll.py             # Change detection: per-bid state + audit trail
check_contract_expiry.py     # Flag SWC contracts expiring within N days
sync_site_to_s3.sh           # Sync site/ directory to S3 website bucket
log-session.sh               # Session logger → docs/sessions/
sync_to_s3.py                # Upload data/docs/RAG corpus to S3
download_from_s3.py          # Download from S3 to restore local files
prepare_rag_corpus.py        # Chunk bid data + extracted text → rag_corpus/chunks.jsonl
embed_corpus.py              # Embed chunks via Bedrock Titan → rag_corpus/embeddings.npy
upload_corpus.py             # Upload RAG corpus to S3
run_rag_rebuild.sh           # Chain: extract → corpus → embed → upload → test queries
query_rag.py                 # CLI query interface against the RAG API
maleg_scraper.py             # MA Legislature bill scraper (194th General Court)
maleg_init_db.py             # Create/migrate data/maleg.db
prepare_maleg_rag_corpus.py  # Build maleg RAG corpus → rag_corpus/maleg_chunks.jsonl
data/
  commbuys.db                # SQLite: bids + quotes + mbpo + mbpo_vendors + cthru_spending
  maleg.db                   # SQLite: bills (8,364 rows) + bill_history (40,574 rows)
  commbuys_results.csv       # One row per bid
  commbuys_quotes.csv        # One row per quote (bid_id FK)
  commbuys_mbpo.csv          # One row per MBPO (1,944 rows)
  commbuys_mbpo_vendors.csv  # One row per vendor-distributor
  commbuys_bid_mbpo_xref.csv # Bid → MBPO cross-reference (1,212 rows)
  commbuys_report.html       # Formatted HTML report
source/
  blanketResults_swc.xlsx    # Export of all 1,944 active SWC MBPOs from COMMBUYS
  swc_category_crosswalk.csv # SWC category reference data (from OSD)
site/                        # Static website files
  statewide-contracts.html   # SWC explorer
  swc_data.json              # SWC data for the explorer (generated)
tests/
  test_bids.txt              # 10 EOHLC test bid IDs
  test_all_bids.py           # Batch test runner
  test_cloudflare_api.py     # Cloudflare PoC tests (proved unnecessary)
docs/
  sessions/                  # Auto-generated session logs (YYYY-MM-DD-HH-MM-<slug>.md)
  MALEG_PLAN.md              # MA Legislature scraper plan, field reference, and phase roadmap
  POLLING_PLAN.md            # Change detection design document
  SWC_MBPO_PLAN.md           # Statewide contract MBPO scraper plan
  PROGRESS.md                # Historical milestones
logs/                        # Log files from scraper and pipeline runs
downloads/                   # Downloaded bid and quote attachments + bill PDFs
  {bid_id}/bid/              # Bid attachments
  {bid_id}/quotes/{quote_id}/ # Quote attachments
  maleg/{bill_id}/           # Bill PDFs (~20 GB)
extracted_text/              # Text extracted from PDFs/docs
rag_corpus/                  # Chunked documents and embeddings for RAG
aws/                         # AWS infrastructure scripts
  deploy.sh                  # Deploy all infrastructure
  teardown.sh                # Tear down all infrastructure
  pause.sh                   # Pause cost-generating services
  rag-stack/                 # Bedrock + Lambda + API Gateway deployment
```
