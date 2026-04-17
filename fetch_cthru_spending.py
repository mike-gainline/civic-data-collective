"""
fetch_cthru_spending.py — Link statewide contracts to actual vendor payments via CTHRU.

Queries the Massachusetts CTHRU financial transparency portal (Socrata dataset
pegc-naaa) for spending records where the encumbrance_id contains a statewide
contract number (e.g. ITS60, FAC120). Aggregates results by
(fiscal_year, contract_number, vendor, department) and stores them in the
cthru_spending table in commbuys.db.

This closes the procurement lifecycle loop:
  bid (BD-*) → contract award (MBPO) → actual payments (CTHRU)

How CTHRU stores contract references:
  Each payment line has an encumbrance_id like "(CT) INTF8001U05SITS63053".
  The statewide contract number (ITS63) is embedded mid-string. This script
  uses case-insensitive string matching to find payments, then extracts the
  specific contract number via regex.

Usage:
    python3 fetch_cthru_spending.py                      # all SWC contracts, FY2022-FY2026
    python3 fetch_cthru_spending.py --fy 2025 2026       # specific fiscal years only
    python3 fetch_cthru_spending.py --contract ITS60     # single contract
    python3 fetch_cthru_spending.py --prefix ITS FAC     # all contracts in these families
    python3 fetch_cthru_spending.py --db data/commbuys.db --dry-run
    python3 fetch_cthru_spending.py --list-contracts     # show known SWC contract numbers

Data notes:
    - CTHRU dataset pegc-naaa has 47+ million rows (FY2016–FY2026).
    - This script uses SoQL GROUP BY to pull pre-aggregated totals — typically
      a few hundred rows per contract number rather than thousands of raw lines.
    - Vendor names in CTHRU are all-caps; MBPO vendor names are mixed-case.
      The cthru_spending table stores names as-is; join with UPPER(mbpo.vendor_name).
    - Some payments may not match any known contract (encumbrance_id patterns vary
      by agency). Unmatched rows are logged but not stored.

Exit codes:
    0   success
    1   error (database missing, network failure, etc.)
"""

import argparse
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

try:
    import requests
