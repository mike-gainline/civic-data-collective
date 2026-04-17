"""
rag_app.py — Streamlit web interface for the COMMBUYS RAG pipeline.

Provides a browser-based query interface over the local COMMBUYS corpus.
Runs entirely on your laptop — no public access, no extra AWS costs beyond
the normal Bedrock per-query charges (~$0.002/query).

Usage:
    streamlit run rag_app.py
    AWS_PROFILE=housing-prototype streamlit run rag_app.py

Then open http://localhost:8501 in your browser.
"""

import json
import os
import time
from pathlib import Path

import boto3
import numpy as np
import requests as http_requests
import streamlit as st
from botocore.exceptions import ClientError

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

EMBEDDINGS_FILE = Path("rag_corpus/embeddings.npy")
META_FILE       = Path("rag_corpus/chunk_meta.json")
EMBED_MODEL_ID  = "amazon.titan-embed-text-v2:0"
DEFAULT_TOP_K   = 5

# Cloud API settings — set via env vars or sidebar inputs
DEFAULT_API_URL = os.environ.get("RAG_API_URL", "")
DEFAULT_API_KEY = os.environ.get("RAG_API_KEY", "")

MODELS = {
    "Llama 3.1 8B  (~$0.002/query)":   "us.meta.llama3-1-8b-instruct-v1:0",
    "Llama 3.1 70B (~$0.010/query)":   "us.meta.llama3-1-70b-instruct-v1:0",
    "Claude Haiku  (~$0.003/query)":   "anthropic.claude-3-haiku-20240307-v1:0",
    "Claude Sonnet (~$0.025/query)":   "anthropic.claude-3-5-sonnet-20241022-v2:0",
}

SYSTEM_PROMPT = """You are a helpful assistant that answers questions about
Massachusetts government procurement bids from the COMMBUYS system.

Answer using only the information in the provided source documents.
Be specific and cite bid numbers when relevant. If the sources do not
contain enough information to answer the question, say so clearly.
Format answers in plain prose; use numbered lists for multiple items."""

EXAMPLE_QUESTIONS = [
    "Which EOHLC bids are currently open?",
    "Which bids require electronic quote submission?",
    "What is the Fair Housing Trust Fund bid about?",
    "Which vendors submitted quotes for the Salesforce Architect position?",
    "What are the CDBG application requirements and deadlines?",
    "What is the Adobe Learning Manager bid asking for?",
    "Which bids have the most vendor competition?",
]

# ---------------------------------------------------------------------------
# Cached resource loading
# ---------------------------------------------------------------------------

@st.cache_resource(show_spinner="Loading vector index...")
def load_index():
    """Load embeddings and chunk metadata once, cache for the session."""
    embeddings = np.load(EMBEDDINGS_FILE)
    chunks = json.loads(META_FILE.read_text(encoding="utf-8"))
    return embeddings, chunks


@st.cache_resource(show_spinner="Connecting to AWS Bedrock...")
def get_bedrock_client(profile: str, region: str):
    """Create a Bedrock client, cached for the session."""
    if profile:
        import boto3.session
        session = boto3.session.Session(profile_name=profile, region_name=region)
        return session.client("bedrock-runtime")
    return boto3.client("bedrock-runtime", region_name=region)


# ---------------------------------------------------------------------------
# RAG logic (mirrors query_rag.py)
# ---------------------------------------------------------------------------

def embed_query(bedrock, question: str) -> np.ndarray:
    body = json.dumps({"inputText": question})
    response = bedrock.invoke_model(
        modelId=EMBED_MODEL_ID,
        contentType="application/json",
        accept="application/json",
        body=body,
    )
    result = json.loads(response["body"].read())
    return np.array(result["embedding"], dtype=np.float32)


def retrieve(
    query_vector: np.ndarray,
    embeddings: np.ndarray,
    chunks: list,
    top_k: int,
    min_score: float = 0.0,
    max_per_bid: int = 999,
) -> list[tuple[dict, float]]:
    """Retrieve top-k chunks with optional score floor and per-bid diversity cap.

    Fetches a larger candidate pool (top_k × 4, capped at corpus size) so that
    the diversity cap has enough candidates to fill the requested top_k slots
    even after filtering by score and per-bid limit.
    """
    norm = np.linalg.norm(query_vector)
    if norm > 0:
        query_vector = query_vector / norm
    similarities = embeddings @ query_vector

    # Fetch a wider candidate pool to give the diversity filter room to work
    candidate_k = min(top_k * 4, len(chunks))
    top_indices = np.argsort(similarities)[-candidate_k:][::-1]

    results: list[tuple[dict, float]] = []
    bid_counts: dict[str, int] = {}
    for i in top_indices:
        score = float(similarities[i])
        if score < min_score:
            break  # remaining candidates are lower — stop early
        chunk = chunks[i]
        bid_id = chunk.get("bid_id", "")
        if bid_counts.get(bid_id, 0) >= max_per_bid:
            continue
        bid_counts[bid_id] = bid_counts.get(bid_id, 0) + 1
        results.append((chunk, score))
        if len(results) >= top_k:
            break

    return results


