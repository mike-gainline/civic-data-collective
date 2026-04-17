"""
extract_bid_ids.py — Extract and filter EOHLC bid IDs from the COMMBUYS XLS export.

Reads the legacy .xls export from COMMBUYS (bidSearchResults_EOHLC_ALL_thru_20260327.xls),
filters to FY20–FY27 bids (bid IDs starting with BD-20 through BD-27), and saves
the list to historical_bids_fy20_fy27.txt for use by the historical scrape scripts.

Why FY20–FY27? The COMMBUYS system uses fiscal year prefixes in bid IDs (BD-YY-...).
Massachusetts FY runs July 1 – June 30, so BD-20 = FY2020 (Jul 2019 – Jun 2020).
We cap at BD-27 because FY27 bids won't close until June 2027, covering all bids
that could plausibly have complete attachment and quote data.

Usage:
    python3 extract_bid_ids.py
    python3 extract_bid_ids.py --input data/myfile.xls --output my_bids.txt
    python3 extract_bid_ids.py --all-years   # no fiscal year filter
"""

import argparse
import re
import sys
from collections import Counter
from pathlib import Path

try:
    import xlrd
except ImportError:
    print("ERROR: xlrd is required. Install it with: pip3 install xlrd", file=sys.stderr)
    sys.exit(1)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_INPUT  = Path("data/bidSearchResults_EOHLC_ALL_thru_20260327.xls")
DEFAULT_OUTPUT = Path("historical_bids_fy20_fy27.txt")

# Fiscal years to include — BD-YY prefix (two-digit year)
INCLUDE_FY_RANGE = range(20, 28)  # 20 through 27 inclusive

# The column header that contains the bid solicitation number
BID_COLUMN_NAMES = [
    "Bid Solicitation #",
    "Bid Solicitation#",
    "Bid Number",
    "BidSolicitation#",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def find_bid_column(header_row: list[str]) -> int:
    """Return the column index for the bid ID column, or raise ValueError."""
    for col_idx, cell_value in enumerate(header_row):
        if cell_value.strip() in BID_COLUMN_NAMES:
            return col_idx
    raise ValueError(
        f"Could not find bid ID column. Expected one of: {BID_COLUMN_NAMES}\n"
        f"Found columns: {header_row}"
    )


def extract_fy(bid_id: str) -> int | None:
    """Extract the two-digit fiscal year from a bid ID like 'BD-20-1076-...'."""
    match = re.match(r"BD-(\d{2})-", bid_id.strip())
    if match:
        return int(match.group(1))
    return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--input", "-i",
        type=Path,
        default=DEFAULT_INPUT,
        metavar="FILE",
        help=f"Path to the .xls export file (default: {DEFAULT_INPUT})",
    )
    parser.add_argument(
        "--output", "-o",
        type=Path,
        default=DEFAULT_OUTPUT,
        metavar="FILE",
        help=f"Path to write filtered bid IDs, one per line (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--all-years",
        action="store_true",
        help="Skip fiscal year filter — include all bid IDs in the file",
    )
    args = parser.parse_args()

    # ── Open workbook ─────────────────────────────────────────────────────────
    if not args.input.exists():
        print(f"ERROR: Input file not found: {args.input}", file=sys.stderr)
        print("Run from the project root, or pass --input with the full path.", file=sys.stderr)
        sys.exit(1)

    print(f"Reading: {args.input}")
    try:
        wb = xlrd.open_workbook(str(args.input))
    except Exception as exc:
        print(f"ERROR opening workbook: {exc}", file=sys.stderr)
        sys.exit(1)

    ws = wb.sheet_by_index(0)
    print(f"Sheet: '{ws.name}'  ({ws.nrows} rows × {ws.ncols} cols)")

    if ws.nrows < 2:
        print("ERROR: Sheet appears empty (fewer than 2 rows).", file=sys.stderr)
        sys.exit(1)

    # ── Find bid ID column ────────────────────────────────────────────────────
    header = [str(ws.cell_value(0, c)).strip() for c in range(ws.ncols)]
    try:
        bid_col = find_bid_column(header)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"Bid ID column: '{header[bid_col]}' (column index {bid_col})")

    # ── Extract all bid IDs ───────────────────────────────────────────────────
    all_bid_ids: list[str] = []
    fy_counts: Counter = Counter()

    for row_idx in range(1, ws.nrows):
        cell = ws.cell_value(row_idx, bid_col)
        bid_id = str(cell).strip()
        if not bid_id or bid_id == "0.0":
            continue
        all_bid_ids.append(bid_id)
        fy = extract_fy(bid_id)
        if fy is not None:
            fy_counts[fy] += 1
        else:
            fy_counts["unknown"] += 1

    print(f"\nTotal bid IDs in file: {len(all_bid_ids)}")

    # ── Print FY breakdown ────────────────────────────────────────────────────
    print("\nFiscal year breakdown:")
    for fy in sorted(k for k in fy_counts if isinstance(k, int)):
        marker = " ← included" if fy in INCLUDE_FY_RANGE and not args.all_years else ""
        print(f"  BD-{fy:02d}: {fy_counts[fy]:4d} bids{marker}")
    if fy_counts.get("unknown"):
        print(f"  unknown format: {fy_counts['unknown']} bids")

    # ── Filter ────────────────────────────────────────────────────────────────
    if args.all_years:
        filtered = all_bid_ids
        print(f"\nNo fiscal year filter applied.")
    else:
        filtered = [
            bid for bid in all_bid_ids
            if (extract_fy(bid) or -1) in INCLUDE_FY_RANGE
        ]
        excluded = len(all_bid_ids) - len(filtered)
        print(f"\nFiltered to FY20–FY27: {len(filtered)} bids ({excluded} excluded)")

    if not filtered:
        print("WARNING: No bids matched the filter. Nothing to write.", file=sys.stderr)
        sys.exit(0)

    # ── Write output ──────────────────────────────────────────────────────────
    args.output.write_text("\n".join(filtered) + "\n", encoding="utf-8")
    print(f"Saved {len(filtered)} bid IDs → {args.output}")
    print("\nNext steps:")
    print("  Full scrape (downloads + metadata, ~5.3 hrs):")
    print("    ./run_historical_scrape.sh")
    print("  Metadata only (~1 hr):")
    print("    ./run_historical_metadata_only.sh")


if __name__ == "__main__":
    main()
