# TODO — COMMBUYS Scraper

## Immediate / next session

- [x] **Give scheduled jobs their own AWS credentials** ✓ (2026-07-23)
  `commbuys-daily`/`commbuys-fullsync` were authenticating via the
  interactive `housing-prototype` SSO profile, which can't be refreshed by
  a headless launchd job — failed 3 days straight (2026-07-21 to 07-23).
  Fixed: dedicated IAM user `civic-data-collective-automation`, scoped to
  exactly the RAG corpus S3 bucket + Titan embeddings model, used only by
  the two AWS-touching scheduled jobs (`AWS_PROFILE=civic-data-automation`
  in their plists). Interactive SSO profile untouched for manual work.
  Tested end-to-end — S3 sync and Bedrock embedding both confirmed working
  with zero interactive login. See `docs/AWS_AUTOMATION_CREDENTIALS_PLAN.md`.

- [x] **Verify cron pipeline is healthy** ✓ (2026-04-01)
  Dry run confirmed pipeline works end-to-end. No cron log exists yet — machine was
  asleep at 7am. Next 7am run will confirm fully automated flow.
  Pipeline status: discovers 10 EOHLC bids, 320 total in DB, all steps clean.

---

## Short-term

- [x] **Daily workflow automated via cron** ✓
  `commbuys_daily.sh` runs at 7am Mon-Sat (data-only sync) and 7am Sun (full sync).
  Logs go to `logs/commbuys_daily_YYYY-MM-DD.log` and `~/commbuys_cron.log`.
  macOS Full Disk Access granted to `/usr/sbin/cron` to allow writes to external drive.

- [x] **Migrate CSV storage to SQLite (`init_db.py`)** ✓
  `commbuys_scraper.py` now writes to `commbuys.db` (SQLite) by default on every run,
  using `INSERT OR REPLACE` so re-scraping the same bid updates the row.
  CSV output is still written by default (use `--no-csv` to skip).
  Schema includes `bids`, `quotes`, `mbpo`, and `mbpo_vendors` tables.
  ```bash
  python3 init_db.py --migrate   # imports all CSVs including mbpo
  sqlite3 data/commbuys.db       # verify: SELECT COUNT(*) FROM bids;
  ```

- [x] **Solve statewide bid discovery (pagination limit)** ✓
  Added `--statewide` flag to `commbuys_discover.py` (2026-04-01).
  Triggers the COMMBUYS CSV export button (button ID `j_idt421`), which returns
  all ~1,100+ open bids in one request — no auth required. Three-step flow:
  GET page → AJAX search (to load results into server session) → POST export button.
  ```bash
  python3 commbuys_discover.py --statewide              # all 1,183 open bids statewide
  python3 commbuys_discover.py --statewide --org 1076   # filter to EOHLC only
  ```
  Export columns: Bid Solicitation #, Org Name, Blanket #, Buyer, Description,
  Bid Opening Date, Bid Holder List, Awarded Vendor(s), Status, Alternate Id.
  Note: export button IDs are server-generated (j_idt417=PDF, j_idt419=XLS,
  j_idt421=CSV) and could change after a COMMBUYS upgrade; run --dump-form
  if the export stops working.

---

## Short-term (original)

- [x] **Weekly PDF validation workflow** — superseded by `--statewide` ✓
  The `commbuys_discover.py --statewide` export now returns all 1,100+ open bids
  programmatically, making the weekly PDF unnecessary for discovery. The PDF can
  still be used as a manual spot-check if needed:
  ```bash
  python3 parse_weekly_pdf.py ~/Downloads/Weekly_Bid_Count_*.pdf --ids-only
  ```

- [x] **Add SWC Category Crosswalk as reference data** ✓
  Downloaded from mass.gov (updated 2026-02-27) and saved as `source/swc_category_crosswalk.csv`.
  96 contracts, 5 columns: Contract Number, Contract Title, Contract Category,
  Contract Category Prefix, Category Manager(s).
  Source: https://www.mass.gov/doc/statewide-contract-category-crosswalk/download
  Update quarterly when OSD publishes a new version (check `last-modified` header).

