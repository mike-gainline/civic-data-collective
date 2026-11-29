#!/bin/bash
# =============================================================================
# commbuys_daily.sh — Daily COMMBUYS scrape, RAG prep, and S3 sync
# =============================================================================
#
# What this script does each run:
#   1. Discovers currently-open bids for the target org (default: EOHLC, 1076)
#      and refreshes bid_status / awarded_vendors in the DB from the statewide export.
#   2. Re-scrapes all currently-open bids to capture new bids AND addenda
#      (new file attachments posted after the initial scrape).
#   3. Downloads any new attachments (existing files are skipped).
#   4. If new DB rows or new files were found:
#        a. Extracts text from new attachments (extract_text.py)
#        b. Rebuilds the RAG corpus chunks (prepare_rag_corpus.py)
#        c. Embeds the new corpus (embed_corpus.py)
#        d. Uploads the updated corpus to S3 (upload_corpus.py)
#   5. Syncs all data and documents to S3 (--data-only for speed on daily runs;
#      use --full-sync flag for the weekly complete sync including all docs)
#   6. Logs everything with timestamps to commbuys_daily_YYYY-MM-DD.log
#
# Typical runtime:
#   - 0 new bids/addenda: ~1 minute (discover + re-scrape page headers + sync)
#   - 1-5 new bids: 5-15 minutes (scrape + download + embed + sync)
#
# Multi-org usage:
#   Run multiple instances with different --org values, or extend to accept
#   COMMBUYS_ORG_IDS as a space-separated list. The --statewide export makes
#   multi-org discovery trivial (one HTTP session returns all ~1,100+ open bids).
#
# Usage:
#   ./commbuys_daily.sh                        # EOHLC (org 1076), normal daily run
#   ./commbuys_daily.sh --org 1080             # different org (OSD)
#   ./commbuys_daily.sh --full-sync            # sync documents too (slower, weekly)
#   ./commbuys_daily.sh --profile PROFILE      # AWS profile override
#   ./commbuys_daily.sh --dry-run              # discover only, no scrape or S3 sync
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATE="$(date +%Y-%m-%d)"
mkdir -p "${SCRIPT_DIR}/logs"
LOG_FILE="${SCRIPT_DIR}/logs/commbuys_daily_${DATE}.log"
AWS_PROFILE="${AWS_PROFILE:-housing-prototype}"
FULL_SYNC=false
DRY_RUN=false
ORG_ID="1076"   # default: EOHLC (Executive Office of Housing & Livable Communities)

while [[ $# -gt 0 ]]; do
  case $1 in
    --full-sync)  FULL_SYNC=true;          shift ;;
    --dry-run)    DRY_RUN=true;            shift ;;
    --profile)    AWS_PROFILE="$2";        shift 2 ;;
    --org)        ORG_ID="$2";            shift 2 ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
done

# ── Helpers ───────────────────────────────────────────────────────────────────

log() {
  local msg="[$(date '+%Y-%m-%d %H:%M:%S')] $*"
  echo "$msg"
  echo "$msg" >> "$LOG_FILE"
}

log_section() {
  log ""
  log "══════════════════════════════════════════════"
  log "  $*"
  log "══════════════════════════════════════════════"
}

# ── Start ─────────────────────────────────────────────────────────────────────

echo ""
echo "============================================================"
echo "  COMMBUYS Daily Workflow — $DATE"
echo "============================================================"
echo ""
echo "  Log:      $LOG_FILE"
echo "  Profile:  $AWS_PROFILE"
echo "  Org:      $ORG_ID"
echo "  Full sync: $FULL_SYNC"
echo ""

log "=== COMMBUYS daily workflow started ==="
log "Profile: $AWS_PROFILE  |  Org: $ORG_ID  |  Full sync: $FULL_SYNC  |  Dry run: $DRY_RUN"

# ── Step 1: Discover open bids + refresh award status ────────────────────────

log_section "Step 1: Discover open bids"

NEW_BIDS=$(python3 -u "${SCRIPT_DIR}/commbuys_discover.py" --org "$ORG_ID" 2>&1 | tee -a "$LOG_FILE" | grep -E '^BD-' | tr '\n' ' ')

if [[ -z "${NEW_BIDS// }" ]]; then
  log "No open bids found via discovery."
else
  BID_COUNT=$(echo "$NEW_BIDS" | wc -w | tr -d ' ')
  log "Discovered $BID_COUNT bid(s): $NEW_BIDS"
fi

# Update bid_status and awarded_vendors from the statewide export.
# This runs even when no new bids are found because award status changes
# independently of new bids being posted.
if [[ "$DRY_RUN" == "true" ]]; then
  log "DRY RUN — skipping award status update."
else
  log "Refreshing award status from statewide export..."
  python3 -u "${SCRIPT_DIR}/commbuys_discover.py" \
    --update-awards "${SCRIPT_DIR}/data/commbuys.db" \
    --org "$ORG_ID" \
    2>&1 | tee -a "$LOG_FILE"
