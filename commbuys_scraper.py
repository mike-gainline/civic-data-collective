"""
COMMBUYS scraper — full field extraction + document download + quote scraping.

For each bid:
  - Fetches the bid detail page via plain HTTP GET
  - Extracts all visible fields (Header, Required Quote Attachments, Item Info)
  - Downloads bid file attachments to ./downloads/{bid_id}/bid/
  - If a Quotes tab exists, fetches submitted quotes, extracts quote metadata,
    and downloads any quote attachments to ./downloads/{bid_id}/quotes/{quote_id}/

Outputs:
  - commbuys.db            (SQLite — one row per bid in `bids` table, quotes in `quotes`)
  - commbuys_results.csv   (CSV — same data, for backwards compat; use --no-csv to skip)
  - commbuys_quotes.csv    (CSV — one row per quote)
  - commbuys_report.html   (formatted report, open in browser)

Usage:
    python3 commbuys_scraper.py
    python3 commbuys_scraper.py --bids BD-26-1076-OCDDE-OCD01-125186
    python3 commbuys_scraper.py --no-download              # skip file downloads
    python3 commbuys_scraper.py --no-quotes                # skip quotes tab
    python3 commbuys_scraper.py --bids $(python3 commbuys_discover.py) --append --skip-known
    python3 commbuys_scraper.py --skip-known               # skip bids already in commbuys.db
    python3 commbuys_scraper.py --no-csv                   # SQLite only, no CSV files
    python3 commbuys_scraper.py --db none                  # CSV only, no SQLite
"""

import argparse
import csv
import os
import re
import sqlite3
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

BIDS_FILE      = "tests/test_bids.txt"
CSV_OUTPUT     = "data/commbuys_results.csv"
QUOTES_CSV     = "data/commbuys_quotes.csv"
HTML_OUTPUT    = "data/commbuys_report.html"
DB_OUTPUT      = "data/commbuys.db"
DOWNLOADS_DIR  = Path("downloads")

DELAY_BETWEEN_BIDS   = 5   # seconds between bids
DELAY_BETWEEN_QUOTES = 2   # seconds between quote fetches

BASE_URL       = "https://www.commbuys.com"
BID_URL        = BASE_URL + "/bso/external/bidDetail.sda?docId={bid}&external=true&parentUrl=bid"
BID_DL_URL     = BASE_URL + "/bso/external/bidDetail.sda"
QUOTES_TAB_URL = BASE_URL + "/bso/external/bid/tabulation/quotes.sda?docId={bid}"
QUOTE_URL      = BASE_URL + "/bso/external/quote/vquoteSummary.sda?mode=initial&external=true&docId={quote_id}"
ATTACH_DETAIL  = BASE_URL + "/bso/external/document/attachments/attachmentFileDetail.sda"
ATTACH_DL_URL  = BASE_URL + "/bso/document/attachments/attachmentFileDetail.sda"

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

HEADER_FIELDS = [
    ("bid number:",             "bid_number",             "Bid Number"),
    ("description:",            "description",            "Description"),
    ("bid opening date:",       "bid_opening_date",       "Bid Opening Date"),
    ("purchaser:",              "purchaser",              "Purchaser"),
    ("organization:",           "organization",           "Organization"),
    ("department:",             "department",             "Department"),
    ("location:",               "location",               "Location"),
    ("fiscal year:",            "fiscal_year",            "Fiscal Year"),
    ("type code:",              "type_code",              "Type Code"),
    ("allow electronic quote:", "allow_electronic_quote", "Allow Electronic Quote"),
    ("alternate id:",           "alternate_id",           "Alternate Id"),
    ("required date:",          "required_date",          "Required Date"),
    ("available date:",         "available_date",         "Available Date"),
    ("info contact:",           "contact_email",          "Info Contact"),
    ("bid type:",               "bid_type",               "Bid Type"),
    ("informal bid flag:",      "informal_bid_flag",      "Informal Bid Flag"),
    ("purchase method:",        "purchase_method",        "Purchase Method"),
    ("pre bid conference:",     "pre_bid_conference",     "Pre Bid Conference"),
    ("bulletin desc:",          "bulletin_desc",          "Bulletin Desc"),
    ("ship-to address:",        "ship_to_address",        "Ship-to Address"),
    ("bill-to address:",        "bill_to_address",        "Bill-to Address"),
    ("print format:",           "print_format",           "Print Format"),
    ("sbpp",                    "sbpp_eligible",          "SBPP Eligible"),
]

ITEM_FIELDS = [
    "item_number", "item_description", "unspsc_code",
    "qty", "unit_cost", "uom", "total_cost",
    "manufacturer", "brand", "model", "make", "packaging",
]

QUOTE_FIELDS = [
    ("quote #:",          "quote_number",    "Quote #"),
    ("bid #:",            "bid_number",      "Bid #"),
    ("status:",           "status",          "Status"),
    ("organization:",     "organization",    "Organization"),
    ("description:",      "description",     "Description"),
    ("delivery days:",    "delivery_days",   "Delivery Days"),
    ("discount percent:", "discount_pct",    "Discount %"),
    ("bid flag:",         "bid_flag",        "Bid Flag"),
    ("alternate bid:",    "alternate_bid",   "Alternate Bid"),
    ("payment term:",     "payment_term",    "Payment Term"),
    ("promised date",     "promised_date",   "Promised Date"),
    ("info contact:",     "contact",         "Info Contact"),
    ("quote total",       "quote_total",     "Quote Total"),
    ("comment:",          "comment",         "Comment"),
    ("date last updated:","date_updated",    "Date Updated"),
    ("user last updated:","user_updated",    "Updated By"),
    ("user created:",     "user_created",    "Created By"),
]

CSV_COLUMNS = (
    [f[1] for f in HEADER_FIELDS]
    + ITEM_FIELDS
    + ["file_attachments", "file_attachment_ids", "downloaded_files",
       "has_quotes_tab", "quote_count"]
)

