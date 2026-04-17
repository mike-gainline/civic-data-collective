"""
init_db.py — Create (or upgrade) the COMMBUYS SQLite database.

SQLite is a single file on disk that supports standard SQL queries, multiple
tables with foreign keys, and concurrent readers — all without running a
database server. It's the right storage layer for this project until the data
grows large enough to justify DynamoDB or PostgreSQL.

The database stores every field the scrapers write to CSV, plus enough metadata
to support the overnight batch workflow:
  - bids              one row per bid, all 25+ scraped fields
  - quotes            one row per quote, linked to bids via bid_id
  - mbpo              one row per MBPO (statewide contract), all scraped fields
  - mbpo_vendors      one row per vendor-distributor entry on each MBPO
  - scrape_runs       audit log — one row per scraper invocation

Usage:
    # Create / upgrade the database (safe to re-run — CREATE TABLE IF NOT EXISTS):
    python3 init_db.py

    # Specify a custom path:
    python3 init_db.py --db path/to/commbuys.db

    # Migrate all CSVs (bids, quotes, MBPO, MBPO vendors) into the database:
    python3 init_db.py --migrate

    # Migrate only MBPO data (e.g. after a bulk scrape):
    python3 init_db.py --migrate --bids-csv "" --quotes-csv ""

The database file defaults to data/commbuys.db. Once created, query with any
SQLite client or from Python:

    import sqlite3
    conn = sqlite3.connect("data/commbuys.db")
    rows = conn.execute(
        "SELECT po_number, vendor_name, end_date, dollars_spent "
        "FROM mbpo WHERE swc_contract_number = 'ITS60'"
    ).fetchall()
"""

import argparse
import csv
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB                = Path("data/commbuys.db")
DEFAULT_BIDS_CSV          = Path("data/commbuys_results.csv")
DEFAULT_QUOTES_CSV        = Path("data/commbuys_quotes.csv")
DEFAULT_MBPO_CSV          = Path("data/commbuys_mbpo.csv")
DEFAULT_MBPO_VENDORS_CSV  = Path("data/commbuys_mbpo_vendors.csv")


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

