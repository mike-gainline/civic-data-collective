#!/usr/bin/env python3
"""
download_from_s3.py — Download all scraper data and documents from S3 to local.

Use this script to:
  - Set up a new development machine from the S3 backup
  - Recover local files after accidental deletion or disk failure
  - Verify that S3 contains what was synced

Downloads the inverse of what sync_to_s3.py uploads:
  s3://bucket/data/           → commbuys_results.csv, commbuys_quotes.csv, commbuys.db
  s3://bucket/documents/      → downloads/{bid_id}/...
  s3://bucket/extracted_text/ → extracted_text/{bid_id}/...
  s3://bucket/corpus/         → rag_corpus/chunks.jsonl
  s3://bucket/rag/            → rag_corpus/embeddings.npy, rag_corpus/chunk_meta.json

Usage:
    python3 download_from_s3.py                  # full download
    python3 download_from_s3.py --dry-run        # show what would download
    python3 download_from_s3.py --data-only      # skip documents (fast refresh)
    python3 download_from_s3.py --profile NAME   # AWS profile
    python3 download_from_s3.py --bucket NAME    # override bucket
"""

import argparse
import subprocess
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_PROFILE = "housing-prototype"
DEFAULT_REGION  = "us-east-1"
SCRIPT_DIR      = Path(__file__).parent

# Individual S3 files → local paths
DATA_DOWNLOADS: list[tuple[str, Path]] = [
    ("data/commbuys_results.csv",       SCRIPT_DIR / "data" / "commbuys_results.csv"),
    ("data/commbuys_quotes.csv",        SCRIPT_DIR / "data" / "commbuys_quotes.csv"),
    ("data/commbuys_mbpo.csv",          SCRIPT_DIR / "data" / "commbuys_mbpo.csv"),
    ("data/commbuys_mbpo_vendors.csv",  SCRIPT_DIR / "data" / "commbuys_mbpo_vendors.csv"),
    ("data/commbuys.db",                SCRIPT_DIR / "data" / "commbuys.db"),
]

# RAG corpus: Lambda-expected S3 keys → local rag_corpus/ files
RAG_DOWNLOADS: list[tuple[str, Path]] = [
    ("corpus/chunks.jsonl",    SCRIPT_DIR / "rag_corpus" / "chunks.jsonl"),
    ("rag/embeddings.npy",     SCRIPT_DIR / "rag_corpus" / "embeddings.npy"),
    ("rag/chunk_meta.json",    SCRIPT_DIR / "rag_corpus" / "chunk_meta.json"),
]

