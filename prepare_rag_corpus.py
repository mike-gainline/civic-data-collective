"""
prepare_rag_corpus.py — Chunk COMMBUYS bid data and extracted documents for RAG.

For each bid:
  1. Builds a structured metadata block from commbuys_results.csv and
     commbuys_quotes.csv
  2. Appends extracted text from all bid and quote attachments (sourced from
     extracted_text/, which must be populated by extract_text.py first)
  3. Splits the combined text into overlapping chunks of ~500 words each
  4. Saves chunks as JSONL to rag_corpus/chunks.jsonl

Each chunk record:
    {
        "chunk_id":    "<bid_id>-<zero-padded-chunk-number>",
        "bid_id":      "<bid_id>",
        "source_file": "metadata" | "<relative path to source document>",
        "text":        "<chunk text>",
        "word_count":  <int>
    }

Usage:
    python3 prepare_rag_corpus.py
    python3 prepare_rag_corpus.py --bids commbuys_results.csv
    python3 prepare_rag_corpus.py --out rag_corpus/
    python3 prepare_rag_corpus.py --chunk-size 500 --overlap 50
    python3 prepare_rag_corpus.py --bid BD-26-1076-OCDDE-OCD01-125186
"""

import argparse
import csv
import json
import re
import sys
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BIDS_CSV        = Path("data/commbuys_results.csv")
QUOTES_CSV      = Path("data/commbuys_quotes.csv")
EXTRACTED_DIR   = Path("extracted_text")
OUTPUT_DIR      = Path("rag_corpus")
OUTPUT_FILE     = OUTPUT_DIR / "chunks.jsonl"
MANIFEST_FILE   = EXTRACTED_DIR / "manifest.json"

DEFAULT_CHUNK_SIZE  = 500   # target words per chunk
DEFAULT_OVERLAP     = 50    # words of overlap between consecutive chunks


# ---------------------------------------------------------------------------
# Metadata formatting
# ---------------------------------------------------------------------------

