# COMMBUYS Scraper — Project Progress

Government transparency project scraping Massachusetts COMMBUYS procurement data for the
Executive Office of Housing & Livable Communities (EOHLC, Org ID 1076).

---

## Phase 0 — Proof of Concept (complete)

**Goal:** Prove the scraping approach works end-to-end before building automation.

### Key discoveries

- Plain HTTP GET works against COMMBUYS — no Cloudflare Browser Rendering needed.
  COMMBUYS is a server-rendered Java/.xhtml app (Periscope Holdings / DemandStar).
  Full bid pages return in ~0.7s with zero cost.
- COMMBUYS `robots.txt` only blocks `/craft` — all `/bso/` paths are allowed.
- Bid detail URL pattern:
  `https://www.commbuys.com/bso/external/bidDetail.sda?docId={BID_ID}&external=true&parentUrl=bid`
- File downloads require a two-step session pattern: GET page in session → extract hidden
  form inputs (ViewState, CSRF) → POST with `mode=download`.
- Quote attachments use a different form endpoint requiring an intermediate GET to the
  attachment detail page (`/bso/external/document/attachments/attachmentFileDetail.sda`)
  before the POST download.

### Files built

| File | Description |
|------|-------------|
| `commbuys_scraper.py` | Main scraper — 25 fields per bid, bid attachments, quotes tab, quote attachments |
| `test_bids.txt` | 10 EOHLC test bid IDs used for development |
| `test_cloudflare_api.py` | Cloudflare API proof-of-concept tests (proved unnecessary) |
| `test_all_bids.py` | Batch test runner against all 10 test bids |
| `commbuys_results.csv` | Output: one row per bid |
| `commbuys_quotes.csv` | Output: one row per submitted quote (with bid_id foreign key) |
| `commbuys_report.html` | Output: formatted HTML report with bid cards and quote cards |
| `downloads/` | Downloaded bid and quote attachments |

### Fields extracted per bid (25)

Header: bid_number, description, bid_opening_date, purchaser, organization, department,
location, fiscal_year, type_code, allow_electronic_quote, alternate_id, required_date,
available_date, contact_email, bid_type, informal_bid_flag, purchase_method,
pre_bid_conference, bulletin_desc, ship_to_address, bill_to_address, print_format,
sbpp_eligible

Item: item_number, item_description, unspsc_code, qty, unit_cost, uom, total_cost,
manufacturer, brand, model, make, packaging

Plus: file_attachments, has_quotes_tab, quote_count, downloaded_files

### Bugs fixed during Phase 0

- `description` field captured "Date Last Modified" — fixed by requiring colon-terminated labels.
- `sbpp_eligible` blank — label is "sbpp (small business purchasing program) eligible?:" — fixed with `startswith()` match.
- `unspsc_code` blank — container `<td>` matched before the data cell. Fixed by requiring `class="tableText-01"`.
- `available_date` blank on two bids — raw label was "available date :" (space before colon). Fixed with `re.sub(r'\s+:', ':', s)`.
- Download 403 errors — CSRF token fetched outside session didn't match session. Fixed by fetching the page inside the session first.
- Quote list "No quotes found" — header row in one `<td>` caused detection to fail. Rewrote `parse_quote_list()` to chunk every 5 consecutive `td.tableText-01` elements.
- Mass timeouts — COMMBUYS throttles requests. Added `get_with_retry()` with exponential backoff (10s → 20s → 40s).

---

## Phase 1 — Daily Automation (complete)

**Goal:** Enable daily incremental pulls of new EOHLC bids.

### Key discoveries

- COMMBUYS advanced search (`advancedSearchBid.xhtml`) **requires authentication** for
  normal searches — always returns "No records found" for anonymous users regardless of filters.
- The "Open Bids" button on the COMMBUYS home page uses `?openBids=true` query parameter,
  which bypasses authentication and returns all 1,161 currently-open bids statewide.
- Combining `openBids=true` with `bidSearchForm:organization=1076` in a single JSF AJAX POST
  returns EOHLC-only results without authentication (10 open bids as of 2026-03-25).
- The three `mojarra.jsfcljs` buttons in the paginator area are Export-to-Excel buttons,
  NOT page navigation. PrimeFaces AJAX pagination returns empty for anonymous users.
- Pagination is not needed for EOHLC: they have ≤25 open bids at any time (well within
  the single-page limit).
