"""
prepare_maleg_rag_corpus.py — Chunk MA Legislature bill data for RAG.

For each bill in maleg_bills.csv:
  1. Builds a metadata block (bill_id, chamber, title, sponsor, status,
     description, similar bills, legislative history events)
  2. Extracts text from the downloaded PDF (downloads/maleg/{bill_id}/{bill_id}.pdf)
  3. Splits the combined content into overlapping chunks of ~500 words
  4. Saves chunks as JSONL to rag_corpus/maleg_chunks.jsonl

Each chunk record:
    {
        "chunk_id":    "<bill_id>-<zero-padded-chunk-number>",
        "bill_id":     "<bill_id>",
        "chamber":     "House" | "Senate",
        "source_file": "metadata" | "pdf",
        "text":        "<chunk text>",
        "word_count":  <int>
    }

Usage:
    python3 prepare_maleg_rag_corpus.py
    python3 prepare_maleg_rag_corpus.py --bills maleg_bills.csv
    python3 prepare_maleg_rag_corpus.py --out rag_corpus/
    python3 prepare_maleg_rag_corpus.py --chunk-size 500 --overlap 50
    python3 prepare_maleg_rag_corpus.py --bill H22
    python3 prepare_maleg_rag_corpus.py --no-pdf   # metadata only (much faster)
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

BILLS_CSV   = Path("maleg_bills.csv")
PDF_DIR     = Path("downloads/maleg")
OUTPUT_DIR  = Path("rag_corpus")
OUTPUT_FILE = OUTPUT_DIR / "maleg_chunks.jsonl"

DEFAULT_CHUNK_SIZE = 500    # target words per chunk
DEFAULT_OVERLAP    = 50     # words of overlap between consecutive chunks


# ---------------------------------------------------------------------------
# Metadata formatting
# ---------------------------------------------------------------------------

def format_bill_metadata(bill: dict) -> str:
    """Format structured bill data as readable plain text.

    This text becomes the metadata chunk(s) for the bill, giving the RAG
    retriever a dense structured summary of every field without requiring
    it to parse PDFs.
    """
    lines: list[str] = [
        "=== BILL METADATA ===",
        f"Bill ID:          {bill.get('bill_id', '')}",
        f"Chamber:          {bill.get('chamber', '')}",
        f"Session:          {bill.get('session', '')}th General Court",
        f"Title:            {bill.get('title', '(no title)')}",
        f"Sponsor:          {bill.get('sponsor', '')}",
        f"Status:           {bill.get('status', '')}",
        f"Description:      {bill.get('description', '')}",
        f"Emergency Preamble: {bill.get('has_emergency_preamble', 'no')}",
        f"Similar Bills:    {bill.get('similar_bills', '')}",
        f"Bill URL:         {bill.get('bill_url', '')}",
        f"PDF URL:          {bill.get('pdf_url', '')}",
    ]

    # Append legislative history if present
    history_raw = bill.get("history_json", "").strip()
    if history_raw and history_raw != "[]":
        try:
            events = json.loads(history_raw)
            if events:
                lines.append("")
                lines.append("--- Legislative History ---")
                for event in events:
                    lines.append(
                        f"  {event.get('date', '')}  [{event.get('branch', '')}]  "
                        f"{event.get('action', '')}"
                    )
        except (json.JSONDecodeError, TypeError):
            pass

    if bill.get("has_emergency_preamble") == "yes" and bill.get("emergency_preamble_text"):
        lines.append("")
        lines.append("--- Emergency Preamble ---")
        lines.append(bill["emergency_preamble_text"])

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

def split_into_sentences(text: str) -> list[str]:
    """Split text into sentences on common sentence-ending punctuation."""
    parts = re.split(r'(?<=[.!?])\s+|\n{2,}', text)
    return [p.strip() for p in parts if p.strip()]


def chunk_text(text: str, chunk_size: int, overlap: int, source_label: str) -> list[dict]:
    """Split text into overlapping word-count-bounded chunks.

    Returns a list of dicts with keys: source_file, text, word_count.
    The caller assigns chunk_id, bill_id, and chamber.
    """
    sentences = split_into_sentences(text)
    if not sentences:
        return []

    chunks: list[dict] = []
    current_words: list[str] = []
    overlap_carry: list[str] = []

    for sentence in sentences:
        sentence_words = sentence.split()
        if current_words and len(current_words) + len(sentence_words) > chunk_size:
            chunk_text_str = " ".join(current_words)
            chunks.append({
                "source_file": source_label,
                "text":        chunk_text_str,
                "word_count":  len(current_words),
            })
            overlap_carry = current_words[-overlap:] if overlap > 0 else []
            current_words = overlap_carry + sentence_words
        else:
            current_words.extend(sentence_words)

    if current_words:
        chunks.append({
            "source_file": source_label,
            "text":        " ".join(current_words),
            "word_count":  len(current_words),
        })

    return chunks


# ---------------------------------------------------------------------------
# PDF text extraction
# ---------------------------------------------------------------------------

def extract_pdf_text(pdf_path: Path) -> str:
    """Extract all text from a PDF using pdfplumber.

    Returns empty string if the file doesn't exist, is unreadable, or has
    no extractable text (e.g. scanned image-only PDFs).
    """
    if not pdf_path.exists():
        return ""
    try:
        import pdfplumber
        with pdfplumber.open(pdf_path) as pdf:
            pages = []
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    pages.append(text.strip())
        return "\n\n".join(pages)
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Corpus builder
# ---------------------------------------------------------------------------

def build_corpus(
    bills_csv: Path,
    output_file: Path,
    chunk_size: int,
    overlap: int,
    include_pdf: bool = True,
    bill_filter: Optional[str] = None,
) -> None:
    """Build the maleg RAG corpus and write chunks to output_file as JSONL."""

    if not bills_csv.exists():
        print(f"ERROR: {bills_csv} not found. Run maleg_scraper.py first.", file=sys.stderr)
        sys.exit(1)

    bills: list[dict] = []
    with open(bills_csv, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if bill_filter and row.get("bill_id") != bill_filter.upper():
                continue
            bills.append(row)

    if not bills:
        print("No bills found matching the given filter.", file=sys.stderr)
        sys.exit(1)

    output_file.parent.mkdir(parents=True, exist_ok=True)

    total_bills      = 0
    total_chunks     = 0
    bills_with_pdf   = 0
    bills_no_pdf     = 0

    with open(output_file, "w", encoding="utf-8") as out_f:
        for bill in bills:
            bill_id = bill.get("bill_id", "").strip()
            if not bill_id:
                continue

            chamber      = bill.get("chamber", "")
            chunk_index  = 0
            bill_chunks  = 0

            # ── 1. Metadata chunk(s) ──────────────────────────────────────
            metadata_text   = format_bill_metadata(bill)
            meta_chunk_list = chunk_text(metadata_text, chunk_size, overlap, "metadata")
            for c in meta_chunk_list:
                record = {
                    "chunk_id":   f"{bill_id}-{chunk_index:04d}",
                    "bill_id":    bill_id,
                    "chamber":    chamber,
                    **c,
                }
                out_f.write(json.dumps(record) + "\n")
                chunk_index += 1
                bill_chunks += 1

            # ── 2. PDF text chunk(s) ──────────────────────────────────────
            if include_pdf:
                pdf_path = PDF_DIR / bill_id / f"{bill_id}.pdf"
                pdf_text = extract_pdf_text(pdf_path)
                if pdf_text.strip():
                    pdf_chunk_list = chunk_text(pdf_text, chunk_size, overlap, "pdf")
                    for c in pdf_chunk_list:
                        record = {
                            "chunk_id":   f"{bill_id}-{chunk_index:04d}",
                            "bill_id":    bill_id,
                            "chamber":    chamber,
                            **c,
                        }
                        out_f.write(json.dumps(record) + "\n")
                        chunk_index += 1
                        bill_chunks += 1
                    bills_with_pdf += 1
                else:
                    bills_no_pdf += 1

            total_bills  += 1
            total_chunks += bill_chunks

            if total_bills % 500 == 0:
                print(f"  [{total_bills:,}/{len(bills):,}] {bill_id}  "
                      f"({total_chunks:,} chunks so far)")

    print(f"\n{'─'*50}")
    print(f"  Bills processed:    {total_bills:,}")
    if include_pdf:
        print(f"  Bills with PDF text:{bills_with_pdf:,}")
        print(f"  Bills without PDF:  {bills_no_pdf:,}  (metadata-only chunks)")
    print(f"  Total chunks:       {total_chunks:,}")
    print(f"  Avg chunks/bill:    {total_chunks // total_bills if total_bills else 0}")
    print(f"  Output:             {output_file}")

    # Cost estimate for embedding
    words_est   = total_chunks * chunk_size
    tokens_est  = int(words_est * 1.33)
    cost_est    = tokens_est / 1000 * 0.00002
    print(f"\n  Embedding cost estimate (Titan Embeddings V2):")
    print(f"    ~{tokens_est:,} tokens → ~${cost_est:.2f}")
    print(f"\n  Next step: python3 embed_corpus.py --corpus {output_file}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--bills", default=str(BILLS_CSV), metavar="CSV",
                        help=f"Bills CSV file (default: {BILLS_CSV})")
    parser.add_argument("--out", default=str(OUTPUT_DIR), metavar="DIR",
                        help=f"Output directory (default: {OUTPUT_DIR})")
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE, metavar="N",
                        help=f"Target words per chunk (default: {DEFAULT_CHUNK_SIZE})")
    parser.add_argument("--overlap", type=int, default=DEFAULT_OVERLAP, metavar="N",
                        help=f"Overlap words between chunks (default: {DEFAULT_OVERLAP})")
    parser.add_argument("--bill", metavar="BILL_ID",
                        help="Process only this bill ID (e.g. H22)")
    parser.add_argument("--no-pdf", action="store_true",
                        help="Build metadata-only corpus (skip PDF extraction). "
                             "Much faster; useful for testing.")
    args = parser.parse_args()

    output_file = Path(args.out) / "maleg_chunks.jsonl"

    print("=" * 60)
    print("  MA Legislature RAG Corpus Builder")
    print("=" * 60)
    if args.no_pdf:
        print("  Mode: metadata only (--no-pdf)")
    else:
        print("  Mode: metadata + PDF full text")
    if args.bill:
        print(f"  Filter: {args.bill.upper()} only")
    print()

    build_corpus(
        bills_csv   = Path(args.bills),
        output_file = output_file,
        chunk_size  = args.chunk_size,
        overlap     = args.overlap,
        include_pdf = not args.no_pdf,
        bill_filter = args.bill,
    )


if __name__ == "__main__":
    main()
