# Search on Google Cloud

`rag_google.py` builds and queries the search index; `llm_providers.py` holds
the model calls. It runs from this machine and uses your `gcloud` login.

| Step | Default model |
|---|---|
| Embeddings | `gemini-embedding-2` (1024 dimensions) |
| Answers | `gemini-3.1-flash-lite` |

GCP project: `civicdatacollective-ai`, with a $25 budget alert.

```bash
.venv/bin/python rag_google.py build                 # embeds only new chunks
.venv/bin/python rag_google.py ask "Which EOHLC bids are open?"
.venv/bin/python rag_google.py ask "..." --corpus maleg --search-only
```

## Using a local model

Any OpenAI-compatible server works (Ollama, LM Studio, `mlx_lm.server`).

Answers only, keeping the existing index:

```bash
GEN_PROVIDER=openai GEN_MODEL=llama3.1:8b \
  .venv/bin/python rag_google.py ask "Which bids are open?"
```

`GEN_BASE_URL` defaults to Ollama's `http://localhost:11434/v1`.

Embeddings (`EMBED_PROVIDER=openai`, `EMBED_MODEL`, `EMBED_BASE_URL`) need
their own index: run `build` once with the same variables you will query with.
Some local embedding models expect task prefixes; check the model's card and
adjust `Embedder.embed` if so.

## Scheduled job and storage

`commbuys_daily.sh` updates the index with `rag_google.py build` and copies data
to Cloud Storage with `gcs_sync.py`. `rag_app.py` searches the same index.

| Bucket | Contents |
|---|---|
| `civicdatacollective-archive` (private) | data, corpus, documents, extracted text |
| `civicdatacollective-data` (**public**) | the files linked from `site/data.html` |

The job acts as the service account `civic-data-daily@civicdatacollective-ai`,
which can write to those two buckets and call Vertex AI. It gets there by
impersonation from this Mac's `gcloud` login, so there is no key file. If the job
starts failing with a sign-in error, run `gcloud auth login`.

## Still on AWS

- The API Gateway and Lambda query service, and the CSV download Lambda. Nothing
  here updates their data any more.
- `query_rag.py`, `embed_corpus.py`, `upload_corpus.py`, `sync_to_s3.py`,
  `download_from_s3.py` and `run_rag_rebuild.sh` are the old AWS tools.
