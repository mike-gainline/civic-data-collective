"""
Phase 0: Cloudflare Browser Rendering API — COMMBUYS Proof of Concept
Tests /scrape, /content (rendered + static), and /crawl endpoints against
a single Massachusetts COMMBUYS bid detail page.

Usage:
    pip install requests beautifulsoup4
    CF_ACCOUNT_ID=xxx CF_API_TOKEN=xxx python test_cloudflare_api.py
"""

import os
import sys
import time
import textwrap
from datetime import datetime

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
API_TOKEN = os.environ.get("CF_API_TOKEN")

TEST_BID = "BD-26-1076-OCDDE-OCD01-126185"
TARGET_URL = (
    f"https://www.commbuys.com/bso/external/bidDetail.sda"
    f"?docId={TEST_BID}&external=true&parentUrl=bid"
)

BASE_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/browser-rendering"

GOTO_OPTIONS = {
    "waitUntil": "networkidle2",
    "timeout": 60000,
}

DELAY_BETWEEN_CALLS = 5  # seconds — responsible crawling
CRAWL_POLL_INTERVAL = 10  # seconds
CRAWL_MAX_WAIT = 120  # seconds

# Fields to extract from the bid detail page
BID_FIELDS = [
    "bid_number",
    "description",
    "organization",
    "purchaser",
    "department",
    "fiscal_year",
    "type_code",
    "bid_type",
    "purchase_method",
    "bid_opening_date",
    "bulletin_desc",
    "unspsc_code",
    "contact_email",
]

RAW_HTML_OUTPUT = "commbuys_raw_response.html"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def check_credentials():
    """Abort early if environment variables are missing."""
    missing = []
    if not ACCOUNT_ID:
        missing.append("CF_ACCOUNT_ID")
    if not API_TOKEN:
        missing.append("CF_API_TOKEN")
    if missing:
        print(f"ERROR: Missing required environment variables: {', '.join(missing)}")
        print("Set them before running:  export CF_ACCOUNT_ID=xxx  CF_API_TOKEN=xxx")
        sys.exit(1)


def auth_headers():
    return {
        "Authorization": f"Bearer {API_TOKEN}",
        "Content-Type": "application/json",
    }


def fmt_size(n_bytes):
    if n_bytes >= 1024 * 1024:
        return f"{n_bytes / 1024 / 1024:.1f} MB"
    if n_bytes >= 1024:
        return f"{n_bytes / 1024:.1f} KB"
    return f"{n_bytes} B"


def fmt_time(seconds):
    return f"{seconds:.1f}s"


def section(title):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


def step(msg):
    print(f"\n>>> {msg}")


def ok(msg):
    print(f"    OK  {msg}")


def warn(msg):
    print(f"    !!  {msg}")


# ---------------------------------------------------------------------------
# BeautifulSoup extraction
# ---------------------------------------------------------------------------

def extract_fields(html: str) -> dict:
    """
    Parse COMMBUYS bid detail HTML and extract known fields.

    COMMBUYS renders label/value pairs as adjacent <td> elements where the
    label cell text ends with a colon (e.g. "Description:").  We match on
    the exact colon-terminated label to avoid hitting column headers that
    share the same word (e.g. the "Description" table header).
    """
    soup = BeautifulSoup(html, "html.parser")

    # Exact colon-terminated label text → field name (case-insensitive)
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
        "unspsc":            "unspsc_code",   # no colon — varies
        "info contact:":     "contact_email",
    }

    results = {f: None for f in BID_FIELDS}

    for td in soup.find_all("td"):
        cell_text = td.get_text(separator=" ", strip=True).lower()
        for label, field in label_map.items():
            # Must end with the label (handles "Pre Bid Conference:Bulletin Desc:")
            if cell_text == label or cell_text.endswith(label):
                sibling = td.find_next_sibling("td")
                if sibling:
                    value = sibling.get_text(separator=" ", strip=True)
                    if value:
                        results[field] = value
                break

    return results


