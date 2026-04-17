# Civic Data Collective — Massachusetts Transparency Platform

## Project Overview
Government transparency tool that scrapes Massachusetts procurement and legislative
data and publishes it as open, structured datasets. Two active data pipelines:
1. **COMMBUYS** — procurement bids and statewide contracts (EOHLC focus, Org ID 1076)
2. **MA Legislature** — bill data from the 194th General Court (2025–2026 session)

Long-term goal: plain-language queries across procurement, spending, and legislative data —
eventually cross-referencing the legislation that authorizes spending with the contracts
that execute it.

Website: civicdatacollective.org (hosted on S3 + CloudFront)

Website: civicdatacollective.org (hosted on S3 + CloudFront)

## What Works Today
- `commbuys_scraper.py` — scrapes 25+ fields per bid, downloads attachments, captures vendor quotes
- `commbuys_discover.py` — finds new open bids daily without authentication
- `commbuys_mbpo_scraper.py` — scrapes all 1,944 statewide contract MBPOs (35+ fields, vendor block, distributor list, spending data from xlsx); bulk scrape completed 2026-03-29
- `parse_weekly_pdf.py` — parses manually-downloaded weekly bid count PDF
- `init_db.py` — SQLite schema management; migrates CSVs into `commbuys.db` (bids, quotes, mbpo, mbpo_vendors tables)
- `sync_to_s3.py` / `download_from_s3.py` — bidirectional S3 sync for all data files and documents
- `commbuys_daily.sh` — automated daily workflow: discover → scrape → extract text → rebuild RAG corpus → S3 sync; runs via cron at 7am Mon-Sat, 7am Sun (full sync)
- RAG pipeline: `prepare_rag_corpus.py` → `embed_corpus.py` → `upload_corpus.py`; corpus built and live in S3
- Live website with landing, about, and data pages
- `maleg_scraper.py` — scrapes MA Legislature bill pages (194th General Court); 15 fields per bill; `--append` skips known bills; `--full` scrapes all ~8,400 bills with resume; `--pdfs-only` downloads PDFs for existing CSV rows; PDFs download to `downloads/maleg/`; history changes logged to `maleg_changes.csv`
- `maleg_init_db.py` — creates/migrates `data/maleg.db` (separate from commbuys.db); tables: bills, bill_history (normalized), scrape_runs; view: v_bills_with_recent_activity
- `prepare_maleg_rag_corpus.py` — chunks bill metadata + PDF text → `rag_corpus/maleg_chunks.jsonl`; use `embed_corpus.py --corpus rag_corpus/maleg_chunks.jsonl` to embed

## Tech Stack
- **Language:** Python 3.9+ (scraping, data processing), HTML/CSS (website)
- **Libraries:** requests, beautifulsoup4, pdfplumber, openpyxl, python-docx
- **AWS services:** S3, CloudFront, DynamoDB, Lambda, SQS, Secrets Manager, Bedrock
- **Hosting:** AWS (us-east-1 region)
- **AI/RAG (planned):** Bedrock Llama 3.1 8B, Titan Embeddings, Bedrock Knowledge Bases

