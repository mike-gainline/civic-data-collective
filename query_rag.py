"""
query_rag.py — Query a RAG corpus with natural language.

Supports both COMMBUYS procurement data and MA Legislature bill data.
By default, sends queries to the deployed Lambda via API Gateway when the
RAG_API_URL environment variable is set. Use --local to run the pipeline
directly on this machine using the local numpy index.

Cloud mode (default when RAG_API_URL is set):
  Sends POST request to the API Gateway endpoint. The Lambda handles
  embedding, retrieval, and generation. Requires RAG_API_URL + RAG_API_KEY.

Local mode (--local, or when RAG_API_URL is not set):
  1. Loads embeddings.npy built by embed_corpus.py
  2. Embeds your question via Bedrock Titan Embeddings V2 (~$0.000004/query)
  3. Finds most relevant chunks via cosine similarity (numpy, no cost)
  4. Sends question + context to a Bedrock generation model (~$0.002/query)

Usage:
    # Cloud (requires RAG_API_URL + RAG_API_KEY env vars):
    export RAG_API_URL=https://xxxxxxxx.execute-api.us-east-1.amazonaws.com/query
    export RAG_API_KEY=your-api-key
    python3 query_rag.py "Which EOHLC bids are currently open?"

    # Local — COMMBUYS corpus (default paths):
    python3 query_rag.py --local "Which EOHLC bids are currently open?"
    python3 query_rag.py --local --top-k 8 "List all housing-related bids"
    python3 query_rag.py --local --no-generate "What vendors submitted quotes?"
    python3 query_rag.py --local --model haiku "Summarize all bids"

    # Local — MA Legislature corpus:
    python3 query_rag.py --local \\
        --embeddings rag_corpus/maleg_embeddings.npy \\
        --meta rag_corpus/maleg_chunk_meta.json \\
        "What bills were filed about housing affordability?"
"""

import argparse
import json
import os
import sys
from pathlib import Path

import boto3
import numpy as np
import requests as http_requests
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

DEFAULT_EMBEDDINGS_FILE = Path("rag_corpus/embeddings.npy")
DEFAULT_META_FILE       = Path("rag_corpus/chunk_meta.json")

EMBED_MODEL_ID      = "amazon.titan-embed-text-v2:0"
DEFAULT_MODEL_ID    = "us.meta.llama3-1-8b-instruct-v1:0"
DEFAULT_TOP_K       = 5
MAX_CONTEXT_CHUNKS  = 10   # hard cap to avoid blowing the context window

# Models known to work with the Bedrock Converse API.
# Llama 3.1+ and Llama 3.2+ require the "us." cross-region inference profile
# prefix when using the Converse API. Claude models use their standard IDs.
# The --model flag accepts any Bedrock model ID or the shortcuts below.
KNOWN_MODELS = {
    "llama-8b":    "us.meta.llama3-1-8b-instruct-v1:0",
    "llama-70b":   "us.meta.llama3-1-70b-instruct-v1:0",
    "llama-3-8b":  "meta.llama3-8b-instruct-v1:0",
    "llama4":      "us.meta.llama4-scout-17b-instruct-v1:0",
    "haiku":       "anthropic.claude-3-haiku-20240307-v1:0",
    "sonnet":      "anthropic.claude-3-5-sonnet-20241022-v2:0",
}

SYSTEM_PROMPT_COMMBUYS = """You are a helpful assistant that answers questions about
Massachusetts government procurement bids from the COMMBUYS system.

You will be given a set of relevant source documents (procurement bid records,
attached documents, and vendor quotes) and a user question. Answer the question
using only the information in the provided sources. Be specific and cite bid
numbers when relevant. If the sources do not contain enough information to
answer the question, say so clearly rather than guessing.

Format your answer in plain prose. Use numbered lists when the question asks
for multiple items. Keep answers concise unless detail is specifically requested."""

SYSTEM_PROMPT_MALEG = """You are a helpful assistant that answers questions about
Massachusetts state legislation from the 194th General Court (2025–2026 session).

You will be given a set of relevant source documents (bill metadata and bill text)
and a user question. Answer the question using only the information in the provided
sources. Be specific and cite bill numbers (e.g. H1500, S956) when relevant. If the
sources do not contain enough information to answer the question, say so clearly
rather than guessing.

Format your answer in plain prose. Use numbered lists when the question asks
for multiple items. Keep answers concise unless detail is specifically requested."""