def rewrite_question(bedrock, question: str, history: list, model_id: str) -> str:
    """Rewrite a follow-up question as a self-contained standalone question.

    Uses the recent conversation history so that pronouns and references like
    "those bids" or "the second one" are resolved before the question is
    embedded for retrieval.  Returns the original question unchanged if the
    model determines no rewrite is needed.
    """
    # Build a compact conversation summary (last 3 turns, oldest first)
    recent = [e for e in history if e.get("answer")][:3]
    convo_lines = []
    for entry in reversed(recent):
        convo_lines.append(f"Q: {entry['question']}")
        # Truncate long answers so we don't waste context window
        answer_preview = entry["answer"][:400].rstrip()
        if len(entry["answer"]) > 400:
            answer_preview += "…"
        convo_lines.append(f"A: {answer_preview}")

    convo_text = "\n".join(convo_lines)

    rewrite_prompt = f"""You are helping reformulate a follow-up question so it can be understood without the conversation history.

Conversation so far:
{convo_text}

Follow-up question: {question}

Rewrite the follow-up question as a complete, standalone question that contains all necessary context from the conversation. If the question is already self-contained, return it unchanged. Output ONLY the rewritten question — no explanation, no preamble."""

    response = bedrock.converse(
        modelId=model_id,
        messages=[{"role": "user", "content": [{"text": rewrite_prompt}]}],
        inferenceConfig={"maxTokens": 150, "temperature": 0.0},
    )
    return response["output"]["message"]["content"][0]["text"].strip()


def generate(bedrock, question: str, retrieved: list, model_id: str,
             history: list | None = None) -> str:
    context_parts = []
    for i, (chunk, score) in enumerate(retrieved, 1):
        header = f"[Source {i}: {chunk.get('bid_id','?')} / {chunk.get('source_file','?')} (score: {score:.3f})]"
        context_parts.append(f"{header}\n{chunk['text']}")
    context = "\n\n---\n\n".join(context_parts)

    current_prompt = f"""Here are relevant source documents from the COMMBUYS procurement system:

{context}

Question: {question}

Answer based only on the sources above:"""

    # Build the messages list.  Prior turns give the model memory of what was
    # already discussed; only the current turn includes the retrieved context.
    messages: list[dict] = []
    if history:
        prior = [e for e in history if e.get("answer")][:3]  # last 3 answered turns
        for entry in reversed(prior):           # oldest → newest
            messages.append({"role": "user",      "content": [{"text": entry["question"]}]})
            messages.append({"role": "assistant", "content": [{"text": entry["answer"]}]})

    messages.append({"role": "user", "content": [{"text": current_prompt}]})

    response = bedrock.converse(
        modelId=model_id,
        system=[{"text": SYSTEM_PROMPT}],
        messages=messages,
        inferenceConfig={"maxTokens": 1024, "temperature": 0.1},
    )
    return response["output"]["message"]["content"][0]["text"]


# ---------------------------------------------------------------------------
# Page layout
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="Civic Data Collective — COMMBUYS Query",
    page_icon="🏛️",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Custom CSS to match the site's navy/gold palette ─────────────────────────
