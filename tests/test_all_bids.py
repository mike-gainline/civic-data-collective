"""
Phase 0: COMMBUYS — Full Batch Test (all 10 bids)
Runs plain HTTP GET and Cloudflare /content against every bid in test_bids.txt.
Saves results to:
  - test_results.csv         (machine-readable, open in Excel/Numbers)
  - test_results_report.html (human-readable, open in any browser)

Usage:
    CF_ACCOUNT_ID=xxx CF_API_TOKEN=xxx python3 test_all_bids.py
"""

import csv
import os
import sys
import time
from datetime import datetime
from html import escape

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
API_TOKEN   = os.environ.get("CF_API_TOKEN")
BASE_URL    = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/browser-rendering"

BIDS_FILE        = "test_bids.txt"
CSV_OUTPUT       = "test_results.csv"
HTML_OUTPUT      = "test_results_report.html"

DELAY_BETWEEN_BIDS  = 5   # seconds between bids — responsible crawling
GOTO_OPTIONS = {"waitUntil": "networkidle2", "timeout": 60000}

BID_FIELDS = [
    "bid_number", "description", "organization", "purchaser",
    "department", "fiscal_year", "type_code", "bid_type",
    "purchase_method", "bid_opening_date", "bulletin_desc",
    "unspsc_code", "contact_email",
]

BID_URL_TEMPLATE = (
    "https://www.commbuys.com/bso/external/bidDetail.sda"
    "?docId={bid}&external=true&parentUrl=bid"
)

PLAIN_GET_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def check_credentials():
    missing = [v for v in ("CF_ACCOUNT_ID", "CF_API_TOKEN") if not os.environ.get(v)]
    if missing:
        print(f"ERROR: Missing environment variables: {', '.join(missing)}")
        sys.exit(1)


def auth_headers():
    return {"Authorization": f"Bearer {API_TOKEN}", "Content-Type": "application/json"}


def fmt_time(s):
    return f"{s:.1f}s"


def extract_fields(html: str) -> dict:
    """Extract bid fields from COMMBUYS HTML using colon-terminated label matching."""
    soup = BeautifulSoup(html, "html.parser")

    label_map = {
        "bid number:":       "bid_number",
        "description:":      "description",
        "organization:":     "organization",
        "purchaser:":        "purchaser",
        "department:":       "department",
        "fiscal year:":      "fiscal_year",
        "type code:":        "type_code",
        "bid type:":         "bid_type",
        "purchase method:":  "purchase_method",
        "bid opening date:": "bid_opening_date",
        "bulletin desc:":    "bulletin_desc",
        "unspsc":            "unspsc_code",
        "info contact:":     "contact_email",
    }

    results = {f: "" for f in BID_FIELDS}
    for td in soup.find_all("td"):
        cell_text = td.get_text(separator=" ", strip=True).lower()
        for label, field in label_map.items():
            if cell_text == label or cell_text.endswith(label):
                sibling = td.find_next_sibling("td")
                if sibling:
                    value = sibling.get_text(separator=" ", strip=True)
                    if value:
                        results[field] = value
                break
    return results


def find_document_links(html: str) -> list:
    soup = BeautifulSoup(html, "html.parser")
    links = []
    for tag in soup.find_all("a", href=True):
        href = tag["href"]
        if "/bso/external/document/" in href:
            full = href if href.startswith("http") else f"https://www.commbuys.com{href}"
            links.append({"url": full, "text": tag.get_text(strip=True) or "(no label)"})
    return links


# ---------------------------------------------------------------------------
# Fetch methods
# ---------------------------------------------------------------------------

def fetch_plain_get(url: str) -> dict:
    start = time.time()
    try:
        resp = requests.get(url, headers=PLAIN_GET_HEADERS, timeout=30)
        elapsed = time.time() - start
        if resp.status_code == 200:
            return {"ok": True, "html": resp.text, "elapsed": elapsed, "status": 200}
        return {"ok": False, "html": "", "elapsed": elapsed, "status": resp.status_code, "error": f"HTTP {resp.status_code}"}
    except Exception as e:
        return {"ok": False, "html": "", "elapsed": time.time() - start, "status": "ERR", "error": str(e)[:80]}


def fetch_cf_content(url: str) -> dict:
    start = time.time()
    try:
        resp = requests.post(
            f"{BASE_URL}/content",
            headers=auth_headers(),
            json={"url": url, "gotoOptions": GOTO_OPTIONS},
            timeout=120,
        )
        elapsed = time.time() - start
        if resp.status_code == 200:
            html = resp.json().get("result", "")
            return {"ok": bool(html), "html": html, "elapsed": elapsed, "status": 200}
        return {"ok": False, "html": "", "elapsed": elapsed, "status": resp.status_code, "error": resp.text[:80]}
    except Exception as e:
        return {"ok": False, "html": "", "elapsed": time.time() - start, "status": "ERR", "error": str(e)[:80]}


