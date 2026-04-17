"""
COMMBUYS Bid Discovery — find active (open) bids for an org or statewide.

Uses the COMMBUYS public Open Bids list combined with an optional org filter.
No authentication required. Results include all currently-open bids
regardless of how long they've been active.

Outputs one bid ID per line to stdout (ready to feed into commbuys_scraper.py).

Usage:
    python3 commbuys_discover.py                       # EOHLC (org 1076), all open bids
    python3 commbuys_discover.py --org 1076            # explicit org
    python3 commbuys_discover.py --all-orgs            # all orgs statewide (first 25 per call)
    python3 commbuys_discover.py --statewide           # ALL statewide bids via CSV export (1,100+)
    python3 commbuys_discover.py --statewide --org 1076  # filter statewide export to one org
    python3 commbuys_discover.py --debug               # verbose output to stderr
    python3 commbuys_discover.py --dump-form           # inspect search form fields

    # Feed directly into scraper:
    python3 commbuys_scraper.py --bids $(python3 commbuys_discover.py) --append --skip-known

    # Or save to file first:
    python3 commbuys_discover.py > new_bids.txt
    cat new_bids.txt
    python3 commbuys_scraper.py --bids $(cat new_bids.txt) --append --skip-known

PAGINATION NOTE:
    COMMBUYS returns at most 25 results per anonymous search. For a single org
    (EOHLC has ~10 open bids) this is never a problem. For --all-orgs the
    statewide pool is ~1,100+ bids, so you will only get the first 25.

    To get the full statewide list without authentication, use --statewide.
    This triggers the CSV export button on the COMMBUYS search results page,
    which returns all ~1,100+ open bids in a single request. No auth required.

    Columns in the export: Bid Solicitation #, Organization Name, Blanket #,
    Buyer, Description, Bid Opening Date, Bid Holder List, Awarded Vendor(s),
    Status, Alternate Id.
"""

import argparse
import csv
import io
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

BASE_URL      = "https://www.commbuys.com"
SEARCH_PAGE   = BASE_URL + "/bso/view/search/external/advancedSearchBid.xhtml"
OPEN_BIDS_URL = SEARCH_PAGE + "?openBids=true"

