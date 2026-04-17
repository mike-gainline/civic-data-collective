"""
rag_rebuild/handler.py — Lambda handler that regenerates the embedding index.

Triggered manually (via aws lambda invoke or the deploy script --rebuild flag).
Never on a schedule — re-embedding costs ~$0.004 and should only happen when
the corpus changes (new bids added).

What it does:
  1. Downloads corpus/chunks.jsonl from S3
  2. Calls Bedrock Titan Embeddings V2 for each chunk (0.5s delay between calls)
  3. Saves the resulting embeddings.npy + chunk_meta.json back to S3
  4. Returns a summary: chunk count, embedding shape, estimated cost, elapsed time

After this runs, the query Lambda will automatically pick up the new index
on its next cold start (or you can force it by deleting the /tmp files via
a dummy invocation with {"action": "clear_cache"}).

Environment variables (set by CloudFormation):
  CORPUS_BUCKET   — S3 bucket containing corpus/chunks.jsonl and rag/ outputs
  CHUNKS_KEY      — S3 key for the corpus (default: corpus/chunks.jsonl)
  EMBEDDINGS_KEY  — S3 key for output embeddings (default: rag/embeddings.npy)
  META_KEY        — S3 key for output metadata (default: rag/chunk_meta.json)
"""

import json
import os
import time
from io import BytesIO

import boto3
import numpy as np
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BUCKET         = os.environ["CORPUS_BUCKET"]
CHUNKS_KEY     = os.environ.get("CHUNKS_KEY", "corpus/chunks.jsonl")
EMBEDDINGS_KEY = os.environ.get("EMBEDDINGS_KEY", "rag/embeddings.npy")
META_KEY       = os.environ.get("META_KEY", "rag/chunk_meta.json")
REGION         = os.environ.get("AWS_REGION", "us-east-1")

EMBED_MODEL_ID   = "amazon.titan-embed-text-v2:0"
EMBED_DIM        = 1024          # Titan V2 output dimension
DELAY_SECONDS    = 0.5           # between Bedrock calls (avoid throttling)
TITAN_MAX_CHARS  = 32000         # Titan V2 max ~8192 tokens ≈ 32K chars


# ---------------------------------------------------------------------------
# Lambda handler
# ---------------------------------------------------------------------------

def lambda_handler(event: dict, context) -> dict:
    """
    Rebuild the embedding index from scratch.

    Accepts an optional {"action": "clear_cache"} event to wipe /tmp files
    on the query Lambda container without generating new embeddings — useful
    after a rebuild to force the query Lambda to reload the index from S3.
    (Note: this only clears /tmp on the rebuild Lambda's own container, not
    the query Lambda's. To force a query Lambda reload, redeploy or wait for
    its container to be recycled.)
    """
    t0 = time.time()

    if event.get("action") == "clear_cache":
        for path in ["/tmp/embeddings.npy", "/tmp/chunk_meta.json"]:
            if os.path.exists(path):
                os.remove(path)
                print(f"Cleared {path}")
        return {"message": "Cache cleared"}

    s3      = boto3.client("s3",              region_name=REGION)
    bedrock = boto3.client("bedrock-runtime", region_name=REGION)

    # ── Download corpus ───────────────────────────────────────────────────────
    print(f"Downloading s3://{BUCKET}/{CHUNKS_KEY}")
    obj   = s3.get_object(Bucket=BUCKET, Key=CHUNKS_KEY)
    lines = obj["Body"].read().decode("utf-8").splitlines()
    chunks = [json.loads(line) for line in lines if line.strip()]
    print(f"Loaded {len(chunks)} chunks")

    # Rough cost estimate: Titan V2 charges $0.00002 per 1,000 tokens
    # Average chunk is ~50 words ≈ 65 tokens
    est_tokens = len(chunks) * 65
    est_cost   = est_tokens / 1000 * 0.00002
    print(f"Estimated embedding cost: ${est_cost:.5f} "
          f"({est_tokens:,} tokens at $0.00002/1K)")

    # ── Generate embeddings ───────────────────────────────────────────────────
    embeddings: list[np.ndarray] = []
    meta:       list[dict]       = []
    failed = 0

    for i, chunk in enumerate(chunks, 1):
        text = (chunk.get("text") or "").strip()

        if not text:
            print(f"  Chunk {i}: empty text — using zero vector")
            embeddings.append(np.zeros(EMBED_DIM, dtype=np.float32))
            failed += 1
        else:
            vec = _embed_with_retry(bedrock, text[:TITAN_MAX_CHARS], i)
            if vec is None:
                print(f"  Chunk {i}: embedding failed — using zero vector")
                embeddings.append(np.zeros(EMBED_DIM, dtype=np.float32))
                failed += 1
            else:
                embeddings.append(vec)

        # Store metadata without the full text (keeps chunk_meta.json small)
        meta.append({k: v for k, v in chunk.items()})

        if i % 50 == 0 or i == len(chunks):
            pct     = i / len(chunks) * 100
            elapsed = time.time() - t0
            print(f"  Progress: {i}/{len(chunks)} ({pct:.0f}%)  "
                  f"— {elapsed:.0f}s elapsed")

        time.sleep(DELAY_SECONDS)

    # ── Save to S3 ────────────────────────────────────────────────────────────
    arr = np.array(embeddings, dtype=np.float32)
    print(f"Embeddings shape: {arr.shape}")

    # embeddings.npy — numpy binary format
    buf = BytesIO()
    np.save(buf, arr)
    buf.seek(0)
    s3.put_object(
        Bucket=BUCKET, Key=EMBEDDINGS_KEY,
        Body=buf.getvalue(), ContentType="application/octet-stream",
    )
    print(f"Saved embeddings → s3://{BUCKET}/{EMBEDDINGS_KEY}")

    # chunk_meta.json — chunk text + metadata (no vectors)
    s3.put_object(
        Bucket=BUCKET, Key=META_KEY,
        Body=json.dumps(meta, ensure_ascii=False).encode("utf-8"),
        ContentType="application/json",
    )
    print(f"Saved metadata   → s3://{BUCKET}/{META_KEY}")

    elapsed_total = round(time.time() - t0, 1)
    result = {
        "status":             "success",
        "chunks_processed":   len(chunks),
        "chunks_failed":      failed,
        "embedding_shape":    list(arr.shape),
        "estimated_cost_usd": f"${est_cost:.5f}",
        "elapsed_seconds":    elapsed_total,
        "embeddings_s3":      f"s3://{BUCKET}/{EMBEDDINGS_KEY}",
        "metadata_s3":        f"s3://{BUCKET}/{META_KEY}",
    }
    print(f"Rebuild complete: {json.dumps(result, indent=2)}")
    return result


def _embed_with_retry(bedrock, text: str, chunk_num: int,
                      max_attempts: int = 2) -> np.ndarray | None:
    """Call Bedrock Titan Embeddings with one retry on throttling."""
    for attempt in range(max_attempts):
        try:
            resp = bedrock.invoke_model(
                modelId=EMBED_MODEL_ID,
                contentType="application/json",
                accept="application/json",
                body=json.dumps({"inputText": text}),
            )
            result = json.loads(resp["body"].read())
            return np.array(result["embedding"], dtype=np.float32)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code == "ThrottlingException" and attempt < max_attempts - 1:
                wait = 30
                print(f"  Chunk {chunk_num}: throttled — waiting {wait}s...")
                time.sleep(wait)
            else:
                print(f"  Chunk {chunk_num}: Bedrock error ({code}) — {exc}")
                return None
    return None
