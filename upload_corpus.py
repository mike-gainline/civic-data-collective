"""
upload_corpus.py — Upload an updated RAG corpus to S3.

Run this after the daily scraper adds new bids to commbuys_results.csv.
The workflow is:

  1. python3 commbuys_scraper.py --bids $(python3 commbuys_discover.py) --append --skip-known
  2. python3 extract_text.py              # extract text from any new attachments
  3. python3 prepare_rag_corpus.py        # rebuild chunks.jsonl
  4. python3 upload_corpus.py             # upload to S3 (this script)
  5. python3 embed_corpus.py --force      # re-embed to include new chunks

Step 4 (this script) uploads chunks.jsonl to S3 as a versioned backup.
Step 5 (embed_corpus.py) regenerates the local embeddings index.

The S3 upload is quick and free (negligible cost for a small file).
Re-embedding costs ~$0.00001 per new chunk (< $0.001 for a typical daily run).

Usage:
    python3 upload_corpus.py
    python3 upload_corpus.py --bucket my-bucket-name
    python3 upload_corpus.py --profile my-aws-profile
    python3 upload_corpus.py --dry-run   # show what would be uploaded, don't upload
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

CORPUS_FILE   = Path("rag_corpus/chunks.jsonl")
SCRIPT_DIR    = Path(__file__).parent
ENV_FILE      = SCRIPT_DIR / "aws" / "rag-stack" / ".env"
S3_KEY        = "corpus/chunks.jsonl"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_bucket_from_env() -> str:
    """Load the S3 bucket name from the deployment .env file."""
    if not ENV_FILE.exists():
        return ""
    for line in ENV_FILE.read_text().splitlines():
        if line.startswith("CORPUS_BUCKET="):
            return line.split("=", 1)[1].strip()
    return ""


def get_corpus_stats(corpus_file: Path) -> dict:
    """Return basic stats about the corpus file."""
    if not corpus_file.exists():
        return {}
    lines = [l for l in corpus_file.read_text().splitlines() if l.strip()]
    chunks = [json.loads(l) for l in lines]
    bid_ids = sorted(set(c.get("bid_id", "") for c in chunks))
    return {
        "chunk_count": len(chunks),
        "bid_count":   len(bid_ids),
        "bid_ids":     bid_ids,
        "file_size_kb": corpus_file.stat().st_size // 1024,
    }


def get_s3_version(s3_client: "boto3.client", bucket: str, key: str) -> str:
    """Return the last-modified timestamp of an S3 object, or 'not found'."""
    try:
        head = s3_client.head_object(Bucket=bucket, Key=key)
        return head["LastModified"].strftime("%Y-%m-%d %H:%M:%S UTC")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "404":
            return "not found"
        raise


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--bucket", default="", metavar="NAME",
                        help="S3 bucket name (default: read from aws/rag-stack/.env)")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", ""),
                        metavar="NAME",
                        help="AWS profile name (default: $AWS_PROFILE env var)")
    parser.add_argument("--region", default="us-east-1",
                        help="AWS region (default: us-east-1)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be uploaded without uploading")
    args = parser.parse_args()

    # ── Validate corpus ───────────────────────────────────────────────────────
    if not CORPUS_FILE.exists():
        print(f"ERROR: {CORPUS_FILE} not found.", file=sys.stderr)
        print("Run prepare_rag_corpus.py first.", file=sys.stderr)
        sys.exit(1)

    stats = get_corpus_stats(CORPUS_FILE)
    if not stats:
        print("ERROR: corpus file is empty.", file=sys.stderr)
        sys.exit(1)

    # ── Resolve bucket name ───────────────────────────────────────────────────
    bucket = args.bucket or load_bucket_from_env()
    if not bucket:
        print("ERROR: S3 bucket name not provided.", file=sys.stderr)
        print("Either:", file=sys.stderr)
        print("  python3 upload_corpus.py --bucket my-bucket-name", file=sys.stderr)
        print("  Or run deploy.sh first (which saves the bucket name to aws/rag-stack/.env)", file=sys.stderr)
        sys.exit(1)

    # ── Initialize S3 client ─────────────────────────────────────────────────
    if args.profile:
        import boto3.session
        session = boto3.session.Session(profile_name=args.profile, region_name=args.region)
        s3 = session.client("s3")
    else:
        s3 = boto3.client("s3", region_name=args.region)

    # ── Show current state ────────────────────────────────────────────────────
    print("")
    print("CORPUS UPLOAD")
    print(f"{'─'*50}")
    print(f"  Local file:     {CORPUS_FILE}")
    print(f"  Chunks:         {stats['chunk_count']}")
    print(f"  Bids:           {stats['bid_count']}")
    print(f"  File size:      {stats['file_size_kb']} KB")
    print(f"  Bid IDs:")
    for bid_id in stats["bid_ids"]:
        print(f"    • {bid_id}")

    current_version = get_s3_version(s3, bucket, S3_KEY)
    print(f"\n  S3 destination: s3://{bucket}/{S3_KEY}")
    print(f"  Current S3 version: {current_version}")
    print("")

    if args.dry_run:
        print("Dry run — no upload performed.")
        return

    # ── Upload ────────────────────────────────────────────────────────────────
    print("Uploading...", end="", flush=True)
    try:
        s3.upload_file(
            str(CORPUS_FILE),
            bucket,
            S3_KEY,
            ExtraArgs={"ContentType": "application/x-ndjson"},
        )
    except ClientError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        sys.exit(1)

    new_version = get_s3_version(s3, bucket, S3_KEY)
    print(f" done.\n")
    print(f"✓ Uploaded to s3://{bucket}/{S3_KEY}")
    print(f"  New version: {new_version}")
    print("")
    print("NEXT STEPS")
    print(f"{'─'*50}")
    print("  Re-generate the local embedding index to include new chunks:")
    print("")
    print("    python3 embed_corpus.py --force")
    print("")
    print("  This calls Bedrock Titan Embeddings for any new chunks.")
    print("  Cost: ~$0.00002 per 1,000 tokens (typically < $0.001 per daily run).")
    print("")


if __name__ == "__main__":
    main()