QUOTE_CSV_COLUMNS = (
    ["bid_id", "quote_id", "vendor_id", "vendor_name", "submit_date"]
    + [f[1] for f in QUOTE_FIELDS]
    + ["attachments", "attachment_ids", "downloaded_files"]
)

DISPLAY_NAMES = {f[1]: f[2] for f in HEADER_FIELDS}
DISPLAY_NAMES.update({
    "item_number": "Item #", "item_description": "Item Description",
    "unspsc_code": "UNSPSC Code", "qty": "Qty", "unit_cost": "Unit Cost",
    "uom": "UOM", "total_cost": "Total Cost", "manufacturer": "Manufacturer",
    "brand": "Brand", "model": "Model", "make": "Make", "packaging": "Packaging",
    "file_attachments": "File Attachments", "file_attachment_ids": "Attachment IDs",
    "downloaded_files": "Downloaded Files", "has_quotes_tab": "Has Quotes Tab",
    "quote_count": "Quote Count",
})

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def normalize_label(text: str) -> str:
    """Collapse all whitespace, strip spaces around colons, lowercase."""
    s = re.sub(r'\s+', ' ', text).strip().lower()
    # Handle 'available date :' → 'available date:' (space before trailing colon)
    s = re.sub(r'\s+:', ':', s)
    return s


def get_with_retry(url: str, retries: int = 3, backoff: float = 10.0, **kwargs) -> requests.Response:
    """GET with exponential backoff on timeout or 5xx."""
    last_err = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, headers=REQUEST_HEADERS, **kwargs)
            if resp.status_code < 500:
                return resp
            last_err = f"HTTP {resp.status_code}"
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last_err = str(e)
        wait = backoff * (2 ** attempt)
        print(f"        Retry {attempt+1}/{retries} in {wait:.0f}s ({last_err[:60]})...")
        time.sleep(wait)
    raise requests.exceptions.RequestException(f"Failed after {retries} retries: {last_err}")


def get_hidden_form_data(soup: BeautifulSoup, form_id: str = None) -> dict:
    form = (soup.find("form", id=form_id) if form_id else None) or soup.find("form")
    if not form:
        return {}
    return {
        inp["name"]: inp.get("value", "")
        for inp in form.find_all("input", type="hidden")
        if inp.get("name")
    }


def safe_filename(name: str, fallback: str) -> str:
    if not name:
        return fallback
    return re.sub(r'[<>:"/\\|?*]', '_', name).strip()


# ---------------------------------------------------------------------------
# Bid field extraction
# ---------------------------------------------------------------------------

