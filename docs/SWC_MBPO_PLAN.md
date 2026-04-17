# Statewide Contract MBPO Scraper — Implementation Plan

**Goal:** Scrape Master Blanket Purchase Order (MBPO) detail pages from COMMBUYS to
capture structured statewide contract data: vendors, pricing, term dates, spending,
attachments, and links to originating bids.

---

## Why this matters

Statewide Contracts (SWCs) are pre-negotiated agreements that any Massachusetts public
entity can use for purchasing. They represent billions of dollars in annual spending
across ~96 contract categories. The contract details live in COMMBUYS as MBPOs, but
the interface makes it difficult to browse, compare, or analyze them. Making this data
structured and searchable serves journalists investigating vendor relationships, policy
makers evaluating contract renewals, and municipal buyers comparing pricing options.

---

## What we know (from research)

### MBPO page structure (confirmed via live page fetch)

MBPO detail pages are at:
```
/bso/external/purchaseorder/poSummary.sdo?docId={PO_ID}&releaseNbr=0&parentUrl=contract
```

Plain HTTP GET works. No authentication needed. Same Periscope Holdings table-based
HTML layout as bid detail pages.

### Fields available on MBPO detail pages

**Header Information:**
| Field Label | Key | Notes |
|-------------|-----|-------|
| Purchase Order Number: | po_number | Primary key (e.g., PO-20-1080-OSD03-SRC02-19394) |
| Release Number: | release_number | Usually 0 for MBPOs |
| Short Description: | description | Contract name (e.g., "PRF73 - Cyber and Data Security...") |
| Status: | status | "3PS - Sent" for active contracts |
| Purchaser: | purchaser | OSD category manager name |
| Fiscal Year: | fiscal_year | Year contract was created |
| PO Type: | po_type | "Blanket" for SWCs |
| Organization: | organization | Usually "Operational Services Division" |
| Department: | department | OSD sub-unit (e.g., "OSD03 - OSD - Category Management") |
| Location: | location | OSD location code |
| Type Code: | type_code | "Statewide Contract" |
| Alternate ID: | alternate_id | Contract-specific ID (e.g., "PRF73 DesignatedCTR") |
| Entered Date: | entered_date | When PO was created |
| Days ARO: | days_aro | After Receipt of Order |
| Retainage %: | retainage_pct | |
| Discount %: | discount_pct | |
| Release Type: | release_type | "Direct Release" |
| Contact Instructions: | contact_instructions | Category manager name, phone, email |
| Actual Cost: | actual_cost | |
| Print Format: | print_format | |
| Special Instructions: | special_instructions | |
| Receipt Method: | receipt_method | "Quantity" |
| Minor Status: | minor_status | |

**Primary Vendor Information:**
| Field Label | Key | Notes |
|-------------|-----|-------|
| Vendor: | vendor_id, vendor_name, vendor_address, vendor_email, vendor_phone, vendor_fax | Full vendor block |
| Payment Terms: | payment_terms | |
| Shipping Method: | shipping_method | |
| Shipping Terms: | shipping_terms | |
| Freight Terms: | freight_terms | |

**Master Blanket Controls:**
| Field Label | Key | Notes |
|-------------|-----|-------|
| Master Blanket Begin Date: | begin_date | Contract start date |
| Master Blanket End Date: | end_date | Contract end date |
| Cooperative Purchasing Allowed: | cooperative_purchasing | Yes/No |
| Dollar Limit: | dollar_limit | Max spending allowed |
| Dollars Spent to Date: | dollars_spent | Actual spending so far |
| Minimum Order Amount: | min_order_amount | |

**Vendor Distributor List (table):**
Multiple rows, each with: Vendor ID, Vendor Name, Preferred Delivery Method, Status

**Item Information:**
UNSPSC codes, linked Bid # and Quote #

**Attachments:**
Agency Attachments and Vendor Attachments, each with `downloadFile('ID')` links.