DEFAULT_ORG = "1076"  # Executive Office of Housing & Livable Communities (EOHLC)

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "identity",
}
AJAX_HEADERS = {
    **REQUEST_HEADERS,
    "Accept": "application/xml, text/xml, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
    "Faces-Request": "partial/ajax",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def log(msg, debug=False):
    if debug:
        print(msg, file=sys.stderr)


def get_all_hidden(soup):
    """Collect all hidden input values from every form on the page."""
    fields = {}
    for form in soup.find_all("form"):
        for inp in form.find_all("input", type="hidden"):
            if inp.get("name"):
                fields[inp["name"]] = inp.get("value", "")
    return fields


def get_select_defaults(form):
    """Return {name: ''} for every select in the form (unselected defaults)."""
    return {sel["name"]: "" for sel in form.find_all("select") if sel.get("name")}


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def fetch_open_bids_page(session, debug=False):
    """
    GET the open-bids page. Returns (soup, hidden_fields).
    """
    resp = session.get(OPEN_BIDS_URL, headers=REQUEST_HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    hidden = get_all_hidden(soup)
    log(f"  Fetched open-bids page  ({len(hidden)} hidden fields)", debug)
    return soup, hidden


def search_open_bids_for_org(session, soup, hidden, org: str, debug=False):
    """
    Submit the bid search form with openBids=true via AJAX.

    Pass org="" to search across all orgs (returns at most 25 results due to
    COMMBUYS anonymous-user pagination limitations).
    """
    search_form = soup.find("form", id="bidSearchForm")
    if not search_form:
        raise RuntimeError("bidSearchForm not found on open-bids page")

    select_defaults = get_select_defaults(search_form)

    data = {
        **hidden,
        **select_defaults,
        "bidSearchForm": "bidSearchForm",
        "bidSearchResultsForm": "bidSearchResultsForm",
        "openBids": "true",
        "bidSearchForm:organization": org,   # "" = no org filter = statewide
        "bidSearchForm:btnBidSearch": "",
        # JSF AJAX fields
        "javax.faces.partial.ajax": "true",
        "javax.faces.source": "bidSearchForm:btnBidSearch",
        "javax.faces.partial.execute": "@all",
        "javax.faces.partial.render": "bidSearchResultsForm:results",
    }

    org_label = f"org={org}" if org else "all orgs"
    log(f"  POSTing {org_label} + openBids=true ...", debug)
    resp = session.post(
        SEARCH_PAGE,
        data=data,
        headers={**AJAX_HEADERS, "Referer": OPEN_BIDS_URL},
        timeout=30,
    )
    log(f"  Response: HTTP {resp.status_code}  Length: {len(resp.text)}", debug)

    # Extract the single CDATA block that contains the results HTML
    cdata_match = re.search(r'<!\[CDATA\[(.*?)\]\]>', resp.text, re.DOTALL)
    if not cdata_match:
        log("  WARNING: No CDATA in response — search may have failed", debug)
        return ""
    return cdata_match.group(1)


def parse_bid_ids(results_html: str, org: str, debug=False) -> list[str]:
    """
    Extract bid IDs from results HTML.

    When org is non-empty, filters to that org via the bid-ID prefix
    (format: BD-{YY}-{ORG_ID}-{DEPT}-{TYPE}-{SEQ}).
    When org is "" all bid IDs are returned regardless of org.
    """
    soup = BeautifulSoup(results_html, "html.parser")
    bid_ids = []
    seen = set()

    # Strategy 1: href links with docId parameter
    for a in soup.find_all("a", href=True):
        m = re.search(r"docId=(BD-[A-Z0-9\-]+)", a["href"])
        if m:
            bid_id = m.group(1)
            if bid_id not in seen:
                seen.add(bid_id)
                bid_ids.append(bid_id)

    # Filter: keep only bids for the requested org (skip when all-orgs mode)
    # Bid ID format: BD-YY-ORGID-... so org is the 3rd segment
    if org:
        bid_ids = [b for b in bid_ids if b.split("-")[2] == org]

    empty = soup.find(class_="ui-datatable-empty-message")
    if empty:
        log(f"  Results: {empty.get_text(strip=True)}", debug)
    else:
        org_label = f"org {org}" if org else "all orgs (statewide)"
        log(f"  Results: {len(bid_ids)} bid(s) for {org_label}", debug)

    return bid_ids


def get_result_count(results_html):
    """Return total result count from paginator text (e.g., '1-25 of 47')."""
    soup = BeautifulSoup(results_html, "html.parser")
    pag = soup.find(class_="ui-paginator-current")
    if pag:
        m = re.search(r"of (\d+)", pag.get_text())
        if m:
            return int(m.group(1))
    return 0


def discover_bids(org: str = DEFAULT_ORG, debug: bool = False) -> list[str]:
    """
    Return currently-open bid IDs for the given org (or all orgs when org="").

    Uses the public COMMBUYS Open Bids list — no authentication required.
    COMMBUYS caps anonymous results at 25 per page and does not expose
    pagination to anonymous users, so this always returns at most 25 bids.
    For single orgs with few open bids (e.g. EOHLC ≤ 25) this is not a
    problem. For all-orgs statewide (~1,100 bids) you will only get the
    first 25 — use the weekly PDF for a complete statewide snapshot.
    """
    session = requests.Session()
    soup, hidden = fetch_open_bids_page(session, debug)

    results_html = search_open_bids_for_org(session, soup, hidden, org, debug)
    if not results_html:
        return []

    bid_ids = parse_bid_ids(results_html, org, debug)

    total = get_result_count(results_html)
    if total > len(bid_ids):
        log(f"  NOTE: {total} total results but only {len(bid_ids)} returned "
            f"(COMMBUYS anonymous pagination cap).", debug)

    return bid_ids


# ---------------------------------------------------------------------------
# Statewide CSV export (all open bids, no auth required)
# ---------------------------------------------------------------------------

# Button ID for the CSV export on the bid search results form.
# COMMBUYS has three export buttons (j_idt417=PDF, j_idt419=XLS, j_idt421=CSV).
# These IDs are server-generated and could theoretically change after a
# COMMBUYS upgrade; if the export stops working, run --dump-form to find them.
_CSV_EXPORT_BUTTON = "bidSearchResultsForm:bidResultId:j_idt421"


def export_statewide_csv(
    org: str = "",
    debug: bool = False,
) -> list[dict]:
    """
    Return all currently-open bids statewide by triggering the COMMBUYS CSV
    export button. No authentication required.

    Each returned dict has keys:
        bid_id, org_name, blanket_nbr, buyer, description,
        bid_opening_date, bid_holder_list, awarded_vendors, status, alternate_id

    If org is non-empty, results are filtered to that org by matching the
    third segment of the bid ID (e.g. "1076" in "BD-26-1076-...").
    """
    session = requests.Session()

    # Step 1: GET the open-bids page to establish session and grab hidden fields.
    log("  Fetching open-bids page...", debug)
    resp = session.get(OPEN_BIDS_URL, headers=REQUEST_HEADERS, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    hidden = {}
    for form in soup.find_all("form"):
        for inp in form.find_all("input", type="hidden"):
            if inp.get("name"):
                hidden[inp["name"]] = inp.get("value", "")

    search_form = soup.find("form", id="bidSearchForm")
    if not search_form:
        raise RuntimeError("bidSearchForm not found on open-bids page")
    select_defaults = get_select_defaults(search_form)

    # Step 2: Submit the search form via AJAX (all orgs, openBids=true) to
    # load results into the server-side view state. The response contains an
    # updated ViewState token we need for the next step.
    log("  Running AJAX search (all orgs, openBids=true)...", debug)
    search_data = {
        **hidden,
        **select_defaults,
        "bidSearchForm": "bidSearchForm",
        "bidSearchResultsForm": "bidSearchResultsForm",
        "openBids": "true",
        "bidSearchForm:organization": "",   # all orgs
        "bidSearchForm:btnBidSearch": "",
        "javax.faces.partial.ajax": "true",
        "javax.faces.source": "bidSearchForm:btnBidSearch",
        "javax.faces.partial.execute": "@all",
        "javax.faces.partial.render": "bidSearchResultsForm:results",
    }
    resp2 = session.post(
        SEARCH_PAGE,
        data=search_data,
        headers={**AJAX_HEADERS, "Referer": OPEN_BIDS_URL},
        timeout=30,
    )
    resp2.raise_for_status()
    log(f"  AJAX search response: HTTP {resp2.status_code}  "
        f"Length: {len(resp2.text)}", debug)

    # Extract the updated ViewState from the AJAX response. JSF embeds it as:
    #   "javax.faces.ViewState","<token>"
    vs_match = re.search(r'"javax\.faces\.ViewState"\s*,\s*"(.*?)"', resp2.text)
    new_viewstate = vs_match.group(1) if vs_match else hidden.get(
        "javax.faces.ViewState", ""
    )
    log(f"  ViewState updated: {new_viewstate[:30]}...", debug)

    # Confirm the result count so we know the export is worth running.
    cdata = re.search(r'<!\[CDATA\[(.*?)\]\]>', resp2.text, re.DOTALL)
    if cdata:
        total = get_result_count(cdata.group(1))
        log(f"  COMMBUYS reports {total} open bids statewide.", debug)

    # Step 3: Trigger the CSV export button. This is a regular (non-AJAX) form
    # submit on the results form that returns the full result set as a CSV file.
    # We must include all search form fields so the server can reconstruct the
    # query, plus the updated ViewState from the AJAX step above.
    log("  Requesting CSV export...", debug)
    export_data = {
        **hidden,
        **select_defaults,
        "bidSearchForm": "bidSearchForm",
        "bidSearchResultsForm": "bidSearchResultsForm",
        "openBids": "true",
        "bidSearchForm:organization": "",
        "javax.faces.ViewState": new_viewstate,
        _CSV_EXPORT_BUTTON: _CSV_EXPORT_BUTTON,
    }
    resp3 = session.post(
        SEARCH_PAGE,
        data=export_data,
        headers={**REQUEST_HEADERS, "Referer": OPEN_BIDS_URL},
        timeout=60,
    )
    resp3.raise_for_status()

    ct = resp3.headers.get("Content-Type", "")
    if "csv" not in ct and "text" not in ct:
        raise RuntimeError(
            f"Expected CSV response but got Content-Type: {ct!r}. "
            "The export button ID may have changed — run --dump-form to inspect."
        )

    log(f"  Received {len(resp3.content):,} bytes  Content-Type: {ct}", debug)

    # Parse the CSV (UTF-8 with BOM).
    text = resp3.content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))

    column_map = {
        "Bid Solicitation #": "bid_id",
        "Organization Name":  "org_name",
        "Blanket #":          "blanket_nbr",
        "Buyer":              "buyer",
        "Description":        "description",
        "Bid Opening Date":   "bid_opening_date",
        "Bid Holder List":    "bid_holder_list",
        "Awarded Vendor(s)":  "awarded_vendors",
        "Status":             "status",
        "Alternate Id":       "alternate_id",
    }

    rows = []
    for raw in reader:
        row = {column_map.get(k, k): v for k, v in raw.items()}
        # Filter to org if requested (match third segment of bid ID).
        # Bid ID format: BD-YY-ORGID-DEPT-TYPE-SEQ; guard against short IDs.
        if org:
            parts = row.get("bid_id", "").split("-")
            if len(parts) < 3 or parts[2] != org:
                continue
        rows.append(row)

    log(f"  Parsed {len(rows)} bid(s)"
        + (f" for org {org}" if org else " (all orgs)"), debug)
    return rows


# ---------------------------------------------------------------------------
# Award status update (writes to SQLite)
# ---------------------------------------------------------------------------

def update_bid_awards(db_path: str, org: str = "", debug: bool = False) -> int:
    """
    Refresh bid_status and awarded_vendors in the SQLite DB using the
    statewide CSV export (no auth required).

    Only bids that already exist in the DB are updated — this never inserts
    new rows. Returns the number of rows updated.

    The statewide export only includes currently-open bids, so bids that have
    already closed and left the export keep whatever award data was last written.
    """
    rows = export_statewide_csv(org=org, debug=debug)
    if not rows:
        log("  No export data — skipping award update.", debug)
        return 0

    now = datetime.now(timezone.utc).isoformat()
    updated = 0

    conn = sqlite3.connect(db_path)
    try:
        for row in rows:
            bid_id = row.get("bid_id", "").strip()
            if not bid_id:
                continue
            status = row.get("status", "").strip()
            awarded = row.get("awarded_vendors", "").strip()

            cur = conn.execute(
                """
                UPDATE bids
                   SET bid_status         = ?,
                       awarded_vendors    = ?,
                       awards_updated_at  = ?
                 WHERE bid_id = ?
                """,
                (status, awarded, now, bid_id),
            )
            if cur.rowcount:
                updated += 1
                log(f"  {bid_id}: status={status!r}  awarded={awarded!r}", debug)

        conn.commit()
    finally:
        conn.close()

    log(f"  Award update complete: {updated} bid(s) updated.", debug)
    return updated


# ---------------------------------------------------------------------------
# Dump form (debugging)
# ---------------------------------------------------------------------------

def dump_form(session):
    """Print the search form fields for inspection."""
    resp = session.get(OPEN_BIDS_URL, headers=REQUEST_HEADERS, timeout=30)
    soup = BeautifulSoup(resp.text, "html.parser")
    form = soup.find("form", id="bidSearchForm")
    if not form:
        print("bidSearchForm not found on page.")
        return

    print(f"=== bidSearchForm fields ===")
    for inp in form.find_all(["input", "select", "textarea"]):
        n = inp.get("name") or inp.get("id") or "(no name)"
        t = inp.get("type") or inp.name
        v = inp.get("value", "")
        print(f"  [{t:12}] {n!r:50s}  = {v[:40]!r}")

    print(f"\n=== Sample open bids (first 3) ===")
    results_div = soup.find("div", id="bidSearchResultsForm:bidResultId")
    if results_div:
        tbody = results_div.find("tbody")
        if tbody:
            for tr in tbody.find_all("tr")[:3]:
                print(f"  {tr.get_text(separator=' | ', strip=True)[:120]}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Discover currently-open COMMBUYS bids for an org.",
        epilog="Pipe output into commbuys_scraper.py --bids to scrape new bids.",
    )
    ap.add_argument("--org",        default=None, metavar="ORG_ID",
                    help=f"Org ID to filter (default: {DEFAULT_ORG} = EOHLC for normal mode; "
                         "no filter for --statewide). Use with --statewide to filter the "
                         "full export to one org.")
    ap.add_argument("--all-orgs",   action="store_true",
                    help="Return bids across all orgs statewide. "
                         "NOTE: returns at most 25 due to COMMBUYS anonymous pagination limits. "
                         "Use --statewide for a complete statewide list.")
    ap.add_argument("--statewide",  action="store_true",
                    help="Export ALL open bids statewide via the COMMBUYS CSV export button "
                         "(~1,100+ bids, no auth required). Combine with --org to filter. "
                         "Outputs one bid ID per line (same as default mode).")
    ap.add_argument("--update-awards", metavar="DB_PATH",
                    help="Refresh bid_status and awarded_vendors in the given SQLite DB "
                         "from the statewide CSV export. Use with --org to filter. "
                         "Prints count of updated rows to stdout.")
    ap.add_argument("--dump-form",  action="store_true",
                    help="Inspect the search form fields and sample results (debugging)")
    ap.add_argument("--debug",      action="store_true",
                    help="Print verbose debug info to stderr")
    args = ap.parse_args()

    if args.dump_form:
        dump_form(requests.Session())
        return

    if args.update_awards:
        org_filter = args.org or ""
        org_label = f"org {org_filter}" if org_filter else "all orgs"
        log(f"Updating award status from statewide export ({org_label})...", args.debug)
        try:
            n = update_bid_awards(args.update_awards, org=org_filter, debug=args.debug)
        except Exception as e:
            print(f"ERROR: {e}", file=sys.stderr)
            sys.exit(1)
        print(f"Updated {n} bid(s).")
        return

    if args.statewide:
        statewide_org = args.org or ""   # no org filter by default in statewide mode
        org_label = f"org {statewide_org}" if statewide_org else "all orgs statewide"
        log(f"Exporting all open bids for {org_label} via CSV export...", args.debug)
        try:
            rows = export_statewide_csv(org=statewide_org, debug=args.debug)
        except Exception as e:
            print(f"ERROR: {e}", file=sys.stderr)
            sys.exit(1)
        if not rows:
            print(f"No open bids found for {org_label}.", file=sys.stderr)
            sys.exit(0)
        log(f"\nFound {len(rows)} open bid(s) for {org_label}:", args.debug)
        for row in rows:
            print(row["bid_id"])
        return

    org = "" if args.all_orgs else (args.org or DEFAULT_ORG)
    org_label = "all orgs statewide" if args.all_orgs else f"org {org}"
    log(f"Discovering open bids for {org_label}...", args.debug)

    if args.all_orgs:
        print("WARNING: --all-orgs returns at most 25 bids (COMMBUYS pagination limit).",
              file=sys.stderr)
        print("For a complete statewide list use --statewide instead.",
              file=sys.stderr)

    try:
        bid_ids = discover_bids(org=org, debug=args.debug)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    if not bid_ids:
        print(f"No open bids found for {org_label}.", file=sys.stderr)
        sys.exit(0)

    log(f"\nFound {len(bid_ids)} open bid(s) for {org_label}:", args.debug)
    for bid_id in bid_ids:
        print(bid_id)


if __name__ == "__main__":
    main()
