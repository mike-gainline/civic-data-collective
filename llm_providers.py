"""Model calls for the search system, behind one small interface.

Embeddings and answer generation are chosen separately, so either can move to a
local model without touching the other. Providers:

  google  Gemini on Google Cloud (default)
  openai  any OpenAI-compatible server, e.g. Ollama, LM Studio or mlx_lm.server

Environment variables (all optional):

  EMBED_PROVIDER, EMBED_MODEL, EMBED_BASE_URL
  GEN_PROVIDER,   GEN_MODEL,   GEN_BASE_URL
  GOOGLE_CLOUD_PROJECT   default: civicdatacollective-ai
  GOOGLE_IMPERSONATE_SA  act as this service account (the scheduled jobs do)

Changing the embedding model means building a new index, because vectors from
different models cannot be compared. Changing the answer model does not.
"""

import os
import shutil
import subprocess
import threading
import time

import requests

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "civicdatacollective-ai")
EMBED_DIM = 1024
LOCAL_URL = "http://localhost:11434/v1"  # Ollama's default

_token = {"value": "", "at": 0.0}
_token_lock = threading.Lock()
_local = threading.local()


def _session() -> requests.Session:
    if not hasattr(_local, "session"):
        _local.session = requests.Session()
    return _local.session


def _google_token() -> str:
    with _token_lock:
        if time.time() - _token["at"] > 1800:
            gcloud = shutil.which("gcloud") or "/opt/homebrew/bin/gcloud"
            command = [gcloud, "auth", "print-access-token"]
            account = os.environ.get("GOOGLE_IMPERSONATE_SA")
            if account:
                command.append(f"--impersonate-service-account={account}")
            _token["value"] = subprocess.check_output(command, text=True).strip()
            _token["at"] = time.time()
        return _token["value"]


def _post(url: str, body: dict, google: bool, attempts: int = 8) -> dict:
    for attempt in range(attempts):
        headers = {"Authorization": f"Bearer {_google_token()}"} if google else {}
        try:
            r = _session().post(url, json=body, headers=headers, timeout=180)
        except requests.RequestException:
            if attempt == attempts - 1:
                raise
        else:
            if r.ok:
                return r.json()
            if r.status_code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                raise RuntimeError(f"{r.status_code} from {url}: {r.text[:300]}")
        time.sleep(min(60, 2 ** attempt))
    raise RuntimeError("unreachable")


def _google_url(model: str, method: str) -> str:
    return (f"https://aiplatform.googleapis.com/v1/projects/{PROJECT}"
            f"/locations/global/publishers/google/models/{model}:{method}")


class Embedder:
    def __init__(self):
        self.provider = os.environ.get("EMBED_PROVIDER", "google")
        if self.provider not in ("google", "openai"):
            raise ValueError(f"Unknown EMBED_PROVIDER: {self.provider}")
        default = "gemini-embedding-2" if self.provider == "google" else "nomic-embed-text"
        self.model = os.environ.get("EMBED_MODEL", default)
        self.base_url = os.environ.get("EMBED_BASE_URL", LOCAL_URL)
        self.name = f"{self.provider}_{self.model}".replace("/", "_").replace(":", "_")

    def embed(self, text: str, is_query: bool = False) -> tuple[list[float], int]:
        """Return (vector, input tokens billed or 0 if unknown)."""
        if self.provider == "openai":
            d = _post(f"{self.base_url}/embeddings",
                      {"model": self.model, "input": text}, google=False)
            return d["data"][0]["embedding"], 0
        # gemini-embedding-2 takes the retrieval task as part of the text.
        prefixed = (f"task: search result | query: {text}" if is_query
                    else f"title: none | text: {text}")
        d = _post(_google_url(self.model, "embedContent"),
                  {"content": {"parts": [{"text": prefixed}]},
                   "embedContentConfig": {"outputDimensionality": EMBED_DIM}},
                  google=True)
        return d["embedding"]["values"], d.get("usageMetadata", {}).get("promptTokenCount", 0)


class Generator:
    def __init__(self):
        self.provider = os.environ.get("GEN_PROVIDER", "google")
        if self.provider not in ("google", "openai"):
            raise ValueError(f"Unknown GEN_PROVIDER: {self.provider}")
        default = "gemini-3.1-flash-lite" if self.provider == "google" else "llama3.1:8b"
        self.model = os.environ.get("GEN_MODEL", default)
        self.base_url = os.environ.get("GEN_BASE_URL", LOCAL_URL)

    def generate(self, system: str, prompt: str) -> str:
        if self.provider == "openai":
            d = _post(f"{self.base_url}/chat/completions",
                      {"model": self.model, "temperature": 0.1, "max_tokens": 1024,
                       "messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": prompt}]}, google=False)
            return d["choices"][0]["message"]["content"].strip()
        d = _post(_google_url(self.model, "generateContent"),
                  {"systemInstruction": {"parts": [{"text": system}]},
                   "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                   "generationConfig": {"temperature": 0.1, "maxOutputTokens": 2048}},
                  google=True)
        parts = d["candidates"][0].get("content", {}).get("parts", [])
        return "".join(p.get("text", "") for p in parts).strip()