## Project Structure
```
commbuys_scraper.py          # Main scraper (25+ fields, attachments, quotes)
commbuys_discover.py         # Bid discovery (open bids, no auth needed)
commbuys_mbpo_scraper.py     # Statewide contract (MBPO) scraper (built; bulk scrape done)
commbuys_daily.sh            # Automated daily workflow (cron: 7am Mon-Sat + Sun full)
parse_weekly_pdf.py          # Weekly PDF safety-net parser
init_db.py                   # SQLite schema + CSV migration (bids, quotes, mbpo, mbpo_vendors, cthru_spending)
fetch_cthru_spending.py      # Pull spending from CTHRU Socrata API (pegc-naaa) → cthru_spending table
commbuys_poll.py             # Change detection: per-bid state + audit trail (commbuys_changes.csv)
sync_site_to_s3.sh           # Sync site/ directory to S3 website bucket (run after aws sso login)
log-session.sh               # Generate structured markdown session log → docs/sessions/
sync_to_s3.py                # Upload data/docs/RAG corpus to S3
download_from_s3.py          # Download from S3 to restore local files
prepare_rag_corpus.py        # Chunk bid data + extracted text → rag_corpus/chunks.jsonl
embed_corpus.py              # Embed chunks via Bedrock Titan → rag_corpus/embeddings.npy
upload_corpus.py             # Upload RAG corpus to S3
run_rag_rebuild.sh           # Chain: extract → corpus → embed → upload → test queries
query_rag.py                 # CLI query interface against the RAG API
maleg_scraper.py             # MA Legislature bill scraper (194th General Court)
maleg_init_db.py             # Create/migrate data/maleg.db (bills, bill_history, scrape_runs)
prepare_maleg_rag_corpus.py  # Build maleg RAG corpus → rag_corpus/maleg_chunks.jsonl
maleg_bills.csv              # Output: one row per bill (15 fields)
maleg_bills_report.html      # Formatted HTML report of scraped bills
maleg_changes.csv            # Append-only log of history changes detected on re-scrape
maleg_full_progress.json     # Resume file for --full corpus scrape (created when --full runs)
maleg_changes.csv            # Append-only log of history changes detected on re-scrape
downloads/maleg/             # Downloaded bill PDFs: downloads/maleg/{bill_id}/{bill_id}.pdf (~20GB, 8,348 files)
data/
  maleg.db                   # SQLite: bills (8,364 rows) + bill_history (40,574 rows)
docs/
  MALEG_PLAN.md              # MA Legislature scraper plan, field reference, and phase roadmap
data/                        # Scraper outputs (generated files, synced to S3)
  commbuys_results.csv       # One row per bid
  commbuys_quotes.csv        # One row per quote (bid_id FK)
  commbuys_mbpo.csv          # One row per MBPO (1,944 rows from bulk scrape)
  commbuys_mbpo_vendors.csv  # One row per vendor-distributor
  commbuys_report.html       # Formatted HTML report
  commbuys.db                # SQLite database (bids + quotes + mbpo + mbpo_vendors)
tests/                       # Test scripts and fixtures
  test_bids.txt              # 10 EOHLC test bid IDs
  test_all_bids.py           # Batch test runner
  test_cloudflare_api.py     # Cloudflare PoC tests (proved unnecessary)
source/                      # Manually-downloaded input files from external systems
  blanketResults_swc.xlsx    # Export of all 1,944 active SWC MBPOs from COMMBUYS
  swc_category_crosswalk.csv # SWC category reference data (from OSD)
docs/                        # Project documentation
  sessions/                  # Auto-generated session logs (YYYY-MM-DD-HH-MM-<slug>.md)
  PROGRESS.md                # What's been built and key discoveries
  POLLING_PLAN.md            # Change detection design document
  SWC_MBPO_PLAN.md           # Statewide contract MBPO scraper plan
logs/                        # Log files from scraper and pipeline runs
downloads/                   # Downloaded bid and quote attachments
  {bid_id}/bid/              # Bid attachments
  {bid_id}/quotes/{quote_id}/ # Quote attachments
extracted_text/              # Text extracted from PDFs/docs
rag_corpus/                  # Chunked documents and embeddings for RAG
aws/                         # AWS infrastructure scripts
  deploy.sh                  # Deploy all infrastructure
  teardown.sh                # Tear down all infrastructure
  pause.sh                   # Pause cost-generating services
TODO.md                      # Prioritized task list (root — active working doc)
```