# Directory syncs: s3_prefix → local_dir
DIR_DOWNLOADS: list[tuple[str, Path, str]] = [
    # (s3_prefix, local_dir, section_label)
    ("documents/",      SCRIPT_DIR / "downloads",      "documents"),
    ("extracted_text/", SCRIPT_DIR / "extracted_text", "extracted text"),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def resolve_bucket(session: boto3.Session) -> str:
    """Auto-detect the corpus bucket name from the AWS account ID."""
    sts = session.client("sts")
    account_id = sts.get_caller_identity()["Account"]
    return f"civic-data-rag-corpus-{account_id}"


def download_file(
    s3: "boto3.client",
    bucket: str,
    s3_key: str,
    local_path: Path,
    dry_run: bool,
) -> tuple[bool, int]:
    """Download a single file from S3. Returns (downloaded, bytes)."""
    try:
        head = s3.head_object(Bucket=bucket, Key=s3_key)
        size = head["ContentLength"]
    except ClientError as e:
        if e.response["Error"]["Code"] == "404":
            print(f"  NOT FOUND: s3://{bucket}/{s3_key} — skipping")
            return False, 0
        raise

    if dry_run:
        print(f"  would download: {s3_key} ({_fmt_size(size)}) → {local_path}")
        return True, size

    local_path.parent.mkdir(parents=True, exist_ok=True)
    s3.download_file(bucket, s3_key, str(local_path))
    print(f"  ✓ {s3_key} ({_fmt_size(size)}) → {local_path.name}")
    return True, size


def run_s3_sync(
    s3_uri: str,
    local_dir: Path,
    aws_args: list[str],
    dry_run: bool,
) -> tuple[int, int]:
    """Run `aws s3 sync` from S3 to local. Returns (files_downloaded, bytes)."""
    local_dir.mkdir(parents=True, exist_ok=True)
    cmd = ["aws", "s3", "sync", s3_uri, str(local_dir)] + aws_args
    if dry_run:
        cmd.append("--dryrun")

    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  ERROR: {result.stderr.strip()}", file=sys.stderr)
        return 0, 0

    files_count = 0
    bytes_total = 0
    prefix      = "(dryrun) download:" if dry_run else "download:"

    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith(prefix):
            files_count += 1
            # We can't easily get the remote file size from sync output,
            # so bytes_total is an approximation (0 if not available).

    return files_count, bytes_total


def _fmt_size(b: int) -> str:
    if b >= 1_073_741_824:
        return f"{b / 1_073_741_824:.1f} GB"
    if b >= 1_048_576:
        return f"{b / 1_048_576:.1f} MB"
    if b >= 1_024:
        return f"{b / 1_024:.1f} KB"
    return f"{b} B"


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be downloaded without downloading")
    parser.add_argument("--data-only", action="store_true",
                        help="Download data files and RAG corpus only; skip documents "
                             "and extracted text (~5 GB saved)")
    parser.add_argument("--profile", default=DEFAULT_PROFILE,
                        help=f"AWS profile name (default: {DEFAULT_PROFILE})")
    parser.add_argument("--bucket", default=None,
                        help="S3 bucket name (auto-detected if omitted)")
    parser.add_argument("--region", default=DEFAULT_REGION,
                        help=f"AWS region (default: {DEFAULT_REGION})")
    args = parser.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    s3      = session.client("s3")
    bucket  = args.bucket or resolve_bucket(session)

    mode_label  = "[DRY RUN] " if args.dry_run else ""
    scope_label = "data + RAG corpus only" if args.data_only else "full download"
    print()
    print("=" * 60)
    print(f"  {mode_label}S3 Download — {scope_label}")
    print("=" * 60)
    print(f"  Source:  s3://{bucket}")
    print(f"  Profile: {args.profile}")
    print()

    total_files = 0
    total_bytes = 0
    aws_args    = ["--profile", args.profile]

    # ── Section 1: Data files ─────────────────────────────────────────────────
    print("── Data files ─────────────────────────────────────────")
    for s3_key, local_path in DATA_DOWNLOADS:
        downloaded, nbytes = download_file(s3, bucket, s3_key, local_path, args.dry_run)
        if downloaded:
            total_files += 1
            total_bytes += nbytes
    print()

    # ── Section 2: RAG corpus ─────────────────────────────────────────────────
    print("── RAG corpus ─────────────────────────────────────────")
    (SCRIPT_DIR / "rag_corpus").mkdir(exist_ok=True)
    for s3_key, local_path in RAG_DOWNLOADS:
        downloaded, nbytes = download_file(s3, bucket, s3_key, local_path, args.dry_run)
        if downloaded:
            total_files += 1
            total_bytes += nbytes
    print()

    # ── Section 3: Directory syncs ────────────────────────────────────────────
    if args.data_only:
        print("── Documents & extracted text ─────────────────────────")
        print("  (skipped — run without --data-only to download these)")
        print()
    else:
        for s3_prefix, local_dir, label in DIR_DOWNLOADS:
            print(f"── {label.capitalize()} ─────────────────────────────────────────")
            s3_uri = f"s3://{bucket}/{s3_prefix}"
            n_files, n_bytes = run_s3_sync(s3_uri, local_dir, aws_args, args.dry_run)
            if n_files:
                verb = "would download" if args.dry_run else "downloaded"
                print(f"  {verb}: {n_files} files")
            else:
                print("  No changes.")
            total_files += n_files
            total_bytes += n_bytes
            print()

    # ── Summary ───────────────────────────────────────────────────────────────
    print("=" * 60)
    verb = "Would download" if args.dry_run else "Downloaded"
    print(f"  {verb}: {total_files} files", end="")
    if total_bytes:
        print(f" ({_fmt_size(total_bytes)})")
    else:
        print()
    print()


if __name__ == "__main__":
    main()