- The weekly Mass.gov "Bid Count" PDF (403s programmatically) is useful as a manual
  safety net to catch any bids the automated discovery might miss.

### Files built

| File | Description |
|------|-------------|
| `commbuys_discover.py` | Discovers all currently-open EOHLC bids via public COMMBUYS API |
| `parse_weekly_pdf.py` | Parses manually-downloaded Weekly Bid Count PDF (requires pdfplumber) |

### Changes to `commbuys_scraper.py`

| Flag | Description |
|------|-------------|
| `--skip-known [CSV]` | Skip bid IDs already in `commbuys_results.csv` (or a specified CSV). |
| `--append` | Append new rows to existing CSVs instead of overwriting them. |

### Daily workflow

```bash
# One-liner
python3 commbuys_scraper.py --bids $(python3 commbuys_discover.py) --append --skip-known

# Two-step (review new bids before scraping)
python3 commbuys_discover.py > new_bids.txt
cat new_bids.txt
python3 commbuys_scraper.py --bids $(cat new_bids.txt) --append --skip-known
```

### Weekly safety-net (manual)

1. Download the PDF each Monday from:
   `https://www.mass.gov/doc/commbuys-home-page-bid-count/download`
2. Run:
   ```bash
   python3 parse_weekly_pdf.py ~/Downloads/Weekly_Bid_Count_*.pdf
   ```
3. Compare the bid number output against `commbuys_results.csv` to confirm nothing was missed.

---

## Statewide Contract (SWC) Research (complete)

**Goal:** Determine how statewide contracts relate to COMMBUYS and plan integration.

### Key discoveries

- **SWCs live in COMMBUYS as Master Blanket Purchase Orders (MBPOs).** Each MBPO is a
  contract between OSD and one vendor on a statewide contract. A single contract number
  (e.g., ITS60 Cloud Solutions) can have dozens of MBPOs — one per awarded vendor.

- **MBPO pages are publicly accessible via plain HTTP GET.** No authentication required.
  URL pattern: `/bso/external/purchaseorder/poSummary.sdo?docId={PO_ID}&releaseNbr=0&parentUrl=contract`
  Same scraping approach as bids: HTTP GET → parse HTML with BeautifulSoup.

- **MBPO detail pages contain rich structured data:**
  - Header: PO number, description, status, purchaser, fiscal year, org, dept, type code,
    alternate ID, entered date, contact instructions
  - Vendor: ID, name, address, email, phone, payment/shipping terms
  - Attachments: agency attachments (RFR, contract forms, price files) and vendor
    attachments (SDP plans, cost proposals, certifications) — with `downloadFile()` links
  - Vendor distributor list: multiple vendor IDs per blanket, each with status (Active/Inactive)
  - Master blanket controls: begin/end dates, cooperative purchasing allowed, dollar limits,
    dollars spent to date
  - Items: UNSPSC codes, linked bid number and quote number
  - PO acknowledgements: email notification history with timestamps

- **1,944 active SWC MBPOs exist** (as of March 2026, exported from COMMBUYS blanket search).
  94 distinct contract numbers across 19 OSD categories. Most (1,884) issued by OSD.

- **Contract volume varies wildly by category:**
  - TRD01 (Tradespersons — Boilers, Electrical, etc.): 326 vendor MBPOs
  - ITS75 (Software and Services): 86 vendor MBPOs
  - ITS60 (Cloud Solutions): appears in crosswalk, specific count TBD
  - Some contracts have only 1 vendor MBPO

- **Blanket export does NOT include bid solicitation numbers.** The Bid # column was
  empty for all 1,944 rows. The link from MBPO → originating bid exists only on the
  MBPO detail page itself (in the Item section).

- **Each MBPO links to its originating bid and quote.** Confirmed on the PRF73 MBPO:
  `Bid # / Bid Item #: BD-20-1080-OSD03-SRC02-45583 / 1` and
  `Quote # / Quote Item #: QT-1080-OSD03-SRC02-72704-R1 / 1`
  This creates a traceable lifecycle: RFR bid → vendor quote → contract award.

- **MBPO attachments use `downloadFile()` pattern** — same as bid attachments. The CSRF
  session download pattern from `commbuys_scraper.py` should work, but the form ID and
  POST URL may differ (needs testing — form is likely `poDetail` not `bidDetail`).

