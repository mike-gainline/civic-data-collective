#!/bin/bash
# run_rag_rebuild.sh — Chain: wait for extraction → corpus → dry-run → embed → upload → test
set -euo pipefail
cd "$(dirname "$0")"

EXTRACT_PID=55659
EXTRACT_LOG="logs/extract_text_$(date +%Y-%m-%d).log"
CORPUS_LOG="logs/prepare_corpus_$(date +%Y-%m-%d).log"
EMBED_LOG="logs/embed_corpus_$(date +%Y-%m-%d).log"
PROFILE="housing-prototype"

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*"; }

# ── Step 1: Wait for extraction to finish ────────────────────────────────────
# Safety check: confirm the PID is actually running before we start waiting.
# If it's not running, we refuse to proceed rather than silently skipping ahead.
if ! kill -0 $EXTRACT_PID 2>/dev/null; then
  log "ERROR: extract_text.py (PID $EXTRACT_PID) is not running."
  log "Update EXTRACT_PID in this script and re-run, or run extract_text.py first."
  exit 1
fi

log "Waiting for text extraction (PID $EXTRACT_PID) to complete..."
while kill -0 $EXTRACT_PID 2>/dev/null; do
  DONE=$(grep -c "✓" "$EXTRACT_LOG" 2>/dev/null || echo 0)
  FAIL=$(grep -c "FAILED" "$EXTRACT_LOG" 2>/dev/null || echo 0)
  log "  Progress: $DONE extracted, $FAIL failed (still running...)"
  sleep 60
done
log "Extraction complete."
tail -6 "$EXTRACT_LOG"

# ── Step 2: Rebuild corpus chunks ────────────────────────────────────────────
log ""
log "=== Step 2: Rebuilding RAG corpus chunks ==="
python3 -u prepare_rag_corpus.py 2>&1 | tee "$CORPUS_LOG"

CHUNK_COUNT=$(wc -l < rag_corpus/chunks.jsonl | tr -d ' ')
log "Corpus built: $CHUNK_COUNT chunks → rag_corpus/chunks.jsonl"

# ── Step 3: Dry-run cost estimate ────────────────────────────────────────────
log ""
log "=== Step 3: Embedding cost estimate (dry run) ==="
python3 embed_corpus.py --dry-run --profile "$PROFILE" 2>&1 | tee -a "$EMBED_LOG"

# ── Step 4: Embed new chunks (stops if the estimate is over $1) ──────────────
log ""
log "=== Step 4: Embedding new chunks ==="
echo "y" | python3 embed_corpus.py --force --max-cost 1.00 --profile "$PROFILE" 2>&1 | tee -a "$EMBED_LOG"
log "Embedding complete."

# ── Step 5: Upload to S3 ─────────────────────────────────────────────────────
log ""
log "=== Step 5: Uploading corpus to S3 ==="
python3 upload_corpus.py --profile "$PROFILE" 2>&1 | tee logs/upload_corpus.log
log "Upload complete."

# ── Step 6: Test queries ─────────────────────────────────────────────────────
log ""
log "=== Step 6: Test queries against cloud API ==="
source aws/rag-stack/.env

for Q in \
  "How many EOHLC bids were posted in 2024?" \
  "Which bids are related to housing development?" \
  "What is the Community Development Block Grant program?"; do
  log "Query: $Q"
  python3 query_rag.py "$Q" 2>&1 | tail -20
  echo ""
done

log "=== RAG REBUILD COMPLETE ==="