**PO Acknowledgements:**
Email notification history (document type, notification details, date).

---

## Data model

### Primary table: `commbuys_mbpo.csv`

One row per MBPO (one per vendor per contract).

| Column | Type | Source |
|--------|------|--------|
| po_number | string (PK) | Header: Purchase Order Number |
| description | string | Header: Short Description |
| status | string | Header: Status |
| purchaser | string | Header: Purchaser |
| fiscal_year | string | Header: Fiscal Year |
| po_type | string | Header: PO Type |
| organization | string | Header: Organization |
| department | string | Header: Department |
| location | string | Header: Location |
| type_code | string | Header: Type Code |
| alternate_id | string | Header: Alternate ID |
| entered_date | string | Header: Entered Date |
| release_type | string | Header: Release Type |
| contact_instructions | string | Header: Contact Instructions |
| actual_cost | string | Header: Actual Cost |
| receipt_method | string | Header: Receipt Method |
| discount_pct | string | Header: Discount % |
| special_instructions | string | Header: Special Instructions |
| vendor_id | string | Vendor block: ID |
| vendor_name | string | Vendor block: Name |
| vendor_address | string | Vendor block: Full address |
| vendor_email | string | Vendor block: Email |
| vendor_phone | string | Vendor block: Phone |
| vendor_fax | string | Vendor block: FAX |
| payment_terms | string | Vendor: Payment Terms |
| shipping_terms | string | Vendor: Shipping Terms |
| begin_date | string | Controls: Begin Date |
| end_date | string | Controls: End Date |
| cooperative_purchasing | string | Controls: Cooperative Purchasing |
| dollar_limit | string | Controls: Dollar Limit |
| dollars_spent | string | Controls: Dollars Spent to Date |
| min_order_amount | string | Controls: Minimum Order Amount |
| unspsc_code | string | Item: UNSPSC Code |
| linked_bid_number | string | Item: Bid # (e.g., BD-20-1080-OSD03-SRC02-45583) |
| linked_quote_number | string | Item: Quote # (e.g., QT-1080-OSD03-SRC02-72704-R1) |
| agency_attachments | string | Semicolon-separated list of agency attachment names |
| agency_attachment_ids | string | Semicolon-separated file IDs |
| vendor_attachments | string | Semicolon-separated list of vendor attachment names |
| vendor_attachment_ids | string | Semicolon-separated file IDs |
| swc_contract_number | string | Derived: extracted from description (e.g., "PRF73") |
| scraped_at | string | ISO 8601 timestamp of scrape |

### Secondary table: `commbuys_mbpo_vendors.csv`

One row per vendor-distributor entry on each MBPO. Many MBPOs have only one vendor,
but some (especially solicitation-enabled contracts) list multiple.

| Column | Type | Source |
|--------|------|--------|
| po_number | string (FK) | Links to commbuys_mbpo.csv |
| vendor_id | string | Distributor list: Vendor ID |
| vendor_name | string | Distributor list: Vendor Name |
| delivery_method | string | Distributor list: Preferred Delivery Method |
| vendor_status | string | Distributor list: Status (Active/Inactive) |

---

## Implementation phases

### Phase 0: Proof of concept (10 test MBPOs)

1. Select 10 MBPOs across different contract categories from `blanketResults_swc.xlsx`:
   - 2-3 IT contracts (ITS60, ITS75, ITS77)
   - 2-3 Facilities contracts (FAC120, FAC114, TRD01)
   - 2-3 other categories (VEH110, CLT09, PRF73)
   - 1 with known high dollars_spent (to verify spending field capture)