## MA Legislature — Key Facts
- **Site:** malegislature.gov — server-rendered ASP.NET MVC, no JavaScript required
- **Session:** 194th General Court (2025–2026). URL prefix: `/Bills/194/`
- **Bill ranges:** House H1–H5335, Senate S1–S3044 (gaps exist; scan top-down)
- **robots.txt:** Wide open — `Disallow:` with nothing after it (everything allowed)
- **Auth:** None required — all bill pages are public GET requests
- **Rate limit:** None observed; scraper uses 2s courtesy delay (lighter site than COMMBUYS)
- **Sponsor field quirk:** Older bills use `Sponsor:` label; newer bills use `Presenters:` — both are mapped to the `sponsor` CSV column
- **Blank title bills:** Committee resolves and orders (e.g. H5331, S3041) have no title h2; `title` will be blank — this is correct, not a bug
- **Nav h2s to skip:** "MyLegislature", "Search the Legislature", "Site Information & Links", "Similar Bills", "Bill History", and "FY YYYY Budget" headings appear on every page and are excluded from title parsing
- **Bill history:** Loaded inline on the main bill page (server-side render) — one GET captures everything; no separate tab request needed
- **URL patterns:**
  - Bill page:    `https://malegislature.gov/Bills/194/{H|S}{number}`
  - Bill PDF:     `https://malegislature.gov/Bills/194/{H|S}{number}.pdf`
  - Bill text:    `https://malegislature.gov/Bills/194/{H|S}{number}/House/Bill/Text`
  - Bill history: `https://malegislature.gov/Bills/194/{H|S}{number}/BillHistory`

## COMMBUYS — Key URLs
- Bid detail: `/bso/external/bidDetail.sda?docId={BID_ID}&external=true&parentUrl=bid`
- MBPO detail: `/bso/external/purchaseorder/poSummary.sdo?docId={PO_ID}&releaseNbr=0&parentUrl=contract`
- Open bids (public): `/bso/view/search/external/advancedSearchBid.xhtml?openBids=true`
- Active blankets (public): COMMBUYS home → "Active Blankets" link
- Contract/Bid search: `/bso/external/advsearch/advancedSearch.sdo`
- COMMBUYS robots.txt only blocks `/craft` — all `/bso/` paths are allowed

## Statewide Contracts (SWC) Context
Statewide Contracts are pre-negotiated agreements managed by OSD (Operational Services
Division, Org ID 1080) that any eligible Massachusetts public entity can use. They live
in COMMBUYS as Master Blanket Purchase Orders (MBPOs). Key facts:
- ~96 active contract numbers (ITS60, FAC120, TRD01, etc.) across 19 categories
- ~1,944 active MBPO records (one per vendor per contract)
- Mostly issued by OSD (1,884 of 1,944), some by other agencies
- MBPO pages are publicly accessible via plain HTTP GET (no auth needed)
- Each MBPO links back to the originating bid (BD-*) and quote (QT-*)
- Category crosswalk: https://www.mass.gov/doc/statewide-contract-category-crosswalk/download
- Contract User Guides (CUGs): https://www.mass.gov/info-details/find-a-statewide-contract-user-guide
- SWC Index (macro-enabled .xlsb): https://www.mass.gov/doc/statewide-contract-index/download

## AWS Rules — FOLLOW THESE ON EVERY AWS TASK

### Tagging
Tag ALL AWS resources with:
```
Project = civic-data-collective
Environment = dev
ManagedBy = claude-code
```

### Cost Control
- **Bedrock spending limit:** $5 per testing cycle. Create a CloudWatch alarm
  + SNS alert that fires when Bedrock charges exceed $5. If building Bedrock
  infrastructure, include this alarm in the deployment script.
- Use free-tier services wherever possible (DynamoDB on-demand, Lambda, SQS, S3)
- NO NAT Gateway creation — if one is needed, ask me for the existing NAT Gateway ID
  from my account (it may need to be spun up separately)
- Prefer serverless (Lambda, DynamoDB on-demand) over provisioned/always-on resources

### Infrastructure Scripts
Every AWS deployment MUST include:
1. **Parameterized deploy script** (`deploy.sh` or CloudFormation/SAM template)
   with configurable parameters for stack name, region, bucket names, etc.
