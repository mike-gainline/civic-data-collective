#!/usr/bin/env python3
"""Copy scraper outputs to Google Cloud Storage. Replaces sync_to_s3.py.

  python3 gcs_sync.py               # data, search corpus, documents and text
  python3 gcs_sync.py --data-only   # skip documents and extracted text
  python3 gcs_sync.py --dry-run     # list what would be uploaded

The private archive bucket gets everything. The public bucket gets only the
files listed in PUBLIC_FILES, which the website's download page links to.
Only new or changed files are uploaded, and nothing is ever deleted.

Uploads run inside this Python process (no gcloud or aws subprocess reads the
repo), so the Full Disk Access already granted to the job's Python covers it.
"""

import argparse
import base64
import hashlib
import mimetypes
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from llm_providers import _google_token, _session

ROOT = Path(__file__).resolve().parent
ARCHIVE = "civicdatacollective-archive"
PUBLIC = "civicdatacollective-data"
API = "https://storage.googleapis.com"

DATA_FILES = {
    "data/commbuys_results.csv": "data/commbuys_results.csv",
    "data/commbuys_quotes.csv": "data/commbuys_quotes.csv",
    "data/commbuys_mbpo.csv": "data/commbuys_mbpo.csv",
    "data/commbuys_mbpo_vendors.csv": "data/commbuys_mbpo_vendors.csv",
    "data/commbuys.db": "data/commbuys.db",
    "maleg_bills.csv": "data/maleg_bills.csv",
    "data/maleg.db": "data/maleg.db",
}
# Anyone on the internet can read these. Add to this list deliberately.
PUBLIC_FILES = list(DATA_FILES)
CORPUS_FILES = {
    "rag_corpus/chunks.jsonl": "corpus/chunks.jsonl",
    "rag_corpus/maleg_chunks.jsonl": "corpus/maleg_chunks.jsonl",
}
DIRS = {"downloads": "documents/", "extracted_text": "extracted_text/"}


def auth() -> dict:
    return {"Authorization": f"Bearer {_google_token()}"}


def listing(bucket: str, prefix: str) -> dict[str, dict]:
    found, page = {}, ""
    while True:
        r = _session().get(f"{API}/storage/v1/b/{bucket}/o", headers=auth(), timeout=120, params={
            "prefix": prefix, "pageToken": page,
            "fields": "nextPageToken,items(name,size,md5Hash,updated)"})
        r.raise_for_status()
        body = r.json()
        found.update({o["name"]: o for o in body.get("items", [])})
        page = body.get("nextPageToken")
        if not page:
            return found


def md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return base64.b64encode(h.digest()).decode()


def upload(path: Path, bucket: str, name: str, attachment: bool = False) -> None:
    meta = {"name": name,
            "contentType": mimetypes.guess_type(path.name)[0] or "application/octet-stream"}
    if attachment:
        meta["contentDisposition"] = f'attachment; filename="{path.name}"'
        meta["cacheControl"] = "no-cache"
    start = _session().post(f"{API}/upload/storage/v1/b/{quote(bucket)}/o",
                            params={"uploadType": "resumable"}, json=meta,
                            headers=auth(), timeout=120)
    start.raise_for_status()
    with path.open("rb") as f:
        # requests sends an empty file-like body as chunked, which GCS rejects.
        body = f if path.stat().st_size else b""
        _session().put(start.headers["Location"], data=body, timeout=900).raise_for_status()


def changed_files(files: dict[str, str], bucket: str, prefix: str):
    remote = listing(bucket, prefix)
    for local, name in files.items():
        path = ROOT / local
        if path.exists() and remote.get(name, {}).get("md5Hash") != md5(path):
            yield path, name


def changed_tree(folder: str, prefix: str):
    remote = listing(ARCHIVE, prefix)
    for path in sorted((ROOT / folder).rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        name = prefix + path.relative_to(ROOT / folder).as_posix()
        old, stat = remote.get(name), path.stat()
        if (old is None or int(old["size"]) != stat.st_size
                or stat.st_mtime > datetime.fromisoformat(
                    old["updated"].replace("Z", "+00:00")).timestamp()):
            yield path, name


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-only", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    jobs = [(path, ARCHIVE, name, False)
            for files, prefix in ((DATA_FILES, "data/"), (CORPUS_FILES, "corpus/"))
            for path, name in changed_files(files, ARCHIVE, prefix)]
    public = {local: Path(local).name for local in PUBLIC_FILES}
    jobs += [(path, PUBLIC, name, True) for path, name in changed_files(public, PUBLIC, "")]
    if not args.data_only:
        for folder, prefix in DIRS.items():
            jobs += [(path, ARCHIVE, name, False) for path, name in changed_tree(folder, prefix)]

    print(f"{len(jobs)} file(s) to upload", flush=True)
    if args.dry_run:
        for path, bucket, name, _ in jobs[:40]:
            print(f"  {path.name} -> gs://{bucket}/{name}")
        return 0

    def run(job) -> bool:
        path, bucket, name, attachment = job
        try:
            upload(path, bucket, name, attachment)
            return True
        except Exception as exc:  # report and carry on; the next run retries
            print(f"FAILED {name}: {exc}", file=sys.stderr, flush=True)
            return False

    with ThreadPoolExecutor(8) as pool:
        failed = sum(not ok for ok in pool.map(run, jobs))
    print(f"Uploaded {len(jobs) - failed}, failed {failed}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
