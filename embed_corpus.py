"""
embed_corpus.py — Generate Bedrock embeddings for the RAG corpus.

Reads rag_corpus/chunks.jsonl, calls Amazon Titan Embeddings V2 for each
chunk, and saves the results as:
  - rag_corpus/embeddings.npy   — numpy array of shape (N, 1024)
  - rag_corpus/chunk_meta.json  — list of chunk dicts in the same row order

The embeddings.npy file is the vector index used by query_rag.py.
Row i of embeddings.npy corresponds to chunk i in chunk_meta.json.

Only text that has never been embedded is sent to Bedrock. Vectors already in
embeddings.npy/chunk_meta.json are reused for identical text, and text that
repeats within the corpus is embedded once. Failed (zero-vector) rows are
retried on the next run.

If embeddings.npy already exists and has the same number of rows as
chunks.jsonl, the script exits without doing anything. --force rebuilds the
index anyway (still reusing vectors). --no-cache re-embeds everything; use it
if EMBED_MODEL_ID or EMBED_DIM changes.

Exit codes:
  0 — success (failure rate within --max-failure-rate)
  1 — corpus file missing/empty
  3 — too many individual embedding calls failed (rate > --max-failure-rate);
      embeddings.npy/chunk_meta.json are still written locally for inspection,
      but callers (e.g. commbuys_daily.sh) MUST NOT publish/upload the corpus
      on this exit code — it contains zero-vector placeholders for the
      failures and would degrade production search quality.
  4 — estimated cost exceeds --max-cost; nothing was called or written

A cost estimate for the text that will actually be sent is printed before any
API calls are made.

Usage:
    python3 embed_corpus.py                   # embed all chunks
    python3 embed_corpus.py --dry-run         # estimate cost, don't call API
    python3 embed_corpus.py --force           # rebuild even if row count matches
    python3 embed_corpus.py --no-cache --force  # re-embed everything
    python3 embed_corpus.py --max-cost 1.0    # stop if the estimate is higher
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


def load_cache(embeddings_file: Path, meta_file: Path) -> dict[str, np.ndarray]:
    """Map chunk text to its vector, taken from the previous index.

    Returns an empty dict if the index is missing, unreadable or inconsistent.
    Zero vectors (earlier failures) are left out so they get retried.
    """
    if not (embeddings_file.exists() and meta_file.exists()):
        return {}
    try:
        vectors = np.load(embeddings_file)
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"WARNING: could not read the previous index ({exc}); embedding everything.")
        return {}
    if vectors.ndim != 2 or vectors.shape != (len(meta), EMBED_DIM):
        print("WARNING: previous index is inconsistent; embedding everything.")
        return {}
    return {c["text"]: v for c, v in zip(meta, vectors) if v.any()}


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
                        help="Rebuild the index even if the row count already matches")
    parser.add_argument("--no-cache", action="store_true",
                        help="Do not reuse vectors from the previous index")
    parser.add_argument("--max-cost", type=float, default=None, metavar="USD",
                        help="Exit with code 4 if the estimated cost exceeds this")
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
    if (embeddings_file.exists() and meta_file.exists()
            and not (args.force or args.no_cache)):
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

    # ── Work out what actually needs embedding ───────────────────────────────
    cache = {} if args.no_cache else load_cache(embeddings_file, meta_file)
    pending = {c["text"]: c for c in chunks if c["text"] not in cache}
    to_embed = list(pending.values())

    # ── Cost estimate ────────────────────────────────────────────────────────
    estimated_tokens, estimated_cost = estimate_cost(to_embed)
    print("")
    print("============================================================")
    print("  EMBEDDING COST ESTIMATE")
    print("============================================================")
    print(f"  Chunks:           {len(chunks)}")
    print(f"  To embed:         {len(to_embed)} (the rest reuse existing vectors)")
    print(f"  Estimated tokens: {estimated_tokens:,}")
    print(f"  Model:            {EMBED_MODEL_ID}")
    print(f"  Price:            ${PRICE_PER_1K:.5f} per 1,000 tokens")
    print(f"  Estimated cost:   ${estimated_cost:.4f}")
    print("")
    print("  Vectors are saved in embeddings.npy and reused on later runs.")
    print("============================================================")
    print("")

    if args.dry_run:
        print("Dry run — no API calls made.")
        return

    if args.max_cost is not None and estimated_cost > args.max_cost:
        print(f"ERROR: estimate ${estimated_cost:.4f} exceeds --max-cost "
              f"${args.max_cost:.2f}. Nothing embedded.", file=sys.stderr)
        sys.exit(4)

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

    # ── Embed new text ───────────────────────────────────────────────────────
    print(f"Embedding {len(to_embed)} chunks via Bedrock Titan Embeddings V2...")
    print(f"(~{len(to_embed) * DELAY_BETWEEN_CALLS:.0f}s at {DELAY_BETWEEN_CALLS}s/call)\n")

    for i, chunk in enumerate(to_embed):
        chunk_id = chunk.get("chunk_id", f"chunk-{i}")
        print(f"  [{i+1:3d}/{len(to_embed)}] {chunk_id}", end="", flush=True)

        try:
            vector = embed_text(bedrock, chunk["text"])
            cache[chunk["text"]] = vector
            print(f"  ✓")
        except ClientError as exc:
            error_code = exc.response["Error"]["Code"]
            if error_code == "ThrottlingException":
                print(f"  throttled — waiting 30s...")
                time.sleep(30)
                # Retry once after backoff
                try:
                    vector = embed_text(bedrock, chunk["text"])
                    cache[chunk["text"]] = vector
                    print(f"  ✓ (after retry)")
                except Exception as retry_exc:
                    print(f"  FAILED: {retry_exc}")
            else:
                print(f"  FAILED: {exc}")
        except Exception as exc:
            print(f"  FAILED: {exc}")

        if i < len(to_embed) - 1:
            time.sleep(DELAY_BETWEEN_CALLS)

    # Rows follow chunk order. Text with no vector gets a zero placeholder.
    zero = [0.0] * EMBED_DIM
    failed_indices = [i for i, c in enumerate(chunks) if c["text"] not in cache]
    embeddings = [cache.get(c["text"], zero) for c in chunks]

    # ── Save results ─────────────────────────────────────────────────────────
    embeddings_array = np.array(embeddings, dtype=np.float32)
    # Write to temp files first so an interrupted run keeps the old index.
    tmp_vectors = embeddings_file.with_name(embeddings_file.name + ".tmp")
    tmp_meta = meta_file.with_name(meta_file.name + ".tmp")
    with open(tmp_vectors, "wb") as fh:
        np.save(fh, embeddings_array)
    tmp_meta.write_text(json.dumps(chunks, indent=2), encoding="utf-8")
    os.replace(tmp_vectors, embeddings_file)
    os.replace(tmp_meta, meta_file)

    # ── Summary ──────────────────────────────────────────────────────────────
    succeeded = len(chunks) - len(failed_indices)
    failure_rate = len(failed_indices) / len(chunks) if chunks else 0.0
    print(f"\n{'─'*50}")
    print(f"  Indexed:   {succeeded}/{len(chunks)} chunks")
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