st.markdown("""
<style>
  /* Header bar */
  .cdc-header {
    background: #0f2240;
    color: white;
    padding: 20px 28px 16px;
    border-radius: 10px;
    margin-bottom: 24px;
  }
  .cdc-header h1 {
    margin: 0 0 4px 0;
    font-size: 1.5rem;
    font-weight: 700;
    color: white;
  }
  .cdc-header p {
    margin: 0;
    color: rgba(255,255,255,0.65);
    font-size: 0.9rem;
  }
  .cdc-header .gold { color: #e8c04a; }

  /* Answer box — explicit colors override Streamlit dark/light theme */
  .answer-box {
    background: #1a3a5c !important;
    border-left: 4px solid #c9a227 !important;
    border-radius: 0 8px 8px 0;
    padding: 20px 24px;
    margin: 16px 0;
    color: #ffffff !important;
    line-height: 1.7;
  }
  .answer-box p, .answer-box li, .answer-box ol, .answer-box ul {
    color: #ffffff !important;
  }

  /* Source pill */
  .source-pill {
    display: inline-block;
    background: #eef1f5 !important;
    border: 1px solid #e2e8f0;
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 0.8rem;
    font-family: monospace;
    margin: 3px 3px 3px 0;
    color: #374151 !important;
  }
  .score-high { border-color: #065f46 !important; color: #065f46 !important; background: #ecfdf5 !important; }
  .score-mid  { border-color: #92400e !important; color: #92400e !important; background: #fffbeb !important; }
  .score-low  { border-color: #6b7280 !important; color: #374151 !important; }

  /* Metric row */
  .metric-row {
    display: flex; gap: 16px; flex-wrap: wrap; margin: 8px 0 20px;
  }
  .metric-card {
    background: #1a3a5c !important;
    border: 1px solid #234b75 !important;
    border-radius: 8px;
    padding: 10px 16px;
    min-width: 120px;
    text-align: center;
  }
  .metric-card .val {
    font-size: 1.3rem;
    font-weight: 700;
    color: #e8c04a !important;
  }
  .metric-card .lbl {
    font-size: 0.75rem;
    color: rgba(255,255,255,0.6) !important;
    text-transform: uppercase;
    letter-spacing: .05em;
  }
</style>
""", unsafe_allow_html=True)

# ── Header ────────────────────────────────────────────────────────────────────
st.markdown("""
<div class="cdc-header">
  <h1>🏛️ Civic Data <span class="gold">Collective</span></h1>
  <p>Ask questions about Massachusetts EOHLC procurement bids — powered by Amazon Bedrock</p>
</div>
""", unsafe_allow_html=True)

# ── Sidebar — settings ────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("### ⚙️ Settings")

    backend = st.radio(
        "Backend",
        options=["Local (this machine)", "Cloud (API Gateway)"],
        help=(
            "Local: runs FAISS search on this laptop, calls Bedrock directly.\n\n"
            "Cloud: sends queries to the deployed Lambda via API Gateway — "
            "accessible from any machine."
        ),
    )
    use_cloud = backend == "Cloud (API Gateway)"

    if use_cloud:
        api_url = st.text_input(
            "API Gateway URL",
            value=DEFAULT_API_URL,
            placeholder="https://xxxxxxxx.execute-api.us-east-1.amazonaws.com/query",
            help="Set RAG_API_URL env var to pre-fill this.",
        )
        api_key = st.text_input(
            "API Key",
            value=DEFAULT_API_KEY,
            type="password",
            help="Set RAG_API_KEY env var to pre-fill this.",
        )
    else:
        aws_profile = st.text_input(
            "AWS Profile",
            value=os.environ.get("AWS_PROFILE", "housing-prototype"),
            help="Your AWS SSO profile name (run 'aws configure sso' to set up)",
        )
        aws_region = st.text_input("AWS Region", value="us-east-1")

    model_label = st.selectbox(
        "Generation Model",
        options=list(MODELS.keys()),
        help="Llama 3.1 8B is the cheapest option (~$0.002/query). Switch to Claude for more nuanced answers.",
    )
    model_id = MODELS[model_label]

    top_k = st.slider(
        "Chunks to retrieve",
        min_value=3, max_value=25, value=DEFAULT_TOP_K,
        help=(
            "How many document chunks to pull as context. "
            "5 is fine for targeted questions about a specific bid. "
            "15–25 is better for broad questions like 'list all housing bids' "
            "where relevant content is spread across many documents. "
            "Cost impact on Llama 8B: going from 5→20 adds ~$0.002/query."
        ),
    )

    min_score = st.slider(
        "Min relevance score",
        min_value=0.0, max_value=0.7, value=0.35, step=0.05,
        help=(
            "Drop retrieved chunks whose similarity score falls below this threshold "
            "before sending them to the model. Scores below ~0.35 are typically noise — "
            "content that matched on surface words but isn't actually relevant. "
            "Filtering these out improves answer quality and slightly reduces cost. "
            "Lower this if you're getting 'sources do not contain enough information' "
            "on questions you expect the corpus to answer."
        ),
    )

    max_per_bid = st.slider(
        "Max chunks per bid",
        min_value=1, max_value=10, value=3,
        help=(
            "Limits how many chunks from the same bid can appear in the context. "
            "Without this, a single large document can fill all retrieval slots, "
            "crowding out other relevant bids. Set to 1–2 for broad questions "
            "spanning many bids; set to 5–10 when deep-diving a single bid."
        ),
    )

    show_sources = st.toggle("Show source text", value=False,
                             help="Expand to see the raw document chunks that informed the answer.")

    st.divider()
    st.markdown("### 📊 Corpus")

    # Show corpus stats
    if EMBEDDINGS_FILE.exists() and META_FILE.exists():
        emb = np.load(EMBEDDINGS_FILE)
        chunks_all = json.loads(META_FILE.read_text())
        bid_ids = sorted(set(c["bid_id"] for c in chunks_all))
        st.markdown(f"**{emb.shape[0]}** chunks · **{len(bid_ids)}** bids")
        with st.expander("Bid IDs in corpus"):
            for bid_id in bid_ids:
                st.caption(bid_id)
    else:
        st.warning("Index not found. Run `embed_corpus.py` first.")

    st.divider()
    st.caption("Local prototype — not publicly accessible.  \nData: COMMBUYS / EOHLC")

