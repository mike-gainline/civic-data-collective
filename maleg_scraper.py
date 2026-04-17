"""
Massachusetts Legislature Bill Scraper — Phase 0 Proof of Concept

Scrapes bill detail pages from malegislature.gov for the 194th General Court.
Extracts bill metadata (title, sponsor, status, description) and bill history
from the main bill page. Designed to work top-down from the highest bill number
to find the N most recent bills per chamber.

URL patterns:
  Bill page:   https://malegislature.gov/Bills/194/{H|S}{number}
  PDF:         https://malegislature.gov/Bills/194/{H|S}{number}.pdf
  Bill History tab is loaded inline on the main bill page.

robots.txt: fully open (Disallow: <nothing>)

Usage:
    python3 maleg_scraper.py                          # 5 most recent per chamber
    python3 maleg_scraper.py --count 10               # 10 most recent per chamber
    python3 maleg_scraper.py --chamber house           # house only
    python3 maleg_scraper.py --chamber senate          # senate only
    python3 maleg_scraper.py --bills H22 H100 S50     # specific bills
    python3 maleg_scraper.py --start H5335             # start from a specific number
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime
from html import escape
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

SESSION = 194  # 194th General Court (2025-2026)
BASE_URL = "https://malegislature.gov"
BILL_URL = BASE_URL + "/Bills/{session}/{bill_id}"

# How many consecutive 404s before we stop scanning downward
MAX_CONSECUTIVE_MISSES = 20

# Responsible crawling: delay between requests
DELAY_BETWEEN_REQUESTS = 2  # seconds

# Known upper bounds for bill numbers (update as session progresses)
HOUSE_MAX = 5335
SENATE_MAX = 3044

CSV_OUTPUT    = "maleg_bills.csv"
HTML_OUTPUT   = "maleg_bills_report.html"
CHANGES_CSV   = "maleg_changes.csv"
PDF_DIR       = Path("downloads/maleg")
PROGRESS_FILE = Path("maleg_full_progress.json")

REQUEST_HEADERS = {
    "User-Agent": (
        "CivicDataCollective/1.0 (Massachusetts transparency project; "
        "https://civicdatacollective.org; responsible scraping)"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}

# ---------------------------------------------------------------------------
# Fields we extract from each bill page
# ---------------------------------------------------------------------------

CSV_COLUMNS = [
    "bill_id",          # e.g. H22, S197
    "chamber",          # House or Senate
    "session",          # 194
    "title",            # Full bill title
    "description",      # Longer description text below the title
    "sponsor",          # Primary sponsor name
    "status",           # Current status text
    "pdf_url",          # Direct PDF download link
    "text_url",         # Link to bill text page
    "bill_url",         # URL we scraped
    "has_emergency_preamble",  # yes/no
    "emergency_preamble_text", # text of emergency preamble if present
    "similar_bills",    # semicolon-separated list of similar bill IDs
    "history_count",    # number of history entries
    "history_json",     # JSON array of history entries
    "scraped_at",       # ISO timestamp
]


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def get_with_retry(url: str, retries: int = 3, backoff: float = 5.0,
                   timeout: int = 30) -> requests.Response:
    """GET with exponential backoff on timeout or 5xx. Returns response even for 404."""
    last_err = None
    for attempt in range(retries):
        try:
            resp = requests.get(url, headers=REQUEST_HEADERS, timeout=timeout)
            # Return immediately for success or client errors (404, etc.)
            if resp.status_code < 500:
                return resp
            last_err = f"HTTP {resp.status_code}"
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last_err = str(e)
        wait = backoff * (2 ** attempt)
        print(f"    Retry {attempt+1}/{retries} in {wait:.0f}s ({last_err[:60]})...",
              file=sys.stderr)
        time.sleep(wait)
    raise requests.exceptions.RequestException(f"Failed after {retries} retries: {last_err}")


# ---------------------------------------------------------------------------
# Bill page parsing
# ---------------------------------------------------------------------------

def parse_bill_page(html: str, bill_id: str, url: str) -> dict:
    """
    Extract structured data from a malegislature.gov bill detail page.

    The page structure (observed from H22):
      - <h1> contains "Bill {ID} {session}th (Current)"
      - First <h2> after mainContent contains the bill title
      - Paragraph after the title <h2> contains the description
      - <dl> with <dt>/<dd> pairs for Sponsor, Status, etc.
      - Optional "Emergency Preamble" section
      - Bill History table: <table> with Date, Branch, Action columns
      - "Similar Bills" section with links
    """
    soup = BeautifulSoup(html, "html.parser")
    result = {col: "" for col in CSV_COLUMNS}
    result["bill_id"] = bill_id
    result["chamber"] = "House" if bill_id.startswith("H") else "Senate"
    result["session"] = str(SESSION)
    result["bill_url"] = url
    result["scraped_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    # --- Find the main content area ---
    main = soup.find("div", id="mainContent") or soup.find("main") or soup

    # --- Title: first h2 that looks like a bill title ---
    # Skip site-wide nav/footer h2s — these appear on every page.
    NAV_H2S = {
        "MyLegislature", "Search the Legislature", "Site Information & Links",
        "Similar Bills", "Bill History",
    }
    for h2 in main.find_all("h2"):
        text = h2.get_text(strip=True)
        # Skip known nav elements and budget/budget-year headings (e.g. "FY 2027 Budget")
        if not text:
            continue
        if text in NAV_H2S:
            continue
        if re.match(r"^FY \d{4}", text):
            continue
        result["title"] = text
        # Description is often the next sibling paragraph or text block
        next_sib = h2.find_next_sibling()
        if next_sib and next_sib.name in ("p", "div"):
            desc = next_sib.get_text(strip=True)
            # Don't capture "View Text" links as description
            if desc and "View Text" not in desc:
                result["description"] = desc
        elif next_sib and next_sib.name is None:
            # Sometimes it's a bare text node
            pass
        # Check if there's text between the h2 and the next element
        # that's not in a tag
        break

    # Sometimes the description is a standalone text node after the h2
    # Let's also check for text that appears before "View Text" links
    if not result["description"]:
        for h2 in main.find_all("h2"):
            text = h2.get_text(strip=True)
            if text == result["title"] and text:
                # Look at all next siblings until we hit another tag
                for sib in h2.next_siblings:
                    if hasattr(sib, 'name') and sib.name in ('a', 'div', 'h3'):
                        break
                    if isinstance(sib, str) and sib.strip():
                        result["description"] = sib.strip()
                        break
                    if hasattr(sib, 'name') and sib.name == 'p':
                        result["description"] = sib.get_text(strip=True)
                        break
                break

    # --- Sponsor and Status from definition list ---
    for dt in main.find_all("dt"):
        label = dt.get_text(strip=True).rstrip(":")
        dd = dt.find_next_sibling("dd")
        if not dd:
            continue
        val = dd.get_text(separator=" ", strip=True)

        if "sponsor" in label.lower() or "presenter" in label.lower():
            result["sponsor"] = val
        elif "status" in label.lower():
            result["status"] = val

    # --- PDF and text links ---
    for a in main.find_all("a", href=True):
        href = a["href"]
        link_text = a.get_text(strip=True).lower()
        if "download pdf" in link_text and ".pdf" in href:
            result["pdf_url"] = href if href.startswith("http") else BASE_URL + href
        elif "view text" in link_text:
            result["text_url"] = href if href.startswith("http") else BASE_URL + href

    # --- Emergency Preamble ---
    for h3 in main.find_all("h3"):
        if "emergency preamble" in h3.get_text(strip=True).lower():
            result["has_emergency_preamble"] = "yes"
            # The preamble text is usually the next sibling
            preamble_el = h3.find_next_sibling()
            if preamble_el:
                result["emergency_preamble_text"] = preamble_el.get_text(strip=True)
            break
    if not result["has_emergency_preamble"]:
        result["has_emergency_preamble"] = "no"

    # --- Bill History table ---
    history = []
    for h3 in main.find_all("h3"):
        if "bill history" in h3.get_text(strip=True).lower():
            # Find the table that follows
            table = h3.find_next("table")
            if table:
                rows = table.find_all("tr")
                for tr in rows:
                    cells = tr.find_all("td")
                    if len(cells) >= 3:
                        date_text = cells[0].get_text(strip=True)
                        branch = cells[1].get_text(strip=True)
                        action = cells[2].get_text(separator=" ", strip=True)
                        if date_text:  # skip empty rows
                            history.append({
                                "date": date_text,
                                "branch": branch,
                                "action": action,
                            })
            break

    result["history_count"] = str(len(history))
    result["history_json"] = json.dumps(history) if history else "[]"

    # --- Similar Bills ---
    similar = []
    for h2 in main.find_all("h2"):
        if "similar bills" in h2.get_text(strip=True).lower():
            # Links in the list that follows
            container = h2.find_next("ul") or h2.find_next("div")
            if container:
                for a in container.find_all("a", href=True):
                    m = re.search(r"/Bills/\d+/([HS]\d+[A-Za-z]?)", a["href"])
                    if m:
                        similar.append(m.group(1))
            break
    result["similar_bills"] = "; ".join(similar)

    return result


# ---------------------------------------------------------------------------
# Bill discovery — scan from top down to find recent bills
# ---------------------------------------------------------------------------

def discover_recent_bills(
    chamber: str,
    count: int,
    start_from: int = None,
    skip_ids: set = None,
) -> list:
    """
    Scan bill numbers from the top down to find the N most recent existing bills.

    Why top-down? The highest-numbered bills are the most recently filed.
    Bills may have gaps in numbering (some numbers don't exist) and some have
    letter suffixes (e.g., H100A) — we handle gaps by allowing consecutive misses.

    Args:
        chamber:   "H" for House, "S" for Senate
        count:     how many bills to find (not counting skipped ones)
        start_from: starting bill number (defaults to known max for chamber)
        skip_ids:  set of bill_id strings to skip (already scraped)

    Returns:
        list of (bill_id, url, html) tuples
    """
    if start_from is None:
        start_from = HOUSE_MAX if chamber == "H" else SENATE_MAX

    found = []
    consecutive_misses = 0
    current = start_from

    print(f"\n  Scanning {chamber} bills from {chamber}{current} downward "
          f"(looking for {count})...")

    while len(found) < count and current > 0 and consecutive_misses < MAX_CONSECUTIVE_MISSES:
        bill_id = f"{chamber}{current}"

        # Skip already-scraped bills in append mode
        if skip_ids and bill_id in skip_ids:
            current -= 1
            continue

        url = BILL_URL.format(session=SESSION, bill_id=bill_id)

        try:
            resp = get_with_retry(url, timeout=20)
        except Exception as e:
            print(f"    ERROR checking {bill_id}: {e}", file=sys.stderr)
            current -= 1
            consecutive_misses += 1
            continue

        if resp.status_code == 200:
            # Verify it's a real bill page (not a generic error page)
            if "Bill Information" in resp.text or "Sponsor" in resp.text:
                found.append((bill_id, url, resp.text))
                consecutive_misses = 0
                print(f"    Found: {bill_id} ({len(found)}/{count})")
            else:
                consecutive_misses += 1
        else:
            consecutive_misses += 1

        current -= 1
        if len(found) < count and current > 0:
            time.sleep(DELAY_BETWEEN_REQUESTS)

    if consecutive_misses >= MAX_CONSECUTIVE_MISSES:
        print(f"    Stopped after {MAX_CONSECUTIVE_MISSES} consecutive misses at "
              f"{chamber}{current+1}")

    return found


def fetch_specific_bills(bill_ids: list) -> list:
    """Fetch specific bill IDs. Returns list of (bill_id, url, html) tuples."""
    results = []
    for i, bill_id in enumerate(bill_ids):
        # Normalize: accept "H22" or "h22"
        bill_id = bill_id.upper()
        url = BILL_URL.format(session=SESSION, bill_id=bill_id)

        print(f"  [{i+1}/{len(bill_ids)}] Fetching {bill_id}...")
        try:
            resp = get_with_retry(url, timeout=20)
            if resp.status_code == 200:
                results.append((bill_id, url, resp.text))
                print(f"    OK")
            else:
                print(f"    HTTP {resp.status_code} — skipping")
        except Exception as e:
            print(f"    ERROR: {e}")

        if i < len(bill_ids) - 1:
            time.sleep(DELAY_BETWEEN_REQUESTS)

    return results


# ---------------------------------------------------------------------------
# Incremental helpers
# ---------------------------------------------------------------------------

def load_existing_bills(csv_path: str = CSV_OUTPUT) -> dict:
    """
    Load already-scraped bills from CSV. Returns {bill_id: row_dict}.
    Used to skip known bills in --append mode and to detect history changes.
    """
    if not os.path.exists(csv_path):
        return {}
    with open(csv_path, newline="", encoding="utf-8") as f:
        return {row["bill_id"]: row for row in csv.DictReader(f) if row.get("bill_id")}


def download_pdf(bill_id: str, pdf_url: str) -> str:
    """
    Download a bill PDF to downloads/maleg/{bill_id}/{bill_id}.pdf.

    Returns: "downloaded", "skipped" (already on disk), "no_url", or "error:<msg>".
    Caller is responsible for the inter-request sleep — this function does not sleep.
    """
    if not pdf_url:
        return "no_url"
    dest = PDF_DIR / bill_id / f"{bill_id}.pdf"
    if dest.exists():
        return "skipped"
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        resp = get_with_retry(pdf_url, timeout=30)
        if resp.status_code == 200:
            dest.write_bytes(resp.content)
            return "downloaded"
        return f"error:HTTP {resp.status_code}"
    except Exception as exc:
        return f"error:{exc}"


def check_history_changes(
    new_row: dict,
    existing: dict,
    changes_path: str = CHANGES_CSV,
) -> bool:
    """
    Compare new_row's history_count against the previously stored value.
    If higher, appends a record to maleg_changes.csv and returns True.
    """
    bill_id = new_row.get("bill_id", "")
    if bill_id not in existing:
        return False  # new bill, not a re-check
    try:
        old_count = int(existing[bill_id].get("history_count") or 0)
        new_count = int(new_row.get("history_count") or 0)
    except ValueError:
        return False
    if new_count <= old_count:
        return False

    record = {
        "bill_id":           bill_id,
        "detected_at":       datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "old_history_count": old_count,
        "new_history_count": new_count,
        "bill_url":          new_row.get("bill_url", ""),
    }
    is_new_file = not os.path.exists(changes_path)
    with open(changes_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(record.keys()))
        if is_new_file:
            writer.writeheader()
        writer.writerow(record)
    print(f"    CHANGE {bill_id}: history {old_count} → {new_count} actions")
    return True


def load_progress(path: Path = PROGRESS_FILE) -> dict:
    """Load full-scrape progress file. Returns defaults (max bill numbers) if missing."""
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {
                "last_h": int(data.get("last_h", HOUSE_MAX)),
                "last_s": int(data.get("last_s", SENATE_MAX)),
            }
        except (json.JSONDecodeError, ValueError):
            pass
    return {"last_h": HOUSE_MAX, "last_s": SENATE_MAX}


def save_progress(last_h: int, last_s: int, path: Path = PROGRESS_FILE) -> None:
    """Atomically save full-scrape resume position."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_h": last_h, "last_s": last_s}), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# CSV output