- [x] **Handle discover pagination for other orgs** — solved by `--statewide` ✓
  `commbuys_discover.py --statewide` returns all open bids across all orgs via CSV export.
  No per-org pagination needed. See statewide discovery entry above.

- [x] **Add `--since DATE` filtering to scraper** ✓
  Added `--since YYYY-MM-DD` to `commbuys_scraper.py` (2026-04-01).
  After fetching each bid detail page, if `available_date` is earlier than `--since`,
  the bid is skipped (no downloads, no DB write). One HTTP request is still made per bid
  before the check (because `available_date` requires the detail page).
  ```bash
  python3 commbuys_scraper.py --bids $(python3 commbuys_discover.py --statewide) \
      --since 2026-01-01 --skip-known --append
  ```

---

## Medium-term (Phase 2)

- [x] **Statewide Contract (MBPO) scraper — Phase 0: Proof of concept** ✓
  `commbuys_mbpo_scraper.py` built and tested against 10 MBPOs (100% success rate).
  Extracts 35+ fields, vendor block, distributor list, attachments, UNSPSC codes,
  linked bid/quote numbers. Outputs `data/commbuys_mbpo.csv`, `data/commbuys_mbpo_vendors.csv`,
  `data/commbuys_mbpo_report.html`.

- [x] **Statewide Contract (MBPO) scraper — Phase 1: Bulk scrape from export** ✓
  Added `--xlsx-feed`, `--contract`, `--list-contracts` flags. Reads all 1,944 PO IDs
  from `source/blanketResults_swc.xlsx`, filters by contract number, merges Dollars Spent from
  the xlsx (not available on public detail pages), supports resume via `--skip-known --append`.
  Full scrape completed 2026-03-29: ~2h 42m at 5s/request.
  Results migrated to SQLite via `python3 init_db.py --migrate --mbpo-csv data/commbuys_mbpo.csv`
  and synced to S3 via `sync_to_s3.py`.

- [x] **Additional bid fields** — investigated 2026-04-01; mostly already captured ✓
  Fields investigated on live bid pages:
  - `bid bond required` — not a structured COMMBUYS field; appears in attachment text if at all
  - `SBE/DBE requirements` — not a structured COMMBUYS field; not visible on any sampled bid
  - `commodity codes / UNSPSC` — already captured in ITEM_FIELDS (`unspsc_code`)
  - `SBPP eligible` — already captured in HEADER_FIELDS (`sbpp_eligible`)
  - `addenda list` — handled by addenda tracking (re-scrape detects new file attachments)
  - `bid_status` and `awarded_vendors` — added as part of awards tracking (from statewide export)
  Quote detail (line-item pricing, delivery terms) not yet captured — low priority until
  more quote data accumulates to understand which fields are consistently populated.

- [x] **Addenda tracking** ✓ (2026-04-01)
  `commbuys_daily.sh` now re-scrapes ALL currently-open bids every run (not just new ones).
  The file downloader already skips files that exist on disk, so only new attachments are
  downloaded. Two counters track actual change: `NEW_BID_ROWS` (new DB rows) and
  `NEW_DL_FILES` (new downloaded files). Either one triggers text extraction + RAG rebuild.
  Also fixed the broken `SCRAPED_COUNT` logic (was grep-counting checkmarks across all
  prior log runs; now uses before/after DB row counts).

- [x] **Awards / results tracking** ✓ (2026-04-01)
  Award data comes from the statewide CSV export (no auth required), not a separate page.
  Added `bid_status` and `awarded_vendors` columns to the `bids` table (via schema migration).
  Daily workflow now calls `commbuys_discover.py --update-awards data/commbuys.db` in Step 1
  to refresh these fields every run. Coverage limited to currently-open bids (export is
  `openBids=true`); once a bid closes and leaves the export, the last captured status is retained.
  Status values observed: "Sent", "Opened", "Approved", "Bid to PO", "Closed".
  Award values: "Award in Process", "Bid Solicitation Closed - Awarded Outside System",
  actual vendor names (e.g. "Ochs Marine LLC"), or "" (no award yet).

