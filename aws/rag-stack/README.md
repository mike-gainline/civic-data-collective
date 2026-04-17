# RAG Stack — Lambda + API Gateway Architecture

This document explains the cloud RAG (Retrieval-Augmented Generation) pipeline:
what it is, how it's built, what it costs, and how to deploy and test it.

---

## What changed from the local setup

The original setup ran entirely on your laptop:

```
Your laptop
  rag_app.py
    → numpy similarity search (local)
    → Bedrock Titan Embeddings (AWS call)
    → Bedrock Llama 3.1 8B (AWS call)
```

The cloud setup moves the index and query logic to Lambda so any machine can query it:

```
Any machine
  browser / curl / rag_app.py (cloud mode)
    → API Gateway HTTPS endpoint
      → Lambda (civic-data-rag-query)
          → S3: download embeddings.npy (cold start only)
          → numpy similarity search (in Lambda memory)
          → Bedrock Titan Embeddings
          → Bedrock Llama 3.1 8B (or other model)
```

---

## Architecture

```
                          AWS (us-east-1)
┌──────────────────────────────────────────────────────────────────┐
│                                                                  │
│  S3: civic-data-rag-corpus-{AccountId}                          │
│    corpus/chunks.jsonl          ← raw corpus                    │
│    rag/embeddings.npy           ← embedding index               │
│    rag/chunk_meta.json          ← chunk text + metadata         │
│                                                                  │
│  Lambda: civic-data-rag-query                                   │
│    Runtime: Python 3.12 + numpy layer                           │
│    Memory: 1024 MB   Timeout: 60s                               │
│    Cache: downloads index to /tmp on cold start                 │
│                                                                  │
│  Lambda: civic-data-rag-rebuild                                 │
│    Invoked manually to regenerate embeddings                    │
│    Runtime: Python 3.12 + numpy layer                           │
│    Timeout: 15 min (900s)                                       │
│                                                                  │
│  API Gateway HTTP API                                           │
│    POST /query → civic-data-rag-query Lambda                   │
│    CORS enabled (for future web UI on civicdatacollective.org)  │
│                                                                  │
│  CloudWatch Alarms                                              │
│    $3 → SNS → email (early warning)                             │
│    $5 → SNS → email (hard stop)                                 │
│                                                                  │
└──────────────────────────────────────────────────────────────────┘
```

---

## Why NOT OpenSearch Serverless / Bedrock Knowledge Bases

AWS Bedrock Knowledge Bases require OpenSearch Serverless as the vector store.

| Option | Monthly cost (idle) | Monthly cost (100 queries) |
|--------|--------------------|-----------------------------|
| Bedrock Knowledge Bases + OpenSearch Serverless | ~$350 | ~$350 |
| This stack (Lambda + numpy + S3) | ~$0.20 | ~$0.40 |

OpenSearch Serverless charges 2 OCU minimum at $0.24/hr each = ~$350/month
even when you run zero queries. For 386 chunks, numpy cosine similarity in
Lambda takes <1ms and costs nothing additional.

---

## Cost breakdown

### Always-on (idle) costs

| Resource | Monthly cost |
|----------|-------------|
| S3 storage (~5 MB corpus + index) | ~$0.001 |
| Lambda invocations (< free tier) | $0.000 |
| API Gateway HTTP API (< 1K req/mo) | ~$0.001 |
| CloudWatch alarm ($3 threshold) | ~$0.10 |
| CloudWatch alarm ($5 threshold) | ~$0.10 |
| **Total idle** | **~$0.20/month** |

### Per-query costs

| Action | Cost |
|--------|------|
| Embedding (Titan V2) | ~$0.000004 |
| Generation — Llama 3.1 8B | ~$0.002 |
| Generation — Claude Haiku | ~$0.003 |
| Generation — Claude Sonnet | ~$0.025 |
| Lambda compute (cold start included) | < $0.001 |
| **Typical query total** | **~$0.002–0.025** |

---

## First-time deployment

### Prerequisites

1. **AWS CLI installed and configured**
   ```bash
   aws --version
   aws sso login --profile housing-prototype
   ```

