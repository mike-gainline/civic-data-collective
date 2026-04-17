"""
COMMBUYS MBPO scraper — Statewide Contract (Master Blanket Purchase Order) extraction.

Each MBPO represents one vendor's award on a Massachusetts Statewide Contract. For
example, the "PRF73 Cyber and Data Security" contract has dozens of MBPOs — one per
awarded vendor. There are ~1,944 active SWC MBPOs across ~96 contract categories.

For each MBPO this script:
  - Fetches the MBPO detail page via plain HTTP GET (no auth required)
  - Extracts all header fields (PO number, status, purchaser, dates, org, etc.)
  - Parses the primary vendor block (ID, name, address, email, phone)
  - Parses the vendor distributor list (table of all vendors on the contract)
  - Extracts master blanket controls (begin/end dates, dollar limits, spending)
  - Extracts item info (UNSPSC codes, linked bid and quote numbers)
  - Captures agency and vendor attachment names/IDs (no downloads in Phase 0)

Outputs:
  - data/commbuys_mbpo.csv          one row per MBPO
  - data/commbuys_mbpo_vendors.csv  one row per vendor-distributor entry
  - data/commbuys_mbpo_report.html  formatted HTML report

Usage:
    python3 commbuys_mbpo_scraper.py                          # reads tests/test_mbpos.txt
    python3 commbuys_mbpo_scraper.py --pos PO-20-1080-...     # specific PO IDs
    python3 commbuys_mbpo_scraper.py --skip-known             # skip already-scraped POs
    python3 commbuys_mbpo_scraper.py --append                 # append to existing CSVs

Phase 0 note: attachment downloads are intentionally omitted. The MBPO attachment
download form uses a different POST endpoint than bid attachments, and the exact
form ID needs to be confirmed against a live page before implementing.
"""

import argparse
import csv
import os
import re
import sys
import time
from datetime import datetime, timezone
from html import escape
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

POS_FILE       = "tests/test_mbpos.txt"
MBPO_CSV       = "data/commbuys_mbpo.csv"
VENDORS_CSV    = "data/commbuys_mbpo_vendors.csv"
HTML_OUTPUT    = "data/commbuys_mbpo_report.html"

DELAY_BETWEEN_POS = 5   # seconds between COMMBUYS requests (responsible crawling)

BASE_URL  = "https://www.commbuys.com"
# The MBPO detail page URL. Note: uses .sdo (not .sda like bid pages), and
# releaseNbr=0 selects the master blanket record rather than a specific release.
MBPO_URL  = (BASE_URL
             + "/bso/external/purchaseorder/poSummary.sdo"
             + "?docId={po_id}&releaseNbr=0&parentUrl=contract")

# Browser-like headers prevent COMMBUYS from returning stripped/error pages.
# These are copied from commbuys_scraper.py to keep behavior consistent.
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

# ---------------------------------------------------------------------------
# Field definitions
# ---------------------------------------------------------------------------

# MBPO header fields and master blanket controls both use the same labeled
# <td>label</td><td>value</td> pattern, so we combine them in one list.
# Tuple: (label_suffix_to_match, csv_column_name, display_name)
MBPO_HEADER_FIELDS = [
    # ── Header Information ────────────────────────────────────────────────
    ("purchase order number:", "po_number",           "PO Number"),
    ("short description:",     "description",         "Description"),
    ("status:",                "status",              "Status"),
    ("purchaser:",             "purchaser",           "Purchaser"),
    ("fiscal year:",           "fiscal_year",         "Fiscal Year"),
    ("po type:",               "po_type",             "PO Type"),
    ("organization:",          "organization",        "Organization"),
    ("department:",            "department",          "Department"),
    ("location:",              "location",            "Location"),
    ("type code:",             "type_code",           "Type Code"),
    ("alternate id:",          "alternate_id",        "Alternate ID"),
    ("entered date:",          "entered_date",        "Entered Date"),
    ("days aro:",              "days_aro",            "Days ARO"),
    ("retainage %:",           "retainage_pct",       "Retainage %"),
    ("discount %:",            "discount_pct",        "Discount %"),
    ("release type:",          "release_type",        "Release Type"),
    ("contact instructions:",  "contact_instructions","Contact Instructions"),
    ("actual cost:",           "actual_cost",         "Actual Cost"),
    ("receipt method:",        "receipt_method",      "Receipt Method"),
    ("print format:",          "print_format",        "Print Format"),
    ("special instructions:",  "special_instructions","Special Instructions"),
    ("minor status:",          "minor_status",        "Minor Status"),
    # ── Master Blanket Controls ───────────────────────────────────────────
    ("master blanket begin date:", "begin_date",           "Begin Date"),
    ("master blanket end date:",   "end_date",             "End Date"),
    ("cooperative purchasing",     "cooperative_purchasing","Cooperative Purchasing"),
    ("dollar limit:",              "dollar_limit",          "Dollar Limit"),
    ("dollars spent to date:",     "dollars_spent",         "Dollars Spent"),
    ("minimum order amount:",      "min_order_amount",      "Min Order Amount"),
    # ── Vendor terms (appear as labeled fields in vendor section) ─────────
    ("payment terms:",    "payment_terms",   "Payment Terms"),
    ("shipping method:",  "shipping_method", "Shipping Method"),
    ("shipping terms:",   "shipping_terms",  "Shipping Terms"),
    ("freight terms:",    "freight_terms",   "Freight Terms"),
]

# All columns written to commbuys_mbpo.csv — in the order they appear.
MBPO_CSV_COLUMNS = [
    "po_number",
    # Header fields
    "description", "status", "purchaser", "fiscal_year", "po_type",
    "organization", "department", "location", "type_code", "alternate_id",
    "entered_date", "release_type", "contact_instructions",
    "actual_cost", "receipt_method", "discount_pct", "special_instructions",
    # Vendor block
    "vendor_id", "vendor_name", "vendor_address",
    "vendor_email", "vendor_phone", "vendor_fax",
    "payment_terms", "shipping_terms",
    # Master blanket controls
    "begin_date", "end_date", "cooperative_purchasing",
    "dollar_limit", "dollars_spent", "min_order_amount",
    # Item linkage
    "unspsc_codes", "linked_bid_numbers", "linked_quote_numbers",
    # Attachments (names and file IDs, semicolon-separated)
    "agency_attachments", "agency_attachment_ids",
    "vendor_attachments", "vendor_attachment_ids",
    # Derived / metadata
    "swc_contract_number", "distributor_count",
    "dollars_spent_source",   # "export" (from xlsx) | "detail_page" | ""
    "scraped_at",
]

# Columns for the vendor-distributor secondary table.
VENDORS_CSV_COLUMNS = [
    "po_number", "vendor_id", "vendor_name", "delivery_method", "vendor_status",
]