- [x] **Multi-org support** ✓ (2026-04-01)
  `commbuys_daily.sh` now accepts `--org ORG_ID` (default: 1076 = EOHLC).
  Any COMMBUYS org can be monitored by passing a different org ID:
  ```bash
  ./commbuys_daily.sh --org 1080   # OSD (Operational Services Division)
  ```
  To monitor multiple orgs, run the script once per org (separate cron entries)
  or use `commbuys_discover.py --statewide` to get all open bids and filter
  the output before passing to the scraper.

---

## Medium-term (Phase 2+) — Statewide Contract Integration

- [x] **Cross-reference bids → MBPOs** ✓ (2026-04-01)
  Built `data/commbuys_bid_mbpo_xref.csv` (1,212 rows) from `linked_bid_numbers` field in MBPO data.
  Also stored as `bid_mbpo_xref` table in SQLite and a `v_bid_to_contract` view that LEFT JOINs
  bids (for when we eventually scrape those bids).
  Coverage: 97 unique bid IDs linked to 68 SWC contracts.
  Note: all MBPO-linked bids are from OSD (org 1080); no overlap with current EOHLC bids table.
  When OSD bids are scraped, the view will auto-populate with full lifecycle detail.
  ```sql
  SELECT * FROM v_bid_to_contract WHERE swc_contract_number = 'ITS87';
  ```

- [x] **SWC website page: Statewide Contracts explorer** ✓ (2026-04-02)
  Built `site/statewide-contracts.html` — searchable/filterable explorer with:
  - Category filter dropdown (all 19 SWC categories)
  - Full-text search across contract numbers, titles, categories, and vendor names
  - Expandable vendor lists per contract with begin/end dates and dollars spent
  - Stats bar: 94 contracts, 1,902 vendors, 15 categories, total spending
  - Vendor links direct to COMMBUYS MBPO pages
  Data file: `site/swc_data.json` (324 KB, generated from MBPO table + crosswalk).
  Added SWC Explorer nav link to all existing pages.

- [x] **Contract expiration tracking** ✓ (2026-04-02)
  Built `check_contract_expiry.py` — flags SWC contracts expiring within N days (default 90).
  Urgency tiers: URGENT (≤30 days), MODERATE (31-60), ADVANCE NOTICE (61-90).
  Exit code 1 if any contracts expiring (safe for shell script integration).
  ```bash
  python3 check_contract_expiry.py              # 90-day window, all contracts
  python3 check_contract_expiry.py --days 30    # 30-day window
  python3 check_contract_expiry.py --csv        # CSV for scripting
  ```
  As of 2026-04-02: 8 contracts expiring by Jul 1, including ITS75 ($471M spent, 86 vendors).

- [x] **Link MBPOs to CTHRU spending** ✓ (2026-04-01)
  Built `fetch_cthru_spending.py` — queries CTHRU Socrata API (dataset pegc-naaa,
  47M rows) for spending where `encumbrance_id` contains the SWC contract number.
  Uses SoQL GROUP BY to pull pre-aggregated totals (FY × vendor × department) —
  avoids downloading millions of raw payment lines.
  Results stored in new `cthru_spending` table + `v_cthru_contract_summary` view.
  Key implementation note: do NOT use `upper(encumbrance_id)` — forces a full table
  scan and timeouts. Plain `LIKE '%ITS60%'` uses the index and returns in <1s.
  ```bash
  python3 fetch_cthru_spending.py                      # all SWC contracts, FY2022–current
  python3 fetch_cthru_spending.py --contract ITS60     # single contract
  python3 fetch_cthru_spending.py --fy 2024 2025       # specific fiscal years
  python3 fetch_cthru_spending.py --list-contracts     # show known contract numbers
  ```
  Join to MBPO: `SELECT * FROM cthru_spending WHERE swc_contract_number='ITS60'`
  or via the summary view: `SELECT * FROM v_cthru_contract_summary ORDER BY total_paid_all_years DESC`

---

## Website refresh