2. **Python 3 with pip3** (for building the numpy Lambda layer)
   ```bash
   python3 --version && pip3 --version
   ```

3. **"Receive Billing Alerts" enabled** in AWS Billing Preferences:
   https://console.aws.amazon.com/billing/home#/preferences

4. **Bedrock model access enabled** for your account:
   https://console.aws.amazon.com/bedrock/home#/modelaccess
   Enable: Amazon Titan Text Embeddings V2, Meta Llama 3.1 8B Instruct

5. **Corpus built locally** (rag_corpus/chunks.jsonl must exist):
   ```bash
   python3 prepare_rag_corpus.py
   ```

### Deploy

```bash
cd aws/rag-stack/

./deploy.sh \
  --email your@email.com \
  --profile housing-prototype

# To also rebuild the embedding index after deploy (~$0.004, takes ~10 min):
./deploy.sh \
  --email your@email.com \
  --profile housing-prototype \
  --rebuild
```

The script will:
1. Show cost estimate and ask for confirmation
2. Build the numpy Lambda layer (Linux-compatible via pip --platform)
3. Package the two Lambda functions as zips
4. Create a deployment S3 bucket for Lambda artifacts
5. Deploy the CloudFormation stack
6. Upload your corpus and embeddings to S3
7. Optionally invoke the rebuild Lambda
8. Print the API URL and API key

**Save the API URL and key** — they're also written to `aws/rag-stack/.env`.

### Confirm billing alert email

Check your inbox for **"AWS Notification - Subscription Confirmation"** from
AWS SNS. Click the link to activate billing alerts. Without this, you won't
receive email alerts when Bedrock charges reach $3 or $5.

---

## Testing the API

### With curl

```bash
# Set these from the deploy.sh output (also in aws/rag-stack/.env)
API_URL="https://xxxxxxxx.execute-api.us-east-1.amazonaws.com/query"
API_KEY="your-api-key-here"

curl -s -X POST "$API_URL" \
  -H "Content-Type: application/json" \
  -H "x-api-key: $API_KEY" \
  -d '{"question": "Which EOHLC bids are currently open?"}' \
  | python3 -m json.tool
```

### With the CLI tool

```bash
# Cloud mode (uses RAG_API_URL + RAG_API_KEY env vars)
export RAG_API_URL="https://xxxxxxxx.execute-api.us-east-1.amazonaws.com/query"
export RAG_API_KEY="your-api-key-here"
python3 query_rag.py "Which EOHLC bids are currently open?"

# Local mode (uses local numpy index + direct Bedrock calls)
python3 query_rag.py --local "Which EOHLC bids are currently open?"
python3 query_rag.py --local --model haiku "Summarize all bids"
python3 query_rag.py --local --no-generate "What vendors submitted quotes?"
```

### With the Streamlit app

```bash
export RAG_API_URL="https://xxxxxxxx.execute-api.us-east-1.amazonaws.com/query"
export RAG_API_KEY="your-api-key-here"
streamlit run rag_app.py
```

In the sidebar, select **"Cloud (API Gateway)"** as the backend. The URL and
key will be pre-filled from the environment variables. You can also type them
manually in the sidebar without setting env vars.

---

## API reference

### POST /query

**Request headers:**
```
Content-Type: application/json
x-api-key: your-api-key
```

**Request body:**
```json
{
  "question": "Which EOHLC bids are currently open?",
  "model":    "us.meta.llama3-1-8b-instruct-v1:0",
  "top_k":    5,
  "history":  [
    {"question": "What bids are open?", "answer": "There are three..."}
  ]
}
```

| Field | Type | Required | Default | Description |
|-------|------|----------|---------|-------------|
| `question` | string | yes | — | The question to answer |
| `model` | string | no | Llama 3.1 8B | Bedrock model ID for generation |
| `top_k` | integer | no | 5 | Chunks to retrieve (max 10) |
| `history` | array | no | [] | Prior Q&A turns for conversation memory |

