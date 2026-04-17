"""
maleg_init_db.py — Create (or upgrade) the MA Legislature SQLite database.

Stores bill data from the 194th General Court scraped by maleg_scraper.py.
The database lives at data/maleg.db (separate from data/commbuys.db) because
legislative queries are mostly independent of procurement queries.

Tables:
  bills         one row per bill (all 15 scraped fields)
  bill_history  normalized history events (one row per event, extracted from
                history_json) — makes date-range and activity queries practical
  scrape_runs   audit log — one row per scraper invocation

Usage:
    # Create / upgrade the database (safe to re-run):
    python3 maleg_init_db.py

    # Migrate maleg_bills.csv into the database:
    python3 maleg_init_db.py --migrate

    # Specify a non-default CSV path:
    python3 maleg_init_db.py --migrate --bills-csv path/to/maleg_bills.csv

    # Specify a non-default DB path:
    python3 maleg_init_db.py --db path/to/maleg.db

Once created, query with any SQLite client or from Python:

    import sqlite3
    conn = sqlite3.connect("data/maleg.db")

    # All bills sponsored by a specific person:
    rows = conn.execute(
        "SELECT bill_id, title, status FROM bills WHERE sponsor LIKE '%Healey%'"
    ).fetchall()

    # All bills with Senate floor activity in 2026:
    rows = conn.execute(
        \"\"\"SELECT DISTINCT b.bill_id, b.title
             FROM bills b
             JOIN bill_history h ON b.bill_id = h.bill_id
            WHERE h.branch = 'Senate'
              AND h.event_date LIKE '%2026'\"\"\"
    ).fetchall()
"""