- [x] **Website refresh** ✓ (2026-04-02)
  Updated all three site pages to reflect current project state:
  - **data.html**: Removed false "known limitations" (pagination solved, awards live).
    Added statewide contracts section (commbuys_mbpo.csv, commbuys_mbpo_vendors.csv),
    CTHRU spending preview section, new data dictionary rows for bid_status/awarded_vendors/
    awards_updated_at, updated "More datasets" box (Awards marked Live, CTHRU added).
    Download buttons changed to "Coming Soon" (no public S3 URL yet).
  - **index.html**: Updated hero badge to "Live", stats bar now shows 1,944 statewide
    contracts + 94 SWC categories, roadmap updated (Public Data Explorer → Live,
    Statewide Contract Coverage → Live), "First Dataset — Launching 2026" → "Pilot Dataset — Live".
  - **about.html**: Current Status updated to mention MBPO + CTHRU data, roadmap updated
    (Awards Tracking → Live, More Agencies → Live with statewide note, new Statewide Contracts card).
  - **sync_site_to_s3.sh**: New script to sync site/ → S3 website bucket with CloudFront
    invalidation. Run after refreshing AWS SSO: `aws sso login --profile $AWS_PROFILE`

- [x] **commbuys_poll.py — Change detection audit trail** ✓ (2026-04-02)
  Built change detection polling script per `docs/POLLING_PLAN.md`.
  Maintains per-bid state in `data/commbuys_poll_state.json`.
  Appends structured changes to `data/commbuys_changes.csv` (audit trail).
  Integrated into `commbuys_daily.sh` as Step 2b (polls tier-1 active bids each run).
  ```bash
  python3 commbuys_poll.py --init           # seed state from commbuys.db (320 bids)
  python3 commbuys_poll.py --tier 1         # poll active bids (6 currently)
  python3 commbuys_poll.py --bid BD-26-...  # single bid
  python3 commbuys_poll.py --summary        # print last 7 days of changes
  python3 commbuys_poll.py --dry-run        # detect without writing
  ```
  State seeded: 320 bids (6 tier-1 active, 312 tier-2 stale, 2 tier-3 closed).
  Implementation note: bid_status/awarded_vendors NOT polled per-bid — those come
  from the statewide export (--update-awards), not individual bid detail pages.

---

## Post-pilot architecture review

- [ ] **Revisit RAG conversational memory architecture after pilot**
  The current implementation uses a "question rewriting" approach: before embedding a
  follow-up question, a second LLM call rewrites it into a standalone question that
  includes context from prior turns. This is simple and works well for short threads,
  but has known limitations worth revisiting once there's real usage data:

  **Limitations to evaluate:**
  - **Extra cost per follow-up**: Every follow-up fires two LLM calls (rewrite + generate).
    At ~$0.002/query, that doubles cost for conversational use. If usage patterns show
    most questions are one-off lookups rather than threads, this overhead isn't worth it.
  - **3-turn memory cap**: History is capped at the last 3 Q&A pairs to avoid blowing
    the context window. Longer research sessions lose early context.
  - **Rewrite quality**: The rewrite step can occasionally hallucinate context that
    wasn't in the conversation, leading to retrieval drift on ambiguous follow-ups.
  - **No persistent sessions**: Conversation history lives in Streamlit session state —
    it resets on page refresh. If this becomes a shared/hosted tool, users will want
    saved sessions.

  **Alternatives to evaluate at scale:**
  - **Sentence-window retrieval**: Retrieve by individual sentence but return surrounding
    paragraph as context — reduces the need for follow-up rewriting.
  - **HyDE (Hypothetical Document Embeddings)**: Generate a hypothetical answer first,
    embed that, retrieve against it. Better retrieval quality but another extra LLM call.
  - **Bedrock Knowledge Bases with full session memory**: If the corpus grows beyond a
    few thousand chunks, the local numpy approach will slow down and a managed vector
    store (OpenSearch Serverless) may become cost-justified. At ~$175/month minimum,
    this only makes sense at production scale with multiple concurrent users.
  - **Conversation summarization**: Instead of passing raw prior Q&A to the model,
    maintain a rolling summary of the conversation. Cheaper on tokens for long threads.

  **Decision trigger**: Revisit when either (a) corpus grows beyond ~5,000 chunks and
  local retrieval latency becomes noticeable, or (b) the tool is used by more than one
  person and shared/hosted deployment is needed.

---

## Long-term / vision

- [ ] **Plain-language query interface across procurement and legislative data**
  The long-term goal: a natural-language query layer that lets users ask questions
  like "what contracts authorize this spending?" across COMMBUYS and MA Legislature
  data simultaneously. Requires a cross-corpus RAG or structured query layer that
  understands the relationship between legislation (authorizes spending) and
  contracts (execute it). Deferred until both corpora are stable and well-indexed.