# ── Check prereqs (local mode only) ───────────────────────────────────────────
if not use_cloud:
    if not EMBEDDINGS_FILE.exists() or not META_FILE.exists():
        st.error("**Vector index not found.** Run `python3 embed_corpus.py` first, then restart the app.")
        st.stop()
    try:
        embeddings, chunks = load_index()
        bedrock = get_bedrock_client(aws_profile, aws_region)
    except Exception as e:
        st.error(f"Failed to initialise: {e}")
        st.stop()
else:
    if not api_url:
        st.warning("Enter your API Gateway URL in the sidebar to use cloud mode.")
        st.stop()

# ── Example questions ─────────────────────────────────────────────────────────
st.markdown("#### Try a question")
cols = st.columns(3)
for i, example in enumerate(EXAMPLE_QUESTIONS):
    if cols[i % 3].button(example, key=f"ex_{i}", use_container_width=True):
        st.session_state["question_text"] = example
        st.session_state["auto_ask"] = True
        st.rerun()

# ── Query input ───────────────────────────────────────────────────────────────
question = st.text_input(
    "Or type your own question:",
    key="question_text",
    placeholder="e.g. What housing programs are funded through these bids?",
    label_visibility="collapsed",
)

ask_col, clear_col = st.columns([6, 1])
ask = ask_col.button("Ask", type="primary", use_container_width=True)
if clear_col.button("New conversation", use_container_width=True):
    st.session_state.pop("history", None)
    st.session_state.pop("question_text", None)
    st.rerun()

should_ask = ask or st.session_state.pop("auto_ask", False)