def format_bid_metadata(bid: dict, quotes: list[dict]) -> str:
    """Format structured bid and quote data as readable plain text.

    This text becomes the "metadata" chunk(s) for the bid, giving the RAG
    retriever a dense summary of structured fields without requiring it to
    parse CSVs.
    """
    lines: list[str] = [
        "=== BID METADATA ===",
        f"Bid Number:       {bid.get('bid_id', '')}",
        f"Description:      {bid.get('description', '')}",
        f"Organization:     {bid.get('organization', '')}",
        f"Department:       {bid.get('department', '')}",
        f"Bid Type:         {bid.get('bid_type', '')}",
        f"Type Code:        {bid.get('type_code', '')}",
        f"Fiscal Year:      {bid.get('fiscal_year', '')}",
        f"Available Date:   {bid.get('available_date', '')}",
        f"Opening Date:     {bid.get('bid_opening_date', '')}",
        f"Required Date:    {bid.get('required_date', '')}",
        f"Purchaser:        {bid.get('purchaser', '')}",
        f"Location:         {bid.get('location', '')}",
        f"Contact Email:    {bid.get('contact_email', '')}",
        f"Alternate ID:     {bid.get('alternate_id', '')}",
        f"Purchase Method:  {bid.get('purchase_method', '')}",
        f"Electronic Quote: {bid.get('allow_electronic_quote', '')}",
        f"Informal Bid:     {bid.get('informal_bid_flag', '')}",
        f"SBPP Eligible:    {bid.get('sbpp_eligible', '')}",
        "",
        "--- Item ---",
        f"Item Number:      {bid.get('item_number', '')}",
        f"Item Description: {bid.get('item_description', '')}",
        f"UNSPSC Code:      {bid.get('unspsc_code', '')}",
        f"Quantity:         {bid.get('qty', '')}",
        f"Unit of Measure:  {bid.get('uom', '')}",
        f"Unit Cost:        {bid.get('unit_cost', '')}",
        "",
        "--- Attachments ---",
        f"Files:            {bid.get('file_attachments', '')}",
        f"Quote Count:      {bid.get('quote_count', '0')}",
    ]

    if quotes:
        lines.append("")
        lines.append("--- Submitted Quotes ---")
        for i, q in enumerate(quotes, 1):
            lines.append(f"Quote {i}:")
            lines.append(f"  Quote ID:       {q.get('quote_id', '')}")
            lines.append(f"  Vendor:         {q.get('vendor_name', '')}")
            lines.append(f"  Address:        {q.get('vendor_address', '')}")
            lines.append(f"  Submitted:      {q.get('submission_date', '')}")
            lines.append(f"  Status:         {q.get('quote_status', '')}")
            lines.append(f"  Total:          {q.get('quote_total', '')}")
            lines.append(f"  Attachments:    {q.get('file_attachments', '')}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def split_into_sentences(text: str) -> list[str]:
    """Split text into sentences on common sentence-ending punctuation.

    Not linguistically perfect, but good enough for chunking purposes.
    Preserves whitespace by keeping the delimiter attached to the preceding
    sentence.
    """
    # Split on ". ", "! ", "? ", newlines; keep the punctuation
    parts = re.split(r'(?<=[.!?])\s+|\n{2,}', text)
    return [p.strip() for p in parts if p.strip()]


def chunk_text(text: str, chunk_size: int, overlap: int, source_label: str) -> list[dict]:
    """Split text into overlapping word-count-bounded chunks.

    Each chunk stays close to chunk_size words. Chunks start on sentence
    boundaries where possible. Overlap is achieved by re-including the last
    `overlap` words of the previous chunk at the start of the next one.

    Returns a list of dicts with keys: source_file, text, word_count.
    The caller assigns chunk_id and bid_id.
    """
    sentences = split_into_sentences(text)
    if not sentences:
        return []

    chunks: list[dict] = []
    current_words: list[str] = []
    overlap_carry: list[str] = []

    for sentence in sentences:
        sentence_words = sentence.split()

        # If adding this sentence would exceed chunk_size and we already have
        # content, flush the current chunk first.
        if current_words and len(current_words) + len(sentence_words) > chunk_size:
            chunk_text_str = " ".join(current_words)
            chunks.append({
                "source_file": source_label,
                "text":        chunk_text_str,
                "word_count":  len(current_words),
            })
            # Carry the last `overlap` words into the next chunk
            overlap_carry = current_words[-overlap:] if overlap > 0 else []
            current_words = overlap_carry + sentence_words
        else:
            current_words.extend(sentence_words)

    # Flush any remaining content
    if current_words:
        chunks.append({
            "source_file": source_label,
            "text":        " ".join(current_words),
            "word_count":  len(current_words),
        })

    return chunks


# ---------------------------------------------------------------------------
# Corpus builder
# ---------------------------------------------------------------------------

def build_corpus(
    bids_csv: Path,
    quotes_csv: Path,
    extracted_dir: Path,
    output_file: Path,
    chunk_size: int,
    overlap: int,
    bid_filter: Optional[str] = None,
) -> None:
    """Build the full RAG corpus and write chunks to output_file as JSONL."""

    # Load bids
    if not bids_csv.exists():
        print(f"ERROR: {bids_csv} not found. Run commbuys_scraper.py first.", file=sys.stderr)
        sys.exit(1)

    bids: list[dict] = []
    with open(bids_csv, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if bid_filter and row.get("bid_id") != bid_filter:
                continue
            bids.append(row)

    if not bids:
        print("No bids found matching the given filter.", file=sys.stderr)
        sys.exit(1)

    # Load quotes grouped by bid_id
    quotes_by_bid: dict[str, list[dict]] = {}
    if quotes_csv.exists():
        with open(quotes_csv, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                bid_id = row.get("bid_id", "")
                if bid_filter and bid_id != bid_filter:
                    continue
                quotes_by_bid.setdefault(bid_id, []).append(row)

    # Load extracted text manifest
    manifest: dict[str, dict] = {}
    if MANIFEST_FILE.exists():
        with open(MANIFEST_FILE) as f:
            manifest = json.load(f)

    # Build output dir and open output file
    output_file.parent.mkdir(parents=True, exist_ok=True)

    total_bids       = 0
    total_documents  = 0
    total_chunks     = 0

    with open(output_file, "w", encoding="utf-8") as out_f:
        for bid in bids:
            bid_id = bid.get("bid_id", "").strip()
            if not bid_id:
                continue

            print(f"  Processing: {bid_id}")
            bid_quotes   = quotes_by_bid.get(bid_id, [])
            chunk_index  = 0
            bid_chunks   = 0

            # ── 1. Metadata chunk(s) ──────────────────────────────────────
            metadata_text = format_bid_metadata(bid, bid_quotes)
            meta_chunks = chunk_text(metadata_text, chunk_size, overlap, "metadata")
            for c in meta_chunks:
                record = {
                    "chunk_id":   f"{bid_id}-{chunk_index:04d}",
                    "bid_id":     bid_id,
                    **c,
                }
                out_f.write(json.dumps(record) + "\n")
                chunk_index += 1
                bid_chunks  += 1

            # ── 2. Document text chunks ───────────────────────────────────
            # Find all manifest entries belonging to this bid
            bid_manifest_entries = {
                source_key: entry
                for source_key, entry in manifest.items()
                if source_key.startswith(bid_id + "/")
            }

            for source_key in sorted(bid_manifest_entries):
                entry = bid_manifest_entries[source_key]
                if not entry.get("extracted_path"):
                    # File was skipped during extraction (e.g. too large) — skip here too
                    continue
                extracted_path = Path(entry["extracted_path"])

                if not extracted_path.exists():
                    print(f"    WARNING: missing extracted file {extracted_path}, skipping")
                    continue

                doc_text = extracted_path.read_text(encoding="utf-8").strip()
                if not doc_text:
                    continue

                doc_chunks = chunk_text(doc_text, chunk_size, overlap, source_key)
                for c in doc_chunks:
                    record = {
                        "chunk_id":   f"{bid_id}-{chunk_index:04d}",
                        "bid_id":     bid_id,
                        **c,
                    }
                    out_f.write(json.dumps(record) + "\n")
                    chunk_index += 1
                    bid_chunks  += 1

                total_documents += 1

            print(f"    → {len(bid_manifest_entries)} document(s), {bid_chunks} chunk(s)")
            total_bids   += 1
            total_chunks += bid_chunks

    # ── Summary ───────────────────────────────────────────────────────────────
    avg_chunk = total_chunks // total_bids if total_bids else 0
    print(f"\n{'─'*50}")
    print(f"  Bids processed:   {total_bids}")
    print(f"  Documents:        {total_documents}")
    print(f"  Total chunks:     {total_chunks}")
    print(f"  Avg chunks/bid:   {avg_chunk}")
    print(f"  Output:           {output_file}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--bids", default=str(BIDS_CSV), metavar="CSV",
                        help=f"Bids CSV file (default: {BIDS_CSV})")
    parser.add_argument("--quotes", default=str(QUOTES_CSV), metavar="CSV",
                        help=f"Quotes CSV file (default: {QUOTES_CSV})")
    parser.add_argument("--extracted", default=str(EXTRACTED_DIR), metavar="DIR",
                        help=f"Extracted text directory (default: {EXTRACTED_DIR})")
    parser.add_argument("--out", default=str(OUTPUT_DIR), metavar="DIR",
                        help=f"Output directory (default: {OUTPUT_DIR})")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE, metavar="N",
                        help=f"Target words per chunk (default: {DEFAULT_CHUNK_SIZE})")
    parser.add_argument("--overlap", type=int, default=DEFAULT_OVERLAP, metavar="N",
                        help=f"Overlap words between chunks (default: {DEFAULT_OVERLAP})")
    parser.add_argument("--bid", metavar="BID_ID",
                        help="Process only this bid ID")
    args = parser.parse_args()

    build_corpus(
        bids_csv      = Path(args.bids),
        quotes_csv    = Path(args.quotes),
        extracted_dir = Path(args.extracted),
        output_file   = Path(args.out) / "chunks.jsonl",
        chunk_size    = args.chunk_size,
        overlap       = args.overlap,
        bid_filter    = args.bid,
    )


if __name__ == "__main__":
    main()