# Display-friendly column names for the HTML report.
DISPLAY_NAMES = {f[1]: f[2] for f in MBPO_HEADER_FIELDS}
DISPLAY_NAMES.update({
    "vendor_id":            "Vendor ID",
    "vendor_name":          "Vendor Name",
    "vendor_address":       "Vendor Address",
    "vendor_email":         "Vendor Email",
    "vendor_phone":         "Vendor Phone",
    "vendor_fax":           "Vendor FAX",
    "unspsc_codes":         "UNSPSC Codes",
    "linked_bid_numbers":   "Linked Bid #",
    "linked_quote_numbers": "Linked Quote #",
    "agency_attachments":   "Agency Attachments",
    "agency_attachment_ids":"Agency Attach IDs",
    "vendor_attachments":   "Vendor Attachments",
    "vendor_attachment_ids":"Vendor Attach IDs",
    "swc_contract_number":  "SWC Contract #",
    "distributor_count":    "Distributors",
    "scraped_at":           "Scraped At",
})

# ---------------------------------------------------------------------------
# Shared helpers  (copied from commbuys_scraper.py — do not import to avoid
# coupling the two scrapers; a shared module can be extracted later)
# ---------------------------------------------------------------------------

def normalize_label(text: str) -> str:
    """Collapse all whitespace, strip spaces around colons, lowercase.

    COMMBUYS page labels have inconsistent spacing: 'Available Date :'
    and 'available date:' must both match the same field entry.
    """
    s = re.sub(r'\s+', ' ', text).strip().lower()
    s = re.sub(r'\s+:', ':', s)
    return s


def get_with_retry(
    url: str,
    retries: int = 3,
    backoff: float = 10.0,
    **kwargs,
) -> requests.Response:
    """GET with exponential backoff on timeout or 5xx server error.

    COMMBUYS occasionally returns 503 under load. This retries up to
    `retries` times with waits of backoff, 2×backoff, 4×backoff seconds.
    """
    last_err = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, headers=REQUEST_HEADERS, **kwargs)
            if resp.status_code < 500:
                return resp
            last_err = f"HTTP {resp.status_code}"
        except (requests.exceptions.Timeout,
                requests.exceptions.ConnectionError) as exc:
            last_err = str(exc)
        wait = backoff * (2 ** attempt)
        print(f"        Retry {attempt + 1}/{retries} in {wait:.0f}s "
              f"({last_err[:60]})...")
        time.sleep(wait)
    raise requests.exceptions.RequestException(
        f"Failed after {retries} retries: {last_err}"
    )


def get_hidden_form_data(
    soup: BeautifulSoup,
    form_id: str | None = None,
) -> dict:
    """Extract hidden <input> fields from a form (for CSRF tokens).

    Used when constructing download POSTs. Prefer the named form
    via form_id; fall back to the first form on the page.
    """
    form = (soup.find("form", id=form_id) if form_id else None) or soup.find("form")
    if not form:
        return {}
    return {
        inp["name"]: inp.get("value", "")
        for inp in form.find_all("input", type="hidden")
        if inp.get("name")
    }


def safe_filename(name: str, fallback: str) -> str:
    """Return a filesystem-safe version of name, or fallback if name is empty."""
    if not name:
        return fallback
    return re.sub(r'[<>:"/\\|?*]', '_', name).strip()


# ---------------------------------------------------------------------------
# MBPO field extraction
# ---------------------------------------------------------------------------