import argparse
import csv
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB        = Path("data/maleg.db")
DEFAULT_BILLS_CSV = Path("maleg_bills.csv")


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA = """
-- ── bills ────────────────────────────────────────────────────────────────────
-- One row per bill. All 15 fields scraped by maleg_scraper.py, plus a computed
-- pdf_path column pointing to the local PDF download (if present).
--
-- history_json is retained as-is from the CSV for reference, but the
-- bill_history table is the recommended way to query history events.
CREATE TABLE IF NOT EXISTS bills (
    -- Primary key
    bill_id                 TEXT PRIMARY KEY,   -- e.g. H22, S197

    -- Chamber and session
    chamber                 TEXT,               -- "House" or "Senate"
    session                 INTEGER,            -- 194 (194th General Court, 2025-2026)

    -- Bill content
    title                   TEXT,               -- Full bill title (blank for committee orders)
    description             TEXT,               -- Legislative description / preamble summary
    sponsor                 TEXT,               -- Sponsor or Presenters (both map here)

    -- Legislative status
    status                  TEXT,               -- Most recent committee referral or action
    has_emergency_preamble  TEXT,               -- "yes" or "no"
    emergency_preamble_text TEXT,               -- Full preamble text if present

    -- Related bills
    similar_bills           TEXT,               -- Semicolon-separated bill IDs

    -- URLs
    bill_url                TEXT,               -- https://malegislature.gov/Bills/194/{bill_id}
    pdf_url                 TEXT,               -- https://malegislature.gov/Bills/194/{bill_id}.pdf
    text_url                TEXT,               -- Bill text tab URL (if present)

    -- History summary
    history_count           INTEGER DEFAULT 0,  -- Number of history events
    history_json            TEXT,               -- Raw JSON array of history events

    -- Local PDF path (relative to project root; NULL if not downloaded)
    pdf_path                TEXT,

    -- Scrape metadata
    scraped_at              TEXT                -- ISO-8601 timestamp of last scrape
);

-- Index chamber for "all House bills" / "all Senate bills" queries.
CREATE INDEX IF NOT EXISTS idx_bills_chamber ON bills (chamber);

-- Index sponsor for "bills by legislator" queries.
CREATE INDEX IF NOT EXISTS idx_bills_sponsor ON bills (sponsor);

-- Index status for filtering by current legislative stage.
CREATE INDEX IF NOT EXISTS idx_bills_status ON bills (status);

-- Index history_count to quickly find bills with recent activity.
CREATE INDEX IF NOT EXISTS idx_bills_history_count ON bills (history_count);


-- ── bill_history ─────────────────────────────────────────────────────────────
-- Normalized history events, one row per event extracted from history_json.
-- This table exists because querying JSON blobs is awkward in SQLite.
-- Use it for "find bills with Senate action after 2026-03-01"-style queries.
CREATE TABLE IF NOT EXISTS bill_history (
    -- Surrogate primary key
    id          INTEGER PRIMARY KEY AUTOINCREMENT,

    -- Foreign key to bills
    bill_id     TEXT NOT NULL REFERENCES bills (bill_id),

    -- Event details (from history_json array elements)
    event_date  TEXT,   -- Original date string from site (e.g. "2/19/2026")
    branch      TEXT,   -- "House", "Senate", or "Governor"
    action      TEXT,   -- Full action text

    -- Preserve the original ordering within each bill's history
    sort_order  INTEGER DEFAULT 0
);

-- Index bill_id for "all history for bill X" queries (most common join).
CREATE INDEX IF NOT EXISTS idx_bill_history_bill_id ON bill_history (bill_id);

-- Index event_date for date-range queries.
CREATE INDEX IF NOT EXISTS idx_bill_history_date ON bill_history (event_date);

-- Index branch for "all Senate actions" queries.
CREATE INDEX IF NOT EXISTS idx_bill_history_branch ON bill_history (branch);


-- ── v_bills_with_recent_activity ─────────────────────────────────────────────
-- Convenience view: bills that have history events, with the most recent action.
-- Useful as a starting point for "what has been moving lately?" queries.
CREATE VIEW IF NOT EXISTS v_bills_with_recent_activity AS
SELECT
    b.bill_id,
    b.chamber,
    b.title,
    b.sponsor,
    b.status,
    b.history_count,
    h.event_date   AS latest_event_date,
    h.branch       AS latest_branch,
    h.action       AS latest_action
FROM bills b
JOIN bill_history h ON b.bill_id = h.bill_id
WHERE h.sort_order = (
    SELECT MAX(sort_order) FROM bill_history WHERE bill_id = b.bill_id
)
ORDER BY b.bill_id;


-- ── scrape_runs ───────────────────────────────────────────────────────────────
-- Audit log — one row per maleg_scraper.py invocation.
CREATE TABLE IF NOT EXISTS scrape_runs (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,   -- ISO-8601 UTC
    completed_at    TEXT,
    bills_inserted  INTEGER DEFAULT 0,
    bills_skipped   INTEGER DEFAULT 0,
    notes           TEXT
);
"""


# ---------------------------------------------------------------------------
# Database setup
# ---------------------------------------------------------------------------