fi

# ── Step 2: Scrape & addenda check ───────────────────────────────────────────
#
# We re-scrape ALL currently-open bids (not just new ones) so that addenda
# (new file attachments posted after the initial scrape) are detected and
# downloaded automatically. The downloader skips files already on disk, so
# only genuinely new attachments are fetched.
#
# New content is measured two ways:
#   NEW_BID_ROWS  — bids added to the DB this run (new solicitations)
#   NEW_DL_FILES  — files added to downloads/ this run (addenda or new bids)
#
# Both trigger the text-extraction and RAG-rebuild pipeline downstream.

log_section "Step 2: Scrape open bids (includes addenda check)"

NEW_BID_ROWS=0
NEW_DL_FILES=0

if [[ -z "${NEW_BIDS// }" ]]; then
  log "No open bids to scrape."
elif [[ "$DRY_RUN" == "true" ]]; then
  log "DRY RUN — skipping scrape."
else
  # Snapshot before scrape
  DB_ROWS_BEFORE=$(python3 -c "
import sqlite3, sys
db = '${SCRIPT_DIR}/data/commbuys.db'
try:
    print(sqlite3.connect(db).execute('SELECT COUNT(*) FROM bids').fetchone()[0])
except:
    print(0)
" 2>/dev/null || echo 0)

  DL_FILES_BEFORE=$(find "${SCRIPT_DIR}/downloads" -type f 2>/dev/null | wc -l | tr -d ' ')

  python3 -u "${SCRIPT_DIR}/commbuys_scraper.py" \
    --bids $NEW_BIDS \
    --append \
    --profile "$AWS_PROFILE" \
    2>&1 | tee -a "$LOG_FILE"

  # Snapshot after scrape
  DB_ROWS_AFTER=$(python3 -c "
import sqlite3, sys
db = '${SCRIPT_DIR}/data/commbuys.db'
try:
    print(sqlite3.connect(db).execute('SELECT COUNT(*) FROM bids').fetchone()[0])
except:
    print(0)
" 2>/dev/null || echo 0)

  DL_FILES_AFTER=$(find "${SCRIPT_DIR}/downloads" -type f 2>/dev/null | wc -l | tr -d ' ')

  NEW_BID_ROWS=$(( DB_ROWS_AFTER - DB_ROWS_BEFORE ))
  NEW_DL_FILES=$(( DL_FILES_AFTER - DL_FILES_BEFORE ))

  log "Scrape complete.  New bid rows: ${NEW_BID_ROWS}  New downloaded files: ${NEW_DL_FILES}"
fi

# NEW_CONTENT is true if anything genuinely new was found (new bids or addenda).
if [[ "$NEW_BID_ROWS" -gt 0 ]] || [[ "$NEW_DL_FILES" -gt 0 ]]; then
  NEW_CONTENT=true
else
  NEW_CONTENT=false
fi

# ── Step 2b: Change detection poll (tier-1 active bids) ─────────────────────
#
# Polls all tier-1 (active) bids for structured change detection.
# Complements Step 2 by producing a timestamped audit trail of what changed
# (new attachments, deadline extensions, quote count changes) vs. just
# updating the database with current values.
#
# The state file (data/commbuys_poll_state.json) is seeded from the DB on
# first run; subsequent runs update it incrementally. The change log
# (data/commbuys_changes.csv) is append-only.

log_section "Step 2b: Change detection poll"

if [[ "$DRY_RUN" == "true" ]]; then
  log "DRY RUN — skipping change detection poll."
else
  # Seed state on first run
  if [[ ! -f "${SCRIPT_DIR}/data/commbuys_poll_state.json" ]]; then
    log "Initializing poll state from database..."
    python3 -u "${SCRIPT_DIR}/commbuys_poll.py" --init 2>&1 | tee -a "$LOG_FILE"
  fi

  log "Polling tier-1 (active) bids for changes..."
  POLL_EXIT=0
  python3 -u "${SCRIPT_DIR}/commbuys_poll.py" \
    --tier 1 \
    --no-download \
    2>&1 | tee -a "$LOG_FILE" || POLL_EXIT=$?

  if [[ "$POLL_EXIT" -eq 1 ]]; then
    log "Change(s) detected — see data/commbuys_changes.csv"
    # Trigger download of any new attachments in Step 2 already handles this,
    # so NEW_CONTENT may already be true. Set it explicitly as a safety net.
    NEW_CONTENT=true
  elif [[ "$POLL_EXIT" -eq 0 ]]; then
    log "No changes detected in tier-1 poll."
  else
    log "WARNING: poll script exited with code $POLL_EXIT (network error?)"
  fi
fi

# ── Step 3: Extract text (only if new bids were scraped) ─────────────────────

log_section "Step 3: Extract text from new attachments"

if [[ "$NEW_CONTENT" != "true" ]] || [[ "$DRY_RUN" == "true" ]]; then
  log "Skipping text extraction (no new content or dry run)."
else
  python3 -u "${SCRIPT_DIR}/extract_text.py" \
    --max-file-mb 20 \
    2>&1 | tee -a "$LOG_FILE"
  log "Text extraction complete."
fi

# ── Step 4: Rebuild RAG corpus (only if new bids were scraped) ────────────────

log_section "Step 4: Rebuild RAG corpus"

if [[ "$NEW_CONTENT" != "true" ]] || [[ "$DRY_RUN" == "true" ]]; then
  log "Skipping RAG rebuild (no new content or dry run)."
else
  log "Rebuilding corpus chunks..."
  python3 -u "${SCRIPT_DIR}/prepare_rag_corpus.py" \
    2>&1 | tee -a "$LOG_FILE"

  CHUNK_COUNT=$(wc -l < "${SCRIPT_DIR}/rag_corpus/chunks.jsonl" | tr -d ' ')
  log "Corpus rebuilt: $CHUNK_COUNT chunks"

  log "Embedding corpus (dry run check first)..."
  COST=$(python3 -c "
import json
chunks = [json.loads(l) for l in open('rag_corpus/chunks.jsonl') if l.strip()]
words = sum(c.get('word_count',0) for c in chunks)
tokens = int(words * 1.33)
cost = (tokens / 1000) * 0.00002
print(f'{cost:.4f}')
" 2>/dev/null || echo "0.0000")

  log "Estimated embed cost: \$$COST"

  if python3 -c "import sys; sys.exit(0 if float('$COST') < 1.0 else 1)" 2>/dev/null; then
    if echo "y" | python3 -u "${SCRIPT_DIR}/embed_corpus.py" \
      --force \
      --profile "$AWS_PROFILE" \
      2>&1 | tee -a "$LOG_FILE"; then
      log "Embedding complete."

      log "Uploading corpus to S3..."
      python3 -u "${SCRIPT_DIR}/upload_corpus.py" \
        --profile "$AWS_PROFILE" \
        2>&1 | tee -a "$LOG_FILE"
      log "Corpus uploaded."
    else
      log "WARNING: embed_corpus.py exited non-zero (too many failed embeddings, or a"
      log "hard error — check the FAILED lines above, e.g. expired AWS SSO session)."
      log "Skipping S3 upload — local rag_corpus/ files were written for inspection,"
      log "but the corpus was NOT published. Fix the issue and re-run manually:"
      log "  python3 embed_corpus.py --force --profile $AWS_PROFILE"
      log "  python3 upload_corpus.py --profile $AWS_PROFILE"
    fi
  else
    log "WARNING: Embed cost \$$COST >= \$1.00. Skipping embedding — review manually."
  fi
fi

# ── Step 5: Sync data to S3 ───────────────────────────────────────────────────

log_section "Step 5: Sync to S3"

if [[ "$DRY_RUN" == "true" ]]; then
  log "DRY RUN — skipping S3 sync."
else
  if [[ "$FULL_SYNC" == "true" ]]; then
    log "Full sync (data + documents + extracted text)..."
    if python3 -u "${SCRIPT_DIR}/sync_to_s3.py" \
      --profile "$AWS_PROFILE" \
      2>&1 | tee -a "$LOG_FILE"; then
      log "S3 sync complete."
    else
      log "WARNING: sync_to_s3.py exited non-zero (check the traceback above, e.g."
      log "an expired AWS SSO session) — S3 was NOT updated this run. Local data is"
      log "still current; re-run manually once the issue is fixed:"
      log "  python3 sync_to_s3.py --profile $AWS_PROFILE"
    fi
  else
    log "Data-only sync (CSV, DB, RAG corpus — skipping large document tree)..."
    if python3 -u "${SCRIPT_DIR}/sync_to_s3.py" \
      --data-only \
      --profile "$AWS_PROFILE" \
      2>&1 | tee -a "$LOG_FILE"; then
      log "S3 sync complete."
    else
      log "WARNING: sync_to_s3.py exited non-zero (check the traceback above, e.g."
      log "an expired AWS SSO session) — S3 was NOT updated this run. Local data is"
      log "still current; re-run manually once the issue is fixed:"
      log "  python3 sync_to_s3.py --data-only --profile $AWS_PROFILE"
    fi
  fi
fi

# ── Wrap-up ───────────────────────────────────────────────────────────────────

log_section "Done"

RESULTS_COUNT=""
if [[ -f "${SCRIPT_DIR}/data/commbuys.db" ]]; then
  RESULTS_COUNT=$(sqlite3 "${SCRIPT_DIR}/data/commbuys.db" "SELECT COUNT(*) FROM bids;" 2>/dev/null || echo "?")
  log "Total bids in database: $RESULTS_COUNT"
fi

log "Log: $LOG_FILE"
log "=== Daily workflow complete ==="
echo ""
echo "  Log: $LOG_FILE"
echo ""