# ---------------------------------------------------------------------------
# Per-bid test
# ---------------------------------------------------------------------------

def test_bid(bid_id: str, index: int, total: int) -> dict:
    url = BID_URL_TEMPLATE.format(bid=bid_id)
    print(f"\n[{index}/{total}] {bid_id}")
    print(f"        URL: {url}")

    row = {"bid_id": bid_id, "url": url}

    # --- Plain GET ---
    print("        Plain GET...", end=" ", flush=True)
    pg = fetch_plain_get(url)
    row["get_status"]  = pg["status"]
    row["get_elapsed"] = fmt_time(pg["elapsed"])
    if pg["ok"]:
        fields = extract_fields(pg["html"])
        doc_links = find_document_links(pg["html"])
        row["get_fields_found"] = sum(1 for v in fields.values() if v)
        row["doc_links"] = len(doc_links)
        row["doc_link_urls"] = "; ".join(l["url"] for l in doc_links)
        row.update({f"get_{k}": v for k, v in fields.items()})
        print(f"OK ({row['get_fields_found']}/13 fields, {len(doc_links)} doc links)")
    else:
        row["get_fields_found"] = 0
        row["doc_links"] = 0
        row["doc_link_urls"] = ""
        row.update({f"get_{k}": "" for k in BID_FIELDS})
        print(f"FAILED — {pg.get('error', '')}")

    time.sleep(2)  # brief pause between methods

    # --- Cloudflare /content ---
    print("        CF /content...", end=" ", flush=True)
    cf = fetch_cf_content(url)
    row["cf_status"]  = cf["status"]
    row["cf_elapsed"] = fmt_time(cf["elapsed"])
    if cf["ok"]:
        fields = extract_fields(cf["html"])
        row["cf_fields_found"] = sum(1 for v in fields.values() if v)
        row.update({f"cf_{k}": v for k, v in fields.items()})
        print(f"OK ({row['cf_fields_found']}/13 fields)")
    else:
        row["cf_fields_found"] = 0
        row.update({f"cf_{k}": "" for k in BID_FIELDS})
        print(f"FAILED — {cf.get('error', '')}")

    return row


# ---------------------------------------------------------------------------
# CSV output
# ---------------------------------------------------------------------------

