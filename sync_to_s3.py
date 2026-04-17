#!/usr/bin/env python3
"""
sync_to_s3.py — Sync local scraper outputs and documents to S3.

Uploads new or changed files only (using aws s3 sync for directories and
ETag comparison for individual files). Safe to run repeatedly — unchanged
files are never re-uploaded.

S3 bucket layout after sync:
  data/commbuys_results.csv        CSV bid metadata
  data/commbuys_quotes.csv         CSV vendor quotes
  data/commbuys.db                 SQLite database
  documents/{bid_id}/...           Downloaded bid and quote attachments
                                   (mirrors local downloads/ directory)
  extracted_text/{bid_id}/...      Plain-text extractions
                                   (mirrors local extracted_text/ directory)
  corpus/chunks.jsonl              RAG chunks  (read by rebuild Lambda)
  rag/embeddings.npy               Embedding vectors (read by query Lambda)
  rag/chunk_meta.json              Chunk metadata    (read by query Lambda)

Usage:
    python3 sync_to_s3.py                  # full sync
    python3 sync_to_s3.py --dry-run        # show what would change, don't upload
    python3 sync_to_s3.py --data-only      # skip documents and extracted text
    python3 sync_to_s3.py --profile NAME   # AWS profile (default: housing-prototype)
    python3 sync_to_s3.py --bucket NAME    # override bucket (auto-detected by default)
"""

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Optional

import boto3
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_PROFILE = "housing-prototype"
DEFAULT_REGION  = "us-east-1"
SCRIPT_DIR      = Path(__file__).parent

# Individual data files → uploaded to data/ prefix
DATA_FILES: list[tuple[Path, str]] = [
    (SCRIPT_DIR / "data" / "commbuys_results.csv",       "data/commbuys_results.csv"),
    (SCRIPT_DIR / "data" / "commbuys_quotes.csv",        "data/commbuys_quotes.csv"),
    (SCRIPT_DIR / "data" / "commbuys_mbpo.csv",          "data/commbuys_mbpo.csv"),
    (SCRIPT_DIR / "data" / "commbuys_mbpo_vendors.csv",  "data/commbuys_mbpo_vendors.csv"),
    (SCRIPT_DIR / "data" / "commbuys.db",                "data/commbuys.db"),
    (SCRIPT_DIR / "maleg_bills.csv",                     "data/maleg_bills.csv"),
    (SCRIPT_DIR / "data" / "maleg.db",                   "data/maleg.db"),
]

# RAG corpus files → specific S3 keys that Lambda expects
RAG_FILES: list[tuple[Path, str]] = [
    (SCRIPT_DIR / "rag_corpus" / "chunks.jsonl",     "corpus/chunks.jsonl"),
    (SCRIPT_DIR / "rag_corpus" / "embeddings.npy",   "rag/embeddings.npy"),
    (SCRIPT_DIR / "rag_corpus" / "chunk_meta.json",  "rag/chunk_meta.json"),
]

# Directories synced as trees (local_dir → s3_prefix)
# These use `aws s3 sync` for efficient change detection.
DIR_SYNCS: list[tuple[Path, str, str]] = [
    # (local_dir, s3_prefix, section_label)
    (SCRIPT_DIR / "downloads",      "documents/",     "documents"),
    (SCRIPT_DIR / "extracted_text", "extracted_text/","extracted text"),
]

S3_STORAGE_COST_PER_GB = 0.023   # USD/GB/month, S3 Standard us-east-1
S3_PUT_COST_PER_1K     = 0.005   # USD per 1,000 PUT requests


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def resolve_bucket(session: boto3.Session) -> str:
    """Auto-detect the corpus bucket name using the account ID."""
    sts = session.client("sts")
    account_id = sts.get_caller_identity()["Account"]
    return f"civic-data-rag-corpus-{account_id}"


