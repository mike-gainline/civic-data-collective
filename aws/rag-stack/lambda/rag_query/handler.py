"""
rag_query/handler.py — Lambda handler for POST /query requests.

Cold start (~3-8s on first invocation):
  Downloads embeddings.npy and chunk_meta.json from S3 into /tmp.
  Loads them into module-level globals that persist across warm invocations.

Per-request work:
  1. Validate x-api-key header
  2. Parse request body (question, model, top_k, history)
  3. (Follow-up only) Rewrite question as standalone via Bedrock LLM call
  4. Embed the search question via Bedrock Titan Embeddings V2
  5. Cosine similarity search over the cached numpy embeddings
  6. Generate answer via Bedrock Converse API with optional conversation history
  7. Return JSON with answer, sources, model used, and rewritten question

Environment variables (set by CloudFormation):
  CORPUS_BUCKET   — S3 bucket containing the RAG corpus and embeddings
  API_KEY         — Secret token; requests must send this as x-api-key header
  EMBEDDINGS_KEY  — S3 object key for embeddings.npy (default: rag/embeddings.npy)
  META_KEY        — S3 object key for chunk_meta.json (default: rag/chunk_meta.json)
"""

import json
import os
import time
from pathlib import Path

import boto3
import numpy as np
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

BUCKET         = os.environ["CORPUS_BUCKET"]
EMBEDDINGS_KEY = os.environ.get("EMBEDDINGS_KEY", "rag/embeddings.npy")
META_KEY       = os.environ.get("META_KEY", "rag/chunk_meta.json")
API_KEY        = os.environ.get("API_KEY", "")
REGION         = os.environ.get("AWS_REGION", "us-east-1")

EMBED_MODEL_ID = "amazon.titan-embed-text-v2:0"
DEFAULT_MODEL  = "us.meta.llama3-1-8b-instruct-v1:0"
MAX_TOP_K      = 10

TMP_EMBEDDINGS = "/tmp/embeddings.npy"
TMP_META       = "/tmp/chunk_meta.json"

SYSTEM_PROMPT = """You are a helpful assistant that answers questions about
Massachusetts government procurement bids from the COMMBUYS system.

Answer using only the information in the provided source documents.
Be specific and cite bid numbers when relevant. If the sources do not
contain enough information to answer the question, say so clearly.
Format answers in plain prose; use numbered lists for multiple items."""

# ---------------------------------------------------------------------------
# Module-level cache — persists across warm Lambda invocations
# ---------------------------------------------------------------------------

_embeddings: np.ndarray | None = None
_chunks: list | None = None
_bedrock = None
_s3 = None


def _get_s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3", region_name=REGION)
    return _s3


def _get_bedrock():
    global _bedrock
    if _bedrock is None:
        _bedrock = boto3.client("bedrock-runtime", region_name=REGION)
    return _bedrock


def _load_index() -> tuple[np.ndarray, list]:
    """
    Download the embedding index from S3 on the first call; return the
    cached globals on subsequent warm invocations.

    Two-level caching:
      1. Module globals (_embeddings, _chunks) — survives within the same
         Lambda execution environment (warm invocations).
      2. /tmp files — survives Lambda container reuse even after a process
         restart within the same container.
    """
    global _embeddings, _chunks

    if _embeddings is not None and _chunks is not None:
        return _embeddings, _chunks

    s3 = _get_s3()

    if not Path(TMP_EMBEDDINGS).exists():
        print(f"Downloading s3://{BUCKET}/{EMBEDDINGS_KEY} → {TMP_EMBEDDINGS}")
        s3.download_file(BUCKET, EMBEDDINGS_KEY, TMP_EMBEDDINGS)

    if not Path(TMP_META).exists():
        print(f"Downloading s3://{BUCKET}/{META_KEY} → {TMP_META}")
        s3.download_file(BUCKET, META_KEY, TMP_META)

    _embeddings = np.load(TMP_EMBEDDINGS)
    with open(TMP_META, encoding="utf-8") as f:
        _chunks = json.load(f)

    print(f"Index loaded: {_embeddings.shape[0]} chunks × "
          f"{_embeddings.shape[1]}-dim embeddings")
    return _embeddings, _chunks


# ---------------------------------------------------------------------------
# RAG pipeline (mirrors rag_app.py / query_rag.py)
# ---------------------------------------------------------------------------

def _embed_query(question: str) -> np.ndarray:
    bedrock = _get_bedrock()
    response = bedrock.invoke_model(
        modelId=EMBED_MODEL_ID,
        contentType="application/json",
        accept="application/json",
        body=json.dumps({"inputText": question}),
    )
    result = json.loads(response["body"].read())
    return np.array(result["embedding"], dtype=np.float32)


def _retrieve(query_vector: np.ndarray, embeddings: np.ndarray,
              chunks: list, top_k: int) -> list[tuple[dict, float]]:
    norm = np.linalg.norm(query_vector)
    if norm > 0:
        query_vector = query_vector / norm
    similarities = embeddings @ query_vector
    k = min(top_k, len(chunks))
    top_indices = np.argsort(similarities)[-k:][::-1]
    return [(chunks[i], float(similarities[i])) for i in top_indices]