def extract_mbpo_header_fields(soup: BeautifulSoup) -> dict:
    """Extract all labeled td-pair fields (header info + blanket controls + vendor terms).

    COMMBUYS renders every field as a pair:
        <td class="...">Label:</td>  <td class="...">Value</td>

    We walk every <td>, normalize its text, and match against MBPO_HEADER_FIELDS.
    When a match is found the sibling <td> holds the value. We stop at the first
    non-empty match per field so that repeated labels (section headers) don't
    overwrite a captured value.
    """
    result = {f[1]: "" for f in MBPO_HEADER_FIELDS}

    for td in soup.find_all("td"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        for suffix, field, _ in MBPO_HEADER_FIELDS:
            if (label == suffix
                    or label.endswith(" " + suffix)
                    or label.endswith(suffix)
                    or label.startswith(suffix)):
                sib = td.find_next_sibling("td")
                if sib:
                    val = sib.get_text(separator=" ", strip=True)
                    if val and not result[field]:
                        result[field] = val
                break

    return result


def extract_mbpo_vendor(soup: BeautifulSoup) -> dict:
    """Parse the primary vendor block from the MBPO page.

    The vendor section renders the vendor ID as a JavaScript link:
        <a href="javascript:viewExternalVendorProfile('00008387')">00008387</a>

    The vendor name and address follow in the same <td> as line-break-separated
    text. Email, phone, and fax may appear as continuation lines in the same
    block or as labeled siblings nearby.

    Returns a dict with keys: vendor_id, vendor_name, vendor_address,
    vendor_email, vendor_phone, vendor_fax.
    """
    result = {
        "vendor_id": "", "vendor_name": "", "vendor_address": "",
        "vendor_email": "", "vendor_phone": "", "vendor_fax": "",
    }

    # Find the td that contains the viewExternalVendorProfile link.
    vendor_td = None
    for td in soup.find_all("td"):
        for a in td.find_all("a", href=True):
            if "viewExternalVendorProfile" in a.get("href", ""):
                vendor_td = td
                break
        if vendor_td:
            break

    if not vendor_td:
        return result

    # Extract vendor ID from the JS link argument.
    for a in vendor_td.find_all("a", href=True):
        m = re.search(r"viewExternalVendorProfile\('?(\w+)'?\)", a["href"])
        if m:
            result["vendor_id"] = m.group(1)
            break

    # The vendor td holds: [ID link]\n[Name]\n[Address lines]
    # and possibly email / phone / fax embedded as "Email: foo@bar.com" lines.
    # We collect all text lines (using <br> as line separators) and parse them.
    raw_lines = [
        line.strip()
        for line in vendor_td.get_text(separator="\n").splitlines()
        if line.strip()
    ]

    # Remove the vendor ID line (it duplicates the link text).
    address_lines = []
    id_seen = False
    for line in raw_lines:
        if not id_seen and line == result["vendor_id"]:
            id_seen = True
            continue
        # Pull out contact fields embedded in the address block.
        lower = line.lower()
        if lower.startswith("email:"):
            result["vendor_email"] = line[6:].strip()
        elif lower.startswith("phone:"):
            result["vendor_phone"] = line[6:].strip()
        elif lower.startswith("fax:"):
            result["vendor_fax"] = line[4:].strip()
        elif not id_seen:
            # Lines before the ID are noise (section header text).
            continue
        else:
            address_lines.append(line)

    # First remaining line after the ID is the vendor name; rest is address.
    if address_lines:
        result["vendor_name"] = address_lines[0]
    if len(address_lines) > 1:
        result["vendor_address"] = ", ".join(address_lines[1:])

    # If email/phone weren't embedded in the vendor td, look for them in
    # adjacent labeled <td> pairs (some page layouts use this format).
    for td in soup.find_all("td"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        sib = td.find_next_sibling("td")
        if not sib:
            continue
        val = sib.get_text(separator=" ", strip=True)
        if not val:
            continue
        if label in ("email:", "vendor email:") and not result["vendor_email"]:
            result["vendor_email"] = val
        elif label in ("phone:", "vendor phone:") and not result["vendor_phone"]:
            result["vendor_phone"] = val
        elif label in ("fax:", "vendor fax:") and not result["vendor_fax"]:
            result["vendor_fax"] = val

    return result


def extract_mbpo_distributors(soup: BeautifulSoup) -> list[dict]:
    """Parse the Vendor Distributor List table.

    COMMBUYS renders this section as:
        <tr><td class="sectionHeader-02">Master Blanket Vendor Distributor List</td></tr>
        <tr><td ...><table>  ← nested table with header + data rows
            <tr>Vendor ID | Vendor Name | Preferred Delivery Method | Status</tr>
            <tr>data rows...</tr>
        </table></td></tr>

    We navigate via the sectionHeader-02 td label → parent <tr> →
    next sibling <tr> → nested <table> inside it.

    Returns a list of dicts with keys: vendor_id, vendor_name,
    delivery_method, vendor_status.
    """
    distributors: list[dict] = []

    # Step 1: Find the sectionHeader-02 <td> whose own text is the distributor
    # section label. We restrict to class="sectionHeader-02" to avoid matching
    # outer wrapper <td> elements whose get_text() would return the entire page.
    section_td = None
    for td in soup.find_all("td", class_="sectionHeader-02"):
        if "vendor distributor" in normalize_label(td.get_text(strip=True)):
            section_td = td
            break

    if not section_td:
        return distributors

    # Step 2: Navigate to the <tr> containing the section header.
    section_tr = section_td.find_parent("tr")
    if not section_tr:
        return distributors

    # Step 3: The very next sibling <tr> contains the nested distributor table.
    content_tr = section_tr.find_next_sibling("tr")
    if not content_tr:
        return distributors

    dist_table = content_tr.find("table")
    if not dist_table:
        return distributors

    all_rows = dist_table.find_all("tr")
    if not all_rows:
        return distributors

    # Step 4: First row is the column header row; map column index → field name.
    header_row = all_rows[0]
    col_headers = [
        normalize_label(td.get_text(strip=True))
        for td in header_row.find_all(["td", "th"])
    ]
    col_map: dict[int, str] = {}
    for i, h in enumerate(col_headers):
        if "vendor id" in h:
            col_map[i] = "vendor_id"
        elif "vendor name" in h:
            col_map[i] = "vendor_name"
        elif "delivery" in h:
            col_map[i] = "delivery_method"
        elif "status" in h:
            col_map[i] = "vendor_status"

    # Step 5: Parse each data row.
    for tr in all_rows[1:]:
        cells = tr.find_all(["td", "th"])
        if not cells:
            continue
        row: dict = {
            "vendor_id": "", "vendor_name": "",
            "delivery_method": "", "vendor_status": "",
        }
        for i, td in enumerate(cells):
            field = col_map.get(i)
            if not field:
                continue
            if field == "vendor_id":
                # Prefer the JS link argument over plain text.
                for a in td.find_all("a", href=True):
                    m = re.search(r"viewExternalVendorProfile\('?(\w+)'?\)", a["href"])
                    if m:
                        row["vendor_id"] = m.group(1)
                        break
                if not row["vendor_id"]:
                    row["vendor_id"] = td.get_text(strip=True)
            else:
                row[field] = td.get_text(separator=" ", strip=True)

        # Only keep rows that have at least a vendor ID or name — skip blank
        # rows that appear when the table has a footer spacer row.
        if row["vendor_id"] or row["vendor_name"]:
            distributors.append(row)

    return distributors


def extract_mbpo_items(soup: BeautifulSoup) -> dict:
    """Extract item information: UNSPSC codes, and linked bid/quote numbers.

    MBPO items contain:
    - UNSPSC code(s) in a <u> tag (same pattern as bid items)
    - Bid # / Bid Item # as a link: bidDetail.sda?docId=BD-...
    - Quote # / Quote Item # as a link: vquoteSummary.sda?...docId=QT-...

    Some MBPOs have multiple line items. We collect all values and join
    them with "; " so the CSV stays one row per MBPO.
    """
    result = {
        "unspsc_codes":         "",
        "linked_bid_numbers":   "",
        "linked_quote_numbers": "",
    }

    unspsc_set:  list[str] = []
    bid_numbers: list[str] = []
    qt_numbers:  list[str] = []

    # UNSPSC codes are rendered inside <u> tags inside tableText-01 cells,
    # same as in the bid scraper.
    for td in soup.find_all("td", class_="tableText-01"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        if "u n s p s c" in label or "unspsc" in label:
            sib = td.find_next_sibling("td")
            if sib:
                codes = [u.get_text(strip=True) for u in sib.find_all("u")]
                for code in codes:
                    if code and code not in unspsc_set:
                        unspsc_set.append(code)

    # COMMBUYS renders linked bid and quote numbers in two ways depending on
    # page layout — either as link text (BD-20-... / QT-...) or embedded in
    # href docId params. We check both patterns to be safe.

    # Pattern A: link text that starts with BD- or QT-
    for a in soup.find_all("a"):
        text = a.get_text(strip=True)
        if re.match(r'^BD-[\w-]+$', text) and text not in bid_numbers:
            bid_numbers.append(text)
        elif re.match(r'^QT-[\w-]+$', text) and text not in qt_numbers:
            qt_numbers.append(text)

    # Pattern B: href contains docId=BD-... or docId=QT-...
    for a in soup.find_all("a", href=True):
        href = a["href"]
        m = re.search(r"docId=(BD-[^&'\"]+)", href)
        if m and m.group(1) not in bid_numbers:
            bid_numbers.append(m.group(1))
        m = re.search(r"docId=(QT-[^&'\"]+)", href)
        if m and m.group(1) not in qt_numbers:
            qt_numbers.append(m.group(1))

    # Pattern C: labeled td pair — "Bid # / Bid Item #:" with value in sibling td
    # or embedded BD-/QT- numbers anywhere in the page's td text.
    for td in soup.find_all("td"):
        raw = td.get_text(separator=" ", strip=True)
        # Pull any BD-/QT- IDs embedded in td content (covers "BD-xx-xxx / 1" format)
        for m in re.finditer(r'\b(BD-[\w-]+)', raw):
            bid_no = m.group(1).rstrip("-")
            if bid_no not in bid_numbers:
                bid_numbers.append(bid_no)
        for m in re.finditer(r'\b(QT-[\w-]+)', raw):
            qt_no = m.group(1).rstrip("-")
            if qt_no not in qt_numbers:
                qt_numbers.append(qt_no)

    result["unspsc_codes"]         = "; ".join(unspsc_set)
    result["linked_bid_numbers"]   = "; ".join(bid_numbers)
    result["linked_quote_numbers"] = "; ".join(qt_numbers)
    return result


def extract_mbpo_attachments(soup: BeautifulSoup) -> dict:
    """Extract agency and vendor attachment names and file IDs.

    MBPO pages have two attachment sections:
    - Agency Attachments: uploaded by the purchasing agency (RFRs, price lists)
    - Vendor Attachments: uploaded by the vendor (proposals, certifications)

    Both use the same downloadFile('ID') JavaScript pattern as bid attachments.
    We capture names and IDs only — no downloads in Phase 0.

    Returns a dict with four keys: agency_attachments, agency_attachment_ids,
    vendor_attachments, vendor_attachment_ids (all semicolon-separated strings).
    """
    result = {
        "agency_attachments":    "",
        "agency_attachment_ids": "",
        "vendor_attachments":    "",
        "vendor_attachment_ids": "",
    }

    # Find attachment section labels. COMMBUYS renders them as labeled td pairs,
    # where the label td says "Agency Attachments:" and the sibling td holds links.
    for td in soup.find_all("td"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        sib = td.find_next_sibling("td")
        if not sib:
            continue

        is_agency = "agency attachment" in label
        is_vendor = (not is_agency) and "vendor attachment" in label

        if not (is_agency or is_vendor):
            continue

        names: list[str] = []
        ids:   list[str] = []

        for a in sib.find_all("a", href=True):
            m = re.search(r"downloadFile\('?(\d+)'?\)", a["href"])
            if m:
                ids.append(m.group(1))
                names.append(a.get_text(strip=True))

        # Also look for onclick-based download links (alternate rendering).
        for a in sib.find_all("a", onclick=True):
            m = re.search(r"downloadFile\('?(\d+)'?\)", a["onclick"])
            if m and m.group(1) not in ids:
                ids.append(m.group(1))
                names.append(a.get_text(strip=True))

        if is_agency:
            result["agency_attachments"]    = "; ".join(names)
            result["agency_attachment_ids"] = "; ".join(ids)
        else:
            result["vendor_attachments"]    = "; ".join(names)
            result["vendor_attachment_ids"] = "; ".join(ids)

    return result


def derive_swc_contract_number(description: str) -> str:
    """Extract the SWC contract number from the start of the description.

    OSD MBPO descriptions typically begin with the contract number:
        "PRF73 - Cyber and Data Security..."
        "ITS87 IT Staff Augmentation"
        "FAC120 Landscaping, Snow Removal..."

    Pattern: 2–4 uppercase letters followed by 1–4 digits.
    ~65 of 1,944 MBPOs don't match (agency-specific contracts with custom names).
    Those are left blank intentionally — forcing a value would be misleading.
    """
    m = re.match(r'^([A-Z]{2,4}\d{1,4})', description.strip())
    return m.group(1) if m else ""


def scrape_mbpo(po_id: str) -> dict | None:
    """Fetch and parse one MBPO detail page. Returns a result dict or None on failure.

    The returned dict contains all MBPO_CSV_COLUMNS plus '_distributor_rows',
    a list of vendor-distributor dicts for commbuys_mbpo_vendors.csv.
    """
    url = MBPO_URL.format(po_id=po_id)
    try:
        resp = get_with_retry(url, timeout=30)
    except Exception as exc:
        print(f"        ERROR fetching {po_id}: {exc}")
        return None

    if resp.status_code != 200:
        print(f"        ERROR: HTTP {resp.status_code} for {po_id}")
        return None

    # Guard against COMMBUYS returning a login/error page instead of the PO.
    if "poSummary" not in resp.url and "No record" in resp.text:
        print(f"        WARN: COMMBUYS returned no record for {po_id}")
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    # ── Extract all field groups ───────────────────────────────────────────
    result: dict = {}
    result["po_number"] = po_id   # primary key

    header = extract_mbpo_header_fields(soup)
    result.update(header)

    vendor = extract_mbpo_vendor(soup)
    result.update(vendor)

    items = extract_mbpo_items(soup)
    result.update(items)

    attachments = extract_mbpo_attachments(soup)
    result.update(attachments)

    # Derived fields
    result["swc_contract_number"] = derive_swc_contract_number(
        result.get("description", "")
    )
    result["scraped_at"] = datetime.now(timezone.utc).isoformat()

    # Distributor list (stored separately, also used for count)
    distributors = extract_mbpo_distributors(soup)
    result["distributor_count"] = str(len(distributors))
    result["_distributor_rows"] = distributors

    return result


# ---------------------------------------------------------------------------
# Skip-known logic
# ---------------------------------------------------------------------------

def load_existing_po_numbers(csv_path: str) -> set[str]:
    """Return the set of PO numbers already recorded in the MBPO CSV.

    Used by --skip-known to avoid re-scraping POs from prior runs.
    Returns an empty set if the file does not exist yet.
    """
    if not os.path.exists(csv_path):
        return set()
    with open(csv_path, newline="", encoding="utf-8") as f:
        return {row["po_number"] for row in csv.DictReader(f) if row.get("po_number")}


# ---------------------------------------------------------------------------
# xlsx feed reader (Phase 1)
# ---------------------------------------------------------------------------

def read_xlsx_feed(path: str) -> list[tuple[str, str, str]]:
    """Read PO IDs, descriptions, and spending data from a COMMBUYS blanket export xlsx.

    The blanket export is downloaded from COMMBUYS and contains one row per active
    MBPO. Expected column layout (0-based index, confirmed against blanketResults_swc.xlsx):
        0: Blanket #              — PO ID (e.g., PO-26-1080-OSD03-SRC3-38775)
        2: Description            — contract name (e.g., "HSP45 - Laboratory Supplies...")
        5: Dollars Spent to Date  — numeric spending amount (may be 0.0 or None)

    Returns a list of (po_id, description, dollars_spent) tuples in spreadsheet order.
    Rows with empty Blanket # are skipped. The header row (row 0) is always skipped.
    """
    try:
        import openpyxl
    except ImportError:
        print(
            "ERROR: openpyxl is required for --xlsx-feed. "
            "Install with: pip3 install openpyxl",
            file=sys.stderr,
        )
        sys.exit(1)

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    results: list[tuple[str, str, str]] = []

    for row_idx, row in enumerate(ws.iter_rows(values_only=True)):
        if row_idx == 0:
            continue  # skip header row

        po_id = str(row[0]).strip() if row[0] else ""
        if not po_id or po_id.lower() == "none":
            continue

        description = str(row[2]).strip() if row[2] else ""

        # Dollars Spent is stored as a float in the xlsx (e.g., 10500.0).
        # Convert to a human-readable dollar string; leave blank when zero/absent
        # so the CSV stays consistent with the "detail page returned nothing" case.
        raw_spent = row[5]
        if raw_spent is None or raw_spent == "" or raw_spent == 0 or raw_spent == 0.0:
            dollars_spent = ""
        else:
            try:
                val = float(raw_spent)
                dollars_spent = (
                    f"${int(val):,}" if val == int(val) else f"${val:,.2f}"
                )
            except (ValueError, TypeError):
                dollars_spent = str(raw_spent).strip()

        results.append((po_id, description, dollars_spent))

    wb.close()
    return results


def list_contracts(xlsx_rows: list[tuple[str, str, str]], xlsx_path: str) -> None:
    """Print a sorted summary of SWC contract numbers in the xlsx feed.

    Groups MBPOs by the contract number prefix in their description and prints
    a count table sorted by MBPO count descending. Also shows a rough time estimate
    for scraping each contract at the configured delay.

    This lets the user choose which contract to start with and estimate run time
    before committing to a 10–30 minute scrape.
    """
    from collections import Counter

    counts: Counter = Counter()
    first_desc: dict[str, str] = {}

    for po_id, description, _ in xlsx_rows:
        contract = derive_swc_contract_number(description)
        key = contract if contract else "(no prefix)"
        counts[key] += 1
        if key not in first_desc:
            first_desc[key] = description

    # Sort by count descending, then alphabetically within equal counts.
    sorted_contracts = sorted(counts.items(), key=lambda x: (-x[1], x[0]))

    total = sum(counts.values())
    n_contracts = sum(1 for k in counts if k != "(no prefix)")

    print(f"\nSWC contracts in {xlsx_path}:\n")
    print(f"  {'Contract':<10}  {'MBPOs':>5}  {'Est. time':>9}  Description")
    print(f"  {'─'*9}  {'─'*5}  {'─'*9}  {'─'*55}")

    for contract, count in sorted_contracts:
        desc = first_desc.get(contract, "")[:55]
        secs = count * DELAY_BETWEEN_POS
        est_str = f"~{secs // 60}m{secs % 60:02d}s"
        print(f"  {contract:<10}  {count:>5}  {est_str:>9}  {desc}")

    print()
    total_secs = total * DELAY_BETWEEN_POS
    print(
        f"  Total: {total:,} MBPOs across {n_contracts} contract numbers\n"
        f"  Full scrape estimate: ~{total_secs // 3600}h "
        f"{(total_secs % 3600) // 60}m at {DELAY_BETWEEN_POS}s/request\n"
    )


# ---------------------------------------------------------------------------
# CSV output
# ---------------------------------------------------------------------------

def write_mbpo_csv(rows: list[dict], append: bool = False) -> None:
    """Write (or append) MBPO rows to commbuys_mbpo.csv.

    Uses extrasaction='ignore' so that the _distributor_rows internal key
    and any unexpected fields never cause a write error.
    """
    existing: list[dict] = []
    if append and os.path.exists(MBPO_CSV):
        with open(MBPO_CSV, newline="", encoding="utf-8") as f:
            existing = list(csv.DictReader(f))

    combined = existing + rows
    Path(MBPO_CSV).parent.mkdir(parents=True, exist_ok=True)
    with open(MBPO_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=MBPO_CSV_COLUMNS, extrasaction="ignore"
        )
        writer.writeheader()
        writer.writerows(combined)
    print(f"  MBPO CSV:     {os.path.abspath(MBPO_CSV)}  ({len(combined)} total rows)")


def write_vendors_csv(rows: list[dict], append: bool = False) -> None:
    """Write (or append) vendor-distributor rows to commbuys_mbpo_vendors.csv."""
    existing: list[dict] = []
    if append and os.path.exists(VENDORS_CSV):
        with open(VENDORS_CSV, newline="", encoding="utf-8") as f:
            existing = list(csv.DictReader(f))

    combined = existing + rows
    if not combined:
        return

    Path(VENDORS_CSV).parent.mkdir(parents=True, exist_ok=True)
    with open(VENDORS_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=VENDORS_CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(combined)
    print(f"  Vendors CSV:  {os.path.abspath(VENDORS_CSV)}  ({len(combined)} total rows)")


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------

_HTML_PAGE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>COMMBUYS MBPO Results</title>
<style>
  body  {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
           font-size: 13px; margin: 32px; color: #222; background: #f5f5f5; }}
  h1   {{ color: #1a4480; margin-bottom: 4px; }}
  h2   {{ color: #1a4480; margin-top: 36px; border-bottom: 2px solid #1a4480;
          padding-bottom: 4px; font-size: 16px; }}
  h3   {{ color: #1a4480; font-size: 14px; margin: 6px 0 10px 0; }}
  .meta {{ color: #666; font-size: 12px; margin-bottom: 24px; }}
  .card {{ background: white; border-radius: 6px; padding: 20px 24px;
           margin-bottom: 20px; box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
  .section-label {{ font-size: 11px; font-weight: 700; text-transform: uppercase;
                    letter-spacing: .06em; color: #1a4480; margin: 14px 0 6px 0; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
           gap: 4px 24px; }}
  .field {{ display: flex; flex-direction: column; padding: 4px 0;
            border-bottom: 1px solid #f0f0f0; }}
  .field-label {{ font-size: 11px; color: #888; font-weight: 600;
                  text-transform: uppercase; letter-spacing: .04em; }}
  .field-value {{ color: #222; }}
  .field-value.missing {{ color: #bbb; font-style: italic; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 10px;
            font-size: 11px; font-weight: 700; margin-right: 4px; }}
  .green  {{ background: #d4edda; color: #155724; }}
  .blue   {{ background: #cce5ff; color: #004085; }}
  .gray   {{ background: #e2e3e5; color: #383d41; }}
  .orange {{ background: #fff3cd; color: #856404; }}
  .red    {{ background: #f8d7da; color: #721c24; }}
  table.summary {{ border-collapse: collapse; width: 100%; background: white;
                   box-shadow: 0 1px 3px rgba(0,0,0,.12); border-radius: 6px;
                   overflow: hidden; margin-bottom: 8px; }}
  table.summary th {{ background: #1a4480; color: white; padding: 9px 12px;
                      text-align: left; font-size: 12px; }}
  table.summary td {{ padding: 7px 12px; border-bottom: 1px solid #eee; font-size: 12px; }}
  table.summary tr:last-child td {{ border-bottom: none; }}
  table.summary tr:hover td {{ background: #f0f4ff; }}
  table.dist {{ border-collapse: collapse; width: 100%; font-size: 12px; margin-top: 6px; }}
  table.dist th {{ background: #eef1f5; padding: 5px 10px; text-align: left;
                   font-size: 11px; font-weight: 700; text-transform: uppercase; }}
  table.dist td {{ padding: 4px 10px; border-bottom: 1px solid #f0f0f0; }}
</style>
</head>
<body>
<h1>COMMBUYS MBPO Scrape Results</h1>
<div class="meta">Run: {run_at} &nbsp;|&nbsp; {total} MBPOs &nbsp;|&nbsp; {total_vendors} vendor-distributor entries</div>

<h2>Summary</h2>
<table class="summary">
<thead><tr>
  <th>#</th><th>PO Number</th><th>SWC #</th><th>Description</th>
  <th>Vendor</th><th>Status</th><th>End Date</th>
  <th>Spent</th><th>Attachments</th><th>Distributors</th>
</tr></thead>
<tbody>{summary_rows}</tbody>
</table>

<h2>MBPO Details</h2>
{detail_cards}
</body></html>"""


def _field_html(label: str, value: str) -> str:
    """Render one field div for the detail card grid."""
    css = "field-value" if value else "field-value missing"
    display = escape(value) if value else "—"
    return (
        f'<div class="field">'
        f'<span class="field-label">{escape(label)}</span>'
        f'<span class="{css}">{display}</span>'
        f'</div>'
    )


def build_html(mbpo_rows: list[dict], run_at: str) -> str:
    """Build the full HTML report from scraped MBPO rows."""
    total_vendors = sum(
        len(r.get("_distributor_rows", [])) for r in mbpo_rows
    )

    summary_html: list[str] = []
    detail_html:  list[str] = []

    for i, r in enumerate(mbpo_rows, 1):
        po_id    = r.get("po_number", "")
        status   = r.get("status", "")
        swc      = r.get("swc_contract_number", "")
        spent    = r.get("dollars_spent", "")
        end_date = r.get("end_date", "")
        vendor   = r.get("vendor_name", "")
        n_agency = len([x for x in r.get("agency_attachment_ids","").split(";") if x.strip()])
        n_vendor = len([x for x in r.get("vendor_attachment_ids","").split(";") if x.strip()])
        n_dist   = int(r.get("distributor_count", 0) or 0)

        # Color-code status badge
        if "sent" in status.lower() or "active" in status.lower():
            status_badge = f'<span class="badge green">{escape(status)}</span>'
        elif status:
            status_badge = f'<span class="badge gray">{escape(status)}</span>'
        else:
            status_badge = "—"

        # Attachment count display
        attach_parts = []
        if n_agency:
            attach_parts.append(f'<span class="badge blue">{n_agency} agency</span>')
        if n_vendor:
            attach_parts.append(f'<span class="badge orange">{n_vendor} vendor</span>')
        attach_cell = " ".join(attach_parts) if attach_parts else "—"

        summary_html.append(
            f'<tr>'
            f'<td>{i}</td>'
            f'<td><a href="#{escape(po_id)}"><code>{escape(po_id)}</code></a></td>'
            f'<td>{escape(swc)}</td>'
            f'<td>{escape(r.get("description","")[:60])}</td>'
            f'<td>{escape(vendor[:35])}</td>'
            f'<td>{status_badge}</td>'
            f'<td>{escape(end_date)}</td>'
            f'<td>{escape(spent)}</td>'
            f'<td>{attach_cell}</td>'
            f'<td>{"<span class=\"badge blue\">" + str(n_dist) + "</span>" if n_dist else "—"}</td>'
            f'</tr>'
        )

        # ── Detail card ───────────────────────────────────────────────────
        desc     = r.get("description", po_id)
        org_short = r.get("organization", "")[:50]

        # Header section fields
        header_fields_display = [
            ("status",              "Status"),
            ("purchaser",           "Purchaser"),
            ("fiscal_year",         "Fiscal Year"),
            ("po_type",             "PO Type"),
            ("organization",        "Organization"),
            ("department",          "Department"),
            ("type_code",           "Type Code"),
            ("alternate_id",        "Alternate ID"),
            ("entered_date",        "Entered Date"),
            ("release_type",        "Release Type"),
            ("actual_cost",         "Actual Cost"),
            ("receipt_method",      "Receipt Method"),
            ("discount_pct",        "Discount %"),
            ("contact_instructions","Contact Instructions"),
        ]
        header_grid = "".join(
            _field_html(lbl, r.get(key, ""))
            for key, lbl in header_fields_display
        )

        # Vendor section fields
        vendor_fields_display = [
            ("vendor_id",      "Vendor ID"),
            ("vendor_name",    "Vendor Name"),
            ("vendor_address", "Address"),
            ("vendor_email",   "Email"),
            ("vendor_phone",   "Phone"),
            ("vendor_fax",     "FAX"),
            ("payment_terms",  "Payment Terms"),
            ("shipping_terms", "Shipping Terms"),
        ]
        vendor_grid = "".join(
            _field_html(lbl, r.get(key, ""))
            for key, lbl in vendor_fields_display
        )

        # Blanket controls fields
        controls_fields_display = [
            ("begin_date",             "Begin Date"),
            ("end_date",               "End Date"),
            ("cooperative_purchasing", "Co-op Purchasing"),
            ("dollar_limit",           "Dollar Limit"),
            ("dollars_spent",          "Dollars Spent"),
            ("min_order_amount",       "Min Order"),
        ]
        controls_grid = "".join(
            _field_html(lbl, r.get(key, ""))
            for key, lbl in controls_fields_display
        )

        # Item linkage
        item_fields_display = [
            ("swc_contract_number",  "SWC Contract #"),
            ("unspsc_codes",         "UNSPSC Codes"),
            ("linked_bid_numbers",   "Linked Bid #"),
            ("linked_quote_numbers", "Linked Quote #"),
        ]
        item_grid = "".join(
            _field_html(lbl, r.get(key, ""))
            for key, lbl in item_fields_display
        )

        # Attachments
        attach_html = ""
        for section, name_key, _ in [
            ("Agency Attachments", "agency_attachments", "agency_attachment_ids"),
            ("Vendor Attachments", "vendor_attachments", "vendor_attachment_ids"),
        ]:
            names = r.get(name_key, "")
            if names:
                items_html = "".join(
                    f"<li>{escape(n.strip())}</li>"
                    for n in names.split(";") if n.strip()
                )
                attach_html += (
                    f'<div class="section-label">{section}</div>'
                    f'<ul class="attach-list">{items_html}</ul>'
                )

        # Distributor table
        dist_rows = r.get("_distributor_rows", [])
        if dist_rows:
            dist_trs = "".join(
                f'<tr>'
                f'<td><code>{escape(d.get("vendor_id",""))}</code></td>'
                f'<td>{escape(d.get("vendor_name",""))}</td>'
                f'<td>{escape(d.get("delivery_method",""))}</td>'
                f'<td>{escape(d.get("vendor_status",""))}</td>'
                f'</tr>'
                for d in dist_rows
            )
            dist_html = (
                '<div class="section-label">Vendor Distributors</div>'
                '<table class="dist">'
                '<thead><tr><th>Vendor ID</th><th>Name</th>'
                '<th>Delivery Method</th><th>Status</th></tr></thead>'
                f'<tbody>{dist_trs}</tbody></table>'
            )
        else:
            dist_html = ""

        detail_html.append(
            f'<div class="card" id="{escape(po_id)}">'
            f'<h3>{escape(desc)}</h3>'
            f'<div style="color:#666;font-size:12px;margin-bottom:12px">'
            f'{escape(po_id)} &nbsp;|&nbsp; {escape(org_short)}'
            f'</div>'
            f'<div class="section-label">Header Information</div>'
            f'<div class="grid">{header_grid}</div>'
            f'<div class="section-label">Primary Vendor</div>'
            f'<div class="grid">{vendor_grid}</div>'
            f'<div class="section-label">Blanket Controls</div>'
            f'<div class="grid">{controls_grid}</div>'
            f'<div class="section-label">Contract Linkage</div>'
            f'<div class="grid">{item_grid}</div>'
            f'{attach_html}'
            f'{dist_html}'
            f'</div>'
        )

    return _HTML_PAGE.format(
        run_at        = escape(run_at),
        total         = len(mbpo_rows),
        total_vendors = total_vendors,
        summary_rows  = "\n".join(summary_html),
        detail_cards  = "\n".join(detail_html),
    )


def write_html(mbpo_rows: list[dict], run_at: str) -> None:
    """Write the HTML report to HTML_OUTPUT."""
    Path(HTML_OUTPUT).parent.mkdir(parents=True, exist_ok=True)
    html = build_html(mbpo_rows, run_at)
    Path(HTML_OUTPUT).write_text(html, encoding="utf-8")
    print(f"  HTML report:  {os.path.abspath(HTML_OUTPUT)}")


# ---------------------------------------------------------------------------
# Main scrape loop
# ---------------------------------------------------------------------------

def run_scrape(
    po_ids: list[str],
    append: bool = False,
    xlsx_spending: dict[str, str] | None = None,
) -> None:
    """Scrape all PO IDs and write outputs.

    Iterates the list, fetches each MBPO page, extracts data, and logs
    progress to the console. Failures are logged but never abort the run —
    every other MBPO continues regardless.

    Args:
        po_ids:        List of PO IDs to scrape.
        append:        If True, append rows to existing CSVs instead of overwriting.
        xlsx_spending: Optional dict mapping po_id → dollars_spent string read from
                       the blanket export xlsx. When provided, this value is written
                       to the dollars_spent column for each MBPO (since the COMMBUYS
                       detail page does not expose spending totals publicly).
    """
    run_at    = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total     = len(po_ids)
    succeeded = 0
    failed    = 0
    skipped   = 0

    mbpo_rows:   list[dict] = []
    vendor_rows: list[dict] = []

    spending_src = xlsx_spending or {}

    print()
    print("=" * 60)
    print("  COMMBUYS MBPO Scraper — Phase 1")
    print("=" * 60)
    print(f"  POs to scrape:   {total}")
    print(f"  Append mode:     {append}")
    print(f"  Spending source: {'xlsx export' if spending_src else 'detail page only'}")
    print(f"  Output dir:      {os.path.abspath('data/')}")
    print()

    for idx, po_id in enumerate(po_ids, 1):
        po_id = po_id.strip()
        if not po_id:
            continue

        # Time remaining estimate: (remaining items × delay). Actual request time
        # varies but this gives a useful lower-bound estimate for long runs.
        remaining_secs = (total - idx) * DELAY_BETWEEN_POS
        eta = f"~{remaining_secs // 60}:{remaining_secs % 60:02d} remaining"
        print(f"[{idx}/{total}] {po_id}  ({eta})")

        result = scrape_mbpo(po_id)

        if result is None:
            failed += 1
            print(f"       ✗ Failed\n")
            continue

        # ── Inject xlsx spending data ──────────────────────────────────────
        # COMMBUYS does not expose dollars_spent on public MBPO pages.
        # When the blanket export xlsx is provided, we use its spending column
        # as the authoritative source and tag it so the origin is traceable.
        if po_id in spending_src and spending_src[po_id]:
            result["dollars_spent"] = spending_src[po_id]
            result["dollars_spent_source"] = "export"
        elif result.get("dollars_spent"):
            result["dollars_spent_source"] = "detail_page"
        else:
            result["dollars_spent_source"] = ""

        # ── Console progress line ─────────────────────────────────────────
        desc     = result.get("description", "")[:55]
        n_fields = sum(
            1 for col in MBPO_CSV_COLUMNS[1:]   # skip po_number
            if result.get(col, "") not in ("", "0")
        )
        n_agency = len([x for x in result.get("agency_attachment_ids","").split(";") if x.strip()])
        n_vendor_attach = len([x for x in result.get("vendor_attachment_ids","").split(";") if x.strip()])
        n_dist   = int(result.get("distributor_count", 0) or 0)

        print(f"       {desc}")
        print(
            f"       {n_fields} fields  |  "
            f"{n_agency} agency attach  |  "
            f"{n_vendor_attach} vendor attach  |  "
            f"{n_dist} distributor(s)"
        )
        if result.get("swc_contract_number"):
            spent_str = result.get("dollars_spent", "")
            src_str   = f" [{result.get('dollars_spent_source','')}]" if spent_str else ""
            print(f"       SWC: {result['swc_contract_number']}  |  "
                  f"End: {result.get('end_date','')}  |  "
                  f"Spent: {spent_str}{src_str}")
        print()

        succeeded += 1
        mbpo_rows.append(result)

        # Expand distributor rows with their parent PO number
        for d in result.get("_distributor_rows", []):
            vendor_rows.append({"po_number": po_id, **d})

        # Delay between requests — COMMBUYS rate-limits aggressive scrapers.
        if idx < total:
            time.sleep(DELAY_BETWEEN_POS)

    # ── Write outputs ─────────────────────────────────────────────────────
    print("=" * 60)
    print("  Writing output files...")
    print("=" * 60)

    if mbpo_rows:
        write_mbpo_csv(mbpo_rows, append=append)
        write_vendors_csv(vendor_rows, append=append)
        write_html(mbpo_rows, run_at)
    else:
        print("  No results to write.")

    # ── Final summary ─────────────────────────────────────────────────────
    print()
    print("=" * 60)
    print("  SUMMARY")
    print("=" * 60)
    print(f"  Attempted:   {total}")
    print(f"  ✓ Success:   {succeeded}")
    print(f"  ✗ Failed:    {failed}")
    if skipped:
        print(f"  ↷ Skipped:   {skipped}")

    if mbpo_rows:
        # Quick field-capture stats across all results
        all_spent = [
            r.get("dollars_spent", "") for r in mbpo_rows
            if r.get("dollars_spent", "")
        ]
        active = sum(
            1 for r in mbpo_rows
            if "sent" in r.get("status","").lower()
            or "active" in r.get("status","").lower()
        )
        total_agency = sum(
            len([x for x in r.get("agency_attachment_ids","").split(";") if x.strip()])
            for r in mbpo_rows
        )
        total_vendor_a = sum(
            len([x for x in r.get("vendor_attachment_ids","").split(";") if x.strip()])
            for r in mbpo_rows
        )
        print()
        print(f"  Active MBPOs:            {active}")
        print(f"  With spending data:      {len(all_spent)}")
        print(f"  Total agency attachments:{total_agency}")
        print(f"  Total vendor attachments:{total_vendor_a}")
        print(f"  Total vendor-dist rows:  {len(vendor_rows)}")
    print()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Scrape COMMBUYS Master Blanket Purchase Order (MBPO) detail pages "
            "and export structured statewide contract data to CSV and HTML."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--pos", nargs="+", metavar="PO_ID",
        help=(
            "One or more PO IDs to scrape "
            "(e.g. PO-20-1080-OSD03-SRC02-19394). "
            f"If omitted, reads from {POS_FILE}."
        ),
    )
    parser.add_argument(
        "--po-file", metavar="FILE", default=POS_FILE,
        help=f"Path to a text file of PO IDs, one per line (default: {POS_FILE}).",
    )
    parser.add_argument(
        "--skip-known", nargs="?", const=MBPO_CSV, metavar="CSV",
        help=(
            "Skip PO IDs already present in the MBPO CSV. "
            "Useful for incremental runs that add new MBPOs without re-scraping "
            f"existing ones. Defaults to checking {MBPO_CSV}."
        ),
    )
    parser.add_argument(
        "--append", action="store_true",
        help=(
            "Append new rows to existing CSV files instead of overwriting them. "
            "Use together with --skip-known for safe incremental runs."
        ),
    )
    parser.add_argument(
        "--xlsx-feed", metavar="FILE",
        help=(
            "Path to a COMMBUYS blanket export xlsx file "
            "(e.g., source/blanketResults_swc.xlsx). "
            "Reads all PO IDs from the Blanket # column and optionally "
            "merges Dollars Spent to Date into the output CSV. "
            "Use with --contract to filter by SWC contract number."
        ),
    )
    parser.add_argument(
        "--contract", nargs="+", metavar="CONTRACT",
        help=(
            "Filter to MBPOs matching one or more SWC contract numbers "
            "(e.g., --contract ITS60 or --contract ITS60 ITS75 ITS77). "
            "Requires --xlsx-feed (contract numbers are derived from the "
            "description column in the xlsx, not from the PO ID itself)."
        ),
    )
    parser.add_argument(
        "--list-contracts", action="store_true",
        help=(
            "Print a summary of SWC contract numbers and MBPO counts from "
            "the xlsx feed, then exit. Requires --xlsx-feed."
        ),
    )
    parser.add_argument(
        "--no-download", action="store_true",
        help=(
            "Skip file downloads (accepted for forward-compatibility; "
            "Phase 0/1 never downloads files regardless of this flag)."
        ),
    )
    args = parser.parse_args()

    # ── Validate flag combinations ────────────────────────────────────────
    if args.list_contracts and not args.xlsx_feed:
        print("ERROR: --list-contracts requires --xlsx-feed.", file=sys.stderr)
        sys.exit(1)
    if args.contract and not args.xlsx_feed:
        print(
            "ERROR: --contract requires --xlsx-feed. "
            "Contract numbers are matched against the Description column "
            "in the xlsx export, which plain text PO files don't contain.",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── Build PO ID list and spending lookup ─────────────────────────────
    xlsx_spending: dict[str, str] = {}

    if args.pos:
        # Explicit PO IDs always take precedence.
        po_ids = args.pos

    elif args.xlsx_feed:
        # Read the blanket export xlsx.
        if not os.path.exists(args.xlsx_feed):
            print(f"ERROR: xlsx feed not found: {args.xlsx_feed}", file=sys.stderr)
            sys.exit(1)

        xlsx_rows = read_xlsx_feed(args.xlsx_feed)

        # --list-contracts: print summary and exit without scraping.
        if args.list_contracts:
            list_contracts(xlsx_rows, args.xlsx_feed)
            sys.exit(0)

        # Build spending lookup for ALL rows (used regardless of --contract filter).
        xlsx_spending = {po: spent for po, _, spent in xlsx_rows}

        # Apply --contract filter: keep only rows whose description starts with
        # one of the requested contract numbers.
        if args.contract:
            contract_set = set(c.upper() for c in args.contract)
            filtered = [
                po for po, desc, _ in xlsx_rows
                if derive_swc_contract_number(desc) in contract_set
            ]
            po_ids = filtered
            print(
                f"  Contract filter: {', '.join(sorted(contract_set))} "
                f"→ {len(po_ids)} matching MBPOs"
            )
            if not po_ids:
                print(
                    f"  No MBPOs found for contract(s): {', '.join(sorted(contract_set))}.\n"
                    f"  Run with --list-contracts to see available contract numbers.",
                    file=sys.stderr,
                )
                sys.exit(1)
        else:
            po_ids = [po for po, _, _ in xlsx_rows]

    else:
        # Fall back to plain text PO file.
        po_file = args.po_file
        if not os.path.exists(po_file):
            print(f"ERROR: PO file not found: {po_file}", file=sys.stderr)
            print(
                f"Create {po_file} with one PO ID per line, or pass IDs via --pos "
                f"or --xlsx-feed.",
                file=sys.stderr,
            )
            sys.exit(1)
        with open(po_file, encoding="utf-8") as f:
            po_ids = [
                line.strip() for line in f
                if line.strip() and not line.startswith("#")
            ]

    if not po_ids:
        print("No PO IDs to scrape.", file=sys.stderr)
        sys.exit(1)

    # ── Apply skip-known filter ───────────────────────────────────────────
    if args.skip_known:
        known = load_existing_po_numbers(args.skip_known)
        original_count = len(po_ids)
        po_ids = [p for p in po_ids if p.strip() not in known]
        skipped = original_count - len(po_ids)
        if skipped:
            print(f"  Skipping {skipped} already-known PO(s) (found in {args.skip_known})")
        if not po_ids:
            print("  All POs already scraped. Nothing to do.")
            sys.exit(0)

    run_scrape(po_ids, append=args.append, xlsx_spending=xlsx_spending)


if __name__ == "__main__":
    main()