# ---------------------------------------------------------------------------
# Index loading
# ---------------------------------------------------------------------------

def load_index(
    embeddings_file: Path = DEFAULT_EMBEDDINGS_FILE,
    meta_file: Path = DEFAULT_META_FILE,
) -> tuple[np.ndarray, list[dict]]:
    """Load the vector index and chunk metadata from disk.

    Returns (embeddings_array, chunks_list).
    Raises SystemExit with a helpful message if files are missing.
    """
    if not embeddings_file.exists():
        print(f"ERROR: Embeddings index not found: {embeddings_file}", file=sys.stderr)
        print("Run embed_corpus.py first to generate the index.", file=sys.stderr)
        sys.exit(1)

    if not meta_file.exists():
        print(f"ERROR: Chunk metadata not found: {meta_file}", file=sys.stderr)
        print("Run embed_corpus.py first to generate chunk_meta.json.", file=sys.stderr)
        sys.exit(1)

    embeddings = np.load(embeddings_file)
    chunks = json.loads(meta_file.read_text(encoding="utf-8"))

    if embeddings.shape[0] != len(chunks):
        print(f"WARNING: Index has {embeddings.shape[0]} vectors but metadata has "
              f"{len(chunks)} chunks. Re-run embed_corpus.py.", file=sys.stderr)

    return embeddings, chunks


# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------

def embed_query(bedrock: "boto3.client", question: str) -> np.ndarray:
    """Embed the user's question using Titan Embeddings V2."""
    body = json.dumps({"inputText": question})
    response = bedrock.invoke_model(
        modelId=EMBED_MODEL_ID,
        contentType="application/json",
        accept="application/json",
        body=body,
    )
    result = json.loads(response["body"].read())
    return np.array(result["embedding"], dtype=np.float32)


def retrieve_top_k(
    query_vector: np.ndarray,
    embeddings: np.ndarray,
    chunks: list[dict],
    top_k: int,
) -> list[tuple[dict, float]]:
    """Find the top-k most relevant chunks using cosine similarity.

    Titan Embeddings V2 produces normalized vectors, so the dot product
    equals cosine similarity. A score of 1.0 is a perfect match; 0.0 is
    orthogonal (unrelated).

    Returns a list of (chunk_dict, score) tuples, sorted by score descending.
    """
    # Normalize the query vector (Titan output is already normalized,
    # but this guards against any floating-point drift)
    norm = np.linalg.norm(query_vector)
    if norm > 0:
        query_vector = query_vector / norm

    # Dot product of (N, 1024) × (1024,) = (N,) similarity scores
    similarities = embeddings @ query_vector

    # Get top-k indices sorted by score descending
    k = min(top_k, len(chunks))
    top_indices = np.argsort(similarities)[-k:][::-1]

    return [(chunks[i], float(similarities[i])) for i in top_indices]


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------

def build_context(retrieved: list[tuple[dict, float]]) -> str:
    """Format retrieved chunks into a context block for the generation prompt."""
    parts: list[str] = []
    for i, (chunk, score) in enumerate(retrieved, 1):
        source = chunk.get("source_file", "unknown")
        bid_id = chunk.get("bid_id", "unknown")
        header = f"[Source {i}: {bid_id} / {source} (relevance: {score:.3f})]"
        parts.append(f"{header}\n{chunk['text']}")
    return "\n\n---\n\n".join(parts)