SCHEMA = """
-- ── bids ─────────────────────────────────────────────────────────────────────
-- One row per bid. All fields from HEADER_FIELDS + ITEM_FIELDS in the scraper,
-- plus computed columns (org_id extracted from bid_id) and scrape metadata.
CREATE TABLE IF NOT EXISTS bids (
    -- Primary key
    bid_id                  TEXT PRIMARY KEY,

    -- Computed / metadata
    org_id                  TEXT,        -- third segment of bid_id, e.g. "1076"
    scraped_at              TEXT,        -- ISO-8601 UTC timestamp of scrape
    scrape_source           TEXT,        -- e.g. "eohlc_daily", "statewide_weekly"

    -- COMMBUYS header fields (25)
    bid_number              TEXT,
    description             TEXT,
    bid_opening_date        TEXT,
    purchaser               TEXT,
    organization            TEXT,
    department              TEXT,
    location                TEXT,
    fiscal_year             TEXT,
    type_code               TEXT,
    allow_electronic_quote  TEXT,
    alternate_id            TEXT,
    required_date           TEXT,
    available_date          TEXT,
    contact_email           TEXT,
    bid_type                TEXT,
    informal_bid_flag       TEXT,
    purchase_method         TEXT,
    pre_bid_conference      TEXT,
    bulletin_desc           TEXT,
    ship_to_address         TEXT,
    bill_to_address         TEXT,
    print_format            TEXT,
    sbpp_eligible           TEXT,

    -- Item fields (12)
    item_number             TEXT,
    item_description        TEXT,
    unspsc_code             TEXT,
    qty                     TEXT,
    unit_cost               TEXT,
    uom                     TEXT,
    total_cost              TEXT,
    manufacturer            TEXT,
    brand                   TEXT,
    model                   TEXT,
    make                    TEXT,
    packaging               TEXT,

    -- Attachment / quote summary fields
    file_attachments        TEXT,        -- semicolon-separated filenames
    file_attachment_ids     TEXT,        -- semicolon-separated COMMBUYS file IDs
    downloaded_files        TEXT,        -- semicolon-separated local paths
    has_quotes_tab          INTEGER,     -- 0 or 1
    quote_count             INTEGER,

    -- Award / status fields (populated from statewide CSV export in daily workflow)
    bid_status              TEXT,        -- e.g. "Sent", "Opened", "Approved", "Bid to PO", "Closed"
    awarded_vendors         TEXT,        -- e.g. "Acme Corp" or "Award in Process" or ""
    awards_updated_at       TEXT         -- ISO-8601 UTC timestamp of last award status update
);

-- Index org_id so you can quickly pull all bids for a given org.
CREATE INDEX IF NOT EXISTS idx_bids_org_id ON bids (org_id);

-- Index bid_opening_date so you can query by date range.
CREATE INDEX IF NOT EXISTS idx_bids_opening_date ON bids (bid_opening_date);


-- ── quotes ───────────────────────────────────────────────────────────────────
-- One row per vendor quote. Linked to bids via bid_id foreign key.
CREATE TABLE IF NOT EXISTS quotes (
    -- Primary key — COMMBUYS internal quote ID (e.g. "QT-26-1076-123456")
    quote_id                TEXT PRIMARY KEY,

    -- Foreign key
    bid_id                  TEXT NOT NULL REFERENCES bids (bid_id),

    -- Scrape metadata
    scraped_at              TEXT,

    -- Vendor identity
    vendor_id               TEXT,
    vendor_name             TEXT,
    submit_date             TEXT,

    -- COMMBUYS quote fields (17 from QUOTE_FIELDS in scraper)
    quote_number            TEXT,
    status                  TEXT,
    organization            TEXT,
    description             TEXT,
    delivery_days           TEXT,
    discount_pct            TEXT,
    bid_flag                TEXT,
    alternate_bid           TEXT,
    payment_term            TEXT,
    promised_date           TEXT,
    contact                 TEXT,
    quote_total             TEXT,
    comment                 TEXT,
    date_updated            TEXT,
    user_updated            TEXT,
    user_created            TEXT,

    -- Attachment fields
    attachments             TEXT,        -- semicolon-separated filenames
    attachment_ids          TEXT,
    downloaded_files        TEXT
);

-- Index bid_id for the common "all quotes for this bid" query.
CREATE INDEX IF NOT EXISTS idx_quotes_bid_id ON quotes (bid_id);


-- ── mbpo ─────────────────────────────────────────────────────────────────────
-- One row per Master Blanket Purchase Order (statewide contract award).
-- Each MBPO represents one vendor's award on a Massachusetts Statewide Contract.
-- ~1,944 active MBPOs across ~96 contract categories as of March 2026.
CREATE TABLE IF NOT EXISTS mbpo (
    -- Primary key — COMMBUYS PO number (e.g. PO-20-1080-OSD03-SRC02-19394)
    po_number               TEXT PRIMARY KEY,

    -- Scrape metadata
    scraped_at              TEXT,            -- ISO-8601 UTC timestamp

    -- COMMBUYS header fields
    description             TEXT,            -- Contract name (e.g. "PRF73 - Cyber...")
    status                  TEXT,            -- "3PS - Sent" for active contracts
    purchaser               TEXT,            -- OSD category manager name
    fiscal_year             TEXT,
    po_type                 TEXT,            -- "Blanket" for SWCs
    organization            TEXT,            -- Usually "Operational Services Division"
    department              TEXT,
    location                TEXT,
    type_code               TEXT,            -- "Statewide Contract"
    alternate_id            TEXT,
    entered_date            TEXT,
    release_type            TEXT,
    contact_instructions    TEXT,
    actual_cost             TEXT,
    receipt_method          TEXT,
    discount_pct            TEXT,
    special_instructions    TEXT,

    -- Primary vendor block
    vendor_id               TEXT,
    vendor_name             TEXT,
    vendor_address          TEXT,
    vendor_email            TEXT,
    vendor_phone            TEXT,
    vendor_fax              TEXT,
    payment_terms           TEXT,
    shipping_terms          TEXT,

    -- Master blanket controls
    begin_date              TEXT,            -- Contract start date (MM/DD/YYYY)
    end_date                TEXT,            -- Contract end date (MM/DD/YYYY)
    cooperative_purchasing  TEXT,            -- "Yes" / "No"
    dollar_limit            TEXT,
    dollars_spent           TEXT,            -- From xlsx export (not on public page)
    dollars_spent_source    TEXT,            -- "export" | "detail_page" | ""
    min_order_amount        TEXT,

    -- Item / contract linkage
    unspsc_codes            TEXT,            -- Semicolon-separated codes
    linked_bid_numbers      TEXT,            -- Originating RFR bid (BD-...)
    linked_quote_numbers    TEXT,            -- Originating vendor quote (QT-...)

    -- Attachments (names and file IDs, semicolon-separated)
    agency_attachments      TEXT,
    agency_attachment_ids   TEXT,
    vendor_attachments      TEXT,
    vendor_attachment_ids   TEXT,

    -- Derived fields
    swc_contract_number     TEXT,            -- e.g. "PRF73", "ITS60", "FAC120"
    distributor_count       INTEGER DEFAULT 0
);

-- Index swc_contract_number for per-contract queries (most common access pattern).
CREATE INDEX IF NOT EXISTS idx_mbpo_swc_contract ON mbpo (swc_contract_number);

-- Index end_date for expiration tracking queries.
CREATE INDEX IF NOT EXISTS idx_mbpo_end_date ON mbpo (end_date);

-- Index vendor_id for vendor-centric queries.
CREATE INDEX IF NOT EXISTS idx_mbpo_vendor_id ON mbpo (vendor_id);


-- ── mbpo_vendors ──────────────────────────────────────────────────────────────
-- One row per vendor-distributor entry on each MBPO. Many MBPOs list only their
-- primary vendor, but solicitation-enabled contracts can have dozens.
-- Use this table for "which vendors are on contract X?" queries.
CREATE TABLE IF NOT EXISTS mbpo_vendors (
    -- Composite PK: one vendor entry per MBPO
    po_number       TEXT NOT NULL REFERENCES mbpo (po_number),
    vendor_id       TEXT NOT NULL,

    -- Vendor details
    vendor_name     TEXT,
    delivery_method TEXT,            -- e.g. "Electronic", "Punchout Catalog"
    vendor_status   TEXT,            -- "Active" | "Inactive"

    PRIMARY KEY (po_number, vendor_id)
);

-- Index vendor_id for "which contracts is vendor X on?" queries.
CREATE INDEX IF NOT EXISTS idx_mbpo_vendors_vendor_id ON mbpo_vendors (vendor_id);


-- ── cthru_spending ───────────────────────────────────────────────────────────
-- Aggregated vendor payments from the Massachusetts CTHRU transparency portal
-- (cthru.data.socrata.com), linked to statewide contracts by extracting the
-- SWC contract number embedded in each payment's encumbrance_id field.
--
-- One row per (budget_fiscal_year, swc_contract_number, vendor, department_code).
-- Amounts are the sum of all payment lines matching that grouping.
-- Refreshed by fetch_cthru_spending.py (run weekly or on demand).
CREATE TABLE IF NOT EXISTS cthru_spending (
    -- Composite primary key — one aggregate row per grouping
    budget_fiscal_year  TEXT NOT NULL,
    swc_contract_number TEXT NOT NULL,   -- e.g. "ITS60", "FAC120" — extracted from encumbrance_id
    vendor              TEXT NOT NULL,   -- Vendor name as reported in CTHRU (all-caps)
    department_code     TEXT NOT NULL,   -- Purchasing department code (e.g. "OCD", "TRC")

    -- Aggregate payment metrics
    total_paid          REAL DEFAULT 0,  -- Sum of all payment amounts in the grouping
    payment_count       INTEGER DEFAULT 0, -- Number of individual payment lines

    -- Metadata
    department          TEXT,            -- Full department name
    cabinet_secretariat TEXT,            -- Cabinet/secretariat name
    fetched_at          TEXT,            -- ISO-8601 UTC timestamp of last fetch

    PRIMARY KEY (budget_fiscal_year, swc_contract_number, vendor, department_code)
);

-- Index swc_contract_number for joining to the mbpo table.
CREATE INDEX IF NOT EXISTS idx_cthru_contract ON cthru_spending (swc_contract_number);

-- Index vendor for joining to mbpo.vendor_name (after normalization).
CREATE INDEX IF NOT EXISTS idx_cthru_vendor ON cthru_spending (vendor);

-- Index fiscal year for time-range queries.
CREATE INDEX IF NOT EXISTS idx_cthru_fy ON cthru_spending (budget_fiscal_year);


-- ── v_cthru_contract_summary ─────────────────────────────────────────────────
-- Convenience view: total CTHRU spending per statewide contract, all years.
-- Use this to quickly see "how much has been spent against ITS60 statewide?"
CREATE VIEW IF NOT EXISTS v_cthru_contract_summary AS
SELECT
    swc_contract_number,
    COUNT(DISTINCT vendor)          AS vendor_count,
    COUNT(DISTINCT budget_fiscal_year) AS fiscal_year_count,
    SUM(total_paid)                 AS total_paid_all_years,
    MIN(budget_fiscal_year)         AS earliest_fy,
    MAX(budget_fiscal_year)         AS latest_fy
FROM cthru_spending
GROUP BY swc_contract_number;


-- ── scrape_runs ───────────────────────────────────────────────────────────────
-- Audit log — one row per scraper invocation. Useful for debugging and for
-- knowing which bids were seen at what time (important once bids close and
-- disappear from COMMBUYS).
CREATE TABLE IF NOT EXISTS scrape_runs (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,   -- ISO-8601 UTC
    completed_at    TEXT,
    source          TEXT,            -- "eohlc_daily", "statewide_weekly", "manual", etc.
    bids_attempted  INTEGER DEFAULT 0,
    bids_succeeded  INTEGER DEFAULT 0,
    bids_failed     INTEGER DEFAULT 0,
    bids_skipped    INTEGER DEFAULT 0,  -- already in DB, --skip-known
    notes           TEXT             -- free text, JSON errors list, etc.
);
"""


