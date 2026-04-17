"""
parse_weekly_pdf.py — Extract bids from the COMMBUYS Weekly Bid Count PDF.

The PDF is published every Monday at:
  https://www.mass.gov/doc/commbuys-home-page-bid-count/download
  (403s programmatically — download manually each Monday)

PDF columns: Org ID | Organization | Bid Date | Bid Time | Description | Bid Number

Usage:
    python3 parse_weekly_pdf.py /path/to/Weekly_Bid_Count_3.23.2026.pdf
    python3 parse_weekly_pdf.py /path/to/Weekly_Bid_Count_3.23.2026.pdf --org 1076
    python3 parse_weekly_pdf.py /path/to/Weekly_Bid_Count_3.23.2026.pdf --all
    python3 parse_weekly_pdf.py /path/to/Weekly_Bid_Count_3.23.2026.pdf --csv

    # Bid numbers only (for piping):
    python3 parse_weekly_pdf.py /path/to/Weekly_Bid_Count_3.23.2026.pdf --ids-only
"""

import argparse
import csv
import sys

import pdfplumber

DEFAULT_ORG = "1076"  # Executive Office of Housing & Livable Communities (EOHLC)

COLS = ["org_id", "organization", "bid_date", "bid_time", "description", "bid_number"]


def extract_rows(pdf_path, org_filter=None):
    """Extract bid rows from the weekly PDF, optionally filtered by org ID."""
    rows = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            table = page.extract_table()
            if not table:
                continue
            for row in table:
                if not row or not row[0]:
                    continue
                org_id = str(row[0]).strip()
                # Skip header rows and blank rows
                if not org_id.isdigit():
                    continue
                if org_filter and org_id != org_filter:
                    continue
                # Guard against rows with fewer than 6 columns
                padded = (list(row) + [""] * 6)[:6]
                rows.append({
                    "org_id":       org_id,
                    "organization": str(padded[1] or "").strip(),
                    "bid_date":     str(padded[2] or "").strip(),
                    "bid_time":     str(padded[3] or "").strip(),
                    "description":  str(padded[4] or "").strip(),
                    "bid_number":   str(padded[5] or "").strip(),
                })
    return rows


def main():
    ap = argparse.ArgumentParser(
        description="Parse COMMBUYS Weekly Bid Count PDF and print EOHLC bids."
    )
    ap.add_argument("pdf",       help="Path to the weekly PDF file")
    ap.add_argument("--org",     default=DEFAULT_ORG,
                    help=f"Org ID to filter (default: {DEFAULT_ORG} = EOHLC)")
    ap.add_argument("--all",     action="store_true",
                    help="Include all orgs (no org filter)")
    ap.add_argument("--csv",     action="store_true",
                    help="Output rows as CSV")
    ap.add_argument("--ids-only", action="store_true",
                    help="Output bid numbers only, one per line (for piping)")
    args = ap.parse_args()

    org_filter = None if args.all else args.org

    try:
        rows = extract_rows(args.pdf, org_filter)
    except FileNotFoundError:
        print(f"ERROR: File not found: {args.pdf}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    label = f"all orgs" if args.all else f"org {org_filter}"

    if not rows:
        print(f"No bids found for {label}.", file=sys.stderr)
        sys.exit(0)

    if args.ids_only:
        for r in rows:
            if r["bid_number"]:
                print(r["bid_number"])
        return

    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=COLS)
        writer.writeheader()
        writer.writerows(rows)
        return

    # Default: human-readable table
    print(f"Found {len(rows)} bid(s) for {label}:\n")
    print(f"  {'Bid Number':<40}  {'Date':<12}  Description")
    print(f"  {'-'*40}  {'-'*12}  {'-'*50}")
    for r in rows:
        desc = r["description"][:55] + ("..." if len(r["description"]) > 55 else "")
        print(f"  {r['bid_number']:<40}  {r['bid_date']:<12}  {desc}")


if __name__ == "__main__":
    main()