# ── Run query ─────────────────────────────────────────────────────────────────
if should_ask and question.strip():
    prior_history = st.session_state.get("history", [])
    is_followup = bool(prior_history and any(e.get("answer") for e in prior_history))

    spinner_msg = ("Following up on conversation..." if is_followup
                   else "Searching corpus and generating answer...")
    with st.spinner(spinner_msg):
        t0 = time.time()
        error = None
        answer = None
        retrieved = []
        rewritten = None  # standalone version of a follow-up question

        if use_cloud:
            # ── Cloud path: send to API Gateway Lambda ─────────────────────
            try:
                payload: dict = {
                    "question":    question,
                    "model":       model_id,
                    "top_k":       top_k,
                    "min_score":   min_score,
                    "max_per_bid": max_per_bid,
                }
                if prior_history:
                    # Send last 3 answered turns for conversation memory
                    payload["history"] = [
                        {"question": e["question"], "answer": e["answer"]}
                        for e in prior_history
                        if e.get("answer")
                    ][:3]

                resp = http_requests.post(
                    api_url,
                    json=payload,
                    headers={"x-api-key": api_key, "Content-Type": "application/json"},
                    timeout=90,
                )
                resp.raise_for_status()
                data = resp.json()
                answer    = data.get("answer", "")
                rewritten = data.get("rewritten_question")
                # Convert sources list back to (chunk, score) tuples for display
                retrieved = [
                    (
                        {
                            "bid_id":      s.get("bid_id", "?"),
                            "source_file": s.get("source_file", "?"),
                            "text":        s.get("text_preview", ""),
                        },
                        s.get("score", 0.0),
                    )
                    for s in data.get("sources", [])
                ]
            except http_requests.exceptions.Timeout:
                error = "Request timed out (>90s). The Lambda may be cold-starting — try again."
            except http_requests.exceptions.HTTPError as e:
                status = e.response.status_code if e.response is not None else "?"
                body = ""
                try:
                    body = e.response.json().get("error", str(e))
                except Exception:
                    body = str(e)
                if status == 401:
                    error = "API key rejected. Check the key in the sidebar matches the deployed key."
                else:
                    error = f"API error ({status}): {body}"
            except Exception as e:
                error = f"Unexpected error: {e}"

        else:
            # ── Local path: run FAISS/numpy search on this machine ─────────
            try:
                search_question = question
                if is_followup:
                    rewritten_candidate = rewrite_question(bedrock, question, prior_history, model_id)
                    if rewritten_candidate.lower().strip("?.") != question.lower().strip("?."):
                        rewritten = rewritten_candidate
                        search_question = rewritten

                query_vec = embed_query(bedrock, search_question)
                retrieved = retrieve(
                    query_vec, embeddings, chunks, top_k,
                    min_score=min_score, max_per_bid=max_per_bid,
                )
                answer = generate(bedrock, question, retrieved, model_id, history=prior_history)
            except ClientError as e:
                error_code = e.response["Error"]["Code"]
                if error_code == "AccessDeniedException":
                    error = f"Model access denied for `{model_id}`. Enable it at: https://console.aws.amazon.com/bedrock/home#/modelaccess"
                elif error_code == "ThrottlingException":
                    error = "Bedrock is throttling requests. Wait a moment and try again."
                else:
                    error = f"AWS error ({error_code}): {e}"
            except Exception as e:
                error = f"Unexpected error: {e}"

        elapsed = time.time() - t0

    # Store in history
    if "history" not in st.session_state:
        st.session_state["history"] = []
    st.session_state["history"].insert(0, {
        "question": question,
        "rewritten": rewritten,
        "answer": answer,
        "retrieved": retrieved,
        "elapsed": elapsed,
        "model": model_label,
        "error": error,
    })

# ── Display history ───────────────────────────────────────────────────────────
for entry in st.session_state.get("history", []):
    st.divider()

    # Question
    st.markdown(f"**Q: {entry['question']}**")
    if entry.get("rewritten"):
        st.caption(f"🔍 Searched as: _{entry['rewritten']}_")

    if entry["error"]:
        st.error(entry["error"])
        continue

    # Metrics row
    unique_bids = len(set(c["bid_id"] for c, _ in entry["retrieved"]))
    top_score = entry["retrieved"][0][1] if entry["retrieved"] else 0
    low_score = entry["retrieved"][-1][1] if entry["retrieved"] else 0
    st.markdown(f"""
    <div class="metric-row">
      <div class="metric-card"><div class="val">{entry['elapsed']:.1f}s</div><div class="lbl">Response time</div></div>
      <div class="metric-card"><div class="val">{len(entry['retrieved'])}</div><div class="lbl">Chunks used</div></div>
      <div class="metric-card"><div class="val">{unique_bids}</div><div class="lbl">Bids covered</div></div>
      <div class="metric-card"><div class="val">{top_score:.2f}</div><div class="lbl">Top score</div></div>
      <div class="metric-card"><div class="val">{low_score:.2f}</div><div class="lbl">Low score</div></div>
    </div>
    """, unsafe_allow_html=True)

    # Answer
    st.markdown(f'<div class="answer-box">{entry["answer"]}</div>', unsafe_allow_html=True)

    # Sources
    st.markdown("**Sources retrieved:**")
    source_html = ""
    for chunk, score in entry["retrieved"]:
        score_class = "score-high" if score >= 0.55 else ("score-mid" if score >= 0.40 else "score-low")
        source_file = chunk.get("source_file", "?")
        display = source_file if source_file == "metadata" else Path(source_file).name
        bid_id = chunk.get("bid_id", "?")
        source_html += f'<span class="source-pill {score_class}" title="{source_file}">{bid_id} · {display} ({score:.2f})</span>'
    st.markdown(source_html, unsafe_allow_html=True)

    # Expandable source text
    if show_sources:
        with st.expander("Source text"):
            for i, (chunk, score) in enumerate(entry["retrieved"], 1):
                st.markdown(f"**Source {i}** — `{chunk.get('source_file','?')}` (score: {score:.3f})")
                st.text(chunk["text"][:800] + ("..." if len(chunk["text"]) > 800 else ""))
                st.divider()

    st.caption(f"Model: {entry['model']}")