2. **Teardown script** (`teardown.sh`) that cleanly removes all created resources
3. **Pause script** (`pause.sh`) that stops cost-generating services without destroying data
4. Clear documentation of what each script creates/destroys
5. All scripts should be idempotent (safe to run multiple times)

### Region
Always use `us-east-1` unless there is a specific reason not to.

## Code Standards
- Python: clear docstrings, type hints on function signatures, descriptive variable names
- Error handling: never let one failed bid/document crash the whole run — log and continue
- Responsible crawling: minimum 5-second delay between COMMBUYS requests, 2-second delay between malegislature.gov requests; use `get_with_retry()` with exponential backoff
- Security: never hardcode credentials. Use environment variables for local dev, AWS Secrets Manager for deployed services. Never print secrets to console or logs.
- No critical/high CVEs in dependencies. Document medium/low CVEs with remediation plan.

## Audience
All documentation, comments, and output should be readable by an IT director
with 20+ years of architecture/governance experience who is a technical novice
with code and infrastructure. Explain the "why" alongside the "what."

## Accessibility
Follow ADA Title II where practical. Document workarounds where full compliance
is not feasible. Website should meet WCAG 2.1 AA contrast ratios, support
keyboard navigation, and use semantic HTML.

## Key Architectural Decisions
- Plain HTTP GET works for COMMBUYS — no Cloudflare Browser Rendering needed
- File downloads require two-step session pattern (GET page → extract CSRF → POST download)
- COMMBUYS advanced search requires auth; Open Bids (`?openBids=true`) does not
- EOHLC has ≤25 open bids at any time — no pagination needed for this org
- MBPO pages are publicly accessible via GET at `/bso/external/purchaseorder/poSummary.sdo`
- MBPO distributor section identified by `<td class="sectionHeader-02">` — must restrict BeautifulSoup searches to this class to avoid matching outer page wrapper td
- Data stored in SQLite (`data/commbuys.db`) with CSV exports; DynamoDB migration deferred
- RAG pipeline: Bedrock Titan Embeddings v1 + Llama 3.1 8B for query answering; corpus live in S3
- Cron log redirect must go to `~/commbuys_cron.log` (not external drive) due to macOS Full Disk Access restrictions on `/usr/sbin/cron`
- `prepare_rag_corpus.py` and all scripts that reference CSVs must use `data/` prefix (files were moved from root)
- CTHRU API (cthru.data.socrata.com, dataset pegc-naaa): do NOT use `upper(encumbrance_id)` in WHERE — forces full table scan on 47M rows and causes timeouts. Plain `encumbrance_id like '%ITS60%'` uses the index and returns in <1s. SWC contract numbers are embedded mid-string in encumbrance_id values.
- MA Legislature scraper (`maleg_scraper.py`): sponsor field maps both `Sponsor:` and `Presenters:` labels to the same column — newer bills switched to "Presenters" label. The `NAV_H2S` set in `parse_bill_page()` must be kept up to date if the site adds new section headings.

## Session Logging

At the end of every work session — before saying goodbye or wrapping up — automatically
run the session logger by calling:

```
Bash: ./log-session.sh "<brief-slug>"
```

Choose the slug based on the primary work done in the session, e.g.:
- `shi-dashboard-gap-analysis`
- `pro-forma-tool-scaffolding`
- `docx-formatting-fix`
- `aws-deployment-setup`

**Rules:**
- Always run this — do not skip it, do not ask the user if they want it done.
- Run it as the final action before ending the session.
- Choose the slug yourself based on what was actually accomplished; keep it under 5 words.
- The log is saved to `docs/sessions/YYYY-MM-DD-HH-MM-<slug>.md` automatically.
- After running, confirm the file path to the user so they can find it.

**If `log-session.sh` is not present** in the project root, copy it from wherever
it exists or recreate it — the script content is in the project README or can be
requested from the user.