# ---------------------------------------------------------------------------
# Database setup
# ---------------------------------------------------------------------------

def create_db(db_path: Path) -> sqlite3.Connection:
    """
    Open (or create) the database and apply the schema.

    Safe to call on an existing database — CREATE TABLE IF NOT EXISTS and
    ADD COLUMN migrations are idempotent.
    """
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode = WAL")   # allows concurrent reads during writes
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate_schema(conn)
    conn.commit()
    return conn


def _migrate_schema(conn: sqlite3.Connection) -> None:
    """
    Add columns introduced after the initial schema without rebuilding the table.

    SQLite does not support IF NOT EXISTS on ALTER TABLE ADD COLUMN, so we
    catch the OperationalError that fires when the column already exists.
    """
    new_columns = [
        ("bids", "bid_status",         "TEXT"),
        ("bids", "awarded_vendors",    "TEXT"),
        ("bids", "awards_updated_at",  "TEXT"),
    ]
    for table, col, col_type in new_columns:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
        except sqlite3.OperationalError:
            pass  # column already exists


# ---------------------------------------------------------------------------
# CSV migration
# ---------------------------------------------------------------------------

def _extract_org_id(bid_id: str) -> str:
    """Extract org ID from bid_id (third segment of BD-YY-ORGID-...) ."""
    parts = bid_id.split("-")
    return parts[2] if len(parts) > 2 else ""