def _rewrite_question(question: str, history: list, model_id: str) -> str:
    """
    Rewrite a follow-up question as a self-contained standalone question so
    that the embedding search has full context instead of dangling pronouns
    like "those bids" or "the second one".

    Returns the original question unchanged if no rewrite is needed.
    """
    bedrock = _get_bedrock()

    # Build compact conversation summary (last 3 answered turns, oldest first)
    recent = [e for e in history if e.get("answer")][:3]
    convo_lines = []
    for entry in reversed(recent):
        convo_lines.append(f"Q: {entry['question']}")
        preview = entry["answer"][:400].rstrip()
        if len(entry["answer"]) > 400:
            preview += "…"
        convo_lines.append(f"A: {preview}")

    rewrite_prompt = f"""You are helping reformulate a follow-up question so it can be understood without the conversation history.

Conversation so far:
{chr(10).join(convo_lines)}

Follow-up question: {question}

Rewrite the follow-up question as a complete, standalone question that contains all necessary context from the conversation. If the question is already self-contained, return it unchanged. Output ONLY the rewritten question — no explanation, no preamble."""

    response = bedrock.converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"text": rewrite_prompt}]}],
        inferenceConfig={"maxTokens": 150, "temperature": 0.0},
    )
    return response["output"]["message"]["content"][0]["text"].strip()


def _generate(question: str, retrieved: list, model_id: str,
              history: list | None = None) -> str:
    bedrock = _get_bedrock()

    context_parts = []
    for i, (chunk, score) in enumerate(retrieved, 1):
        header = (f"[Source {i}: {chunk.get('bid_id', '?')} / "
                  f"{chunk.get('source_file', '?')} (score: {score:.3f})]")
        context_parts.append(f"{header}\n{chunk['text']}")
    context = "\n\n---\n\n".join(context_parts)

    current_prompt = f"""Here are relevant source documents from the COMMBUYS procurement system:

{context}

Question: {question}

Answer based only on the sources above:"""

    # Build messages: inject prior turns so the model has conversation memory
    messages: list[dict] = []
    if history:
        prior = [e for e in history if e.get("answer")][:3]   # last 3 answered turns
        for entry in reversed(prior):                          # oldest → newest
            messages.append({"role": "user",
                             "content": [{"text": entry["question"]}]})
            messages.append({"role": "assistant",
                             "content": [{"text": entry["answer"]}]})
    messages.append({"role": "user", "content": [{"text": current_prompt}]})

    response = bedrock.converse(
        modelId=model_id,
        system=[{"text": SYSTEM_PROMPT}],
        messages=messages,
        inferenceConfig={"maxTokens": 1024, "temperature": 0.1},
    )
    return response["output"]["message"]["content"][0]["text"]


# ---------------------------------------------------------------------------
# HTTP response helpers
# ---------------------------------------------------------------------------

_CORS = {
    "Content-Type":                "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Content-Type,x-api-key",
    "Access-Control-Allow-Methods": "POST,OPTIONS",
}


def _ok(body: dict) -> dict:
    return {"statusCode": 200, "headers": _CORS, "body": json.dumps(body)}


def _err(status: int, message: str) -> dict:
    return {"statusCode": status, "headers": _CORS,
            "body": json.dumps({"error": message})}


# ---------------------------------------------------------------------------
# Lambda handler
# ---------------------------------------------------------------------------

def lambda_handler(event: dict, context) -> dict:
    t0 = time.time()

    # CORS preflight
    method = ((event.get("requestContext") or {})
              .get("http", {}).get("method", "GET"))
    if method == "OPTIONS":
        return {"statusCode": 200, "headers": _CORS, "body": ""}

    # API key validation
    if API_KEY:
        hdrs = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
        if hdrs.get("x-api-key") != API_KEY:
            return _err(401, "Unauthorized — include your API key as the "
                             "x-api-key request header.")

    # Parse body
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError as exc:
        return _err(400, f"Invalid JSON: {exc}")

    question = body.get("question", "").strip()
    if not question:
        return _err(400, "Missing required field: question")

    model_id = body.get("model", DEFAULT_MODEL)
    top_k    = min(int(body.get("top_k", 5)), MAX_TOP_K)
    history  = body.get("history", [])

    try:
        embeddings, chunks = _load_index()

        # Rewrite follow-up questions before embedding
        rewritten: str | None = None
        search_question = question
        if history and any(e.get("answer") for e in history):
            candidate = _rewrite_question(question, history, model_id)
            if candidate.lower().strip("?.") != question.lower().strip("?."):
                rewritten = candidate
                search_question = rewritten

        # Embed → retrieve → generate
        query_vec = _embed_query(search_question)
        retrieved = _retrieve(query_vec, embeddings, chunks, top_k)
        answer    = _generate(question, retrieved, model_id, history)

        sources = [
            {
                "bid_id":       chunk.get("bid_id", "?"),
                "source_file":  chunk.get("source_file", "?"),
                "score":        round(score, 4),
                "text_preview": chunk.get("text", "")[:250],
            }
            for chunk, score in retrieved
        ]

        return _ok({
            "answer":             answer,
            "sources":            sources,
            "model_used":         model_id,
            "rewritten_question": rewritten,
            "chunks_retrieved":   len(retrieved),
            "elapsed_seconds":    round(time.time() - t0, 2),
        })

    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "AccessDeniedException":
            msg = (f"Bedrock access denied for model '{model_id}'. "
                   "Enable it at: https://console.aws.amazon.com/bedrock/home#/modelaccess")
        elif code == "ThrottlingException":
            msg = "Bedrock is throttling requests — wait a moment and retry."
        else:
            msg = f"AWS error ({code}): {exc}"
        print(f"ClientError: {msg}")
        return _err(502, msg)

    except Exception as exc:
        print(f"Unexpected error: {exc}")
        return _err(500, f"Internal error: {exc}")