def create_db(db_path: Path) -> sqlite3.Connection:
    """
    Open (or create) the database at db_path and apply the schema.
    Safe to call on an existing database — all DDL uses IF NOT EXISTS.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode = WAL")   # allows concurrent reads during writes
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


# ---------------------------------------------------------------------------
# CSV migration
# ---------------------------------------------------------------------------

def _pdf_path(bill_id: str) -> str | None:
    """Return relative path to the local PDF if it exists on disk, else None."""
    p = Path("downloads/maleg") / bill_id / f"{bill_id}.pdf"
    return str(p) if p.exists() else None


def migrate_bills(conn: sqlite3.Connection, csv_path: Path) -> tuple[int, int]:
    """
    Import rows from maleg_bills.csv into the bills and bill_history tables.

    Uses INSERT OR REPLACE on bills so re-running after a re-scrape updates
    existing rows (title, status, history_count, etc. can all change as the
    session progresses).

    History events are deleted and re-inserted for each bill on every run to
    keep bill_history in sync with the latest history_json.

    Returns (upserted, skipped_blank_id).
    """
    if not csv_path.exists():
        print(f"  Bills CSV not found: {csv_path}", file=sys.stderr)
        return 0, 0

    upserted = skipped = 0
    now = datetime.now(timezone.utc).isoformat()

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bill_id = row.get("bill_id", "").strip()
            if not bill_id:
                skipped += 1
                continue

            # Upsert the bill row
            conn.execute("""
                INSERT OR REPLACE INTO bills (
                    bill_id, chamber, session,
                    title, description, sponsor, status,
                    has_emergency_preamble, emergency_preamble_text,
                    similar_bills,
                    bill_url, pdf_url, text_url,
                    history_count, history_json,
                    pdf_path, scraped_at
                ) VALUES (
                    :bill_id, :chamber, :session,
                    :title, :description, :sponsor, :status,
                    :has_emergency_preamble, :emergency_preamble_text,
                    :similar_bills,
                    :bill_url, :pdf_url, :text_url,
                    :history_count, :history_json,
                    :pdf_path, :scraped_at
                )
            """, {
                **row,
                "session":       int(row.get("session") or 0),
                "history_count": int(row.get("history_count") or 0),
                "pdf_path":      _pdf_path(bill_id),
                "scraped_at":    row.get("scraped_at") or now,
            })

            # Rebuild history events for this bill
            conn.execute("DELETE FROM bill_history WHERE bill_id = ?", (bill_id,))
            history_raw = row.get("history_json", "").strip()
            if history_raw and history_raw != "[]":
                try:
                    events = json.loads(history_raw)
                    for i, event in enumerate(events):
                        conn.execute("""
                            INSERT INTO bill_history (bill_id, event_date, branch, action, sort_order)
                            VALUES (?, ?, ?, ?, ?)
                        """, (
                            bill_id,
                            event.get("date", ""),
                            event.get("branch", ""),
                            event.get("action", ""),
                            i,
                        ))
                except (json.JSONDecodeError, TypeError):
                    pass  # Malformed JSON — skip history for this bill

            upserted += 1

    conn.commit()
    return upserted, skipped


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--db", default=str(DEFAULT_DB), metavar="PATH",
                    help=f"SQLite database file path (default: {DEFAULT_DB})")
    ap.add_argument("--migrate", action="store_true",
                    help="Import maleg_bills.csv into the database after creating tables")
    ap.add_argument("--bills-csv", default=str(DEFAULT_BILLS_CSV), metavar="PATH",
                    help=f"Bills CSV to migrate (default: {DEFAULT_BILLS_CSV})")
    args = ap.parse_args()

    db_path = Path(args.db)
    is_new  = not db_path.exists()

    print(f"{'Creating' if is_new else 'Opening'} database: {db_path}")
    conn = create_db(db_path)

    # Report what tables and views now exist
    tables = conn.execute(
        "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') ORDER BY type, name"
    ).fetchall()
    print(f"Tables: {', '.join(t[0] for t in tables if t[1]=='table')}")
    print(f"Views:  {', '.join(t[0] for t in tables if t[1]=='view')}")

    if args.migrate:
        print(f"\nMigrating {args.bills_csv} ...")
        upserted, skipped = migrate_bills(conn, Path(args.bills_csv))
        print(f"  bills:        {upserted:,} upserted, {skipped} skipped (blank bill_id)")

    # Row counts
    table_names = [t[0] for t in tables if t[1] == "table"]
    counts = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in table_names
    }
    print(f"\nRow counts: " + ", ".join(f"{k}={v:,}" for k, v in counts.items()))
    print(f"\nDatabase ready: {db_path.resolve()}")
    print("Query it with:  sqlite3 data/maleg.db")
    print('  Example:  SELECT bill_id, title, status FROM bills WHERE sponsor LIKE \'%Healey%\';')

    conn.close()


if __name__ == "__main__":
    main()