def write_csv(rows: list):
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    with open(CSV_OUTPUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    print(f"\n  CSV saved: {CSV_OUTPUT}")


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>COMMBUYS Phase 0 Results</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
         font-size: 14px; margin: 32px; color: #222; background: #f5f5f5; }}
  h1 {{ color: #1a4480; }}
  h2 {{ color: #1a4480; margin-top: 32px; border-bottom: 2px solid #1a4480; padding-bottom: 4px; }}
  .meta {{ color: #666; margin-bottom: 24px; }}
  .summary-table {{ border-collapse: collapse; width: 100%; background: white;
                    box-shadow: 0 1px 3px rgba(0,0,0,.15); border-radius: 6px;
                    overflow: hidden; margin-bottom: 32px; }}
  .summary-table th {{ background: #1a4480; color: white; padding: 10px 12px;
                       text-align: left; font-weight: 600; }}
  .summary-table td {{ padding: 8px 12px; border-bottom: 1px solid #eee; }}
  .summary-table tr:last-child td {{ border-bottom: none; }}
  .summary-table tr:hover td {{ background: #f0f4ff; }}
  .ok  {{ color: #1d7a3c; font-weight: 600; }}
  .err {{ color: #b00020; font-weight: 600; }}
  .bid-section {{ background: white; border-radius: 6px; padding: 20px 24px;
                  margin-bottom: 24px; box-shadow: 0 1px 3px rgba(0,0,0,.12); }}
  .bid-section h3 {{ margin: 0 0 12px 0; color: #1a4480; font-size: 15px; }}
  .fields-table {{ border-collapse: collapse; width: 100%; }}
  .fields-table td {{ padding: 5px 8px; border-bottom: 1px solid #f0f0f0; vertical-align: top; }}
  .fields-table td:first-child {{ font-weight: 600; color: #555; width: 160px; white-space: nowrap; }}
  .fields-table td.missing {{ color: #999; font-style: italic; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 10px;
            font-size: 12px; font-weight: 600; margin-right: 6px; }}
  .badge-green {{ background: #d4edda; color: #155724; }}
  .badge-red   {{ background: #f8d7da; color: #721c24; }}
  .badge-blue  {{ background: #cce5ff; color: #004085; }}
  .doc-link {{ display: block; color: #1a4480; word-break: break-all; margin: 3px 0; }}
  .timing {{ color: #888; font-size: 12px; }}
  .col-get {{ background: #f8fff8; }}
  .col-cf  {{ background: #f8f8ff; }}
</style>
</head>
<body>
<h1>COMMBUYS Phase 0 — Batch Test Results</h1>
<div class="meta">
  <strong>Run at:</strong> {run_at}<br>
  <strong>Bids tested:</strong> {total_bids}<br>
  <strong>Methods:</strong> Plain HTTP GET &amp; Cloudflare /content (JS rendered)
</div>

<h2>Summary</h2>
<table class="summary-table">
<thead>
  <tr>
    <th>#</th>
    <th>Bid ID</th>
    <th>Plain GET</th>
    <th>GET Fields</th>
    <th>GET Time</th>
    <th>CF /content</th>
    <th>CF Fields</th>
    <th>CF Time</th>
    <th>Doc Links</th>
  </tr>
</thead>
<tbody>
{summary_rows}
</tbody>
</table>

<h2>Full Field Details</h2>
{detail_sections}

<h2>Recommendations</h2>
<div class="bid-section">
{recommendations}
</div>

</body>
</html>
"""

FIELD_LABELS = {
    "bid_number":      "Bid Number",
    "description":     "Description",
    "organization":    "Organization",
    "purchaser":       "Purchaser",
    "department":      "Department",
    "fiscal_year":     "Fiscal Year",
    "type_code":       "Type Code",
    "bid_type":        "Bid Type",
    "purchase_method": "Purchase Method",
    "bid_opening_date":"Bid Opening Date",
    "bulletin_desc":   "Bulletin Desc",
    "unspsc_code":     "UNSPSC Code",
    "contact_email":   "Contact Email",
}


def badge(ok, label):
    cls = "badge-green" if ok else "badge-red"
    return f'<span class="badge {cls}">{escape(str(label))}</span>'


def build_html_report(rows: list, run_at: str) -> str:
    summary_rows = []
    for i, r in enumerate(rows, 1):
        get_ok = r["get_status"] == 200
        cf_ok  = r["cf_status"] == 200
        doc_count = r.get("doc_links", 0)
        summary_rows.append(f"""
  <tr>
    <td>{i}</td>
    <td><code>{escape(r['bid_id'])}</code></td>
    <td class="{'ok' if get_ok else 'err'}">{r['get_status']}</td>
    <td>{r.get('get_fields_found',0)}/13</td>
    <td class="timing">{r['get_elapsed']}</td>
    <td class="{'ok' if cf_ok else 'err'}">{r['cf_status']}</td>
    <td>{r.get('cf_fields_found',0)}/13</td>
    <td class="timing">{r['cf_elapsed']}</td>
    <td>{'<span class="badge badge-blue">' + str(doc_count) + '</span>' if doc_count else '—'}</td>
  </tr>""")

    detail_sections = []
    for r in rows:
        field_rows = []
        for f in BID_FIELDS:
            label = FIELD_LABELS.get(f, f)
            get_val = r.get(f"get_{f}", "")
            cf_val  = r.get(f"cf_{f}", "")
            val = get_val or cf_val
            td_class = "" if val else ' class="missing"'
            field_rows.append(
                f'<tr><td>{escape(label)}</td>'
                f'<td{td_class}>{escape(val) if val else "(not found)"}</td></tr>'
            )

        doc_links_html = ""
        if r.get("doc_link_urls"):
            for link_url in r["doc_link_urls"].split("; "):
                if link_url.strip():
                    doc_links_html += f'<a class="doc-link" href="{escape(link_url)}">{escape(link_url)}</a>'
        else:
            doc_links_html = '<span style="color:#999">None found</span>'

        get_ok = r["get_status"] == 200
        cf_ok  = r["cf_status"] == 200

        detail_sections.append(f"""
<div class="bid-section">
  <h3>{escape(r['bid_id'])}</h3>
  <p>
    {badge(get_ok, f"GET {r['get_status']} · {r['get_fields_found']}/13 fields · {r['get_elapsed']}")}
    {badge(cf_ok, f"CF {r['cf_status']} · {r['cf_fields_found']}/13 fields · {r['cf_elapsed']}")}
  </p>
  <table class="fields-table">{''.join(field_rows)}</table>
  <p><strong>Document links:</strong><br>{doc_links_html}</p>
</div>""")

    # Recommendations
    get_successes = sum(1 for r in rows if r["get_status"] == 200)
    cf_successes  = sum(1 for r in rows if r["cf_status"] == 200)
    total = len(rows)
    doc_bids = [r["bid_id"] for r in rows if r.get("doc_links", 0) > 0]

    recs = [
        f"<p><strong>Plain HTTP GET:</strong> Succeeded on {get_successes}/{total} bids. "
        "COMMBUYS is server-rendered — no JavaScript execution needed. "
        "For the full pipeline, use <code>requests.get()</code> directly. "
        "This is free, fast (~1s/bid), and does not consume Cloudflare browser credits.</p>",

        f"<p><strong>Cloudflare /content:</strong> Succeeded on {cf_successes}/{total} bids. "
        "Use this as a fallback if plain GET ever starts returning incomplete HTML "
        "(e.g. if COMMBUYS adds bot detection or a CAPTCHA in the future).</p>",
    ]
    if doc_bids:
        recs.append(
            f"<p><strong>Document links found</strong> on {len(doc_bids)} bid(s): "
            + ", ".join(f"<code>{escape(b)}</code>" for b in doc_bids)
            + ". These will be handled in Phase 1 via Cloudflare Worker → S3 presigned URL pipeline.</p>"
        )
    else:
        recs.append(
            "<p><strong>No document links found</strong> in this batch. "
            "These 10 bids may not have attached documents, or the document section "
            "requires a different page or authenticated session.</p>"
        )

    return HTML_TEMPLATE.format(
        run_at=escape(run_at),
        total_bids=total,
        summary_rows="\n".join(summary_rows),
        detail_sections="\n".join(detail_sections),
        recommendations="\n".join(recs),
    )


def write_html(rows: list, run_at: str):
    html = build_html_report(rows, run_at)
    with open(HTML_OUTPUT, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"  HTML report saved: {HTML_OUTPUT}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    check_credentials()

    # Load bids
    if not os.path.exists(BIDS_FILE):
        print(f"ERROR: {BIDS_FILE} not found. Run from the project directory.")
        sys.exit(1)

    with open(BIDS_FILE) as f:
        bids = [line.strip() for line in f if line.strip()]

    total = len(bids)
    run_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    print("=" * 60)
    print("  COMMBUYS Phase 0 — Batch Test")
    print("=" * 60)
    print(f"  Bids to test: {total}")
    print(f"  Methods: Plain GET + Cloudflare /content")
    print(f"  Output files: {CSV_OUTPUT}, {HTML_OUTPUT}")
    print(f"  Account ID: {ACCOUNT_ID[:6]}...{ACCOUNT_ID[-4:]} (masked)")
    print(f"  Started: {run_at}")

    rows = []
    for i, bid_id in enumerate(bids, 1):
        row = test_bid(bid_id, i, total)
        rows.append(row)
        if i < total:
            print(f"        Waiting {DELAY_BETWEEN_BIDS}s before next bid...")
            time.sleep(DELAY_BETWEEN_BIDS)

    # Write outputs
    print("\n" + "=" * 60)
    print("  Saving results...")
    print("=" * 60)
    write_csv(rows)
    write_html(rows, run_at)

    # Print console summary
    print("\n=== FINAL SUMMARY ===\n")
    hdr = f"{'Bid ID':<38} {'GET':>5} {'Flds':>5} {'CF':>5} {'Flds':>5} {'Docs':>5}"
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        get_ok = "OK" if r["get_status"] == 200 else "FAIL"
        cf_ok  = "OK" if r["cf_status"] == 200 else "FAIL"
        print(
            f"{r['bid_id']:<38} "
            f"{get_ok:>5} {r.get('get_fields_found',0):>5} "
            f"{cf_ok:>5} {r.get('cf_fields_found',0):>5} "
            f"{r.get('doc_links',0):>5}"
        )

    get_wins = sum(1 for r in rows if r["get_status"] == 200)
    cf_wins  = sum(1 for r in rows if r["cf_status"] == 200)
    print(f"\nPlain GET success: {get_wins}/{total}")
    print(f"CF /content success: {cf_wins}/{total}")
    print(f"\nResults saved to:")
    print(f"  {os.path.abspath(CSV_OUTPUT)}")
    print(f"  {os.path.abspath(HTML_OUTPUT)}")
    print(f"\nOpen the HTML report in your browser to view full field details.")


if __name__ == "__main__":
    main()