**Response (200 OK):**
```json
{
  "answer": "The currently open EOHLC bids are...",
  "sources": [
    {
      "bid_id": "BD-26-1076-OCDDE-OCD01-126185",
      "source_file": "metadata",
      "score": 0.8432,
      "text_preview": "Bid Number: BD-26-1076..."
    }
  ],
  "model_used": "us.meta.llama3-1-8b-instruct-v1:0",
  "rewritten_question": null,
  "chunks_retrieved": 5,
  "elapsed_seconds": 4.2
}
```

**Error responses:**
| Status | Meaning |
|--------|---------|
| 400 | Missing `question` field or invalid JSON |
| 401 | Missing or invalid `x-api-key` header |
| 502 | Bedrock error (model access denied, throttling) |
| 500 | Unexpected Lambda error |

---

## Rebuilding the embedding index

Run this after adding new bids to the corpus (re-running `prepare_rag_corpus.py`
and uploading the updated `chunks.jsonl` to S3):

```bash
# Upload updated corpus first
python3 upload_corpus.py --profile housing-prototype

# Then rebuild the index via Lambda (~$0.004, ~10 minutes)
aws lambda invoke \
  --function-name civic-data-rag-rebuild \
  --payload '{}' \
  /tmp/rebuild-output.json \
  --region us-east-1 \
  --profile housing-prototype

cat /tmp/rebuild-output.json | python3 -m json.tool
```

The query Lambda will pick up the new index on its next cold start
(when its /tmp storage is cleared by AWS — typically within hours).
To force an immediate refresh, you can redeploy the query Lambda:

```bash
./deploy.sh --email your@email.com --profile housing-prototype
```

---

## Supported Bedrock models

| Model ID | Shortcut | Cost/query (est.) |
|----------|----------|-------------------|
| `us.meta.llama3-1-8b-instruct-v1:0` | default | ~$0.002 |
| `us.meta.llama3-1-70b-instruct-v1:0` | — | ~$0.010 |
| `anthropic.claude-3-haiku-20240307-v1:0` | — | ~$0.003 |
| `anthropic.claude-3-5-sonnet-20241022-v2:0` | — | ~$0.025 |

---

## Files in this stack

| File | Purpose |
|------|---------|
| `template.yaml` | CloudFormation — all AWS resources |
| `deploy.sh` | Build Lambda artifacts and deploy the stack |
| `teardown.sh` | Remove all AWS resources (preserves local files) |
| `pause.sh` | Explain cost structure (nothing to pause) |
| `lambda/rag_query/handler.py` | Query Lambda — handles POST /query |
| `lambda/rag_rebuild/handler.py` | Rebuild Lambda — regenerates embeddings |

| File (project root) | Purpose |
|---------------------|---------|
| `rag_app.py` | Streamlit UI — local or cloud backend toggle |
| `query_rag.py` | CLI tool — cloud by default, `--local` flag for local mode |
| `embed_corpus.py` | Generate embeddings locally (alternative to rebuild Lambda) |
| `upload_corpus.py` | Upload chunks.jsonl to S3 |

---

## Teardown

```bash
./teardown.sh --profile housing-prototype
```

This removes the CloudFormation stack, empties and deletes the corpus bucket,
deletes the deployment artifacts bucket, and removes the local `.env` file.
Your local files (`rag_corpus/`, `downloads/`) are preserved.

---

## Troubleshooting

### "The query Lambda returns 401"
Check that your `x-api-key` header value matches the key that was set during
deployment. The key is in `aws/rag-stack/.env` as `API_KEY=...`.

### "Cold start takes 5–10 seconds"
This is normal on the first call after the Lambda container has been recycled.
Subsequent calls within ~15 minutes will use the cached index (warm start, ~2s).
If latency is critical, configure a Lambda provisioned concurrency setting —
but this adds ~$0.015/hour.

### "Model access denied"
Enable the model at: https://console.aws.amazon.com/bedrock/home#/modelaccess

### "The rebuild Lambda times out"
At 900s (15 minutes), the rebuild Lambda can handle ~3,600 chunks (at 0.25s/chunk).
If your corpus grows beyond that, split the rebuild into batches or run
`embed_corpus.py` locally (which has no timeout constraint).

### "Billing alarm stays in INSUFFICIENT_DATA state"
This is normal before first Bedrock use. The `EstimatedCharges` metric only
appears in CloudWatch after that service has been charged at least once.