def find_document_links(html: str) -> list:
    """Return all hrefs containing /bso/external/document/"""
    soup = BeautifulSoup(html, "html.parser")
    links = []
    for tag in soup.find_all("a", href=True):
        href = tag["href"]
        if "/bso/external/document/" in href:
            full = href if href.startswith("http") else f"https://www.commbuys.com{href}"
            text = tag.get_text(strip=True) or "(no link text)"
            links.append({"url": full, "text": text})
    return links


def html_has_bid_content(html: str) -> bool:
    """Quick sanity check — does the HTML look like a bid page?"""
    markers = ["bidDetail", "Bid Number", "bid_number", TEST_BID.split("-")[-1]]
    lower = html.lower()
    return any(m.lower() in lower for m in markers)


# ---------------------------------------------------------------------------
# Test 1: /scrape
# ---------------------------------------------------------------------------

def test_scrape() -> dict:
    section("TEST 1: /scrape endpoint")
    step(f"POST {BASE_URL}/scrape")
    print(f"    Target URL: {TARGET_URL}")
    print(f"    Selector: table  |  waitUntil: networkidle2  |  timeout: 60s")

    payload = {
        "url": TARGET_URL,
        "elements": [{"selector": "table"}],
        "gotoOptions": GOTO_OPTIONS,
    }

    start = time.time()
    try:
        resp = requests.post(
            f"{BASE_URL}/scrape",
            headers=auth_headers(),
            json=payload,
            timeout=120,
        )
        elapsed = time.time() - start
        size = len(resp.content)

        ok(f"HTTP {resp.status_code}  |  {fmt_time(elapsed)}  |  {fmt_size(size)}")

        data_returned = False
        notes = ""

        if resp.status_code == 200:
            body = resp.json()
            # The API returns result as a list of {selector, results:[{html,...}]}
            raw = body.get("result", [])
            elements = raw if isinstance(raw, list) else raw.get("elements", [])
            if elements:
                tables_found = len(elements)
                total_html = 0
                for e in elements:
                    inner = e.get("results") or []
                    for item in inner:
                        total_html += len(item.get("html", ""))
                ok(f"Scraped {tables_found} table element(s), ~{fmt_size(total_html)} of HTML")
                data_returned = True
                notes = f"{tables_found} table(s) found"
            else:
                warn("No elements returned in response")
                notes = "No elements returned"
        else:
            warn(f"Non-200 response: {resp.text[:300]}")
            notes = resp.text[:100]

        return {
            "endpoint": "/scrape",
            "status": resp.status_code,
            "elapsed": elapsed,
            "data_returned": data_returned,
            "notes": notes,
            "html": None,
        }

    except requests.exceptions.Timeout:
        elapsed = time.time() - start
        warn("Request timed out after 120s")
        return {"endpoint": "/scrape", "status": "TIMEOUT", "elapsed": elapsed,
                "data_returned": False, "notes": "Client timeout", "html": None}
    except Exception as e:
        elapsed = time.time() - start
        warn(f"Request failed: {e}")
        return {"endpoint": "/scrape", "status": "ERROR", "elapsed": elapsed,
                "data_returned": False, "notes": str(e)[:80], "html": None}


# ---------------------------------------------------------------------------
# Test 2: /content (rendered)
# ---------------------------------------------------------------------------

