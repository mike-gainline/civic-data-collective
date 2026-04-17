"""
extract_text.py — Extract text from all downloaded bid and quote attachments.

Walks the downloads/ directory, extracts text from every PDF, DOCX, XLS, and
XLSX file, and saves the results as plain-text files under extracted_text/.

Directory structure mirrored from downloads/:
    extracted_text/{bid_id}/bid/{filename}.txt
    extracted_text/{bid_id}/quotes/{quote_id}/{filename}.txt

Also writes extracted_text/manifest.json mapping each source file to its
extracted text path, file type, page/sheet count, and word count.

Usage:
    python3 extract_text.py
    python3 extract_text.py --downloads downloads/
    python3 extract_text.py --out extracted_text/
    python3 extract_text.py --bid BD-26-1076-OCDDE-OCD01-125186
"""

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

import pdfplumber
import docx
import openpyxl
import xlrd

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DOWNLOADS_DIR    = Path("downloads")
OUTPUT_DIR       = Path("extracted_text")
MANIFEST_FILE    = OUTPUT_DIR / "manifest.json"
SUPPORTED_EXTS   = {".pdf", ".docx", ".xlsx", ".xls"}
MANUAL_REVIEW_DIR = Path("manual_review") / "large_files"
DEFAULT_MAX_MB   = 20


# ---------------------------------------------------------------------------
# Extractors
# ---------------------------------------------------------------------------

def extract_pdf(path: Path) -> tuple[str, int]:
    """Extract text from a PDF file using pdfplumber.

    Returns (text, page_count). Raises on unrecoverable errors.
    """
    pages_text: list[str] = []
    with pdfplumber.open(path) as pdf:
        page_count = len(pdf.pages)
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                pages_text.append(page_text)
    return "\n\n".join(pages_text), page_count


def extract_docx(path: Path) -> tuple[str, int]:
    """Extract text from a DOCX file using python-docx.

    Returns (text, paragraph_count).
    """
    doc = docx.Document(path)
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    return "\n\n".join(paragraphs), len(paragraphs)


def extract_xlsx(path: Path) -> tuple[str, int]:
    """Extract text from an XLSX file using openpyxl.

    Returns (text, sheet_count). Each sheet is rendered as tab-separated rows.
    """
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet_count = len(wb.sheetnames)
    sections: list[str] = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows: list[str] = []
        for row in ws.iter_rows(values_only=True):
            cells = [str(c) if c is not None else "" for c in row]
            row_text = "\t".join(cells).strip()
            if row_text:
                rows.append(row_text)
        if rows:
            sections.append(f"[Sheet: {sheet_name}]\n" + "\n".join(rows))
    wb.close()
    return "\n\n".join(sections), sheet_count


def extract_xls(path: Path) -> tuple[str, int]:
    """Extract text from a legacy .xls file using xlrd.

    Returns (text, sheet_count).
    """
    wb = xlrd.open_workbook(str(path))
    sheet_count = wb.nsheets
    sections: list[str] = []
    for sheet_name in wb.sheet_names():
        ws = wb.sheet_by_name(sheet_name)
        rows: list[str] = []
        for row_idx in range(ws.nrows):
            cells = [str(ws.cell_value(row_idx, col)) for col in range(ws.ncols)]
            row_text = "\t".join(cells).strip()
            if row_text:
                rows.append(row_text)
        if rows:
            sections.append(f"[Sheet: {sheet_name}]\n" + "\n".join(rows))
    return "\n\n".join(sections), sheet_count


def extract_file(path: Path) -> tuple[str, int]:
    """Dispatch to the correct extractor based on file extension.

    Returns (text, unit_count) where unit_count is pages, paragraphs, or sheets.
    Raises ValueError for unsupported file types.
    """
    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_pdf(path)
    elif ext == ".docx":
        return extract_docx(path)
    elif ext == ".xlsx":
        return extract_xlsx(path)
    elif ext == ".xls":
        return extract_xls(path)
    else:
        raise ValueError(f"Unsupported file type: {ext}")


# ---------------------------------------------------------------------------
# Directory walker
# ---------------------------------------------------------------------------

def find_source_files(downloads_dir: Path, bid_filter: Optional[str] = None) -> list[Path]:
    """Return all supported files under bid/ and quotes/ subdirectories.

    Skips files at the bid root level (they are duplicates of files in bid/).
    If bid_filter is provided, only returns files for that bid ID.
    """
    source_files: list[Path] = []
    for bid_dir in sorted(downloads_dir.iterdir()):
        if not bid_dir.is_dir():
            continue
        if bid_filter and bid_dir.name != bid_filter:
            continue

        # bid attachments
        bid_subdir = bid_dir / "bid"
        if bid_subdir.is_dir():
            for f in sorted(bid_subdir.iterdir()):
                if f.suffix.lower() in SUPPORTED_EXTS:
                    source_files.append(f)

        # quote attachments
        quotes_subdir = bid_dir / "quotes"
        if quotes_subdir.is_dir():
            for quote_dir in sorted(quotes_subdir.iterdir()):
                if not quote_dir.is_dir():
                    continue
                for f in sorted(quote_dir.iterdir()):
                    if f.suffix.lower() in SUPPORTED_EXTS:
                        source_files.append(f)

    return source_files