def extract_header_fields(soup: BeautifulSoup) -> dict:
    result = {f[1]: "" for f in HEADER_FIELDS}
    for td in soup.find_all("td"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        for suffix, field, _ in HEADER_FIELDS:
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


def extract_item_info(soup: BeautifulSoup) -> dict:
    result = {f: "" for f in ITEM_FIELDS}

    # Item number + description from t-head-01 cell
    for td in soup.find_all("td", class_="t-head-01"):
        if re.search(r"Item\s*#\s*\d", td.get_text()):
            m = re.search(r"Item\s*#\s*(\d+)", td.get_text())
            if m:
                result["item_number"] = m.group(1)
            desc_td = td.find("td", class_="inputs-01")
            if not desc_td:
                inner = td.find("tr")
                if inner:
                    tds = inner.find_all("td")
                    if len(tds) >= 2:
                        desc_td = tds[1]
            if desc_td:
                result["item_description"] = desc_td.get_text(separator=" ", strip=True)
            break

    # UNSPSC — require tableText-01 class to avoid container td false positives
    for td in soup.find_all("td", class_="tableText-01"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        if "u n s p s c" in label or "unspsc" in label:
            sib = td.find_next_sibling("td")
            if sib:
                codes = [u.get_text(strip=True) for u in sib.find_all("u")]
                if codes:
                    result["unspsc_code"] = ", ".join(dict.fromkeys(codes))
                    break

    # Qty / Unit Cost / UOM / Total Cost
    qty_map = {"qty": "qty", "unit cost": "unit_cost", "uom": "uom", "total cost": "total_cost"}
    for tr in soup.find_all("tr"):
        cells = [td.get_text(separator=" ", strip=True) for td in tr.find_all("td")]
        cells_lower = [c.lower() for c in cells]
        if any(k in " ".join(cells_lower) for k in ("qty", "unit cost", "uom")):
            next_tr = tr.find_next_sibling("tr")
            if next_tr:
                vals = [td.get_text(separator=" ", strip=True) for td in next_tr.find_all("td")]
                for i, hdr in enumerate(cells_lower):
                    for lbl, fld in qty_map.items():
                        if lbl in hdr and i < len(vals) and vals[i]:
                            result[fld] = vals[i]
            break

    # Manufacturer / Brand / Model / Make / Packaging
    for td in soup.find_all("td"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        for lbl, fld in {"manufacturer:": "manufacturer", "brand:": "brand",
                          "model:": "model", "make:": "make", "packaging:": "packaging"}.items():
            if label == lbl:
                sib = td.find_next_sibling("td")
                if sib:
                    val = sib.get_text(separator=" ", strip=True)
                    if val:
                        result[fld] = val
                break

    return result


def extract_file_attachments(soup: BeautifulSoup) -> tuple:
    """Returns (names_str, [file_ids])."""
    for td in soup.find_all("td"):
        if normalize_label(td.get_text(separator=" ", strip=True)) == "file attachments:":
            sib = td.find_next_sibling("td")
            if sib:
                names, ids = [], []
                for a in sib.find_all("a", href=True):
                    m = re.search(r"downloadFile\('?(\d+)'?\)", a["href"])
                    if m:
                        ids.append(m.group(1))
                        names.append(a.get_text(strip=True))
                return "; ".join(names), ids
            break
    return "", []


def extract_quotes_tab_url(soup: BeautifulSoup) -> str | None:
    """Returns the quotes tab URL if the button exists, else None."""
    for inp in soup.find_all("input", onclick=True):
        onclick = inp["onclick"]
        m = re.search(r"document\.location\.href='([^']*quotes[^']*)'", onclick)
        if m:
            path = m.group(1)
            return BASE_URL + path if path.startswith("/") else path
    return None


def extract_all_bid(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    result = {}
    result.update(extract_header_fields(soup))
    result.update(extract_item_info(soup))
    names, ids = extract_file_attachments(soup)
    result["file_attachments"]    = names
    result["file_attachment_ids"] = "; ".join(ids)
    result["_attachment_ids_list"] = ids
    result["_quotes_tab_url"]      = extract_quotes_tab_url(soup)
    return result


# ---------------------------------------------------------------------------
# Quote extraction
# ---------------------------------------------------------------------------

def parse_quote_list(html: str) -> list:
    """
    Parse the quotes tabulation page.
    The page renders columns (Quote #, Description, Vendor ID, Vendor Name, Submit Date)
    as consecutive td.tableText-01 elements — no separate header row per td.
    We chunk every 5 tds into one quote record.
    """
    soup = BeautifulSoup(html, "html.parser")

    # Collect all data cells in document order
    data_tds = soup.find_all("td", class_="tableText-01")
    if not data_tds:
        return []

    # Each quote occupies exactly 5 consecutive cells
    COLS = 5  # Quote #, Description, Vendor ID, Vendor Name, Submit Date
    quotes = []

    for i in range(0, len(data_tds) - COLS + 1, COLS):
        chunk = data_tds[i:i + COLS]
        # First cell must contain a QT- link
        qt_link = chunk[0].find("a", href=re.compile(r"QT-"))
        if not qt_link:
            continue
        m = re.search(r"'(QT-[^']+)'", qt_link.get("href", ""))
        if not m:
            continue
        quotes.append({
            "quote_id":    m.group(1),
            "description": chunk[1].get_text(separator=" ", strip=True),
            "vendor_id":   chunk[2].get_text(separator=" ", strip=True),
            "vendor_name": chunk[3].get_text(separator=" ", strip=True),
            "submit_date": chunk[4].get_text(separator=" ", strip=True),
        })

    return quotes


def extract_quote_fields(html: str) -> dict:
    """Extract header fields from a quote summary page."""
    soup = BeautifulSoup(html, "html.parser")
    result = {f[1]: "" for f in QUOTE_FIELDS}

    for td in soup.find_all("td"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        for suffix, field, _ in QUOTE_FIELDS:
            if label == suffix or label.endswith(" " + suffix) or label.endswith(suffix) or label.startswith(suffix):
                sib = td.find_next_sibling("td")
                if sib:
                    val = sib.get_text(separator=" ", strip=True)
                    if val and not result[field]:
                        result[field] = val
                break

    return result


def extract_quote_attachments(html: str) -> tuple:
    """Returns (names_str, [(file_id, quote_id), ...])."""
    soup = BeautifulSoup(html, "html.parser")
    for td in soup.find_all("td"):
        label = normalize_label(td.get_text(separator=" ", strip=True))
        if label == "attachments:":
            sib = td.find_next_sibling("td")
            if sib:
                names, ids = [], []
                for a in sib.find_all("a", href=True):
                    m = re.search(r"editFile\('?(\d+)'?,\s*'([^']+)'", a["href"])
                    if m:
                        ids.append((m.group(1), m.group(2)))
                        names.append(a.get_text(strip=True))
                return "; ".join(names), ids
            break
    return "", []


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------

def download_bid_files(bid_id: str, file_ids: list) -> list:
    """Download bid file attachments. Returns list of saved paths."""
    if not file_ids:
        return []

    save_dir = DOWNLOADS_DIR / bid_id / "bid"
    save_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    session = requests.Session()

    page_url = BID_URL.format(bid=bid_id)
    page_resp = session.get(page_url, headers=REQUEST_HEADERS, timeout=30)
    form_data = get_hidden_form_data(BeautifulSoup(page_resp.text, "html.parser"), "bidDetail")
    if not form_data:
        print("        WARN: no form found for bid download CSRF")
        return []

    for file_id in file_ids:
        data = {**form_data, "mode": "download", "downloadFileNbr": file_id}
        try:
            resp = session.post(BID_DL_URL, data=data,
                                headers={**REQUEST_HEADERS, "Referer": page_url}, timeout=60)
            _save_download(resp, save_dir, f"attachment_{file_id}", saved)
        except Exception as e:
            print(f"        ERROR bid file {file_id}: {e}")
        time.sleep(1)

    return saved


def download_quote_files(quote_id: str, file_ids: list, save_dir: Path) -> list:
    """Download quote attachment files. Returns list of saved paths."""
    if not file_ids:
        return []

    save_dir.mkdir(parents=True, exist_ok=True)
    saved = []
    session = requests.Session()

    for file_id, qt_id in file_ids:
        # Must GET the attachment detail page in session to get matching CSRF
        detail_url = (
            f"{ATTACH_DETAIL}?fileNbr={file_id}&docId={qt_id}"
            f"&docType=Q&parentUrl=/external/quote/vquoteSummary.sda&external=true"
        )
        try:
            detail_resp = session.get(detail_url, headers=REQUEST_HEADERS, timeout=30)
            form_data = get_hidden_form_data(BeautifulSoup(detail_resp.text, "html.parser"))
            if not form_data:
                print(f"        WARN: no form for quote file {file_id}")
                continue
            data = {**form_data, "mode": "download", "downloadFileNbr": file_id}
            resp = session.post(ATTACH_DL_URL, data=data,
                                headers={**REQUEST_HEADERS, "Referer": detail_url}, timeout=60)
            _save_download(resp, save_dir, f"attachment_{file_id}", saved)
        except Exception as e:
            print(f"        ERROR quote file {file_id}: {e}")
        time.sleep(1)

    return saved


def _save_download(resp, save_dir: Path, fallback_name: str, saved: list):
    content_type = resp.headers.get("Content-Type", "")
    disposition  = resp.headers.get("Content-Disposition", "")
    if resp.status_code != 200 or "text/html" in content_type:
        print(f"        WARN: download got {resp.status_code} {content_type[:40]}")
        return
    m = re.search(r'filename="?([^";\n]+)"?', disposition)
    fname = safe_filename(m.group(1).strip() if m else "", fallback_name)
    out = save_dir / fname
    out.write_bytes(resp.content)
    saved.append(str(out))
    print(f"        Downloaded: {fname}  ({len(resp.content):,} bytes)")


# ---------------------------------------------------------------------------
# Quotes tab scraping
# ---------------------------------------------------------------------------

def scrape_quotes(bid_id: str, quotes_url: str, do_download: bool) -> list:
    """
    Fetch the quotes tabulation page, iterate all quotes, extract fields
    and optionally download attachments.
    Returns list of quote row dicts for commbuys_quotes.csv.
    """
    print(f"        Fetching quotes tab ({quotes_url.split('?')[0].split('/')[-1]})...")
    try:
        resp = get_with_retry(quotes_url, timeout=30)
    except Exception as e:
        print(f"        ERROR fetching quotes tab: {e}")
        return []

    quote_list = parse_quote_list(resp.text)
    if not quote_list:
        print("        No quotes found on tab.")
        return []

    print(f"        {len(quote_list)} quote(s) found — fetching each...")
    rows = []

    for q in quote_list:
        qt_id = q["quote_id"]
        qt_url = QUOTE_URL.format(quote_id=qt_id)

        try:
            qt_resp = get_with_retry(qt_url, timeout=30)
        except Exception as e:
            print(f"          WARN: could not fetch {qt_id}: {e}")
            continue

        fields = extract_quote_fields(qt_resp.text)
        attach_names, attach_ids = extract_quote_attachments(qt_resp.text)
        n_attach = len(attach_ids)

        row = {
            "bid_id":       bid_id,
            "quote_id":     qt_id,
            "vendor_id":    q["vendor_id"],
            "vendor_name":  q["vendor_name"],
            "submit_date":  q["submit_date"],
            "attachments":  attach_names,
            "attachment_ids": "; ".join(f"{fid}" for fid, _ in attach_ids),
            "downloaded_files": "",
        }
        row.update(fields)

        dl_paths = []
        if do_download and attach_ids:
            print(f"          {qt_id} — {n_attach} attachment(s)")
            save_dir = DOWNLOADS_DIR / bid_id / "quotes" / qt_id
            dl_paths = download_quote_files(qt_id, attach_ids, save_dir)
        else:
            status = f"{n_attach} attachment(s)" if n_attach else "no attachments"
            print(f"          {qt_id} ({q['vendor_name'][:30]}) — {status}")

        row["downloaded_files"] = "; ".join(dl_paths)
        rows.append(row)
        time.sleep(DELAY_BETWEEN_QUOTES)

    return rows


# ---------------------------------------------------------------------------
# CSV output
# ---------------------------------------------------------------------------

def load_existing_bid_ids(csv_path: str | None, db_path: str | None = None) -> set:
    """Return the set of bid_ids already in the SQLite database and/or a CSV file."""
    ids: set = set()
    if db_path:
        ids.update(load_existing_bid_ids_from_db(db_path))
    if csv_path and os.path.exists(csv_path):
        with open(csv_path, newline="", encoding="utf-8") as f:
            ids.update(row["bid_id"] for row in csv.DictReader(f) if row.get("bid_id"))
    return ids


def write_bid_csv(rows: list, append: bool = False):
    existing = []
    if append and os.path.exists(CSV_OUTPUT):
        with open(CSV_OUTPUT, newline="", encoding="utf-8") as f:
            existing = list(csv.DictReader(f))
    combined = existing + rows
    with open(CSV_OUTPUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["bid_id"] + CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(combined)
    print(f"  Bids CSV:   {os.path.abspath(CSV_OUTPUT)}  ({len(combined)} total rows)")


def write_quotes_csv(rows: list, append: bool = False):
    if not rows and not append:
        return
    existing = []
    if append and os.path.exists(QUOTES_CSV):
        with open(QUOTES_CSV, newline="", encoding="utf-8") as f:
            existing = list(csv.DictReader(f))
    combined = existing + rows
    if not combined:
        return
    with open(QUOTES_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=QUOTE_CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(combined)
    print(f"  Quotes CSV: {os.path.abspath(QUOTES_CSV)}  ({len(combined)} total rows)")


# ---------------------------------------------------------------------------
# SQLite output
# ---------------------------------------------------------------------------

def _extract_org_id(bid_id: str) -> str:
    """Extract the org ID from a bid ID (third dash-segment, e.g. '1076' from BD-26-1076-...)."""
    parts = bid_id.split("-")
    return parts[2] if len(parts) > 2 else ""


def open_db(db_path: str) -> sqlite3.Connection:
    """
    Open (or create) the SQLite database and ensure all tables exist.
    Uses CREATE TABLE IF NOT EXISTS so it's safe to call on every run.
    """
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode = WAL")   # concurrent reads safe during writes
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS bids (
            bid_id TEXT PRIMARY KEY,
            org_id TEXT, scraped_at TEXT, scrape_source TEXT,
            bid_number TEXT, description TEXT, bid_opening_date TEXT,
            purchaser TEXT, organization TEXT, department TEXT,
            location TEXT, fiscal_year TEXT, type_code TEXT,
            allow_electronic_quote TEXT, alternate_id TEXT,
            required_date TEXT, available_date TEXT, contact_email TEXT,
            bid_type TEXT, informal_bid_flag TEXT, purchase_method TEXT,
            pre_bid_conference TEXT, bulletin_desc TEXT,
            ship_to_address TEXT, bill_to_address TEXT,
            print_format TEXT, sbpp_eligible TEXT,
            item_number TEXT, item_description TEXT, unspsc_code TEXT,
            qty TEXT, unit_cost TEXT, uom TEXT, total_cost TEXT,
            manufacturer TEXT, brand TEXT, model TEXT, make TEXT,
            packaging TEXT, file_attachments TEXT, file_attachment_ids TEXT,
            downloaded_files TEXT, has_quotes_tab INTEGER, quote_count INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_bids_org_id ON bids (org_id);
        CREATE INDEX IF NOT EXISTS idx_bids_opening_date ON bids (bid_opening_date);

        CREATE TABLE IF NOT EXISTS quotes (
            quote_id TEXT PRIMARY KEY,
            bid_id TEXT NOT NULL REFERENCES bids (bid_id),
            scraped_at TEXT, vendor_id TEXT, vendor_name TEXT,
            submit_date TEXT, quote_number TEXT, status TEXT,
            organization TEXT, description TEXT, delivery_days TEXT,
            discount_pct TEXT, bid_flag TEXT, alternate_bid TEXT,
            payment_term TEXT, promised_date TEXT, contact TEXT,
            quote_total TEXT, comment TEXT, date_updated TEXT,
            user_updated TEXT, user_created TEXT,
            attachments TEXT, attachment_ids TEXT, downloaded_files TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_quotes_bid_id ON quotes (bid_id);

        CREATE TABLE IF NOT EXISTS scrape_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL, completed_at TEXT,
            source TEXT, bids_attempted INTEGER DEFAULT 0,
            bids_succeeded INTEGER DEFAULT 0, bids_failed INTEGER DEFAULT 0,
            bids_skipped INTEGER DEFAULT 0, notes TEXT
        );
    """)
    conn.commit()
    return conn


def write_bids_to_db(conn: sqlite3.Connection, rows: list[dict],
                     scrape_source: str = "manual") -> int:
    """
    Upsert bid rows into the bids table. INSERT OR REPLACE means re-running
    the scraper on the same bid_id updates the row rather than duplicating it.
    Returns the number of rows written.
    """
    # All non-primary-key columns — used to supply defaults for sparse rows
    _BID_TEXT_COLS = [
        "bid_number", "description", "bid_opening_date", "purchaser",
        "organization", "department", "location", "fiscal_year",
        "type_code", "allow_electronic_quote", "alternate_id",
        "required_date", "available_date", "contact_email",
        "bid_type", "informal_bid_flag", "purchase_method",
        "pre_bid_conference", "bulletin_desc", "ship_to_address",
        "bill_to_address", "print_format", "sbpp_eligible",
        "item_number", "item_description", "unspsc_code",
        "qty", "unit_cost", "uom", "total_cost",
        "manufacturer", "brand", "model", "make", "packaging",
        "file_attachments", "file_attachment_ids", "downloaded_files",
    ]

    now = datetime.now(timezone.utc).isoformat()
    written = 0
    for row in rows:
        bid_id = row.get("bid_id", "")
        if not bid_id:
            continue
        # Build a complete parameter dict — missing text fields default to ""
        params = {col: row.get(col, "") for col in _BID_TEXT_COLS}
        params.update({
            "bid_id":       bid_id,
            "org_id":       _extract_org_id(bid_id),
            "scraped_at":   now,
            "scrape_source": scrape_source,
            "has_quotes_tab": 1 if str(row.get("has_quotes_tab","")).lower()
                                   in ("yes","true","1") else 0,
            "quote_count":  int(row.get("quote_count") or 0),
        })
        conn.execute("""
            INSERT OR REPLACE INTO bids (
                bid_id, org_id, scraped_at, scrape_source,
                bid_number, description, bid_opening_date, purchaser,
                organization, department, location, fiscal_year,
                type_code, allow_electronic_quote, alternate_id,
                required_date, available_date, contact_email,
                bid_type, informal_bid_flag, purchase_method,
                pre_bid_conference, bulletin_desc, ship_to_address,
                bill_to_address, print_format, sbpp_eligible,
                item_number, item_description, unspsc_code,
                qty, unit_cost, uom, total_cost,
                manufacturer, brand, model, make, packaging,
                file_attachments, file_attachment_ids, downloaded_files,
                has_quotes_tab, quote_count
            ) VALUES (
                :bid_id, :org_id, :scraped_at, :scrape_source,
                :bid_number, :description, :bid_opening_date, :purchaser,
                :organization, :department, :location, :fiscal_year,
                :type_code, :allow_electronic_quote, :alternate_id,
                :required_date, :available_date, :contact_email,
                :bid_type, :informal_bid_flag, :purchase_method,
                :pre_bid_conference, :bulletin_desc, :ship_to_address,
                :bill_to_address, :print_format, :sbpp_eligible,
                :item_number, :item_description, :unspsc_code,
                :qty, :unit_cost, :uom, :total_cost,
                :manufacturer, :brand, :model, :make, :packaging,
                :file_attachments, :file_attachment_ids, :downloaded_files,
                :has_quotes_tab, :quote_count
            )
        """, params)
        written += 1
    conn.commit()
    return written


def write_quotes_to_db(conn: sqlite3.Connection, rows: list[dict]) -> int:
    """
    Upsert quote rows into the quotes table.
    Returns the number of rows written.
    """
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    for row in rows:
        quote_id = row.get("quote_id", "")
        if not quote_id:
            continue
        conn.execute("""
            INSERT OR REPLACE INTO quotes (
                quote_id, bid_id, scraped_at,
                vendor_id, vendor_name, submit_date,
                quote_number, status, organization, description,
                delivery_days, discount_pct, bid_flag, alternate_bid,
                payment_term, promised_date, contact, quote_total,
                comment, date_updated, user_updated, user_created,
                attachments, attachment_ids, downloaded_files
            ) VALUES (
                :quote_id, :bid_id, :scraped_at,
                :vendor_id, :vendor_name, :submit_date,
                :quote_number, :status, :organization, :description,
                :delivery_days, :discount_pct, :bid_flag, :alternate_bid,
                :payment_term, :promised_date, :contact, :quote_total,
                :comment, :date_updated, :user_updated, :user_created,
                :attachments, :attachment_ids, :downloaded_files
            )
        """, {
            "quote_id":       quote_id,
            "bid_id":         row.get("bid_id", ""),
            "scraped_at":     now,
            "vendor_id":      row.get("vendor_id", ""),
            "vendor_name":    row.get("vendor_name", ""),
            "submit_date":    row.get("submit_date", ""),
            "quote_number":   row.get("quote_number", ""),
            "status":         row.get("status", ""),
            "organization":   row.get("organization", ""),
            "description":    row.get("description", ""),
            "delivery_days":  row.get("delivery_days", ""),
            "discount_pct":   row.get("discount_pct", ""),
            "bid_flag":       row.get("bid_flag", ""),
            "alternate_bid":  row.get("alternate_bid", ""),
            "payment_term":   row.get("payment_term", ""),
            "promised_date":  row.get("promised_date", ""),
            "contact":        row.get("contact", ""),
            "quote_total":    row.get("quote_total", ""),
            "comment":        row.get("comment", ""),
            "date_updated":   row.get("date_updated", ""),
            "user_updated":   row.get("user_updated", ""),
            "user_created":   row.get("user_created", ""),
            "attachments":    row.get("attachments", ""),
            "attachment_ids": row.get("attachment_ids", ""),
            "downloaded_files": row.get("downloaded_files", ""),
        })
        written += 1
    conn.commit()
    return written


def load_existing_bid_ids_from_db(db_path: str) -> set:
    """Return the set of bid_ids already in the SQLite database."""
    if not os.path.exists(db_path):
        return set()
    conn = sqlite3.connect(db_path)
    ids = {row[0] for row in conn.execute("SELECT bid_id FROM bids").fetchall()}
    conn.close()
    return ids


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------

HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>COMMBUYS Results</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
         font-size: 13px; margin: 32px; color: #222; background: #f5f5f5; }}
  h1   {{ color: #1a4480; margin-bottom: 4px; }}
  h2   {{ color: #1a4480; margin-top: 36px; border-bottom: 2px solid #1a4480;
          padding-bottom: 4px; font-size: 16px; }}
  h3   {{ color: #1a4480; font-size: 14px; margin: 6px 0 10px 0; }}
  h4   {{ color: #555; font-size: 12px; margin: 12px 0 4px 0; font-weight: 600;
          text-transform: uppercase; letter-spacing: .05em; }}
  .meta {{ color: #666; font-size: 12px; margin-bottom: 24px; }}
  .card {{ background: white; border-radius: 6px; padding: 20px 24px;
           margin-bottom: 20px; box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
  .quote-card {{ background: #f8f9ff; border-radius: 4px; padding: 12px 16px;
                 margin: 8px 0; border-left: 3px solid #1a4480; }}
  .section-label {{ font-size: 11px; font-weight: 700; text-transform: uppercase;
                    letter-spacing: .06em; color: #1a4480; margin: 14px 0 6px 0; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
           gap: 4px 24px; }}
  .field {{ display: flex; flex-direction: column; padding: 4px 0;
            border-bottom: 1px solid #f0f0f0; }}
  .field-label {{ font-size: 11px; color: #888; font-weight: 600; text-transform: uppercase;
                  letter-spacing: .04em; }}
  .field-value {{ color: #222; }}
  .field-value.missing {{ color: #bbb; font-style: italic; }}
  .attach-list {{ margin: 4px 0 0 0; padding: 0; list-style: none; }}
  .attach-list li {{ padding: 2px 0; font-size: 12px; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 10px;
            font-size: 11px; font-weight: 700; margin-right: 4px; }}
  .green  {{ background: #d4edda; color: #155724; }}
  .blue   {{ background: #cce5ff; color: #004085; }}
  .gray   {{ background: #e2e3e5; color: #383d41; }}
  .orange {{ background: #fff3cd; color: #856404; }}
  table.summary {{ border-collapse: collapse; width: 100%; background: white;
                   box-shadow: 0 1px 3px rgba(0,0,0,.12); border-radius: 6px;
                   overflow: hidden; margin-bottom: 8px; }}
  table.summary th {{ background: #1a4480; color: white; padding: 9px 12px;
                      text-align: left; font-size: 12px; }}
  table.summary td {{ padding: 7px 12px; border-bottom: 1px solid #eee; font-size: 12px; }}
  table.summary tr:last-child td {{ border-bottom: none; }}
  table.summary tr:hover td {{ background: #f0f4ff; }}
  .qt-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(200px,1fr));
              gap: 3px 16px; margin-top: 6px; }}
  .qt-field {{ display: flex; flex-direction: column; padding: 3px 0;
               border-bottom: 1px solid #eee; }}
  .qt-label {{ font-size: 10px; color: #999; font-weight: 600; text-transform: uppercase; }}
  .qt-value {{ font-size: 12px; color: #333; }}
</style>
</head>
<body>
<h1>COMMBUYS Bid Scrape Results</h1>
<div class="meta">Run: {run_at} &nbsp;|&nbsp; {total} bids &nbsp;|&nbsp; {total_quotes} quotes</div>

<h2>Summary</h2>
<table class="summary">
<thead><tr>
  <th>#</th><th>Bid ID</th><th>Description</th><th>Org</th>
  <th>Opening Date</th><th>Fields</th><th>Bid Docs</th><th>Quotes</th>
</tr></thead>
<tbody>{summary_rows}</tbody>
</table>

<h2>Bid Details</h2>
{detail_cards}
</body></html>"""


def build_html(bid_rows: list, quote_rows: list, run_at: str) -> str:
    # Index quotes by bid_id
    quotes_by_bid = {}
    for qr in quote_rows:
        quotes_by_bid.setdefault(qr["bid_id"], []).append(qr)

    summary_html = []
    detail_html  = []

    for i, r in enumerate(bid_rows, 1):
        bid_id   = r["bid_id"]
        n_fields = sum(1 for f in CSV_COLUMNS[:-2] if r.get(f, ""))
        n_docs   = len([x for x in r.get("file_attachment_ids","").split(";") if x.strip()])
        n_quotes = len(quotes_by_bid.get(bid_id, []))
        n_attach_quotes = sum(
            len([x for x in qr.get("attachment_ids","").split(";") if x.strip()])
            for qr in quotes_by_bid.get(bid_id, [])
        )

        summary_html.append(
            f'<tr>'
            f'<td>{i}</td>'
            f'<td><a href="#{escape(bid_id)}"><code>{escape(bid_id)}</code></a></td>'
            f'<td>{escape(r.get("description",""))}</td>'
            f'<td>{escape(r.get("organization","")[:40])}</td>'
            f'<td>{escape(r.get("bid_opening_date",""))}</td>'
            f'<td><span class="badge {"green" if n_fields > 10 else "gray"}">{n_fields}</span></td>'
            f'<td>{"<span class=\"badge blue\">" + str(n_docs) + "</span>" if n_docs else "—"}</td>'
            f'<td>{"<span class=\"badge orange\">" + str(n_quotes) + " quotes" + (" / " + str(n_attach_quotes) + " docs" if n_attach_quotes else "") + "</span>" if n_quotes else "—"}</td>'
            f'</tr>'
        )

        # Bid fields
        field_sections = []
        for section_name, fields in [("Header Information", [f[1] for f in HEADER_FIELDS]),
                                      ("Item Information", ITEM_FIELDS)]:
            cells = []
            for f in fields:
                label = DISPLAY_NAMES.get(f, f)
                val   = r.get(f, "").strip()
                wide  = ' style="grid-column:1/-1"' if f in ("description","item_description","department","ship_to_address","bill_to_address","unspsc_code") else ""
                cls   = "" if val else " missing"
                cells.append(
                    f'<div class="field"{wide}>'
                    f'<span class="field-label">{escape(label)}</span>'
                    f'<span class="field-value{cls}">{escape(val) if val else "—"}</span>'
                    f'</div>'
                )
            field_sections.append(
                f'<div class="section-label">{escape(section_name)}</div>'
                f'<div class="grid">{"".join(cells)}</div>'
            )

        # Bid attachments
        attach_names = r.get("file_attachments","")
        attach_ids   = [x.strip() for x in r.get("file_attachment_ids","").split(";") if x.strip()]
        if attach_names:
            items = [f'<li>{escape(n)} <span class="badge gray">ID {escape(fid)}</span></li>'
                     for n, fid in zip(attach_names.split("; "), attach_ids)]
            field_sections.append(
                f'<div class="section-label">Bid File Attachments</div>'
                f'<ul class="attach-list">{"".join(items)}</ul>'
            )
        else:
            field_sections.append('<div class="section-label">Bid File Attachments</div><span style="color:#bbb;font-style:italic">None</span>')

        # Quotes section
        bid_quotes = quotes_by_bid.get(bid_id, [])
        if bid_quotes:
            qt_cards = []
            for qr in bid_quotes:
                qa_names = qr.get("attachments","")
                qa_ids   = [x.strip() for x in qr.get("attachment_ids","").split(";") if x.strip()]
                attach_badge = f'<span class="badge blue">{len(qa_ids)} doc(s)</span>' if qa_ids else ""
                qt_fields = []
                for _, fld, lbl in QUOTE_FIELDS:
                    val = qr.get(fld,"").strip()
                    if val:
                        qt_fields.append(f'<div class="qt-field"><span class="qt-label">{escape(lbl)}</span><span class="qt-value">{escape(val)}</span></div>')
                attach_html = ""
                if qa_names:
                    items = [f'<li>{escape(n)}</li>' for n in qa_names.split("; ")]
                    attach_html = f'<div class="qt-label" style="margin-top:6px">Attachments</div><ul class="attach-list">{"".join(items)}</ul>'
                qt_cards.append(
                    f'<div class="quote-card">'
                    f'<strong>{escape(qr["quote_id"])}</strong> &nbsp; {escape(qr.get("vendor_name",""))} {attach_badge}'
                    f'<div class="qt-grid">{"".join(qt_fields)}</div>'
                    f'{attach_html}'
                    f'</div>'
                )
            field_sections.append(
                f'<div class="section-label">Submitted Quotes ({len(bid_quotes)})</div>'
                + "".join(qt_cards)
            )

        detail_html.append(
            f'<div class="card" id="{escape(bid_id)}">'
            f'<h3>{escape(bid_id)}</h3>'
            + "".join(field_sections)
            + "</div>"
        )

    return HTML_PAGE.format(
        run_at=escape(run_at),
        total=len(bid_rows),
        total_quotes=len(quote_rows),
        summary_rows="\n".join(summary_html),
        detail_cards="\n".join(detail_html),
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bids",        nargs="+",   help="Override bid list")
    parser.add_argument("--no-download", action="store_true", help="Skip all file downloads")
    parser.add_argument("--no-quotes",   action="store_true", help="Skip quotes tab scraping")
    parser.add_argument("--skip-known",  nargs="?",   const=CSV_OUTPUT, metavar="CSV",
                        help=f"Skip bid IDs already in SQLite DB (and CSV if specified). "
                             f"With no argument, checks both {DB_OUTPUT} and {CSV_OUTPUT}.")
    parser.add_argument("--append",      action="store_true",
                        help="Append new rows to existing CSVs instead of overwriting")
    parser.add_argument("--db",          default=DB_OUTPUT, metavar="PATH",
                        help=f"SQLite database path (default: {DB_OUTPUT}). "
                             f"Pass 'none' to disable SQLite output.")
    parser.add_argument("--no-csv",      action="store_true",
                        help="Skip CSV output (write to SQLite only)")
    parser.add_argument("--since",       default=None, metavar="YYYY-MM-DD",
                        help="Skip bids whose available_date is earlier than this date. "
                             "Useful to process only recently-posted bids. "
                             "available_date is read from the bid detail page after fetch, "
                             "so one HTTP request is still made per bid before the check.")
    parser.add_argument("--profile",     default="", metavar="NAME",
                        help="AWS profile (unused in scraper; accepted for shell script compat)")
    args = parser.parse_args()

    db_path = None if args.db.lower() == "none" else args.db

    since_date = None
    if args.since:
        try:
            since_date = datetime.strptime(args.since, "%Y-%m-%d").date()
        except ValueError:
            print(f"ERROR: --since value {args.since!r} is not a valid YYYY-MM-DD date.")
            sys.exit(1)

    if args.bids:
        bids = args.bids
    elif os.path.exists(BIDS_FILE):
        with open(BIDS_FILE) as f:
            bids = [l.strip() for l in f if l.strip()]
    else:
        print(f"ERROR: {BIDS_FILE} not found and no --bids argument given.")
        sys.exit(1)

    if args.skip_known is not None:
        # If --skip-known was given without a value, check DB + default CSV.
        # If a CSV path was given explicitly, check that CSV + the DB.
        csv_check = args.skip_known if args.skip_known != CSV_OUTPUT else CSV_OUTPUT
        known = load_existing_bid_ids(csv_check, db_path)
        before = len(bids)
        bids = [b for b in bids if b not in known]
        skipped = before - len(bids)
        if skipped:
            print(f"  Skipping {skipped} already-known bid(s) — {len(bids)} new to process.")

    run_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total  = len(bids)
    DOWNLOADS_DIR.mkdir(exist_ok=True)

    print("=" * 62)
    print("  COMMBUYS Full Scrape")
    print("=" * 62)
    print(f"  Bids: {total}")
    print(f"  Downloads: {'disabled' if args.no_download else 'enabled'}")
    print(f"  Quotes tab: {'disabled' if args.no_quotes else 'enabled'}")
    print(f"  Since filter: {since_date or '(none — process all)'}")
    print(f"  Output DB:  {db_path or '(disabled)'}")
    print(f"  Output CSV: {'disabled (--no-csv)' if args.no_csv else CSV_OUTPUT}")
    print(f"  Started: {run_at}\n")

    bid_rows   = []
    quote_rows = []

    for i, bid_id in enumerate(bids, 1):
        print(f"[{i}/{total}] {bid_id}")
        try:
            resp = get_with_retry(BID_URL.format(bid=bid_id), timeout=30)
            resp.raise_for_status()
        except Exception as e:
            print(f"        FAILED fetch — {e}")
            bid_rows.append({"bid_id": bid_id, **{f: "" for f in CSV_COLUMNS}})
            continue

        data           = extract_all_bid(resp.text)
        attachment_ids = data.pop("_attachment_ids_list", [])
        quotes_tab_url = data.pop("_quotes_tab_url", None)

        # --since DATE filter: skip bids posted before the cutoff date.
        # available_date format from COMMBUYS: "MM/DD/YYYY HH:MM:SS AM/PM"
        if since_date and data.get("available_date"):
            try:
                bid_date = datetime.strptime(
                    data["available_date"].split()[0], "%m/%d/%Y"
                ).date()
                if bid_date < since_date:
                    print(f"        SKIPPED (available_date {data['available_date']} "
                          f"is before --since {since_date})")
                    if i < total:
                        time.sleep(DELAY_BETWEEN_BIDS)
                    continue
            except ValueError:
                pass  # unparseable date — proceed normally

        n_fields = sum(1 for f in CSV_COLUMNS[:-3] if data.get(f,""))
        n_docs   = len(attachment_ids)
        print(f"        {n_fields} fields  |  {n_docs} bid attachment(s)  |  quotes tab: {'yes' if quotes_tab_url else 'no'}")

        # Bid attachments
        dl_paths = []
        if not args.no_download and attachment_ids:
            dl_paths = download_bid_files(bid_id, attachment_ids)

        # Quotes tab
        bid_quotes = []
        if not args.no_quotes and quotes_tab_url:
            bid_quotes = scrape_quotes(bid_id, quotes_tab_url, not args.no_download)
            quote_rows.extend(bid_quotes)

        row = {
            "bid_id": bid_id,
            **data,
            "downloaded_files": "; ".join(dl_paths),
            "has_quotes_tab":   "yes" if quotes_tab_url else "no",
            "quote_count":      str(len(bid_quotes)),
        }
        bid_rows.append(row)

        if i < total:
            time.sleep(DELAY_BETWEEN_BIDS)

    # Save outputs
    print("\n" + "=" * 62)
    print("  Saving outputs...")

    # SQLite (default, unless --db none)
    if db_path:
        conn = open_db(db_path)
        n_bids   = write_bids_to_db(conn, bid_rows)
        n_quotes = write_quotes_to_db(conn, quote_rows)
        conn.close()
        print(f"  SQLite:     {os.path.abspath(db_path)}  "
              f"({n_bids} bids, {n_quotes} quotes upserted)")

    # CSV (always written unless --no-csv)
    if not args.no_csv:
        write_bid_csv(bid_rows, append=args.append)
        write_quotes_csv(quote_rows, append=args.append)

    html = build_html(bid_rows, quote_rows, run_at)
    with open(HTML_OUTPUT, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"  HTML:       {os.path.abspath(HTML_OUTPUT)}")

    # Console summary
    print(f"\n{'Bid ID':<40} {'Flds':>5}  {'BDocs':>5}  {'QTs':>4}  {'QDocs':>5}")
    print("-" * 64)
    qmap = {}
    for qr in quote_rows:
        qmap.setdefault(qr["bid_id"], []).append(qr)

    for r in bid_rows:
        bid_id = r["bid_id"]
        n  = sum(1 for f in CSV_COLUMNS[:-3] if r.get(f,""))
        bd = len([x for x in r.get("file_attachment_ids","").split(";") if x.strip()])
        qt = len(qmap.get(bid_id, []))
        qd = sum(len([x for x in qr.get("attachment_ids","").split(";") if x.strip()]) for qr in qmap.get(bid_id,[]))
        print(f"{bid_id:<40} {n:>5}  {bd:>5}  {qt:>4}  {qd:>5}")

    total_qdocs = sum(len([x for x in qr.get("attachment_ids","").split(";") if x.strip()]) for qr in quote_rows)
    total_bdocs = sum(len([x for x in r.get("file_attachment_ids","").split(";") if x.strip()]) for r in bid_rows)
    print(f"\nBid attachments: {total_bdocs}  |  Quotes: {len(quote_rows)}  |  Quote attachments: {total_qdocs}")
    print(f"Downloads: {DOWNLOADS_DIR.resolve()}")


if __name__ == "__main__":
    main()