def generate_answer(
    bedrock: "boto3.client",
    question: str,
    context: str,
    model_id: str,
    system_prompt: str = SYSTEM_PROMPT_COMMBUYS,
    max_tokens: int = 1024,
) -> str:
    """Generate an answer using a Bedrock foundation model via the Converse API.

    The Converse API is model-agnostic — the same code works for Claude,
    Llama, and other Bedrock models. This is why we use it instead of
    InvokeModel with model-specific request formats.
    """
    prompt = f"""Here are relevant source documents:

{context}

Question: {question}

Answer based only on the sources above:"""

    response = bedrock.converse(
        modelId=model_id,
        system=[{"text": system_prompt}],
        messages=[{"role": "user", "content": [{"text": prompt}]}],
        inferenceConfig={
            "maxTokens": max_tokens,
            "temperature": 0.1,   # low temperature for factual retrieval tasks
        },
    )

    return response["output"]["message"]["content"][0]["text"]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _query_cloud(question: str, model_id: str, top_k: int,
                 api_url: str, api_key: str) -> None:
    """Send a query to the cloud API Gateway endpoint and print the result."""
    print(f"\nQuestion: {question}")
    print(f"{'─'*60}")
    print(f"Sending to cloud API ({api_url})...", end="", flush=True)

    try:
        resp = http_requests.post(
            api_url,
            json={"question": question, "model": model_id, "top_k": top_k},
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
            timeout=90,
        )
        resp.raise_for_status()
    except http_requests.exceptions.Timeout:
        print("\nERROR: Request timed out (Lambda may be cold-starting). Try again.", file=sys.stderr)
        sys.exit(1)
    except http_requests.exceptions.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else "?"
        try:
            body = exc.response.json().get("error", str(exc))
        except Exception:
            body = str(exc)
        if status == 401:
            print(f"\nERROR: Unauthorized. Check RAG_API_KEY.", file=sys.stderr)
        else:
            print(f"\nERROR ({status}): {body}", file=sys.stderr)
        sys.exit(1)

    data = resp.json()
    print(f" done ({data.get('elapsed_seconds', '?')}s)\n")

    if data.get("rewritten_question"):
        print(f"(Searched as: {data['rewritten_question']})\n")

    print("RETRIEVED SOURCES")
    print(f"{'─'*60}")
    for i, src in enumerate(data.get("sources", []), 1):
        print(f"  {i}. [{src['score']:.3f}] {src['bid_id']}")
        print(f"       {src['source_file']}")
    print()

    print("ANSWER")
    print(f"{'─'*60}")
    print(data.get("answer", "(no answer)"))
    print(f"{'─'*60}")
    print(f"\nModel: {data.get('model_used', '?')}")
    print(f"Chunks: {data.get('chunks_retrieved', '?')} from "
          f"{len(set(s['bid_id'] for s in data.get('sources', [])))} bid(s)")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("question", nargs="?",
                        help="Natural language question to ask about the COMMBUYS data")
    parser.add_argument("--local", action="store_true",
                        help="Force local mode: use the local numpy index and call Bedrock directly "
                             "(default when RAG_API_URL is not set)")
    parser.add_argument("--model", default=DEFAULT_MODEL_ID, metavar="MODEL_ID",
                        help=(f"Bedrock model ID for generation "
                              f"(default: {DEFAULT_MODEL_ID}). "
                              f"Shortcuts: {', '.join(KNOWN_MODELS.keys())}"))
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K, metavar="K",
                        help=f"Number of chunks to retrieve (default: {DEFAULT_TOP_K})")
    parser.add_argument("--embeddings", default=str(DEFAULT_EMBEDDINGS_FILE), metavar="PATH",
                        help=f"Path to embeddings .npy file (default: {DEFAULT_EMBEDDINGS_FILE}). "
                             f"Use rag_corpus/maleg_embeddings.npy for MA Legislature corpus.")
    parser.add_argument("--meta", default=str(DEFAULT_META_FILE), metavar="PATH",
                        help=f"Path to chunk metadata JSON file (default: {DEFAULT_META_FILE}). "
                             f"Use rag_corpus/maleg_chunk_meta.json for MA Legislature corpus.")
    parser.add_argument("--no-generate", action="store_true",
                        help="Only retrieve relevant chunks; skip generation (local mode only)")
    parser.add_argument("--profile", default=os.environ.get("AWS_PROFILE", ""),
                        metavar="NAME",
                        help="AWS profile name (default: $AWS_PROFILE env var)")
    parser.add_argument("--region", default="us-east-1",
                        help="AWS region (default: us-east-1)")
    args = parser.parse_args()

    # Resolve model shortcut names
    model_id = KNOWN_MODELS.get(args.model, args.model)

    # Prompt for question if not provided
    question = args.question
    if not question:
        try:
            question = input("Question: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("")
            sys.exit(0)
    if not question:
        print("No question provided.", file=sys.stderr)
        sys.exit(1)

    top_k = min(args.top_k, MAX_CONTEXT_CHUNKS)

    # ── Cloud mode ────────────────────────────────────────────────────────────
    api_url = os.environ.get("RAG_API_URL", "")
    api_key = os.environ.get("RAG_API_KEY", "")
    use_cloud = bool(api_url) and not args.local

    if use_cloud:
        _query_cloud(question, model_id, top_k, api_url, api_key)
        return

    if not api_url and not args.local:
        print("(RAG_API_URL not set — running in local mode)", file=sys.stderr)

    # ── Load index ────────────────────────────────────────────────────────────
    embeddings_path = Path(args.embeddings)
    meta_path = Path(args.meta)
    embeddings, chunks = load_index(embeddings_path, meta_path)

    # Choose system prompt based on which corpus is loaded
    is_maleg = "maleg" in embeddings_path.name
    system_prompt = SYSTEM_PROMPT_MALEG if is_maleg else SYSTEM_PROMPT_COMMBUYS

    # ── Initialize Bedrock client ─────────────────────────────────────────────
    if args.profile:
        import boto3.session
        session = boto3.session.Session(
            profile_name=args.profile, region_name=args.region
        )
        bedrock = session.client("bedrock-runtime")
    else:
        bedrock = boto3.client("bedrock-runtime", region_name=args.region)

    # ── Embed query ───────────────────────────────────────────────────────────
    print(f"\nQuestion: {question}")
    print(f"{'─'*60}")
    print(f"Retrieving top {top_k} relevant chunks...", end="", flush=True)

    try:
        query_vector = embed_query(bedrock, question)
    except ClientError as exc:
        print(f"\nERROR embedding query: {exc}", file=sys.stderr)
        sys.exit(1)

    # ── Retrieve ──────────────────────────────────────────────────────────────
    retrieved = retrieve_top_k(query_vector, embeddings, chunks, top_k)
    print(f" done.\n")

    # ── Print sources ─────────────────────────────────────────────────────────
    print("RETRIEVED SOURCES")
    print(f"{'─'*60}")
    for i, (chunk, score) in enumerate(retrieved, 1):
        source = chunk.get("source_file", "unknown")
        doc_id = chunk.get("bill_id") or chunk.get("bid_id", "unknown")
        word_count = chunk.get("word_count", 0)
        # Truncate long source paths for display
        display_source = source if len(source) <= 60 else "..." + source[-57:]
        print(f"  {i}. [{score:.3f}] {doc_id}")
        print(f"       {display_source}  ({word_count} words)")
    print("")

    if args.no_generate:
        # Print chunk text and exit without calling generation model
        print("CHUNK TEXT (--no-generate mode)")
        print(f"{'─'*60}")
        for i, (chunk, score) in enumerate(retrieved, 1):
            print(f"\n[Source {i}: score={score:.3f}]")
            print(chunk["text"][:500] + ("..." if len(chunk["text"]) > 500 else ""))
        return

    # ── Generate answer ───────────────────────────────────────────────────────
    print(f"Generating answer with {model_id}...", end="", flush=True)
    context = build_context(retrieved)

    try:
        answer = generate_answer(bedrock, question, context, model_id, system_prompt)
    except ClientError as exc:
        error_code = exc.response["Error"]["Code"]
        print(f"\nERROR calling generation model: {error_code}", file=sys.stderr)
        if error_code == "AccessDeniedException":
            print(f"\nModel access not enabled. Enable '{model_id}' at:", file=sys.stderr)
            print("https://console.aws.amazon.com/bedrock/home#/modelaccess", file=sys.stderr)
        elif error_code == "ValidationException":
            print(f"Model ID may be incorrect: {model_id}", file=sys.stderr)
        sys.exit(1)

    print(" done.\n")

    # ── Print answer ──────────────────────────────────────────────────────────
    print("ANSWER")
    print(f"{'─'*60}")
    print(answer)
    print(f"{'─'*60}")
    id_key = "bill_id" if is_maleg else "bid_id"
    doc_label = "bill" if is_maleg else "bid"
    print(f"\nModel: {model_id}")
    print(f"Sources used: {len(retrieved)} chunks from "
          f"{len(set(c.get(id_key, 'unknown') for c, _ in retrieved))} {doc_label}(s)")


if __name__ == "__main__":
    main()