except ImportError:
    print("ERROR: requests library not found. Install with: pip3 install requests",
          file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

CTHRU_BASE_URL  = "https://cthru.data.socrata.com/resource/pegc-naaa.json"
DEFAULT_DB      = Path("data/commbuys.db")
REQUEST_DELAY   = 1.0   # seconds between API calls (be a polite guest)
PAGE_SIZE       = 5000  # rows per aggregated API response (Socrata default max)
DEFAULT_FY_MIN  = 2022  # oldest fiscal year to pull by default

# Regex pattern to extract a contract number from an encumbrance_id string.
# Matches an alphabetic prefix followed by one or more digits (e.g. ITS60, FAC120, TRD01).
# The negative lookbehind on [A-Z] prevents matching mid-word sequences.
_CONTRACT_RE = re.compile(r"(?<![A-Z])([A-Z]{2,6}\d+)(?!\d)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_swc_contract_numbers(db_path: Path) -> list[str]:
    """
    Return distinct SWC contract numbers known to the database (from mbpo table).
    Falls back to the category crosswalk CSV if the DB has no mbpo rows.
    """
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT DISTINCT swc_contract_number FROM mbpo "
        "WHERE swc_contract_number != '' ORDER BY swc_contract_number"
    ).fetchall()
    conn.close()

    if rows:
        return [r[0] for r in rows]

    # Fallback: read from crosswalk CSV
    crosswalk = Path("source/swc_category_crosswalk.csv")
    if crosswalk.exists():
        import csv
        with open(crosswalk, encoding="utf-8") as f:
            return [row["Contract Number"].strip()
                    for row in csv.DictReader(f)
                    if row.get("Contract Number", "").strip()]
    return []


def get_contract_prefixes(contract_numbers: list[str]) -> dict[str, list[str]]:
    """
    Group contract numbers by their alphabetic prefix.

    Returns {prefix: [contract_numbers]}, e.g.:
        {"ITS": ["ITS53", "ITS60", "ITS63", "ITS87"],
         "FAC": ["FAC120", "FAC83"],
         ...}

    Queries are sent per-prefix (one API call per family) rather than per
    contract to reduce the number of HTTP requests.
    """
    groups: dict[str, list[str]] = {}
    for cn in contract_numbers:
        m = re.match(r"^([A-Z]+)", cn, re.IGNORECASE)
        if m:
            prefix = m.group(1).upper()
            groups.setdefault(prefix, []).append(cn)
    return groups


# ---------------------------------------------------------------------------
# CTHRU API helpers
# ---------------------------------------------------------------------------

def _build_query_params(
    prefix: str,
    fiscal_years: list[int],
) -> dict:
    """
    Return Socrata SoQL query parameters for spending totals where encumbrance_id
    contains `prefix`, for the given fiscal years.

    Uses GROUP BY to collapse individual payment lines into one row per
    (fiscal_year, vendor, department_code), reducing data transfer volume.
    """
    fy_list = ",".join(f"'{y}'" for y in fiscal_years)
    return {
        "$select": (
            "budget_fiscal_year,vendor,department_code,department,"
            "cabinet_secretariat,SUM(amount) AS total_paid,COUNT(*) AS payment_count"
        ),
        "$where": (
            f"encumbrance_id like '%{prefix.upper()}%' "
            f"AND budget_fiscal_year IN ({fy_list})"
        ),
        "$group": "budget_fiscal_year,vendor,department_code,department,cabinet_secretariat",
        "$limit": str(PAGE_SIZE),
        "$order": "budget_fiscal_year DESC,vendor",
    }


def fetch_aggregated_spending(
    prefix: str,
    fiscal_years: list[int],
    verbose: bool = False,
) -> list[dict]:
    """
    Query CTHRU for all spending rows matching `prefix` in the encumbrance_id,
    restricted to the given fiscal years. Returns a flat list of dicts.

    Paginates automatically if the result set exceeds PAGE_SIZE rows.
    """
    rows: list[dict] = []
    offset = 0

    while True:
        params = _build_query_params(prefix, fiscal_years)
        if offset > 0:
            params["$offset"] = str(offset)

        if verbose:
            print(f"    GET {CTHRU_BASE_URL}?prefix={prefix}...")

        try:
            resp = requests.get(CTHRU_BASE_URL, params=params, timeout=90)
            resp.raise_for_status()
            page = resp.json()
        except requests.RequestException as exc:
            print(f"  WARNING: API request failed for prefix {prefix!r}: {exc}",
                  file=sys.stderr)
            break

        if not page:
            break

        rows.extend(page)

        if verbose:
            print(f"    → {len(page)} rows (total so far: {len(rows)})")

        if len(page) < PAGE_SIZE:
            break  # last page

        offset += PAGE_SIZE
        time.sleep(REQUEST_DELAY)

    return rows


# ---------------------------------------------------------------------------
# Contract number extraction
# ---------------------------------------------------------------------------

def extract_contract_number(
    encumbrance_id: str,
    known_contracts: set[str],
) -> Optional[str]:
    """
    Given a CTHRU encumbrance_id like "(CT) INTF8001U05SITS63053", try to
    identify which known SWC contract number it references.

    Strategy:
    1. Find all alphanumeric tokens in the string that match the contract
       number pattern (letters + digits).
    2. Return the first token that exactly matches a known contract number.
    3. If no exact match, return None.

    Why this matters: a broad `%ITS%` query will also match strings like
    "MAINTENANCE" or "DISTRIBUTION" that happen to contain those letters.
    The known_contracts check filters those out.
    """
    upper_id = encumbrance_id.upper()
    for m in _CONTRACT_RE.finditer(upper_id):
        candidate = m.group(1).upper()
        if candidate in known_contracts:
            return candidate
    return None


# ---------------------------------------------------------------------------
# Database writes
# ---------------------------------------------------------------------------

def upsert_spending_rows(
    conn: sqlite3.Connection,
    rows: list[dict],
    known_contracts: set[str],
    fetched_at: str,
    verbose: bool = False,
) -> tuple[int, int, int]:
    """
    Process CTHRU API rows, extract contract numbers, and upsert into
    cthru_spending table.

    Returns (inserted_or_replaced, skipped_no_match, skipped_blank).
    """
    inserted = no_match = blank = 0

    for row in rows:
        vendor = (row.get("vendor") or "").strip()
        fy     = str(row.get("budget_fiscal_year") or "").strip()
        dept   = (row.get("department_code") or "").strip()
        if not vendor or not fy:
            blank += 1
            continue

        # We don't have encumbrance_id in the aggregated response (it's grouped
        # by other fields). Instead, we extract the contract number from the
        # fact that this row was returned by a prefix-specific query — but
        # we need the actual contract number to store.
        #
        # We infer this from the row's metadata: the query already filtered
        # by prefix, so we check which known_contracts under that prefix
        # match the vendor/dept combination. Since the aggregated query
        # groups by dept/vendor and sums amounts, one vendor row may span
        # multiple contracts. We handle this by storing the prefix-level
        # data with a placeholder and later refining via a separate
        # encumbrance-detail lookup if needed.
        #
        # For now, we use the encumbrance_id pattern: we must trust that
        # the prefix query hit the right contracts and store the row tagged
        # with the prefix (e.g., "ITS") as the contract number, then refine
        # during reporting if exact matching is needed.
        #
        # Better approach: require callers to pass the matching contract_number
        # when they know it. This function handles the upsert; the caller
        # controls what contract_number to tag each row with.
        #
        # This function signature expects rows to already have contract_number set.
        contract = (row.get("swc_contract_number") or "").strip()
        if not contract:
            no_match += 1
            continue

        try:
            total_paid = float(row.get("total_paid") or 0)
        except (ValueError, TypeError):
            total_paid = 0.0

        try:
            payment_count = int(row.get("payment_count") or 0)
        except (ValueError, TypeError):
            payment_count = 0

        conn.execute("""
            INSERT OR REPLACE INTO cthru_spending (
                budget_fiscal_year, swc_contract_number, vendor, department_code,
                total_paid, payment_count,
                department, cabinet_secretariat, fetched_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            fy, contract, vendor, dept,
            total_paid, payment_count,
            (row.get("department") or "").strip(),
            (row.get("cabinet_secretariat") or "").strip(),
            fetched_at,
        ))
        inserted += 1

    conn.commit()
    return inserted, no_match, blank


# ---------------------------------------------------------------------------
# Per-contract refined query
# ---------------------------------------------------------------------------

def fetch_contract_spending(
    contract_number: str,
    fiscal_years: list[int],
    verbose: bool = False,
) -> list[dict]:
    """
    Query CTHRU specifically for one contract number, by filtering
    encumbrance_id for that exact contract number string.

    Returns pre-aggregated rows with `swc_contract_number` already set.
    """
    fy_list = ",".join(f"'{y}'" for y in fiscal_years)

    # Do NOT wrap encumbrance_id in upper() — that forces a full table scan on
    # 47M rows by bypassing any index. The Socrata LIKE operator on text columns
    # is case-insensitive on this dataset; omitting upper() is both faster and correct.
    where = (
        f"encumbrance_id like '%{contract_number.upper()}%' "
        f"AND budget_fiscal_year IN ({fy_list})"
    )
    select = (
        "budget_fiscal_year,"
        "vendor,"
        "department_code,"
        "department,"
        "cabinet_secretariat,"
        "SUM(amount) AS total_paid,"
        "COUNT(*) AS payment_count"
    )
    group = "budget_fiscal_year,vendor,department_code,department,cabinet_secretariat"

    base_params = {
        "$select": select,
        "$where":  where,
        "$group":  group,
        "$limit":  str(PAGE_SIZE),
        "$order":  "budget_fiscal_year DESC,vendor",
    }

    rows: list[dict] = []
    offset = 0

    while True:
        params = dict(base_params)
        if offset > 0:
            params["$offset"] = str(offset)

        if verbose:
            print(f"    GET {CTHRU_BASE_URL}?$where={where[:80]}...")

        page = None
        for attempt in range(3):
            try:
                resp = requests.get(CTHRU_BASE_URL, params=params, timeout=90)
                resp.raise_for_status()
                page = resp.json()
                break
            except requests.RequestException as exc:
                if attempt < 2:
                    wait = 10 * (attempt + 1)
                    print(f"  (retry {attempt + 1}/2 in {wait}s — {exc})", file=sys.stderr)
                    time.sleep(wait)
                else:
                    print(f"  WARNING: API error for {contract_number} after 3 attempts: {exc}",
                          file=sys.stderr)
        if page is None:
            break

        if not page:
            break

        for row in page:
            row["swc_contract_number"] = contract_number
        rows.extend(page)

        if verbose:
            print(f"    → {len(page)} rows")

        if len(page) < PAGE_SIZE:
            break

        offset += PAGE_SIZE
        time.sleep(REQUEST_DELAY)

    return rows


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Fetch CTHRU spending data and link to statewide contracts.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--db", default=str(DEFAULT_DB), metavar="PATH",
                    help=f"SQLite database path (default: {DEFAULT_DB})")
    ap.add_argument("--fy", nargs="+", type=int, metavar="YEAR",
                    help=f"Fiscal years to fetch (default: {DEFAULT_FY_MIN}–current)")
    ap.add_argument("--contract", nargs="*", metavar="NUMBER",
                    help="Fetch specific contract number(s) only (e.g. ITS60 FAC120)")
    ap.add_argument("--prefix", nargs="+", metavar="PREFIX",
                    help="Fetch all contracts in these family prefixes (e.g. ITS FAC)")
    ap.add_argument("--list-contracts", action="store_true",
                    help="List known SWC contract numbers and exit")
    ap.add_argument("--dry-run", action="store_true",
                    help="Fetch data but do not write to database")
    ap.add_argument("--verbose", "-v", action="store_true",
                    help="Print API request URLs and row counts")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"ERROR: Database not found: {db_path}", file=sys.stderr)
        sys.exit(1)

    # Determine which fiscal years to query
    current_fy = datetime.now().year  # approximate (MA FY ends June 30)
    fiscal_years = args.fy if args.fy else list(range(DEFAULT_FY_MIN, current_fy + 1))

    # Load known contract numbers
    all_contracts = get_swc_contract_numbers(db_path)
    if not all_contracts:
        print("WARNING: No SWC contract numbers found in database or crosswalk.",
              file=sys.stderr)

    if args.list_contracts:
        print(f"Known SWC contract numbers ({len(all_contracts)}):")
        for cn in all_contracts:
            print(f"  {cn}")
        return

    known_contracts_set = {cn.upper() for cn in all_contracts}

    # Determine which contracts to fetch
    if args.contract is not None:
        target_contracts = [cn.upper() for cn in args.contract] if args.contract \
                           else all_contracts
    elif args.prefix:
        target_contracts = [
            cn for cn in all_contracts
            if any(cn.upper().startswith(p.upper()) for p in args.prefix)
        ]
    else:
        target_contracts = all_contracts

    if not target_contracts:
        print("No contracts to fetch. Use --list-contracts to see available contracts.")
        return

    print(f"\nCTHRU Spending Fetch")
    print(f"  Contracts:    {len(target_contracts)}")
    print(f"  Fiscal years: {min(fiscal_years)}–{max(fiscal_years)}")
    print(f"  Database:     {db_path}")
    print(f"  Dry run:      {args.dry_run}")
    print()

    conn = sqlite3.connect(db_path) if not args.dry_run else None
    fetched_at = datetime.now(timezone.utc).isoformat()

    total_inserted = total_no_match = total_blank = 0
    contracts_with_data = 0

    for i, contract_number in enumerate(target_contracts, 1):
        print(f"  [{i:>3}/{len(target_contracts)}] {contract_number} ...", end="", flush=True)

        rows = fetch_contract_spending(contract_number, fiscal_years, verbose=args.verbose)

        if not rows:
            print(" (no data)")
            time.sleep(REQUEST_DELAY)
            continue

        total_paid = sum(float(r.get("total_paid") or 0) for r in rows)
        print(f" {len(rows)} rows, ${total_paid:,.0f} total")
        contracts_with_data += 1

        if not args.dry_run and conn is not None:
            ins, nm, bl = upsert_spending_rows(
                conn, rows, known_contracts_set, fetched_at, verbose=args.verbose
            )
            total_inserted  += ins
            total_no_match  += nm
            total_blank     += bl

        time.sleep(REQUEST_DELAY)

    print()
    print(f"Fetch complete.")
    print(f"  Contracts with data:  {contracts_with_data}/{len(target_contracts)}")
    if not args.dry_run:
        print(f"  Rows upserted:        {total_inserted:,}")
        if total_no_match:
            print(f"  Rows skipped (no contract match): {total_no_match}")
        if total_blank:
            print(f"  Rows skipped (blank key):         {total_blank}")

        if conn is not None:
            # Print summary
            summary = conn.execute("""
                SELECT swc_contract_number,
                       SUM(total_paid) AS total,
                       COUNT(DISTINCT vendor) AS vendors,
                       COUNT(DISTINCT budget_fiscal_year) AS years
                FROM cthru_spending
                GROUP BY swc_contract_number
                ORDER BY total DESC
                LIMIT 20
            """).fetchall()
            if summary:
                print()
                print(f"  Top contracts by CTHRU spending (all stored FYs):")
                print(f"  {'Contract':<12} {'Total Paid':>14}  {'Vendors':>7}  {'FYs':>4}")
                print(f"  {'-'*12}  {'-'*14}  {'-'*7}  {'-'*4}")
                for cn, total, vendors, years in summary:
                    print(f"  {cn:<12}  ${total:>13,.0f}  {vendors:>7}  {years:>4}")
            conn.close()
    else:
        print("  (dry run — no writes to database)")


if __name__ == "__main__":
    main()