- **OSD manages contract categories via a crosswalk spreadsheet** (96 rows, updated
  quarterly). Categories changed in July 2024 — some contracts moved between categories.
  The crosswalk maps old/new locations.

- **Contract User Guides (CUGs) are published on mass.gov** as Word docs, one per contract.
  They contain structured info (vendor list, pricing, quote requirements, UNSPSC codes)
  but are better linked to than scraped — OSD maintains them.

- **The SWC Index (.xlsb with macros) has ~265 keyword-to-contract mappings** plus
  SDO/SBPP certification data for each vendor. The underlying data is useful but the
  macro-dependent format limits reuse.

### Reference files

| File | Description |
|------|-------------|
| `source/blanketResults_swc.xlsx` | Export of all 1,944 active SWC MBPOs from COMMBUYS |
| `source/Statewide-Contract-Category-Crosswalk-27Feb2026.xlsx` | OSD category crosswalk (96 contracts) |
| `source/SWCIndex_3_26_2026.xlsb` | OSD SWC Index with macros (keyword search, vendor certs) |
| `source/ITS60_Contract_User_Guide_11_24_25.docx` | Sample CUG for Cloud Solutions contract |
| `docs/SWC_MBPO_PLAN.md` | Implementation plan for MBPO scraper |

---

## Phase 2 — MBPO Scraper (complete)

**Goal:** Scrape all 1,944 statewide contract MBPOs and load them into the database.

### Key discoveries

- MBPO distributor section is identified by `<td class="sectionHeader-02">` — must restrict
  BeautifulSoup searches to this class to avoid matching the outermost page-wrapper `<td>`,
  whose `get_text()` returns the entire page.
- `dollars_spent_source` field distinguishes data from the xlsx export vs. the MBPO detail page.
  The public detail page does not expose this figure; the blanket export does.
- `INSERT OR REPLACE` used for MBPO migration (contracts can be updated; different from bids
  which use skip-if-exists to avoid re-fetching unchanged records).
- Full scrape of 1,944 MBPOs at 5s/request takes ~2h 42m. Use `--skip-known --append` to resume.

### Files built / changed

| File | Change |
|------|--------|
| `commbuys_mbpo_scraper.py` | Built: 35+ fields, distributor list, xlsx spending injection, `--xlsx-feed`, `--contract`, `--list-contracts`, `--skip-known`, `--append` flags, progress time estimates |
| `init_db.py` | Added `mbpo` and `mbpo_vendors` tables + `migrate_mbpo()` / `migrate_mbpo_vendors()` |
| `sync_to_s3.py` | Added `commbuys_mbpo.csv` and `commbuys_mbpo_vendors.csv` to `DATA_FILES` |
| `download_from_s3.py` | Added same two files to `DATA_DOWNLOADS` |
| `data/commbuys_mbpo.csv` | 1,944 rows (one per MBPO) |
| `data/commbuys_mbpo_vendors.csv` | Distributor rows per MBPO |

### MBPO scraper CLI options

```
python3 commbuys_mbpo_scraper.py [OPTIONS]

  --xlsx-feed FILE         Read PO IDs and spending from blanket export xlsx
  --contract CONTRACT      Filter to a specific contract number (e.g. ITS60)
  --list-contracts         Print all contract numbers found in the xlsx and exit
  --skip-known             Skip PO IDs already in the output CSV
  --append                 Append to existing CSV instead of overwriting
  --no-download            Skip attachment downloads
```

---

## Phase 3 — SQLite + Daily Automation (complete)

**Goal:** Replace flat-file CSV storage with SQLite and run the full workflow automatically.

### What was built

- **SQLite database** (`data/commbuys.db`): four tables — `bids`, `quotes`, `mbpo`,
  `mbpo_vendors`. Indexes on `swc_contract_number`, `end_date`, `vendor_id`.
  Populated via `python3 init_db.py --migrate`.

- **`commbuys_daily.sh`**: end-to-end daily workflow script:
  1. Discover open EOHLC bids (`commbuys_discover.py`)
  2. Scrape new bids (`commbuys_scraper.py --append --skip-known`)
  3. Extract text from new attachments (`extract_text.py`)
  4. Rebuild RAG corpus chunks (`prepare_rag_corpus.py`)
  5. Embed corpus via Bedrock Titan (`embed_corpus.py --force`)
  6. Upload corpus to S3 (`upload_corpus.py`)
  7. Sync all data to S3 (`sync_to_s3.py`)