# ---------------------------------------------------------------------------

def write_csv(rows: list, path: str = CSV_OUTPUT, append: bool = False):
    """
    Write bill rows to CSV.

    If append=True and the file already exists, existing rows are loaded and
    prepended so the output contains the full history (not just this run's new rows).
    """
    if append and os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            existing_rows = list(csv.DictReader(f))
        rows = existing_rows + rows
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(f"\n  CSV: {os.path.abspath(path)} ({len(rows)} bills)")


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>MA Legislature Bills — Civic Data Collective</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
         font-size: 13px; margin: 32px; color: #222; background: #f5f5f5; }}
  h1   {{ color: #1a4480; margin-bottom: 4px; }}
  h2   {{ color: #1a4480; margin-top: 36px; border-bottom: 2px solid #1a4480;
          padding-bottom: 4px; font-size: 16px; }}
  .meta {{ color: #666; font-size: 12px; margin-bottom: 24px; }}
  .card {{ background: white; border-radius: 6px; padding: 20px 24px;
           margin-bottom: 16px; box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
  .card h3 {{ margin: 0 0 4px 0; color: #1a4480; font-size: 15px; }}
  .card h3 a {{ color: #1a4480; text-decoration: none; }}
  .card h3 a:hover {{ text-decoration: underline; }}
  .bill-title {{ font-size: 14px; font-weight: 600; color: #333; margin-bottom: 8px; }}
  .bill-desc {{ font-size: 12px; color: #555; margin-bottom: 12px;
                line-height: 1.5; }}
  .field-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
                 gap: 4px 20px; margin-bottom: 12px; }}
  .field {{ display: flex; flex-direction: column; padding: 3px 0;
            border-bottom: 1px solid #f0f0f0; }}
  .field-label {{ font-size: 10px; color: #888; font-weight: 600;
                  text-transform: uppercase; letter-spacing: .04em; }}
  .field-value {{ color: #222; font-size: 12px; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 10px;
            font-size: 11px; font-weight: 700; margin-right: 4px; }}
  .house  {{ background: #cce5ff; color: #004085; }}
  .senate {{ background: #d4edda; color: #155724; }}
  .history-table {{ width: 100%; border-collapse: collapse; font-size: 12px;
                    margin-top: 8px; }}
  .history-table th {{ text-align: left; padding: 4px 8px; background: #f0f4ff;
                       border-bottom: 2px solid #1a4480; font-size: 11px;
                       text-transform: uppercase; color: #1a4480; }}
  .history-table td {{ padding: 4px 8px; border-bottom: 1px solid #eee; }}
  table.summary {{ border-collapse: collapse; width: 100%; background: white;
                   box-shadow: 0 1px 3px rgba(0,0,0,.12); border-radius: 6px;
                   overflow: hidden; margin-bottom: 8px; }}
  table.summary th {{ background: #1a4480; color: white; padding: 9px 12px;
                      text-align: left; font-size: 12px; }}
  table.summary td {{ padding: 7px 12px; border-bottom: 1px solid #eee; font-size: 12px; }}
  table.summary tr:hover td {{ background: #f0f4ff; }}
  a {{ color: #1a4480; }}
</style>
</head>
<body>
<h1>Massachusetts Legislature — Bill Scrape Results</h1>
<div class="meta">194th General Court &nbsp;|&nbsp; Run: {run_at} &nbsp;|&nbsp;
{total_house} House bills, {total_senate} Senate bills</div>

<h2>Summary</h2>
<table class="summary">
<thead><tr>
  <th>Bill</th><th>Chamber</th><th>Title</th><th>Sponsor</th>
  <th>Status</th><th>History</th>
</tr></thead>
<tbody>{summary_rows}</tbody>
</table>

<h2>Bill Details</h2>
{detail_cards}
</body></html>"""


def build_html(rows: list) -> str:
    run_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_house = sum(1 for r in rows if r["chamber"] == "House")
    n_senate = sum(1 for r in rows if r["chamber"] == "Senate")

    summary_html = []
    detail_html = []

    for r in rows:
        badge_cls = "house" if r["chamber"] == "House" else "senate"
        summary_html.append(
            f'<tr>'
            f'<td><a href="#{escape(r["bill_id"])}"><code>{escape(r["bill_id"])}</code></a></td>'
            f'<td><span class="badge {badge_cls}">{escape(r["chamber"])}</span></td>'
            f'<td>{escape(r["title"][:80])}</td>'
            f'<td>{escape(r["sponsor"][:40])}</td>'
            f'<td>{escape(r["status"][:60])}</td>'
            f'<td>{escape(r["history_count"])}</td>'
            f'</tr>'
        )

        # Detail card
        history = json.loads(r["history_json"]) if r["history_json"] else []
        history_rows = ""
        if history:
            for h in history:
                history_rows += (
                    f'<tr><td>{escape(h["date"])}</td>'
                    f'<td>{escape(h["branch"])}</td>'
                    f'<td>{escape(h["action"])}</td></tr>'
                )
            history_html = (
                f'<table class="history-table"><thead><tr>'
                f'<th>Date</th><th>Branch</th><th>Action</th>'
                f'</tr></thead><tbody>{history_rows}</tbody></table>'
            )
        else:
            history_html = '<span style="color:#999;font-style:italic">No history recorded</span>'

        links = []
        if r.get("pdf_url"):
            links.append(f'<a href="{escape(r["pdf_url"])}">PDF</a>')
        if r.get("text_url"):
            links.append(f'<a href="{escape(r["text_url"])}">Text</a>')
        if r.get("bill_url"):
            links.append(f'<a href="{escape(r["bill_url"])}">malegislature.gov</a>')

        preamble = ""
        if r.get("has_emergency_preamble") == "yes":
            preamble = (
                f'<div style="background:#fff3cd;padding:8px 12px;border-radius:4px;'
                f'margin:8px 0;font-size:12px;">'
                f'<strong>Emergency Preamble:</strong> '
                f'{escape(r.get("emergency_preamble_text","")[:200])}'
                f'</div>'
            )

        similar = ""
        if r.get("similar_bills"):
            similar = (
                f'<div style="margin-top:8px;font-size:12px;">'
                f'<strong>Similar bills:</strong> {escape(r["similar_bills"])}</div>'
            )

        detail_html.append(
            f'<div class="card" id="{escape(r["bill_id"])}">'
            f'<h3><span class="badge {badge_cls}">{escape(r["chamber"])}</span> '
            f'<a href="{escape(r.get("bill_url",""))}">{escape(r["bill_id"])}</a></h3>'
            f'<div class="bill-title">{escape(r["title"])}</div>'
            f'<div class="bill-desc">{escape(r.get("description",""))}</div>'
            f'<div class="field-grid">'
            f'<div class="field"><span class="field-label">Sponsor</span>'
            f'<span class="field-value">{escape(r["sponsor"]) or "—"}</span></div>'
            f'<div class="field"><span class="field-label">Status</span>'
            f'<span class="field-value">{escape(r["status"]) or "—"}</span></div>'
            f'<div class="field"><span class="field-label">Links</span>'
            f'<span class="field-value">{" · ".join(links)}</span></div>'
            f'</div>'
            f'{preamble}{similar}'
            f'<div style="margin-top:12px;"><strong style="font-size:11px;'
            f'text-transform:uppercase;color:#1a4480;">Bill History '
            f'({r["history_count"]} actions)</strong>{history_html}</div>'
            f'</div>'
        )

    return HTML_TEMPLATE.format(
        run_at=escape(run_at),
        total_house=n_house,
        total_senate=n_senate,
        summary_rows="\n".join(summary_html),
        detail_cards="\n".join(detail_html),
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Scrape Massachusetts Legislature bills (194th General Court).",
        epilog="Part of the Civic Data Collective transparency project.",
    )
    parser.add_argument("--count", type=int, default=5,
                        help="Number of most-recent bills to find per chamber (default: 5)")
    parser.add_argument("--chamber", choices=["house", "senate", "both"], default="both",
                        help="Which chamber to scrape (default: both)")
    parser.add_argument("--bills", nargs="+", metavar="BILL_ID",
                        help="Scrape specific bills (e.g., H22 S197 H5335)")
    parser.add_argument("--start", metavar="BILL_ID",
                        help="Start scanning from this bill number (e.g., H5335)")
    parser.add_argument("--delay", type=float, default=DELAY_BETWEEN_REQUESTS,
                        help=f"Seconds between requests (default: {DELAY_BETWEEN_REQUESTS})")
    parser.add_argument("--csv-output", default=CSV_OUTPUT,
                        help=f"CSV output file (default: {CSV_OUTPUT})")
    parser.add_argument("--html-output", default=HTML_OUTPUT,
                        help=f"HTML report file (default: {HTML_OUTPUT})")
    parser.add_argument("--append", action="store_true",
                        help="Skip already-scraped bills; append only new rows to CSV.")
    parser.add_argument("--no-pdf", action="store_true",
                        help="Skip PDF downloads (PDFs are downloaded by default in "
                             "--append and --full modes).")
    parser.add_argument("--full", action="store_true",
                        help=f"Scrape all H1-{HOUSE_MAX} and S1-{SENATE_MAX} bills. "
                             f"Reads/writes {PROGRESS_FILE} so the run can resume "
                             "after interruption. Implies --append.")
    parser.add_argument("--pdfs-only", action="store_true",
                        help="Download PDFs for all bills already in the CSV without "
                             "re-scraping any HTML. Skips files already on disk, so "
                             "safe to re-run after interruption.")
    args = parser.parse_args()

    do_append = args.append or args.full
    do_pdf    = (args.append or args.full) and not args.no_pdf

    run_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print("=" * 62)
    print("  Massachusetts Legislature Bill Scraper")
    print("  194th General Court")
    print("=" * 62)
    print(f"  Started:  {run_at}")
    if do_append:
        print(f"  Append:   yes  |  PDFs: {'yes' if do_pdf else 'no'}")

    # Load existing bills for skip/change-detection
    existing = {}
    if do_append:
        existing = load_existing_bills(args.csv_output)
        print(f"  Existing: {len(existing)} bill(s) already in {args.csv_output}")

    fetched = []  # list of (bill_id, url, html)

    # ── PDF-only mode ─────────────────────────────────────────────────────────
    if args.pdfs_only:
        all_bills = load_existing_bills(args.csv_output)
        to_download = [
            (bill_id, row["pdf_url"])
            for bill_id, row in all_bills.items()
            if row.get("pdf_url")
        ]
        total   = len(to_download)
        done    = 0
        skipped = 0
        errors  = 0
        print(f"\n  PDF download mode — {total} bills with PDF URLs")
        print(f"  Destination: {PDF_DIR}/{{bill_id}}/{{bill_id}}.pdf")
        print(f"  Already-downloaded files will be skipped.\n")
        for i, (bill_id, pdf_url) in enumerate(to_download, 1):
            status = download_pdf(bill_id, pdf_url)
            if status == "downloaded":
                done += 1
                if done % 100 == 0 or i == total:
                    print(f"  [{i}/{total}] {bill_id}: downloaded  "
                          f"({done} new, {skipped} skipped, {errors} errors)")
            elif status == "skipped":
                skipped += 1
                if i % 500 == 0:
                    print(f"  [{i}/{total}] ... ({done} new, {skipped} skipped, {errors} errors)")
            else:
                errors += 1
                print(f"  [{i}/{total}] {bill_id}: {status}")
            if status != "skipped":
                time.sleep(args.delay)
        print(f"\n  PDF download complete: {done} downloaded, {skipped} already on disk, "
              f"{errors} errors")
        return

    # ── Full corpus mode ──────────────────────────────────────────────────────
    if args.full:
        progress = load_progress()
        print(f"\n  Full corpus mode — resuming from H{progress['last_h']}, "
              f"S{progress['last_s']}")
        print(f"  (Ctrl-C to stop; progress is saved after each bill)\n")

        # How often to flush new rows to CSV during a long run.
        # At 2s/bill, 250 bills = ~8 minutes between flushes. If the process
        # is killed, at most 8 minutes of scraping is lost rather than hours.
        FLUSH_EVERY = 250

        new_rows = []
        total_new = 0
        total_changes = 0

        def flush_to_csv():
            """Append accumulated new_rows to CSV and clear the buffer."""
            if new_rows:
                write_csv(new_rows, args.csv_output, append=True)
                # Reload existing so change-detection stays current
                existing.update({r["bill_id"]: r for r in new_rows})
                new_rows.clear()

        for chamber, prog_key in [("H", "last_h"), ("S", "last_s")]:
            current = progress[prog_key]
            bills_since_flush = 0

            while current >= 1:
                bill_id = f"{chamber}{current}"
                url = BILL_URL.format(session=SESSION, bill_id=bill_id)

                is_known = bill_id in existing
                label = "(re-check)" if is_known else ""
                print(f"  {bill_id} {label}...", end="", flush=True)

                try:
                    resp = get_with_retry(url, timeout=20)
                except Exception as e:
                    print(f" ERROR: {e}")
                    current -= 1
                    continue

                if resp.status_code != 200:
                    print(f" {resp.status_code}")
                    current -= 1
                    progress[prog_key] = current
                    save_progress(progress["last_h"], progress["last_s"])
                    time.sleep(args.delay)
                    continue

                if "Bill Information" not in resp.text and "Sponsor" not in resp.text:
                    print(" (no bill)")
                    current -= 1
                    progress[prog_key] = current
                    save_progress(progress["last_h"], progress["last_s"])
                    time.sleep(args.delay)
                    continue

                try:
                    row = parse_bill_page(resp.text, bill_id, url)
                except Exception as e:
                    print(f" PARSE ERROR: {e}")
                    current -= 1
                    progress[prog_key] = current
                    save_progress(progress["last_h"], progress["last_s"])
                    time.sleep(args.delay)
                    continue

                if is_known:
                    if check_history_changes(row, existing):
                        total_changes += 1
                        print(f" updated")
                    else:
                        print(f" ok")
                else:
                    new_rows.append(row)
                    total_new += 1
                    bills_since_flush += 1
                    print(f" scraped ({row['title'][:40]})")
                    if do_pdf and row.get("pdf_url"):
                        pdf_status = download_pdf(bill_id, row["pdf_url"])
                        if pdf_status not in ("skipped", "no_url"):
                            print(f"    PDF: {pdf_status}")

                current -= 1
                progress[prog_key] = current
                save_progress(progress["last_h"], progress["last_s"])

                # Flush to disk periodically so a crash loses at most FLUSH_EVERY bills
                if bills_since_flush >= FLUSH_EVERY:
                    print(f"\n  [checkpoint] Flushing {len(new_rows)} rows to CSV...")
                    flush_to_csv()
                    bills_since_flush = 0
                    print(f"  [checkpoint] Saved. Resuming...\n")

                time.sleep(args.delay)

            # Flush at end of each chamber
            flush_to_csv()
            bills_since_flush = 0

        print(f"\n  Full run complete: {total_new} new, {total_changes} updated")
        # Remove progress file when fully done (both chambers hit 0)
        if progress["last_h"] <= 0 and progress["last_s"] <= 0:
            PROGRESS_FILE.unlink(missing_ok=True)
            print(f"  Full corpus complete — progress file removed.")
        return

    # ── Specific bills or discovery mode ─────────────────────────────────────
    if args.bills:
        bill_ids = [b.upper() for b in args.bills]
        if do_append:
            to_fetch = [b for b in bill_ids if b not in existing]
            skipped  = len(bill_ids) - len(to_fetch)
            if skipped:
                print(f"  Skipping {skipped} already-scraped bill(s)")
        else:
            to_fetch = bill_ids
        print(f"  Mode: specific bills ({len(to_fetch)})")
        fetched = fetch_specific_bills(to_fetch)

    else:
        skip_ids = set(existing.keys()) if do_append else None
        print(f"  Mode: discover {args.count} most recent per chamber"
              + (f" (skipping {len(skip_ids)} known)" if skip_ids else ""))

        if args.chamber in ("house", "both"):
            start = None
            if args.start and args.start.upper().startswith("H"):
                start = int(re.search(r'\d+', args.start).group())
            fetched.extend(discover_recent_bills("H", args.count, start, skip_ids))

        if args.chamber in ("senate", "both"):
            start = None
            if args.start and args.start.upper().startswith("S"):
                start = int(re.search(r'\d+', args.start).group())
            fetched.extend(discover_recent_bills("S", args.count, start, skip_ids))

    if not fetched:
        print("\n  No new bills found.")
        sys.exit(0)

    # Parse all fetched bills
    print(f"\n  Parsing {len(fetched)} bill(s)...")
    rows = []
    for bill_id, url, html in fetched:
        try:
            row = parse_bill_page(html, bill_id, url)
            rows.append(row)
            sponsor_short = row["sponsor"][:30] if row["sponsor"] else "(none)"
            print(f"    {bill_id:8s}  {row['title'][:50]:50s}  sponsor={sponsor_short}")
            if do_append:
                check_history_changes(row, existing)
            if do_pdf and row.get("pdf_url"):
                pdf_status = download_pdf(bill_id, row["pdf_url"])
                if pdf_status not in ("skipped", "no_url"):
                    print(f"    PDF {bill_id}: {pdf_status}")
        except Exception as e:
            print(f"    ERROR parsing {bill_id}: {e}", file=sys.stderr)

    # Write outputs
    print(f"\n  Writing outputs...")
    write_csv(rows, args.csv_output, append=do_append)

    html_out = build_html(rows)
    with open(args.html_output, "w", encoding="utf-8") as f:
        f.write(html_out)
    print(f"  HTML: {os.path.abspath(args.html_output)}")

    # Console summary
    print(f"\n{'Bill':<10} {'Chamber':<8} {'Sponsor':<30} {'History':>7}  Title")
    print("-" * 95)
    for r in rows:
        print(f"{r['bill_id']:<10} {r['chamber']:<8} {r['sponsor'][:28]:<30} "
              f"{r['history_count']:>7}  {r['title'][:40]}")

    print(f"\n  Total: {len(rows)} new bill(s) scraped")


if __name__ == "__main__":
    main()
