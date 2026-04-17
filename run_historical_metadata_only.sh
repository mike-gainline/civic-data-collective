#!/bin/bash
# =============================================================================
# run_historical_metadata_only.sh — Scrape EOHLC bid metadata only (no downloads)
# =============================================================================
#
# This script runs a fast historical scrape that captures metadata for ~319
# EOHLC bids (FY20–FY27) WITHOUT downloading any attachments. Use this when:
#   - You want a quick inventory of all bids first (~1 hour)
#   - Storage space is limited
#   - You only need the structured fields (status, amounts, dates, vendors)
#
# What it does:
#   1. Runs extract_bid_ids.py to generate/refresh the bid ID list (if needed)
#   2. Calls commbuys_scraper.py with:
#        --append       → adds rows to existing commbuys_results.csv
#        --skip-known   → skips any bids already in commbuys_results.csv
#        --no-download  → skips all file downloads (PDFs, DOCX, XLSX)
#   3. Logs all output to historical_metadata_YYYY-MM-DD.log
#
# Estimated runtime: ~319 bids × ~11s/bid = ~58 minutes
#   The 11s/bid estimate includes:
#     - 5s minimum delay between requests (COMMBUYS rate limit)
#     - HTML parsing for metadata fields
#     - No file downloads (the time savings vs full scrape)
#
# How to run in the background (so it survives terminal close):
#   screen -S historical-meta
#   ./run_historical_metadata_only.sh
#   Ctrl+A, D    ← detach
#   screen -r historical-meta   ← re-attach later
#
#   OR with tmux:
#   tmux new -s historical-meta
#   ./run_historical_metadata_only.sh
#   Ctrl+B, D    ← detach
#   tmux attach -t historical-meta   ← re-attach later
#
# Usage:
#   ./run_historical_metadata_only.sh [--profile AWS_PROFILE] [--bid-file FILE]
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BID_FILE="${SCRIPT_DIR}/historical_bids_fy20_fy27.txt"
mkdir -p "${SCRIPT_DIR}/logs"
LOG_FILE="${SCRIPT_DIR}/logs/historical_metadata_$(date +%Y-%m-%d).log"
XLS_FILE="${SCRIPT_DIR}/source/bidSearchResults_EOHLC_ALL_thru_20260327.xls"
AWS_PROFILE="${AWS_PROFILE:-housing-prototype}"

while [[ $# -gt 0 ]]; do
  case $1 in
    --profile)   AWS_PROFILE="$2"; shift 2 ;;
    --bid-file)  BID_FILE="$2";    shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

# ── Helpers ───────────────────────────────────────────────────────────────────

log() {
  local msg="[$(date '+%Y-%m-%d %H:%M:%S')] $*"
  echo "$msg"
  echo "$msg" >> "$LOG_FILE"
}

# ── Pre-flight ─────────────────────────────────────────────────────────────────

echo ""
echo "============================================================"
echo "  EOHLC Historical Scrape — Metadata Only (no downloads)"
echo "============================================================"
echo ""
echo "  Log file:     $LOG_FILE"
echo "  AWS profile:  $AWS_PROFILE"
echo ""

# Step 1: Generate bid ID list if it doesn't exist or is older than the XLS
if [[ ! -f "$BID_FILE" ]] || [[ "$XLS_FILE" -nt "$BID_FILE" ]]; then
  echo "Generating bid ID list from XLS export..."
  python3 "${SCRIPT_DIR}/extract_bid_ids.py" 2>&1 | tee -a "$LOG_FILE"
  echo ""
fi

if [[ ! -f "$BID_FILE" ]]; then
  echo "ERROR: Bid ID file not found: $BID_FILE" >&2
  echo "Run: python3 extract_bid_ids.py" >&2
  exit 1
fi

BID_COUNT=$(wc -l < "$BID_FILE" | tr -d ' ')
ESTIMATED_MINS=$(echo "scale=0; $BID_COUNT * 11 / 60" | bc)

echo "  Bid IDs to scrape: $BID_COUNT"
echo "  Estimated runtime: ~${ESTIMATED_MINS} minutes (~${BID_COUNT} bids × 11s/bid)"
echo ""
echo "  Mode: metadata only — no attachment downloads"
echo ""
echo "  To also download all attachments (PDFs, quotes, etc.), run:"
echo "    ./run_historical_scrape.sh"
echo ""

# Check for existing results (--skip-known will handle these)
RESULTS_FILE="${SCRIPT_DIR}/data/commbuys_results.csv"
if [[ -f "$RESULTS_FILE" ]]; then
  EXISTING=$(tail -n +2 "$RESULTS_FILE" | wc -l | tr -d ' ')
  echo "  Existing bids in commbuys_results.csv: $EXISTING (these will be skipped)"
  echo ""
fi

read -r -p "Start metadata-only historical scrape? [y/N] " confirm
if [[ ! "$confirm" =~ ^[Yy]$ ]]; then
  echo "Aborted."
  exit 0
fi

echo ""
echo "Starting scrape. Output is logged to: $LOG_FILE"
echo "You can detach safely with screen/tmux (see header comments)."
echo ""

# ── Run scraper ────────────────────────────────────────────────────────────────

log "=== Historical metadata scrape started ==="
log "Bid file: $BID_FILE ($BID_COUNT bids)"
log "Mode: metadata only (--no-download)"

BIDS_ARG=$(cat "$BID_FILE" | tr '\n' ' ')

python3 "${SCRIPT_DIR}/commbuys_scraper.py" \
  --bids $BIDS_ARG \
  --append \
  --skip-known \
  --no-download \
  --profile "$AWS_PROFILE" \
  2>&1 | tee -a "$LOG_FILE"

EXIT_CODE=${PIPESTATUS[0]}

log "=== Historical metadata scrape finished (exit code: $EXIT_CODE) ==="

# ── Post-scrape summary ────────────────────────────────────────────────────────

echo ""
echo "============================================================"
echo "  SCRAPE COMPLETE"
echo "============================================================"
echo ""

if [[ -f "$RESULTS_FILE" ]]; then
  TOTAL=$(tail -n +2 "$RESULTS_FILE" | wc -l | tr -d ' ')
  echo "  commbuys_results.csv: $TOTAL total bids"
fi

QUOTES_FILE="${SCRIPT_DIR}/data/commbuys_quotes.csv"
if [[ -f "$QUOTES_FILE" ]]; then
  TOTAL_QUOTES=$(tail -n +2 "$QUOTES_FILE" | wc -l | tr -d ' ')
  echo "  commbuys_quotes.csv:  $TOTAL_QUOTES total quotes"
fi

echo ""
echo "  Log: $LOG_FILE"
echo ""
echo "  Recommended next steps:"
echo "    1. Import into SQLite:"
echo "         python3 init_db.py --migrate"
echo "    2. Run full download for bids with attachments:"
echo "         ./run_historical_scrape.sh"
echo ""

exit $EXIT_CODE