def output_path_for(source_file: Path, downloads_dir: Path, output_dir: Path) -> Path:
    """Return the .txt output path that mirrors a source file's location."""
    relative = source_file.relative_to(downloads_dir)
    return output_dir / relative.with_suffix(relative.suffix + ".txt")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--downloads", default=str(DOWNLOADS_DIR), metavar="DIR",
                        help=f"Downloads directory (default: {DOWNLOADS_DIR})")
    parser.add_argument("--out", default=str(OUTPUT_DIR), metavar="DIR",
                        help=f"Output directory for extracted text (default: {OUTPUT_DIR})")
    parser.add_argument("--bid", metavar="BID_ID",
                        help="Process only this bid ID")
    parser.add_argument("--max-file-mb", type=float, default=DEFAULT_MAX_MB, metavar="MB",
                        help=f"Skip files larger than this size in MB (default: {DEFAULT_MAX_MB}). "
                             "Skipped files are logged and symlinked into manual_review/large_files/.")
    args = parser.parse_args()

    downloads_dir  = Path(args.downloads)
    output_dir     = Path(args.out)
    max_bytes      = int(args.max_file_mb * 1024 * 1024)

    if not downloads_dir.is_dir():
        print(f"ERROR: downloads directory not found: {downloads_dir}", file=sys.stderr)
        sys.exit(1)

    output_dir.mkdir(parents=True, exist_ok=True)

    # Load existing manifest if present (to allow incremental runs)
    manifest: dict[str, dict] = {}
    manifest_path = output_dir / "manifest.json"
    if manifest_path.exists():
        with open(manifest_path) as f:
            manifest = json.load(f)

    source_files = find_source_files(downloads_dir, bid_filter=args.bid)

    if not source_files:
        print("No supported files found.")
        return

    print(f"Found {len(source_files)} file(s) to process.\n")

    succeeded    = 0
    skipped      = 0
    skipped_large: list[dict] = []
    failed       = 0
    errors: list[str] = []

    for source_file in source_files:
        out_path = output_path_for(source_file, downloads_dir, output_dir)
        source_key = str(source_file.relative_to(downloads_dir))

        # Skip if already extracted and output file exists
        if out_path.exists() and source_key in manifest:
            skipped += 1
            continue

        # Skip files over the size limit — log and symlink for manual review
        file_size = source_file.stat().st_size
        if file_size > max_bytes:
            size_mb = file_size / (1024 * 1024)
            print(f"  SKIPPED (too large: {size_mb:.1f} MB): {source_key}")
            skipped_large.append({
                "source_path": str(source_file),
                "relative_path": source_key,
                "size_mb": round(size_mb, 2),
            })
            manifest[source_key] = {
                "source_path":    str(source_file),
                "extracted_path": None,
                "file_type":      source_file.suffix.lower().lstrip("."),
                "unit_count":     None,
                "word_count":     None,
                "extracted_at":   None,
                "skipped_reason": f"file_too_large ({size_mb:.1f} MB > {args.max_file_mb} MB limit)",
            }
            # Symlink into manual_review/large_files/ (no data duplication)
            MANUAL_REVIEW_DIR.mkdir(parents=True, exist_ok=True)
            link_path = MANUAL_REVIEW_DIR / source_file.name
            # Append a suffix if name collides
            if link_path.exists() or link_path.is_symlink():
                stem = source_file.stem
                suffix = source_file.suffix
                link_path = MANUAL_REVIEW_DIR / f"{stem}__{source_file.parent.name}{suffix}"
            if not link_path.is_symlink():
                link_path.symlink_to(source_file.resolve())
            continue

        print(f"  Extracting: {source_key}", end="", flush=True)

        try:
            text, unit_count = extract_file(source_file)
            word_count = len(text.split())

            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(text, encoding="utf-8")

            manifest[source_key] = {
                "source_path":    str(source_file),
                "extracted_path": str(out_path),
                "file_type":      source_file.suffix.lower().lstrip("."),
                "unit_count":     unit_count,
                "word_count":     word_count,
                "extracted_at":   datetime.utcnow().isoformat(),
            }

            print(f"  ✓  ({word_count:,} words)")
            succeeded += 1

        except Exception as exc:
            error_msg = f"{source_key}: {exc}"
            errors.append(error_msg)
            print(f"  FAILED: {exc}")
            failed += 1

    # Write updated manifest
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    # Write large-files log if any were skipped
    if skipped_large:
        large_log_path = output_dir / "large_files_skipped.json"
        with open(large_log_path, "w", encoding="utf-8") as f:
            json.dump(skipped_large, f, indent=2)

    # Summary
    print(f"\n{'─'*50}")
    print(f"  Extracted:     {succeeded}")
    print(f"  Skipped:       {skipped}  (already done)")
    print(f"  Skipped large: {len(skipped_large)}  (over {args.max_file_mb} MB limit)")
    print(f"  Failed:        {failed}")
    print(f"  Manifest:      {manifest_path}  ({len(manifest)} total entries)")

    if skipped_large:
        print(f"\nLarge files skipped (symlinked to manual_review/large_files/):")
        for entry in skipped_large:
            print(f"  ⚠  {entry['size_mb']:>6.1f} MB  {entry['relative_path']}")
        print(f"\n  Full list: {output_dir}/large_files_skipped.json")

    if errors:
        print(f"\nFailed files:")
        for e in errors:
            print(f"  ✗ {e}")


if __name__ == "__main__":
    main()
