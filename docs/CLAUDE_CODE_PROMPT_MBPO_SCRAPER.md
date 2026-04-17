# Claude Code Prompt: Build COMMBUYS MBPO Scraper (Phase 0)

## Context

Read `CLAUDE.md`, `PROGRESS.md`, and `SWC_MBPO_PLAN.md` before starting. This project
already has a working bid scraper (`commbuys_scraper.py`) that extracts 25+ fields from
COMMBUYS bid detail pages. We are now building a companion scraper for Master Blanket
Purchase Orders (MBPOs) — these are the statewide contracts in COMMBUYS.

The MBPO scraper follows the exact same architectural pattern as the bid scraper:
plain HTTP GET → parse HTML with BeautifulSoup → extract labeled fields → output CSV + HTML report.

## Task

Build `commbuys_mbpo_scraper.py` that scrapes COMMBUYS MBPO detail pages and extracts
structured contract data. Follow the architecture of `commbuys_scraper.py` closely —
reuse the same helper functions and patterns.

## MBPO page details

**URL pattern:**
```
https://www.commbuys.com/bso/external/purchaseorder/poSummary.sdo?docId={PO_ID}&releaseNbr=0&parentUrl=contract
```

**Key difference from bid pages:** The URL uses `.sdo` (not `.sda`), and the page
structure has different sections than bids. But it's the same Periscope Holdings
table-based HTML with labeled fields in `<td>` pairs.

**Page sections to extract:**

1. **Header Information** — labeled td pairs just like bid headers:
   - Purchase Order Number, Short Description, Status, Purchaser, Fiscal Year,
     PO Type, Organization, Department, Location, Type Code, Alternate ID,
     Entered Date, Days ARO, Retainage %, Discount %, Release Type,
     Contact Instructions, Actual Cost, Receipt Method, Print Format,
     Special Instructions, Minor Status

2. **Primary Vendor Information** — a vendor block containing:
   - Vendor ID + Name (in a link like `viewExternalVendorProfile('00008387')`)
   - Address (multi-line text)
   - Email, Phone, FAX
   - Payment Terms, Shipping Method, Shipping Terms, Freight Terms

3. **Vendor Distributor List** — a table with columns:
   - Vendor ID, Vendor Name, Preferred Delivery Method, Vendor Distributor Status

4. **Master Blanket Controls** — labeled td pairs:
   - Master Blanket Begin Date, Master Blanket End Date,
     Cooperative Purchasing Allowed, Dollar Limit, Dollars Spent to Date,
     Minimum Order Amount
   - Also an organization/department/dollar limit table

5. **Item Information** — similar to bid items:
   - UNSPSC Code (nested code display)
   - Bid # / Bid Item # (link with docId)
   - Quote # / Quote Item # (link with docId)
   - Qty, Unit Cost, UOM, Discount %, Total Cost, Manufacturer, Brand, Model, Make, Packaging

6. **Attachments** — two separate sections:
   - Agency Attachments: links with `downloadFile('ID')` pattern
   - Vendor Attachments: links with `downloadFile('ID')` pattern
   Extract filenames and IDs only — do NOT download files in Phase 0.

7. **PO Acknowledgements** — a table with:
   - Document type, Notification details, Acknowledged Date/Time
   Low priority — capture if easy, skip if complex.

## Implementation requirements

1. **Reuse shared utilities from `commbuys_scraper.py`:**
   - Copy `get_with_retry()`, `normalize_label()`, `get_hidden_form_data()`,
     `safe_filename()` into the new script (or import from a shared module if you
     prefer to refactor — but ask me before refactoring existing code).
   - Use the same `REQUEST_HEADERS` and delay constants.

2. **Field extraction pattern:**
   Use the same `HEADER_FIELDS` tuple-list pattern as the bid scraper:
   ```python
   MBPO_HEADER_FIELDS = [
       ("purchase order number:", "po_number", "PO Number"),
       ("short description:",     "description", "Description"),
       ("status:",                "status",      "Status"),
       # ... etc
   ]
   ```
   With `normalize_label()` matching and sibling-td value extraction.

3. **Vendor block parsing:**
   The primary vendor section renders ID, name, and address as a single block.
   The vendor ID is in a JavaScript link: `viewExternalVendorProfile('00008387')`.
   Parse the vendor ID from the link href, then extract name and address from
   the text content. Email/phone/fax may be in the same block or in labeled fields.

4. **Vendor distributor list:**
   Parse the distributor table rows. Each row has: vendor ID (in a link),
   vendor name, delivery method, status. Output to `commbuys_mbpo_vendors.csv`.

5. **SWC contract number derivation:**
   Extract the contract number from the description using:
   ```python
   m = re.match(r'^([A-Z]{2,4}\d{1,4})', description)
   swc_contract_number = m.group(1) if m else ""
   ```

6. **CLI interface:**
   ```
   python3 commbuys_mbpo_scraper.py                           # reads test_mbpos.txt
   python3 commbuys_mbpo_scraper.py --pos PO-20-1080-...      # specific PO IDs
   python3 commbuys_mbpo_scraper.py --no-download             # (default for Phase 0)
   python3 commbuys_mbpo_scraper.py --skip-known [CSV]        # skip already-scraped POs
   python3 commbuys_mbpo_scraper.py --append                  # append to existing CSVs
   ```

7. **Output files:**
   - `commbuys_mbpo.csv` — one row per MBPO (see column list in SWC_MBPO_PLAN.md)
   - `commbuys_mbpo_vendors.csv` — one row per vendor-distributor entry
   - `commbuys_mbpo_report.html` — formatted HTML report with summary table + detail cards
     (follow the same styling as `commbuys_report.html`)

8. **Test file:**
   Create `test_mbpos.txt` with these 10 PO IDs (diverse contract categories):
   ```
   PO-20-1080-OSD03-SRC02-19394
   PO-26-1080-OSD03-OSD03-38705
   PO-26-1080-OSD03-SRC3-38775
   PO-26-1080-OSD06-OSD01-37542
   PO-26-1080-OSD06-OSD01-37182
   PO-24-1080-OSD03-OSD03-34671
   PO-22-1080-OSD03-SRC3-26298
   PO-26-1080-OSD03-SRC3-38774
   PO-26-1080-OSD03-OSD03-36573
   PO-26-1376-ALA-ALA1-37258
   ```

9. **Code standards (from CLAUDE.md):**
   - Clear docstrings on all functions
   - Type hints on function signatures
   - Error handling: never let one failed MBPO crash the whole run — log and continue
   - Minimum 5-second delay between COMMBUYS requests
   - Use `get_with_retry()` with exponential backoff
   - Well-commented code explaining the "why" alongside the "what"

10. **Console output:**
    Follow the same progress logging pattern as `commbuys_scraper.py`:
    ```
    [1/10] PO-20-1080-OSD03-SRC02-19394
           PRF73 - Cyber and Data Security...
           15 fields  |  10 agency attachments  |  5 vendor attachments  |  1 distributor(s)
    ```
    End with a summary table showing fields captured, attachment counts, and spending per MBPO.

## What NOT to do

- Do NOT download attachments in Phase 0. Just capture filenames and file IDs.
- Do NOT refactor `commbuys_scraper.py`. Copy shared utilities into the new file.
  We can refactor into a shared module later.
- Do NOT add AWS integration. This is a local-only script for now.
- Do NOT build discovery/polling. Phase 0 uses a static list of PO IDs.