2. Build `commbuys_mbpo_scraper.py` following the same architecture as `commbuys_scraper.py`:
   - Reuse: `get_with_retry()`, `normalize_label()`, `get_hidden_form_data()`, `safe_filename()`
   - New: `extract_mbpo_header()`, `extract_mbpo_vendor()`, `extract_mbpo_controls()`,
     `extract_mbpo_distributors()`, `extract_mbpo_items()`, `extract_mbpo_attachments()`
   - Output: `commbuys_mbpo.csv`, `commbuys_mbpo_vendors.csv`, `commbuys_mbpo_report.html`

3. **Do NOT download attachments in Phase 0.** Just capture filenames and IDs.
   Attachment downloads can be added later once the CSRF pattern is confirmed
   (it may use a different form endpoint than bid attachments).

4. Validate: compare scraped data against the blanket export spreadsheet to verify
   field extraction accuracy.

### Phase 1: Bulk scrape from export

1. Extract all 1,944 PO IDs from `blanketResults_swc.xlsx`
2. Add `--skip-known` and `--append` flags (same pattern as bid scraper)
3. Run full scrape (at 5s/request = ~2.7 hours). Add progress logging.
4. Add `--contract` filter flag to scrape only MBPOs for a specific SWC number

### Phase 2: Discovery and change detection

1. Investigate the "Active Blankets" browse page on COMMBUYS home for automated discovery
2. Add change detection similar to `POLLING_PLAN.md`: track end dates, spending, vendor status
3. Build cross-reference table linking bids → quotes → MBPOs

---

## Architectural notes

### What to reuse from `commbuys_scraper.py`

The existing scraper has battle-tested utilities that should be imported or copied:
- `get_with_retry()` — exponential backoff for COMMBUYS throttling
- `normalize_label()` — whitespace/colon normalization for label matching
- `get_hidden_form_data()` — CSRF token extraction
- `safe_filename()` — filesystem-safe filenames
- `_save_download()` — content-disposition parsing and file saving
- HTML report template pattern (summary table + detail cards)

Consider extracting shared utilities into `commbuys_utils.py` to avoid duplication.

### Feed list approach

Unlike bids (which use the discover script to find new ones), MBPOs will initially
use the COMMBUYS blanket export as a static feed list. The export file
`blanketResults_swc.xlsx` contains all 1,944 PO IDs. This is equivalent to how
the bid scraper started with `test_bids.txt`.

### SWC contract number extraction

The description field on MBPOs typically starts with the contract number:
- "PRF73 - Cyber and Data Security..."
- "ITS87 IT Staff Augmentation"
- "FAC120 Landscaping, Snow Removal..."
- "TRD01 - Fencing Services"

Pattern: `r'^([A-Z]{2,4}\d{1,4})'` — same regex used in analysis.
~65 of 1,944 rows don't match this pattern (agency-specific MBPOs with custom descriptions).
For non-matching rows, leave `swc_contract_number` blank.

### Responsible crawling

Same rules as bid scraping:
- Minimum 5-second delay between requests
- `get_with_retry()` with exponential backoff (10s → 20s → 40s)
- Reasonable User-Agent header
- COMMBUYS robots.txt allows `/bso/` paths

---

## Open questions (to resolve during Phase 0)

1. **Attachment download form:** The MBPO page has `downloadFile('ID')` links just like
   bid pages, but the form ID is likely different (not `bidDetail`). Need to inspect the
   actual form element on the MBPO page to determine the POST URL and form ID.

2. **Vendor block parsing:** The vendor info (ID, name, address, email, phone) is rendered
   as a single block with line breaks. Need to test parsing strategy — may need regex
   splitting rather than sibling-td matching.

3. **Multiple items:** Some MBPOs may have multiple line items (each with different UNSPSC
   codes and linked bids). The bid scraper only captures the first item. Decide whether
   to capture all items or just the first.

4. **PO acknowledgements:** These contain notification history (emails sent, dates).
   Low priority for Phase 0 but useful for tracking when contracts were modified.

5. **Release orders:** MBPOs can have release orders (individual purchases against the
   blanket). These are separate pages linked from the MBPO. Capture scope TBD.