def migrate_bids(conn: sqlite3.Connection, csv_path: Path) -> tuple[int, int]:
    """
    Import rows from commbuys_results.csv into the bids table.
    Skips rows whose bid_id is already in the database (idempotent).
    Returns (inserted, skipped).
    """
    if not csv_path.exists():
        print(f"  Bids CSV not found: {csv_path}", file=sys.stderr)
        return 0, 0

    inserted = skipped = 0
    now = datetime.now(timezone.utc).isoformat()

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bid_id = row.get("bid_id") or row.get("bid_number", "")
            if not bid_id:
                continue

            # Check if already present
            existing = conn.execute(
                "SELECT 1 FROM bids WHERE bid_id = ?", (bid_id,)
            ).fetchone()
            if existing:
                skipped += 1
                continue

            conn.execute("""
                INSERT INTO bids (
                    bid_id, org_id, scraped_at, scrape_source,
                    bid_number, description, bid_opening_date, purchaser,
                    organization, department, location, fiscal_year,
                    type_code, allow_electronic_quote, alternate_id,
                    required_date, available_date, contact_email,
                    bid_type, informal_bid_flag, purchase_method,
                    pre_bid_conference, bulletin_desc, ship_to_address,
                    bill_to_address, print_format, sbpp_eligible,
                    item_number, item_description, unspsc_code,
                    qty, unit_cost, uom, total_cost,
                    manufacturer, brand, model, make, packaging,
                    file_attachments, file_attachment_ids, downloaded_files,
                    has_quotes_tab, quote_count
                ) VALUES (
                    :bid_id, :org_id, :scraped_at, 'csv_import',
                    :bid_number, :description, :bid_opening_date, :purchaser,
                    :organization, :department, :location, :fiscal_year,
                    :type_code, :allow_electronic_quote, :alternate_id,
                    :required_date, :available_date, :contact_email,
                    :bid_type, :informal_bid_flag, :purchase_method,
                    :pre_bid_conference, :bulletin_desc, :ship_to_address,
                    :bill_to_address, :print_format, :sbpp_eligible,
                    :item_number, :item_description, :unspsc_code,
                    :qty, :unit_cost, :uom, :total_cost,
                    :manufacturer, :brand, :model, :make, :packaging,
                    :file_attachments, :file_attachment_ids, :downloaded_files,
                    :has_quotes_tab, :quote_count
                )
            """, {
                **row,
                "bid_id":     bid_id,
                "org_id":     _extract_org_id(bid_id),
                "scraped_at": now,
                # Normalise boolean-ish fields
                "has_quotes_tab": 1 if str(row.get("has_quotes_tab", "")).lower()
                                       in ("true", "1", "yes") else 0,
                "quote_count":    int(row.get("quote_count") or 0),
            })
            inserted += 1

    conn.commit()
    return inserted, skipped