def test_content_rendered() -> dict:
    section("TEST 2: /content endpoint  (JavaScript rendered)")
    step(f"POST {BASE_URL}/content")
    print(f"    render: true (default)  |  waitUntil: networkidle2  |  timeout: 60s")

    payload = {
        "url": TARGET_URL,
        "gotoOptions": GOTO_OPTIONS,
    }

    start = time.time()
    try:
        resp = requests.post(
            f"{BASE_URL}/content",
            headers=auth_headers(),
            json=payload,
            timeout=120,
        )
        elapsed = time.time() - start
        size = len(resp.content)

        ok(f"HTTP {resp.status_code}  |  {fmt_time(elapsed)}  |  {fmt_size(size)}")

        html = None
        data_returned = False
        notes = ""
        extracted = {}
        doc_links = []

        if resp.status_code == 200:
            body = resp.json()
            html = body.get("result", "")
            if html:
                data_returned = True
                has_content = html_has_bid_content(html)
                notes = "Bid content present" if has_content else "HTML returned but bid content unclear"
                ok(f"Full HTML length: {fmt_size(len(html))}")
                ok(f"Bid content detected: {has_content}")

                # Save raw HTML
                with open(RAW_HTML_OUTPUT, "w", encoding="utf-8") as f:
                    f.write(html)
                ok(f"Raw HTML saved to: {RAW_HTML_OUTPUT}")

                # Extract fields
                step("Parsing bid fields with BeautifulSoup...")
                extracted = extract_fields(html)
                doc_links = find_document_links(html)

                found = sum(1 for v in extracted.values() if v)
                ok(f"Extracted {found}/{len(BID_FIELDS)} fields")
                ok(f"Document links found: {len(doc_links)}")
            else:
                warn("Empty result in response body")
                notes = "Empty result"
        else:
            warn(f"Non-200 response: {resp.text[:300]}")
            notes = resp.text[:100]

        return {
            "endpoint": "/content (render)",
            "status": resp.status_code,
            "elapsed": elapsed,
            "data_returned": data_returned,
            "notes": notes,
            "html": html,
            "extracted": extracted,
            "doc_links": doc_links,
        }

    except requests.exceptions.Timeout:
        elapsed = time.time() - start
        warn("Request timed out after 120s")
        return {"endpoint": "/content (render)", "status": "TIMEOUT", "elapsed": elapsed,
                "data_returned": False, "notes": "Client timeout", "html": None,
                "extracted": {}, "doc_links": []}
    except Exception as e:
        elapsed = time.time() - start
        warn(f"Request failed: {e}")
        return {"endpoint": "/content (render)", "status": "ERROR", "elapsed": elapsed,
                "data_returned": False, "notes": str(e)[:80], "html": None,
                "extracted": {}, "doc_links": []}


# ---------------------------------------------------------------------------
# Test 2b: /content (static — render: false)
# ---------------------------------------------------------------------------

def test_content_static() -> dict:
    section("TEST 2b: Plain HTTP GET (no browser rendering)")
    step(f"GET {TARGET_URL}")
    print("    This tests whether COMMBUYS serves usable HTML without any browser.")
    print("    If it works, this is free and skips Cloudflare entirely.")

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.5",
    }

    start = time.time()
    try:
        resp = requests.get(TARGET_URL, headers=headers, timeout=30)
        elapsed = time.time() - start
        size = len(resp.content)

        ok(f"HTTP {resp.status_code}  |  {fmt_time(elapsed)}  |  {fmt_size(size)}")

        data_returned = False
        notes = ""
        static_extracted = {}

        if resp.status_code == 200:
            html = resp.text
            has_content = html_has_bid_content(html)
            ok(f"Full HTML length: {fmt_size(len(html))}")
            ok(f"Bid content detected: {has_content}")

            static_extracted = extract_fields(html)
            found = sum(1 for v in static_extracted.values() if v)
            ok(f"Extracted {found}/{len(BID_FIELDS)} fields (no browser)")

            if found >= 5:
                data_returned = True
                notes = "Plain HTTP works — Cloudflare rendering may not be needed"
            elif has_content:
                data_returned = True
                notes = "Some content returned but fields sparse — rendering helps"
            else:
                notes = "No bid data in plain HTML — JS rendering required"
        else:
            warn(f"Non-200 response: {resp.status_code}")
            notes = f"HTTP {resp.status_code}"

        return {
            "endpoint": "plain GET (no CF)",
            "status": resp.status_code,
            "elapsed": elapsed,
            "data_returned": data_returned,
            "notes": notes,
            "extracted": static_extracted,
        }

    except requests.exceptions.Timeout:
        elapsed = time.time() - start
        warn("Request timed out after 30s")
        return {"endpoint": "plain GET (no CF)", "status": "TIMEOUT", "elapsed": elapsed,
                "data_returned": False, "notes": "Client timeout", "extracted": {}}
    except Exception as e:
        elapsed = time.time() - start
        warn(f"Request failed: {e}")
        return {"endpoint": "plain GET (no CF)", "status": "ERROR", "elapsed": elapsed,
                "data_returned": False, "notes": str(e)[:80], "extracted": {}}