- **Cron schedule**:
  ```
  0 7 * * 1-6   ./commbuys_daily.sh           >> ~/commbuys_cron.log 2>&1
  0 7 * * 0     ./commbuys_daily.sh --full-sync >> ~/commbuys_cron.log 2>&1
  ```
  Log redirect goes to `~/commbuys_cron.log` (not external drive) because macOS restricts
  cron from writing to `/Volumes/` without Full Disk Access. Grant FDA to `/usr/sbin/cron`
  in System Settings → Privacy & Security → Full Disk Access.

### Bugs found and fixed (2026-03-31)

| Bug | Root cause | Fix |
|-----|-----------|-----|
| `[[: 0\n0: syntax error` in `commbuys_daily.sh` | `grep -c` exits with code 1 on 0 matches, causing `\|\| echo 0` to also run, producing `"0\n0"` | Changed to `\|\| true` |
| `ERROR: commbuys_results.csv not found` in `prepare_rag_corpus.py` | Hardcoded relative paths still pointed to root after CSV files were moved to `data/` | Updated `BIDS_CSV` and `QUOTES_CSV` constants to `data/commbuys_results.csv` etc. |

---

## Target org

| Field | Value |
|-------|-------|
| Org ID | 1076 |
| Name | Executive Office of Housing & Livable Communities (EOHLC) |
| Bid pattern | `BD-{YY}-1076-OCDDE-{TYPE}-{SEQNUM}` |
| Volume | ~1 new bid/week; ~10 open at any time |
| Test bids | `BD-26-1076-OCDDE-*` series (see `test_bids.txt`) |

---

## Technical reference

### Scraper CLI options

```
python3 commbuys_scraper.py [OPTIONS]

  --bids BID [BID ...]     Override the bid list (reads test_bids.txt by default)
  --no-download            Skip all file downloads
  --no-quotes              Skip the quotes tab
  --skip-known [CSV]       Skip bid IDs already in commbuys_results.csv
  --append                 Append to existing CSVs instead of overwriting
```

### Discover CLI options

```
python3 commbuys_discover.py [OPTIONS]

  --org ORG_ID             Org ID to filter (default: 1076 = EOHLC)
  --dump-form              Print the search form fields and sample open bids
  --debug                  Verbose output to stderr
```

### PDF parser CLI options

```
python3 parse_weekly_pdf.py PDF [OPTIONS]

  --org ORG_ID             Org ID to filter (default: 1076)
  --all                    Include all orgs
  --csv                    Output CSV format
  --ids-only               Output bid numbers only (one per line, for piping)
```

### Key URLs

| Purpose | URL |
|---------|-----|
| Bid detail | `/bso/external/bidDetail.sda?docId={BID_ID}&external=true&parentUrl=bid` |
| Bid file download | `POST /bso/external/bidDetail.sda` |
| Quotes tab | `/bso/external/bid/tabulation/quotes.sda?docId={BID_ID}` |
| Quote detail | `/bso/external/quote/vquoteSummary.sda?mode=initial&external=true&docId={QUOTE_ID}` |
| Quote attachment detail | `/bso/external/document/attachments/attachmentFileDetail.sda?fileNbr=...` |
| Quote attachment download | `POST /bso/document/attachments/attachmentFileDetail.sda` |
| Open bids (public) | `/bso/view/search/external/advancedSearchBid.xhtml?openBids=true` |
| Advanced search (auth required) | `/bso/view/search/external/advancedSearchBid.xhtml` |
| MBPO detail (public) | `/bso/external/purchaseorder/poSummary.sdo?docId={PO_ID}&releaseNbr=0&parentUrl=contract` |
| Contract/Bid search | `/bso/external/advsearch/advancedSearch.sdo` |
| Weekly PDF (manual download) | `https://www.mass.gov/doc/commbuys-home-page-bid-count/download` |
| SWC Category Crosswalk | `https://www.mass.gov/doc/statewide-contract-category-crosswalk/download` |
| SWC User Guides | `https://www.mass.gov/info-details/find-a-statewide-contract-user-guide` |
| SWC Index (.xlsb) | `https://www.mass.gov/doc/statewide-contract-index/download` |
