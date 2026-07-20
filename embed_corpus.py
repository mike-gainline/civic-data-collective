"""
embed_corpus.py — Generate Bedrock embeddings for the RAG corpus.

Reads rag_corpus/chunks.jsonl, calls Amazon Titan Embeddings V2 for each
chunk, and saves the results as:
  - rag_corpus/embeddings.npy   — numpy array of shape (N, 1024)
  - rag_corpus/chunk_meta.json  — list of chunk dicts in the same row order

The embeddings.npy file is the vector index used by query_rag.py.
Row i of embeddings.npy corresponds to chunk i in chunk_meta.json.

This script is idempotent: if embeddings.npy already exists and has the same
number of rows as chunks.jsonl, it will skip re-embedding and exit. Use
--force to re-embed everything.

Exit codes:
  0 — success (failure rate within --max-failure-rate)
  1 — corpus file missing/empty
  3 — too many individual embedding calls failed (rate > --max-failure-rate);
      embeddings.npy/chunk_meta.json are still written locally for inspection,
      but callers (e.g. commbuys_daily.sh) MUST NOT publish/upload the corpus
      on this exit code — it contains zero-vector placeholders for the
      failures and would degrade production search quality.

Cost estimate (printed before any API calls are made):
  386 chunks × ~665 tokens each = ~257K tokens × $0.00002/1K = ~$0.005

Usage:
    python3 embed_corpus.py                   # embed all chunks
    python3 embed_corpus.py --dry-run         # estimate cost, don't call API
    python3 embed_corpus.py --force           # re-embed even if index exists
    python3 embed_corpus.py --profile NAME    # use a named AWS profile
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import boto3
import boto3.session
import numpy as np
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

CORPUS_FILE     = Path("rag_corpus/chunks.jsonl")
EMBEDDINGS_FILE = Path("rag_corpus/embeddings.npy")
META_FILE       = Path("rag_corpus/chunk_meta.json")

EMBED_MODEL_ID  = "amazon.titan-embed-text-v2:0"
EMBED_DIM       = 1024       # Titan Embeddings V2 default output dimension
PRICE_PER_1K    = 0.00002    # USD per 1,000 input tokens (Titan Embeddings V2)
TOKENS_PER_WORD = 1.33       # approximate tokens per English word

# Bedrock throttles embedding requests; this delay prevents ThrottlingException.
# Titan Embeddings V2 allows ~20-50 requests/minute on on-demand throughput.
DELAY_BETWEEN_CALLS = 0.5    # seconds between API calls


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def estimate_cost(chunks: list[dict]) -> tuple[int, float]:
    """Estimate the Bedrock embedding cost for the given chunks.

    Returns (estimated_token_count, estimated_cost_usd).
    Tokens are estimated because exact tokenization requires calling the API.
    """
    total_words = sum(c.get("word_count", 0) for c in chunks)
    estimated_tokens = int(total_words * TOKENS_PER_WORD)
    estimated_cost = (estimated_tokens / 1000) * PRICE_PER_1K
    return estimated_tokens, estimated_cost


def embed_text(bedrock_client: "boto3.client", text: str) -> list[float]:
    """Embed a single text string using Titan Embeddings V2.

    Returns a list of 1024 floats (the embedding vector).
    Raises ClientError on unrecoverable API errors.
    """
    body = json.dumps({"inputText": text})
    response = bedrock_client.invoke_model(
        modelId=EMBED_MODEL_ID,
        contentType="application/json",
        accept="application/json",
        body=body,
    )
    result = json.loads(response["body"].read())
    return result["embedding"]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Print cost estimate and exit without calling Bedrock")
    parser.add_argument("--force", action="store_true",
                        help="Re-embed all chunks even if embeddings.npy already exists")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", ""),
                        metavar="NAME",
                        help="AWS profile name (default: $AWS_PROFILE env var)")
    parser.add_argument("--region", default="us-east-1",
                        help="AWS region (default: us-east-1)")
    parser.add_argument("--corpus", default=str(CORPUS_FILE), metavar="PATH",
                        help=f"JSONL corpus file to embed (default: {CORPUS_FILE})")
    parser.add_argument("--embeddings", default=str(EMBEDDINGS_FILE), metavar="PATH",
                        help=f"Output .npy embeddings file (default: {EMBEDDINGS_FILE})")
    parser.add_argument("--meta", default=str(META_FILE), metavar="PATH",
                        help=f"Output chunk metadata JSON file (default: {META_FILE})")
    parser.add_argument("--max-failure-rate", type=float, default=0.02, metavar="RATE",
                        help="Abort with exit code 3 if the fraction of chunks that "
                             "failed to embed exceeds this (default: 0.02 = 2%%). "
                             "Local output files are still written; callers should "
                             "treat a nonzero exit as 'do not upload'.")
    args = parser.parse_args()

    corpus_file     = Path(args.corpus)
    embeddings_file = Path(args.embeddings)
    meta_file       = Path(args.meta)

    # ── Load corpus ──────────────────────────────────────────────────────────
    if not corpus_file.exists():
        print(f"ERROR: {corpus_file} not found.", file=sys.stderr)
        print("Run prepare_rag_corpus.py or prepare_maleg_rag_corpus.py first.", file=sys.stderr)
        sys.exit(1)

    chunks = [json.loads(line) for line in corpus_file.read_text().splitlines() if line.strip()]
    if not chunks:
        print(f"ERROR: {corpus_file} is empty.", file=sys.stderr)
        sys.exit(1)

    # ── Check if already embedded ────────────────────────────────────────────
    if embeddings_file.exists() and meta_file.exists() and not args.force:
        existing = np.load(embeddings_file)
        if existing.shape[0] == len(chunks):
            print(f"Embeddings already exist ({existing.shape[0]} vectors). "
                  f"Use --force to re-embed.")
            print(f"  {embeddings_file}  ({existing.shape[0]} × {existing.shape[1]})")
            print(f"  {meta_file}")
            return
        else:
            print(f"Corpus size changed ({existing.shape[0]} embeddings vs "
                  f"{len(chunks)} chunks). Re-embedding.")

    # ── Cost estimate ────────────────────────────────────────────────────────
    estimated_tokens, estimated_cost = estimate_cost(chunks)
    print("")
    print("============================================================")
    print("  EMBEDDING COST ESTIMATE")
    print("============================================================")
    print(f"  Chunks:           {len(chunks)}")
    print(f"  Estimated tokens: {estimated_tokens:,}")
    print(f"  Model:            {EMBED_MODEL_ID}")
    print(f"  Price:            ${PRICE_PER_1K:.5f} per 1,000 tokens")
    print(f"  Estimated cost:   ${estimated_cost:.4f}")
    print("")
    print("  This is a one-time cost. The resulting embeddings.npy file")
    print("  is reused for all future queries at no additional charge.")
    print("============================================================")
    print("")

    if args.dry_run:
        print("Dry run — no API calls made.")
        return

    import builtins
    confirm = builtins.input("Proceed with embedding? [y/N] ").strip().lower()
    print("")
    if confirm != "y":
        print("Embedding cancelled.")
        return

    # ── Initialize Bedrock client ────────────────────────────────────────────
    session_kwargs: dict = {"region_name": args.region}
    if args.profile:
        session = boto3.session.Session(profile_name=args.profile, region_name=args.region)
        bedrock = session.client("bedrock-runtime")
    else:
        bedrock = boto3.client("bedrock-runtime", region_name=args.region)

    # ── Embed all chunks ─────────────────────────────────────────────────────
    print(f"Embedding {len(chunks)} chunks via Bedrock Titan Embeddings V2...")
    print(f"(~{len(chunks) * DELAY_BETWEEN_CALLS:.0f}s at {DELAY_BETWEEN_CALLS}s/call)\n")

    embeddings: list[list[float]] = []
    failed_indices: list[int] = []

    for i, chunk in enumerate(chunks):
        chunk_id = chunk.get("chunk_id", f"chunk-{i}")
        print(f"  [{i+1:3d}/{len(chunks)}] {chunk_id}", end="", flush=True)

        try:
            vector = embed_text(bedrock, chunk["text"])
            embeddings.append(vector)
            print(f"  ✓")
        except ClientError as exc:
            error_code = exc.response["Error"]["Code"]
            if error_code == "ThrottlingException":
                print(f"  throttled — waiting 30s...")
                time.sleep(30)
                # Retry once after backoff
                try:
                    vector = embed_text(bedrock, chunk["text"])
                    embeddings.append(vector)
                    print(f"  ✓ (after retry)")
                except Exception as retry_exc:
                    print(f"  FAILED: {retry_exc}")
                    failed_indices.append(i)
                    embeddings.append([0.0] * EMBED_DIM)  # placeholder to preserve index alignment
            else:
                print(f"  FAILED: {exc}")
                failed_indices.append(i)
                embeddings.append([0.0] * EMBED_DIM)
        except Exception as exc:
            print(f"  FAILED: {exc}")
            failed_indices.append(i)
            embeddings.append([0.0] * EMBED_DIM)

        if i < len(chunks) - 1:
            time.sleep(DELAY_BETWEEN_CALLS)

    # ── Save results ─────────────────────────────────────────────────────────
    embeddings_array = np.array(embeddings, dtype=np.float32)
    np.save(embeddings_file, embeddings_array)

    meta_file.write_text(json.dumps(chunks, indent=2), encoding="utf-8")

    # ── Summary ──────────────────────────────────────────────────────────────
    succeeded = len(chunks) - len(failed_indices)
    failure_rate = len(failed_indices) / len(chunks) if chunks else 0.0
    print(f"\n{'─'*50}")
    print(f"  Embedded:  {succeeded}/{len(chunks)} chunks")
    if failed_indices:
        print(f"  Failed:    {len(failed_indices)} ({failure_rate:.1%}) "
              f"(zero vectors — will not be retrieved)")
        for idx in failed_indices:
            print(f"    • {chunks[idx].get('chunk_id', idx)}")
    print(f"  Index:     {embeddings_file}  "
          f"(shape: {embeddings_array.shape[0]} × {embeddings_array.shape[1]})")
    print(f"  Metadata:  {meta_file}")

    if failure_rate > args.max_failure_rate:
        print(f"\n{'='*60}")
        print(f"  ERROR: failure rate {failure_rate:.1%} exceeds "
              f"--max-failure-rate {args.max_failure_rate:.1%}")
        print(f"  Local files above were written for inspection, but this")
        print(f"  corpus must NOT be uploaded — it contains zero-vector")
        print(f"  placeholders for the failed chunks. Fix the underlying")
        print(f"  problem (check the FAILED lines above) and re-run.")
        print(f"{'='*60}")
        sys.exit(3)

    print(f"\n  Run queries with:")
    print(f"  python3 query_rag.py \"Which EOHLC bids are currently open?\"")


if __name__ == "__main__":
    main()