# ---------------------------------------------------------------------------
# Test 3: /crawl (async — submit + poll)
# ---------------------------------------------------------------------------

def test_crawl() -> dict:
    section("TEST 3: /crawl endpoint  (async)")
    step(f"POST {BASE_URL}/crawl  — submitting job...")

    payload = {
        "url": TARGET_URL,
        "limit": 1,
        "formats": ["html", "markdown"],
        "gotoOptions": GOTO_OPTIONS,
    }

    overall_start = time.time()

    try:
        resp = requests.post(
            f"{BASE_URL}/crawl",
            headers=auth_headers(),
            json=payload,
            timeout=60,
        )

        if resp.status_code not in (200, 201, 202):
            warn(f"Crawl submission failed: HTTP {resp.status_code}")
            warn(resp.text[:300])
            return {
                "endpoint": "/crawl",
                "status": resp.status_code,
                "elapsed": time.time() - overall_start,
                "data_returned": False,
                "notes": f"Submission failed: {resp.text[:80]}",
            }

        raw_body = resp.json()
        # Normalise: the API may return a plain string (immediate HTML/markdown result)
        # or a dict with an "id" / "result" key for async polling.
        if not isinstance(raw_body, dict):
            # Immediate non-dict response — treat as completed content
            ok("Response returned immediately as raw content (no async job)")
            elapsed = time.time() - overall_start
            data_returned = bool(raw_body)
            notes = "Immediate content response, 1 page"
            return {
                "endpoint": "/crawl",
                "status": resp.status_code,
                "elapsed": elapsed,
                "data_returned": data_returned,
                "notes": notes,
            }
        body = raw_body
        # Submission response: {"success": true, "result": "<uuid-job-id>"}
        # The result field is the job ID string.
        result_val = body.get("result")
        if isinstance(result_val, str):
            job_id = result_val  # UUID string IS the job ID
        elif isinstance(result_val, dict):
            job_id = result_val.get("id") or body.get("id") or body.get("jobId")
        else:
            job_id = body.get("id") or body.get("jobId")

        if not job_id:
            ok("Response returned immediately (no job ID in response)")
            elapsed = time.time() - overall_start
            return {
                "endpoint": "/crawl",
                "status": resp.status_code,
                "elapsed": elapsed,
                "data_returned": False,
                "notes": "No job ID returned",
            }

        ok(f"Job submitted, ID: {job_id}")
        step(f"Polling every {CRAWL_POLL_INTERVAL}s for up to {CRAWL_MAX_WAIT}s...")

        poll_url = f"{BASE_URL}/crawl/{job_id}"
        deadline = time.time() + CRAWL_MAX_WAIT
        poll_count = 0

        while time.time() < deadline:
            time.sleep(CRAWL_POLL_INTERVAL)
            poll_count += 1
            elapsed_so_far = time.time() - overall_start
            print(f"    Poll #{poll_count}  ({fmt_time(elapsed_so_far)} elapsed)...", end=" ", flush=True)

            poll_resp = requests.get(poll_url, headers=auth_headers(), timeout=30)
            poll_body = poll_resp.json()
            job_status = (
                poll_body.get("status")
                or poll_body.get("result", {}).get("status", "unknown")
            )
            print(f"status={job_status}")

            if job_status == "disallowed":
                elapsed = time.time() - overall_start
                warn("Crawl was disallowed by the target site or robots.txt rules.")
                return {
                    "endpoint": "/crawl",
                    "status": poll_resp.status_code,
                    "elapsed": elapsed,
                    "data_returned": False,
                    "notes": "Disallowed by target site",
                }

            if job_status in ("complete", "completed", "done", "success"):
                elapsed = time.time() - overall_start
                result = poll_body.get("result", {}) or {}
                if isinstance(result, dict):
                    # Records contain url, status, html, markdown per page
                    records = result.get("records") or result.get("pages") or []
                elif isinstance(result, list):
                    records = result
                else:
                    records = []
                data_returned = bool(records)
                total = result.get("total", len(records)) if isinstance(result, dict) else len(records)
                if records:
                    ok(f"Crawl complete — {len(records)}/{total} record(s) returned in {fmt_time(elapsed)}")
                    notes = f"{len(records)} record(s) crawled"
                else:
                    ok(f"Crawl complete — no records in response (total={total})")
                    notes = "Completed but no records content"
                return {
                    "endpoint": "/crawl",
                    "status": poll_resp.status_code,
                    "elapsed": elapsed,
                    "data_returned": data_returned,
                    "notes": notes,
                }

            if job_status in ("error", "failed"):
                elapsed = time.time() - overall_start
                msg = poll_body.get("error") or poll_body.get("message") or "Unknown error"
                warn(f"Crawl job failed: {msg}")
                return {
                    "endpoint": "/crawl",
                    "status": poll_resp.status_code,
                    "elapsed": elapsed,
                    "data_returned": False,
                    "notes": f"Job failed: {str(msg)[:80]}",
                }

        # Timed out waiting
        elapsed = time.time() - overall_start
        warn(f"Crawl did not complete within {CRAWL_MAX_WAIT}s")
        return {
            "endpoint": "/crawl",
            "status": "TIMEOUT",
            "elapsed": elapsed,
            "data_returned": False,
            "notes": f"Job still running after {CRAWL_MAX_WAIT}s",
        }

    except requests.exceptions.Timeout:
        elapsed = time.time() - overall_start
        warn("Request timed out")
        return {"endpoint": "/crawl", "status": "TIMEOUT", "elapsed": elapsed,
                "data_returned": False, "notes": "Client timeout"}
    except Exception as e:
        elapsed = time.time() - overall_start
        warn(f"Request failed: {e}")
        return {"endpoint": "/crawl", "status": "ERROR", "elapsed": elapsed,
                "data_returned": False, "notes": str(e)[:80]}