- [ ] **Cross-reference legislation → contracts**
  MA Legislature bills that authorize spending (appropriations, bond bills) should
  be linkable to the COMMBUYS procurements that execute them. Design pattern TBD —
  likely keyword/agency matching + manual curation for key contracts.

---

## Deferred / low priority

- [ ] **Decide whether to purge scraper-output CSVs from git history (2026-07-20)**
  `data/*.csv`, `data/*.html`, `maleg_bills.csv`, `maleg_bills_report.html`, and
  `tests/test_results.csv` were tracked in git from the initial commit
  (2026-04-17) through 2026-07-20 — despite CLAUDE.md's own guardrail (added
  2026-04-19) saying scraper outputs must never be committed, since they may
  contain PII from real bid/quote records. Confirmed: `data/commbuys_quotes.csv`
  and `data/commbuys_results.csv` contain hundreds of real vendor contact
  emails/phone numbers; `tests/test_results.csv` contains real
  `@mass.gov` staff emails.
  As of 2026-07-20 these are untracked going forward (`git rm --cached` +
  `.gitignore`) — see that commit. But the historical snapshot with real PII
  is still permanently in git history on this public repo. Revisit: does it
  need to be purged (`git filter-repo`/BFG + force-push, which breaks
  existing clones/forks and needs coordination), or is leaving it as-is
  acceptable? Not decided yet — deliberately deferred, not forgotten.
  **Findings from 2026-11-29 (read-only survey, nothing changed):**
  - Paths to purge: the 8 `data/*` files above plus `maleg_bills.csv`,
    `maleg_bills_report.html`, `tests/test_results.csv`. Leave `source/`
    exports (read by 7 scripts; scanned: 0 emails, 1 phone) and the
    `*.txt` bid-ID lists (no contact info).
  - Repo has 0 forks, 0 stars, no branch protection or rulesets.
  - A force-push alone is not enough: `refs/pull/1/head` (PR #1, merged
    2026-11-29) keeps the old commits reachable on GitHub and can't be
    deleted by the owner. Options: (a) rewrite + force-push + GitHub
    Support request to drop cached refs/views, or (b) rewrite locally,
    delete and recreate the repo, push the clean history (loses PR #1).
  - Needs `brew install git-filter-repo`. When syncing the local copy
    afterwards, untracked/ignored data files on disk are unaffected.

- [ ] **DynamoDB migration**
  Currently using SQLite (`data/commbuys.db`, `data/maleg.db`). DynamoDB migration
  deferred — SQLite is sufficient for current single-machine, single-user scale.
  Revisit if data grows beyond single-machine size, if multi-user access is needed,
  or if the project is adopted by an agency with hosted infrastructure.


- [ ] **Cloudflare fallback**
  Cloudflare Browser Rendering API (CF_ACCOUNT_ID, CF_API_TOKEN) was tested in Phase 0
  and proved unnecessary. Keep the env vars. If COMMBUYS adds bot detection, revisit.

- [ ] **PDF auto-download workaround**
  The weekly PDF at `https://www.mass.gov/doc/commbuys-home-page-bid-count/download`
  returns 403 programmatically. The user-agent and cookie pattern from a real browser
  session might bypass this, but the manual download workflow is acceptable for now.

- [ ] **HTML report improvements**
  - Add a "new this week" highlight/badge for bids posted since the last run
  - Add a search/filter input to the HTML report (client-side JavaScript)
  - Add direct links to the live COMMBUYS bid pages
  - Add delta tracking: show which fields changed if a bid is re-scraped

- [ ] **SWC Index extraction**
  The OSD Statewide Contract Index (`SWCIndex_*.xlsb`) is a macro-enabled spreadsheet
  with keyword-to-contract mappings (~265 entries), vendor SDO/SBPP certifications,
  and links. The data inside is useful but the .xlsb format requires Excel with macros.
  Could extract the three data sheets (Alphabetical Index, Expanded Search, Programs)
  to plain CSV and host as searchable reference data. Low priority because OSD updates
  this frequently and links to it from COMMBUYS.