def migrate_quotes(conn: sqlite3.Connection, csv_path: Path) -> tuple[int, int]:
    """
    Import rows from commbuys_quotes.csv into the quotes table.
    Skips rows whose quote_id is already present (idempotent).
    Returns (inserted, skipped).
    """
    if not csv_path.exists():
        print(f"  Quotes CSV not found: {csv_path}", file=sys.stderr)
        return 0, 0

    inserted = skipped = 0
    now = datetime.now(timezone.utc).isoformat()

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            quote_id = row.get("quote_id", "")
            if not quote_id:
                continue

            existing = conn.execute(
                "SELECT 1 FROM quotes WHERE quote_id = ?", (quote_id,)
            ).fetchone()
            if existing:
                skipped += 1
                continue

            conn.execute("""
                INSERT INTO quotes (
                    quote_id, bid_id, scraped_at,
                    vendor_id, vendor_name, submit_date,
                    quote_number, status, organization, description,
                    delivery_days, discount_pct, bid_flag, alternate_bid,
                    payment_term, promised_date, contact, quote_total,
                    comment, date_updated, user_updated, user_created,
                    attachments, attachment_ids, downloaded_files
                ) VALUES (
                    :quote_id, :bid_id, :scraped_at,
                    :vendor_id, :vendor_name, :submit_date,
                    :quote_number, :status, :organization, :description,
                    :delivery_days, :discount_pct, :bid_flag, :alternate_bid,
                    :payment_term, :promised_date, :contact, :quote_total,
                    :comment, :date_updated, :user_updated, :user_created,
                    :attachments, :attachment_ids, :downloaded_files
                )
            """, {**row, "scraped_at": now})
            inserted += 1

    conn.commit()
    return inserted, skipped


