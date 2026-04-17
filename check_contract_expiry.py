"""
check_contract_expiry.py — Flag statewide contracts expiring within a lookout window.

Queries the mbpo table for SWC contracts whose end_date falls within the next
N days (default 90) and prints a summary. Intended to run as a daily report or
to be piped into a notification workflow.

Usage:
    python3 check_contract_expiry.py                      # 90-day window, all SWCs
    python3 check_contract_expiry.py --days 30            # 30-day window
    python3 check_contract_expiry.py --contract ITS75     # single contract
    python3 check_contract_expiry.py --csv                # CSV output (for scripting)
    python3 check_contract_expiry.py --db data/commbuys.db  # non-default DB path

Exit code:
    0  no contracts expiring in the window
    1  one or more contracts expiring (use in shell: if python3 check_contract_expiry.py; then ...)
"""

import argparse
import csv
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path


DEFAULT_DB   = Path("data/commbuys.db")
DEFAULT_DAYS = 90


def load_category_crosswalk() -> dict:
    """Load swc_category_crosswalk.csv if available. Returns {contract_number: {...}}."""
    path = Path("source/swc_category_crosswalk.csv")
    if not path.exists():
        return {}
    result = {}
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            result[row["Contract Number"].strip()] = {
                "title": row["Contract Title"].strip(),
                "category": row["Contract Category"].strip(),
            }
    return result


def query_expiring(
    db_path: Path,
    days: int,
    contract_filter: str = "",
) -> list[dict]:
    """
    Return a list of SWC contracts expiring within `days` days from today.

    Each entry contains:
        contract_number, title, category, vendor_count, earliest_end,
        total_spent_raw, expiring_vendor_count, days_until_expiry
    """
    today = date.today()
    cutoff = today + timedelta(days=days)

    crosswalk = load_category_crosswalk()

    conn = sqlite3.connect(db_path)

    # Convert MM/DD/YYYY to YYYY-MM-DD using SQLite string slicing, then compare.
    # We GROUP BY contract and find the range of end dates within the window.
    params: list = [str(today), str(cutoff)]
    contract_clause = ""
    if contract_filter:
        contract_clause = "AND swc_contract_number = ?"
        params.append(contract_filter)

    rows = conn.execute(f"""
        SELECT
            swc_contract_number,
            COUNT(DISTINCT po_number)  AS vendor_count,
            MIN(end_date)              AS earliest_end,
            MAX(end_date)              AS latest_end,
            SUM(
                CASE WHEN dollars_spent != ''
                THEN CAST(
                    REPLACE(REPLACE(REPLACE(dollars_spent, '$', ''), ',', ''), ' ', '')
                    AS REAL)
                ELSE 0 END
            ) AS total_spent
        FROM mbpo
        WHERE end_date != ''
          AND swc_contract_number != ''
          {contract_clause}
          AND substr(end_date, 7, 4) || '-' || substr(end_date, 1, 2) || '-' || substr(end_date, 4, 2)
              BETWEEN ? AND ?
        GROUP BY swc_contract_number
        ORDER BY
            substr(earliest_end, 7, 4) || '-' || substr(earliest_end, 1, 2) || '-' || substr(earliest_end, 4, 2),
            swc_contract_number
    """, params).fetchall()

    conn.close()

    results = []
    for contract_num, vendor_count, earliest_end, latest_end, total_spent in rows:
        info = crosswalk.get(contract_num, {})
        # Parse MM/DD/YYYY to compute days_until_expiry
        try:
            m, d2, y = earliest_end.split("/")
            exp_date = date(int(y), int(m), int(d2))
            days_left = (exp_date - today).days
        except (ValueError, AttributeError):
            days_left = None

        results.append({
            "contract_number":   contract_num,
            "title":             info.get("title", ""),
            "category":          info.get("category", ""),
            "vendor_count":      vendor_count,
            "earliest_end":      earliest_end,
            "latest_end":        latest_end,
            "total_spent":       total_spent or 0.0,
            "days_until_expiry": days_left,
        })

    return results


def fmt_dollars(n: float) -> str:
    """Human-readable dollar amount."""
    if n >= 1e9:
        return f"${n / 1e9:.1f}B"
    if n >= 1e6:
        return f"${n / 1e6:.1f}M"
    if n >= 1e3:
        return f"${n / 1e3:.0f}K"
    return f"${n:.0f}"


def print_report(contracts: list[dict], days: int) -> None:
    """Print a human-readable expiry report."""
    today = date.today()
    cutoff = today + timedelta(days=days)

    print(f"\nStalewide Contract Expiry Report")
    print(f"Window: {today}  →  {cutoff}  ({days} days)")
    print(f"Contracts expiring in window: {len(contracts)}")
    print()

    if not contracts:
        print("  No contracts expiring in this window.")
        return

    # Urgency tiers
    urgent   = [c for c in contracts if (c["days_until_expiry"] or 999) <= 30]
    moderate = [c for c in contracts if 30 < (c["days_until_expiry"] or 999) <= 60]
    advance  = [c for c in contracts if (c["days_until_expiry"] or 999) > 60]

    sections = [
        ("URGENT — expiring within 30 days", urgent),
        ("MODERATE — expiring in 31-60 days", moderate),
        ("ADVANCE NOTICE — expiring in 61-90 days", advance),
    ]
    for label, group in sections:
        if not group:
            continue
        print(f"  {'─' * 60}")
        print(f"  {label}")
        print(f"  {'─' * 60}")
        for c in group:
            spent_str = fmt_dollars(c["total_spent"]) if c["total_spent"] else "—"
            days_str  = f"{c['days_until_expiry']}d" if c["days_until_expiry"] is not None else "?"
            print(f"  [{days_str:>4}]  {c['contract_number']:<10}  "
                  f"{c['vendor_count']:>3} vendors  "
                  f"{spent_str:>8} spent  "
                  f"ends {c['earliest_end']}")
            if c["title"]:
                print(f"          {c['title'][:70]}")
            if c["category"]:
                print(f"          Category: {c['category']}")
            print()


def print_csv(contracts: list[dict]) -> None:
    """Print CSV output for scripting/piping."""
    fields = [
        "contract_number", "title", "category", "vendor_count",
        "earliest_end", "total_spent", "days_until_expiry",
    ]
    w = csv.DictWriter(sys.stdout, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    w.writerows(contracts)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Report statewide contracts expiring within a lookout window.",
    )
    ap.add_argument("--days",     type=int, default=DEFAULT_DAYS, metavar="N",
                    help=f"Lookout window in days (default: {DEFAULT_DAYS})")
    ap.add_argument("--contract", default="", metavar="NUMBER",
                    help="Filter to a single contract number (e.g. ITS75)")
    ap.add_argument("--db",       default=str(DEFAULT_DB), metavar="PATH",
                    help=f"SQLite database path (default: {DEFAULT_DB})")
    ap.add_argument("--csv",      action="store_true",
                    help="Output as CSV instead of human-readable report")
    args = ap.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"ERROR: Database not found: {db_path}", file=sys.stderr)
        sys.exit(2)

    contracts = query_expiring(db_path, args.days, args.contract)

    if args.csv:
        print_csv(contracts)
    else:
        print_report(contracts, args.days)

    # Non-zero exit if any contracts are expiring (useful in shell scripts)
    sys.exit(0 if not contracts else 1)


if __name__ == "__main__":
    main()