def etag_matches(s3: "boto3.client", bucket: str, key: str, local_path: Path) -> bool:
    """Return True if the S3 object ETag matches the local file's MD5.

    For files under 8 MB, S3 stores a simple MD5 as the ETag.
    For multipart-uploaded files the ETag is a composite hash — we skip
    the comparison and always re-upload in that case (safe, just slightly
    less efficient for very large individual files).
    """
    try:
        head = s3.head_object(Bucket=bucket, Key=key)
        etag = head["ETag"].strip('"')
        if "-" in etag:
            # Multipart upload — can't compare cheaply; skip
            return False
        local_md5 = hashlib.md5(local_path.read_bytes()).hexdigest()
        return etag == local_md5
    except ClientError as e:
        if e.response["Error"]["Code"] == "404":
            return False
        raise


def run_s3_sync(
    local_dir: Path,
    s3_uri: str,
    aws_args: list[str],
    dry_run: bool,
) -> tuple[int, int]:
    """Run `aws s3 sync` and return (files_uploaded, bytes_uploaded).

    Parses the sync output to count uploaded files and sum their local sizes.
    """
    cmd = ["aws", "s3", "sync", str(local_dir), s3_uri] + aws_args
    if dry_run:
        cmd.append("--dryrun")

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ERROR running aws s3 sync: {result.stderr.strip()}", file=sys.stderr)
        return 0, 0

    files_count  = 0
    bytes_total  = 0
    prefix = "(dryrun) upload:" if dry_run else "upload:"

    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith(prefix):
            # Line format: "upload: path/to/file to s3://bucket/key"
            parts = line.split(" to ")[0]
            local_rel = parts[len(prefix):].strip()
            local_file = Path(local_rel)
            if local_file.exists():
                bytes_total += local_file.stat().st_size
                files_count += 1

    return files_count, bytes_total


def upload_file(
    s3: "boto3.client",
    bucket: str,
    local_path: Path,
    s3_key: str,
    dry_run: bool,
) -> tuple[bool, int]:
    """Upload a single file to S3 if it has changed. Returns (uploaded, bytes)."""
    if not local_path.exists():
        return False, 0

    file_size = local_path.stat().st_size

    if dry_run:
        exists = etag_matches(s3, bucket, s3_key, local_path)
        status = "unchanged" if exists else "would upload"
        print(f"  {status:>14}: {local_path.name} ({_fmt_size(file_size)}) → {s3_key}")
        return not exists, file_size if not exists else 0

    if etag_matches(s3, bucket, s3_key, local_path):
        print(f"       unchanged: {local_path.name} ({_fmt_size(file_size)})")
        return False, 0

    s3.upload_file(
        str(local_path),
        bucket,
        s3_key,
        ExtraArgs={"ContentType": _content_type(local_path)},
    )
    print(f"      ✓ uploaded: {local_path.name} ({_fmt_size(file_size)}) → {s3_key}")
    return True, file_size


def _content_type(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".csv":  "text/csv",
        ".db":   "application/octet-stream",
        ".json": "application/json",
        ".jsonl":"application/x-ndjson",
        ".npy":  "application/octet-stream",
        ".html": "text/html",
    }.get(ext, "application/octet-stream")


def _fmt_size(b: int) -> str:
    if b >= 1_073_741_824:
        return f"{b / 1_073_741_824:.1f} GB"
    if b >= 1_048_576:
        return f"{b / 1_048_576:.1f} MB"
    if b >= 1_024:
        return f"{b / 1_024:.1f} KB"
    return f"{b} B"