def migrate_mbpo(conn: sqlite3.Connection, csv_path: Path) -> tuple[int, int]:
    """Import rows from commbuys_mbpo.csv into the mbpo table.

    Uses INSERT OR REPLACE so that re-running after a re-scrape updates
    existing rows rather than silently skipping them. This is the right
    behaviour for MBPO data because contract details (status, end date,
    spending) change over time and we want the database to reflect the
    most recently scraped values.

    Returns (inserted_or_replaced, skipped_blank).
    """
    if not csv_path.exists():
        print(f"  MBPO CSV not found: {csv_path}", file=sys.stderr)
        return 0, 0

    upserted = skipped = 0

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            po_number = row.get("po_number", "").strip()
            if not po_number:
                skipped += 1
                continue

            conn.execute("""
                INSERT OR REPLACE INTO mbpo (
                    po_number, scraped_at,
                    description, status, purchaser, fiscal_year, po_type,
                    organization, department, location, type_code, alternate_id,
                    entered_date, release_type, contact_instructions,
                    actual_cost, receipt_method, discount_pct, special_instructions,
                    vendor_id, vendor_name, vendor_address,
                    vendor_email, vendor_phone, vendor_fax,
                    payment_terms, shipping_terms,
                    begin_date, end_date, cooperative_purchasing,
                    dollar_limit, dollars_spent, dollars_spent_source, min_order_amount,
                    unspsc_codes, linked_bid_numbers, linked_quote_numbers,
                    agency_attachments, agency_attachment_ids,
                    vendor_attachments, vendor_attachment_ids,
                    swc_contract_number, distributor_count
                ) VALUES (
                    :po_number, :scraped_at,
                    :description, :status, :purchaser, :fiscal_year, :po_type,
                    :organization, :department, :location, :type_code, :alternate_id,
                    :entered_date, :release_type, :contact_instructions,
                    :actual_cost, :receipt_method, :discount_pct, :special_instructions,
                    :vendor_id, :vendor_name, :vendor_address,
                    :vendor_email, :vendor_phone, :vendor_fax,
                    :payment_terms, :shipping_terms,
                    :begin_date, :end_date, :cooperative_purchasing,
                    :dollar_limit, :dollars_spent, :dollars_spent_source, :min_order_amount,
                    :unspsc_codes, :linked_bid_numbers, :linked_quote_numbers,
                    :agency_attachments, :agency_attachment_ids,
                    :vendor_attachments, :vendor_attachment_ids,
                    :swc_contract_number, :distributor_count
                )
            """, {
                **row,
                "po_number":        po_number,
                "distributor_count": int(row.get("distributor_count") or 0),
                # Provide empty string defaults for columns added in Phase 1
                # that may be absent from older CSV files.
                "dollars_spent_source": row.get("dollars_spent_source", ""),
            })
            upserted += 1

    conn.commit()
    return upserted, skipped