# ---------------------------------------------------------------------------
# Final report
# ---------------------------------------------------------------------------

def print_report(results: list, content_result: dict):
    section("CLOUDFLARE API TEST RESULTS")
    print(f"Test Bid:  {TEST_BID}")
    print(f"Target:    {TARGET_URL}")
    print(f"Run at:    {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")

    # Table header
    col = [28, 8, 14, 14, 30]
    def row(*cells):
        parts = [str(c).ljust(w) for c, w in zip(cells, col)]
        print("| " + " | ".join(parts) + " |")

    separator = "+-" + "-+-".join("-" * w for w in col) + "-+"
    print(separator)
    row("Endpoint", "Status", "Response Time", "Data Returned", "Notes")
    print(separator)
    for r in results:
        row(
            r["endpoint"],
            str(r["status"]),
            fmt_time(r["elapsed"]) if isinstance(r["elapsed"], float) else r["elapsed"],
            "Yes" if r["data_returned"] else "No",
            r.get("notes", "")[:28],
        )
    print(separator)

    # Extracted fields
    print("\n=== EXTRACTED FIELDS (from /content rendered) ===")
    extracted = content_result.get("extracted", {})
    if extracted:
        for field in BID_FIELDS:
            value = extracted.get(field) or "(not found)"
            print(f"  {field:<20} {value}")
    else:
        print("  (no fields extracted — /content test may have failed)")

    # Document links
    print("\n=== DOCUMENT LINKS FOUND ===")
    doc_links = content_result.get("doc_links", [])
    if doc_links:
        for link in doc_links:
            print(f"  {link['text']}")
            print(f"    {link['url']}")
    else:
        print("  None found")
    print()
    print("  NOTE: Document downloads will be handled in a later phase via")
    print("  Cloudflare Worker → S3 presigned URL pipeline.")

    # Recommendations
    print("\n=== RECOMMENDATIONS ===")
    rendered = next((r for r in results if r["endpoint"] == "/content (render)"), None)
    static   = next((r for r in results if r["endpoint"] == "plain GET (no CF)"), None)
    crawl    = next((r for r in results if r["endpoint"] == "/crawl"), None)
    scrape   = next((r for r in results if r["endpoint"] == "/scrape"), None)

    recs = []

    if static and static["data_returned"] and "Plain HTTP works" in static.get("notes", ""):
        recs.append(
            "Plain HTTP GET works: No Cloudflare browser rendering needed at all. "
            "This is free, fast, and simple — use requests.get() directly."
        )
    elif rendered and rendered["data_returned"]:
        recs.append(
            "JS rendering required: Use /content with render=true (default). "
            "COMMBUYS appears to need JavaScript execution to populate bid fields."
        )

    if scrape and scrape["data_returned"]:
        recs.append(
            "/scrape works: For structured table extraction you can use /scrape with "
            "selector='table' instead of parsing the full page yourself."
        )

    if crawl and crawl["data_returned"]:
        recs.append(
            "/crawl works: Useful if you need markdown output for LLM processing "
            "or want to crawl multiple pages in one call."
        )
    elif crawl and "disallowed" in crawl.get("notes", "").lower():
        recs.append(
            "/crawl was disallowed: Stick to /scrape or /content for COMMBUYS."
        )

    if not recs:
        recs.append(
            "All tests produced errors or no data. Check your CF_ACCOUNT_ID and "
            "CF_API_TOKEN, and verify the Browser Rendering API is enabled on your account."
        )

    for i, rec in enumerate(recs, 1):
        print(f"\n  {i}. " + textwrap.fill(rec, width=70, subsequent_indent="     "))

    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    check_credentials()

    print("=" * 60)
    print("  COMMBUYS × Cloudflare Browser Rendering — Phase 0 Test")
    print("=" * 60)
    print(f"  Bid:    {TEST_BID}")
    print(f"  URL:    {TARGET_URL}")
    print(f"  Delay between calls: {DELAY_BETWEEN_CALLS}s (responsible crawling)")
    print(f"  Account ID: {ACCOUNT_ID[:6]}...{ACCOUNT_ID[-4:]} (masked)")

    results = []

    # --- Test 1 ---
    r1 = test_scrape()
    results.append(r1)

    print(f"\n    Waiting {DELAY_BETWEEN_CALLS}s before next call...")
    time.sleep(DELAY_BETWEEN_CALLS)

    # --- Test 2: rendered ---
    r2 = test_content_rendered()
    results.append(r2)

    print(f"\n    Waiting {DELAY_BETWEEN_CALLS}s before next call...")
    time.sleep(DELAY_BETWEEN_CALLS)

    # --- Test 2b: static ---
    r3 = test_content_static()
    results.append(r3)

    print(f"\n    Waiting {DELAY_BETWEEN_CALLS}s before next call...")
    time.sleep(DELAY_BETWEEN_CALLS)

    # --- Test 3: crawl ---
    r4 = test_crawl()
    results.append(r4)

    # --- Final report ---
    print_report(results, r2)


if __name__ == "__main__":
    main()