def get_bucket_size(s3: "boto3.client", bucket: str) -> tuple[int, int]:
    """Return (total_objects, total_bytes) for the entire bucket."""
    paginator = s3.get_paginator("list_objects_v2")
    total_objects = 0
    total_bytes   = 0
    for page in paginator.paginate(Bucket=bucket):
        for obj in page.get("Contents", []):
            total_objects += 1
            total_bytes   += obj["Size"]
    return total_objects, total_bytes


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be uploaded without actually uploading")
    parser.add_argument("--data-only", action="store_true",
                        help="Sync data files and RAG corpus only; skip documents and "
                             "extracted text (much faster)")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        help=f"AWS profile name (default: {DEFAULT_PROFILE})")
    parser.add_argument("--bucket", default=None,
                        help="S3 bucket name (auto-detected from account ID if omitted)")
    parser.add_argument("--region", default=DEFAULT_REGION,
                        help=f"AWS region (default: {DEFAULT_REGION})")
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    s3      = session.client("s3")

    bucket = args.bucket or resolve_bucket(session)

    mode_label = "[DRY RUN] " if args.dry_run else ""
    scope_label = "data + RAG corpus only" if args.data_only else "full sync"
    print()
    print("=" * 60)
    print(f"  {mode_label}S3 Sync — {scope_label}")
    print("=" * 60)
    print(f"  Bucket:  s3://{bucket}")
    print(f"  Profile: {args.profile}")
    print()

    total_files  = 0
    total_bytes  = 0
    aws_args     = ["--profile", args.profile]

    # ── Section 1: Individual data files ──────────────────────────────────────
    print("── Data files ─────────────────────────────────────────")
    for local_path, s3_key in DATA_FILES:
        uploaded, nbytes = upload_file(s3, bucket, local_path, s3_key, args.dry_run)
        if uploaded:
            total_files += 1
            total_bytes += nbytes
    print()

    # ── Section 2: RAG corpus files ───────────────────────────────────────────
    print("── RAG corpus ─────────────────────────────────────────")
    for local_path, s3_key in RAG_FILES:
        uploaded, nbytes = upload_file(s3, bucket, local_path, s3_key, args.dry_run)
        if uploaded:
            total_files += 1
            total_bytes += nbytes
    print()

    # ── Section 3: Directory syncs (skipped with --data-only) ─────────────────
    if args.data_only:
        print("── Documents & extracted text ─────────────────────────")
        print("  (skipped — use without --data-only to sync these)")
        print()
    else:
        for local_dir, s3_prefix, label in DIR_SYNCS:
            print(f"── {label.capitalize()} ─────────────────────────────────────────")
            if not local_dir.exists():
                print(f"  (skipped — {local_dir} not found)")
                print()
                continue

            s3_uri = f"s3://{bucket}/{s3_prefix}"
            n_files, n_bytes = run_s3_sync(local_dir, s3_uri, aws_args, args.dry_run)
            if n_files:
                verb = "would upload" if args.dry_run else "uploaded"
                print(f"  {verb}: {n_files} files ({_fmt_size(n_bytes)})")
            else:
                print("  No changes.")
            total_files += n_files
            total_bytes += n_bytes
            print()

    # ── Summary ───────────────────────────────────────────────────────────────
    print("=" * 60)
    print("  SYNC SUMMARY")
    print("=" * 60)
    if args.dry_run:
        print(f"  Would upload:  {total_files} files ({_fmt_size(total_bytes)})")
    else:
        print(f"  Uploaded:      {total_files} files ({_fmt_size(total_bytes)})")

    # Storage cost estimate (full bucket, not just this sync)
    if not args.dry_run and total_files > 0:
        try:
            total_objects, bucket_bytes = get_bucket_size(s3, bucket)
            bucket_gb    = bucket_bytes / 1_073_741_824
            storage_cost = bucket_gb * S3_STORAGE_COST_PER_GB
            put_cost     = (total_files / 1000) * S3_PUT_COST_PER_1K
            print()
            print(f"  Bucket total:  {total_objects} objects ({_fmt_size(bucket_bytes)})")
            print(f"  Storage cost:  ~${storage_cost:.2f}/month ({bucket_gb:.2f} GB × "
                  f"${S3_STORAGE_COST_PER_GB}/GB)")
            print(f"  PUT requests:  ~${put_cost:.4f} (this sync: {total_files} requests)")
        except Exception:
            pass  # Cost estimate is informational — don't fail the sync

    print()
    if not args.dry_run:
        print(f"  s3://{bucket}/data/           ← CSV and SQLite")
        print(f"  s3://{bucket}/documents/      ← bid attachments")
        print(f"  s3://{bucket}/extracted_text/ ← plain-text extractions")
        print(f"  s3://{bucket}/corpus/         ← RAG chunks (Lambda input)")
        print(f"  s3://{bucket}/rag/            ← embeddings (Lambda query)")
    print()


if __name__ == "__main__":
    main()