def migrate_mbpo_vendors(conn: sqlite3.Connection, csv_path: Path) -> tuple[int, int]:
    """Import rows from commbuys_mbpo_vendors.csv into the mbpo_vendors table.

    Uses INSERT OR REPLACE so re-runs stay current with the latest scrape.
    The composite primary key (po_number, vendor_id) prevents duplicates.

    Returns (inserted_or_replaced, skipped_blank).
    """
    if not csv_path.exists():
        print(f"  MBPO vendors CSV not found: {csv_path}", file=sys.stderr)
        return 0, 0

    upserted = skipped = 0

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            po_number = row.get("po_number", "").strip()
            vendor_id = row.get("vendor_id", "").strip()
            if not po_number or not vendor_id:
                skipped += 1
                continue

            conn.execute("""
                INSERT OR REPLACE INTO mbpo_vendors (
                    po_number, vendor_id, vendor_name, delivery_method, vendor_status
                ) VALUES (
                    :po_number, :vendor_id, :vendor_name, :delivery_method, :vendor_status
                )
            """, row)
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
                    help="Import existing CSV data into all tables after creating them")
    ap.add_argument("--bids-csv",   default=str(DEFAULT_BIDS_CSV),   metavar="PATH",
                    help=f"Bids CSV to migrate (default: {DEFAULT_BIDS_CSV})")
    ap.add_argument("--quotes-csv", default=str(DEFAULT_QUOTES_CSV), metavar="PATH",
                    help=f"Quotes CSV to migrate (default: {DEFAULT_QUOTES_CSV})")
    ap.add_argument("--mbpo-csv",   default=str(DEFAULT_MBPO_CSV),   metavar="PATH",
                    help=f"MBPO CSV to migrate (default: {DEFAULT_MBPO_CSV})")
    ap.add_argument("--mbpo-vendors-csv", default=str(DEFAULT_MBPO_VENDORS_CSV), metavar="PATH",
                    help=f"MBPO vendors CSV to migrate (default: {DEFAULT_MBPO_VENDORS_CSV})")
    args = ap.parse_args()

    db_path = Path(args.db)
    is_new  = not db_path.exists()

    print(f"{'Creating' if is_new else 'Opening'} database: {db_path}")
    conn = create_db(db_path)

    # Report what tables now exist
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    print(f"Tables: {', '.join(t[0] for t in tables)}")

    if args.migrate:
        print("\nMigrating CSV data...")

        if args.bids_csv:
            b_ins, b_skip = migrate_bids(conn, Path(args.bids_csv))
            print(f"  bids:         {b_ins} inserted, {b_skip} already present")

        if args.quotes_csv:
            q_ins, q_skip = migrate_quotes(conn, Path(args.quotes_csv))
            print(f"  quotes:       {q_ins} inserted, {q_skip} already present")

        if args.mbpo_csv:
            m_ups, m_skip = migrate_mbpo(conn, Path(args.mbpo_csv))
            print(f"  mbpo:         {m_ups} upserted, {m_skip} skipped (blank key)")

        if args.mbpo_vendors_csv:
            v_ups, v_skip = migrate_mbpo_vendors(conn, Path(args.mbpo_vendors_csv))
            print(f"  mbpo_vendors: {v_ups} upserted, {v_skip} skipped (blank key)")

    # Show row counts for all tables
    counts = {
        t[0]: conn.execute(f"SELECT COUNT(*) FROM {t[0]}").fetchone()[0]
        for t in tables
    }
    print(f"\nRow counts: " + ", ".join(f"{k}={v:,}" for k, v in counts.items()))
    print(f"\nDatabase ready: {db_path.resolve()}")
    print("Query it with:  sqlite3 data/commbuys.db")
    print('  Example:  SELECT po_number, vendor_name, end_date FROM mbpo WHERE swc_contract_number="ITS60";')

    conn.close()


if __name__ == "__main__":
    main()
