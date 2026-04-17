"""
commbuys_poll.py — Change detection for open COMMBUYS bids.

Maintains a per-bid state snapshot (data/commbuys_poll_state.json) and detects
changes by comparing the current COMMBUYS bid page against the stored values.
All detected changes are appended to data/commbuys_changes.csv for the audit trail.

Why this exists alongside the daily re-scraper:
  The daily workflow (commbuys_daily.sh) re-scrapes all open bids and downloads
  new attachments — so new files ARE caught within 24 hours. What commbuys_poll.py
  adds is a *structured record* of exactly what changed, when it was first detected,
  and what the old versus new values were. This audit trail closes the transparency
  loop: users can see not just the current state of a bid but its full change history.

Polling tiers (see docs/POLLING_PLAN.md for full design):
  Tier 1 — Active bids (posted within last 60 days): poll 3×/week
  Tier 2 — Stale open bids (posted > 60 days ago): poll weekly
  Tier 3 — Closed / awarded bids: archive only, no polling

Change types logged:
  new_attachment   — a new file attachment ID appeared on the bid
  attachment_removed — an attachment ID is no longer present (file may already be on disk)
  opening_date_changed — bid_opening_date field changed
  status_changed   — bid status (from statewide export) changed
  quote_count_changed — number of submitted quotes changed
  field_changed    — any other extracted field changed

Usage:
    python3 commbuys_poll.py                   # poll all tier-1 and tier-2 bids
    python3 commbuys_poll.py --tier 1          # poll active bids only
    python3 commbuys_poll.py --tier 2          # poll stale open bids only
    python3 commbuys_poll.py --init            # seed state from commbuys.db
    python3 commbuys_poll.py --bid BD-26-...   # poll a single specific bid
    python3 commbuys_poll.py --dry-run         # detect and report changes, no writes
    python3 commbuys_poll.py --summary         # print change log from last N days
    python3 commbuys_poll.py --summary --since 2026-04-01  # changes since date

Exit codes:
    0  no changes detected (or summary/init mode)
    1  one or more changes detected (useful for shell scripting)
    2  error (network failure, missing database, etc.)
"""

import argparse
import csv
import json
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

# Import shared utilities from the scraper.
# These are stable, tested functions — no need to copy them here.
try:
    from commbuys_scraper import (
        BID_URL,
        QUOTES_TAB_URL,
        DELAY_BETWEEN_BIDS,
        get_with_retry,
        extract_all_bid,
        extract_file_attachments,
        extract_quotes_tab_url,
        download_bid_files,
        scrape_quotes,
        parse_quote_list,
    )
    from bs4 import BeautifulSoup
except ImportError as exc:
    print(f"ERROR: Could not import from commbuys_scraper.py: {exc}", file=sys.stderr)
    print("Make sure commbuys_scraper.py is in the same directory.", file=sys.stderr)
    sys.exit(2)


# ---------------------------------------------------------------------------
# Paths and config
# ---------------------------------------------------------------------------

SCRIPT_DIR     = Path(__file__).parent
DEFAULT_DB     = SCRIPT_DIR / "data" / "commbuys.db"
STATE_FILE     = SCRIPT_DIR / "data" / "commbuys_poll_state.json"
CHANGES_CSV    = SCRIPT_DIR / "data" / "commbuys_changes.csv"

ACTIVE_DAYS    = 60     # bids newer than this are tier 1; older are tier 2
SUMMARY_DAYS   = 7      # --summary shows changes from this many days back by default

# Fields compared on each poll (lightweight: no download needed to check these).
# NOTE: bid_status and awarded_vendors are NOT included here — those come from
# the statewide CSV export (commbuys_discover.py --update-awards) and are NOT
# present on individual bid detail pages. The daily workflow handles those.
POLL_FIELDS = [
    "bid_opening_date",
    "available_date",
]

CHANGES_CSV_FIELDS = [
    "detected_at", "bid_id", "change_type", "field", "old_value", "new_value", "notes",
]

# Bid statuses that mean the bid is done — stop polling
TERMINAL_STATUSES = {"Closed", "Evaluated", "Intent To Award", "Bid to PO", "Approved"}


# ---------------------------------------------------------------------------
# State management
# ---------------------------------------------------------------------------

def load_state() -> dict:
    """Load poll state from JSON file. Returns empty dict if file doesn't exist."""
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"WARNING: Could not load state file {STATE_FILE}: {exc}", file=sys.stderr)
    return {}


def save_state(state: dict) -> None:
    """Persist poll state to JSON file (atomic write)."""
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE_FILE)


def determine_tier(available_date_str: str, bid_status: str) -> int:
    """
    Assign a polling tier based on when the bid was posted and its current status.

    Tier 1: posted within last ACTIVE_DAYS days — poll 3×/week
    Tier 2: posted earlier but still open — poll weekly
    Tier 3: terminal status (Closed, Evaluated, etc.) — archive only, stop polling
    """
    if bid_status and any(s.lower() in bid_status.lower() for s in TERMINAL_STATUSES):
        return 3

    if not available_date_str:
        return 2  # unknown age → treat as stale

    try:
        # COMMBUYS format is typically "MM/DD/YYYY" or "MM/DD/YYYY HH:MM:SS"
        date_part = available_date_str.strip().split()[0]
        m, d, y = date_part.split("/")
        available = date(int(y), int(m), int(d))
        age_days = (date.today() - available).days
        if age_days <= ACTIVE_DAYS:
            return 1
    except (ValueError, IndexError, AttributeError):
        pass

    return 2


# ---------------------------------------------------------------------------
# Change log
# ---------------------------------------------------------------------------

def log_change(
    bid_id: str,
    change_type: str,
    field: str,
    old_value: str,
    new_value: str,
    notes: str = "",
    dry_run: bool = False,
) -> None:
    """Append a change record to commbuys_changes.csv."""
    row = {
        "detected_at": datetime.now(timezone.utc).isoformat(),
        "bid_id":       bid_id,
        "change_type":  change_type,
        "field":        field,
        "old_value":    str(old_value),
        "new_value":    str(new_value),
        "notes":        notes,
    }
    prefix = "DRY-RUN " if dry_run else ""
    print(f"    {prefix}CHANGE [{change_type}] {field}: {old_value!r} → {new_value!r}"
          + (f" ({notes})" if notes else ""))

    if not dry_run:
        is_new = not CHANGES_CSV.exists()
        with open(CHANGES_CSV, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CHANGES_CSV_FIELDS)
            if is_new:
                writer.writeheader()
            writer.writerow(row)


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def load_bids_from_db(db_path: Path) -> list[dict]:
    """
    Return all bids from commbuys.db as a list of dicts with the fields
    needed to initialize or update poll state.
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("""
        SELECT bid_id, available_date, bid_opening_date,
               file_attachment_ids, has_quotes_tab, quote_count,
               bid_status, awarded_vendors
        FROM bids
        ORDER BY available_date DESC
    """).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_bid_in_db(
    db_path: Path,
    bid_id: str,
    fields: dict,
) -> None:
    """
    Update specific columns on a bid row in the database.
    Only columns present in `fields` are touched.
    """
    if not fields:
        return
    set_clause = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [bid_id]
    conn = sqlite3.connect(db_path)
    conn.execute(f"UPDATE bids SET {set_clause} WHERE bid_id = ?", values)
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Core poll logic
# ---------------------------------------------------------------------------

def poll_bid(
    bid_id: str,
    stored: dict,
    db_path: Path,
    dry_run: bool = False,
    do_download: bool = True,
) -> list[dict]:
    """
    Fetch the current bid detail page and compare against stored state.

    Returns a list of change dicts (may be empty if nothing changed).
    Side effects: may download new files, update state dict in-place,
    append to changes CSV.
    """
    url = BID_URL.format(bid=bid_id)
    try:
        resp = get_with_retry(url, timeout=30)
    except Exception as exc:
        print(f"    ERROR fetching {bid_id}: {exc}", file=sys.stderr)
        return []

    if resp.status_code == 404:
        print(f"    {bid_id} — 404 (bid removed from COMMBUYS)")
        return []

    # Parse the bid page
    data = extract_all_bid(resp.text)
    soup = BeautifulSoup(resp.text, "html.parser")
    _, current_ids = extract_file_attachments(soup)
    current_ids_set = set(current_ids)
    stored_ids_set  = set(stored.get("attachment_ids", []))

    changes = []
    db_updates = {}

    # ── 1. New attachments ─────────────────────────────────────────────────
    new_ids = current_ids_set - stored_ids_set
    for fid in sorted(new_ids):
        log_change(bid_id, "new_attachment", "file_attachment_ids",
                   "", fid, notes=f"file_id={fid}", dry_run=dry_run)
        changes.append({"type": "new_attachment", "file_id": fid})

    if new_ids and do_download and not dry_run:
        print(f"    Downloading {len(new_ids)} new file(s)...")
        download_bid_files(bid_id, sorted(new_ids))

    # ── 2. Removed attachments ─────────────────────────────────────────────
    removed_ids = stored_ids_set - current_ids_set
    for fid in sorted(removed_ids):
        log_change(bid_id, "attachment_removed", "file_attachment_ids",
                   fid, "", notes=f"file_id={fid} (existing download retained)",
                   dry_run=dry_run)
        changes.append({"type": "attachment_removed", "file_id": fid})

    # ── 3. Polled scalar fields ────────────────────────────────────────────
    for field in POLL_FIELDS:
        current_val = str(data.get(field) or "").strip()
        stored_val  = str(stored.get(field) or "").strip()
        if current_val != stored_val and (current_val or stored_val):
            change_type = (
                "opening_date_changed" if field == "bid_opening_date"
                else "status_changed"  if field in ("bid_status", "awarded_vendors")
                else "field_changed"
            )
            log_change(bid_id, change_type, field,
                       stored_val, current_val, dry_run=dry_run)
            changes.append({"type": change_type, "field": field,
                             "old": stored_val, "new": current_val})
            db_updates[field] = current_val

    # ── 4. Quote count ─────────────────────────────────────────────────────
    quotes_url = data.get("_quotes_tab_url") or extract_quotes_tab_url(soup)
    has_quotes  = bool(quotes_url)
    stored_qcount = int(stored.get("quote_count") or 0)

    if has_quotes:
        # Fetch quotes tab to get current count
        try:
            qresp = get_with_retry(quotes_url, timeout=30)
            quote_list = parse_quote_list(qresp.text)
            current_qcount = len(quote_list)
        except Exception as exc:
            print(f"    WARN: could not fetch quotes tab for {bid_id}: {exc}",
                  file=sys.stderr)
            current_qcount = stored_qcount

        if current_qcount != stored_qcount:
            log_change(bid_id, "quote_count_changed", "quote_count",
                       str(stored_qcount), str(current_qcount),
                       notes=f"+{current_qcount - stored_qcount} new quote(s)",
                       dry_run=dry_run)
            changes.append({"type": "quote_count_changed",
                             "old": stored_qcount, "new": current_qcount})
            db_updates["quote_count"] = current_qcount
    else:
        current_qcount = 0

    # Update DB with any changed values
    if db_updates and not dry_run:
        update_bid_in_db(db_path, bid_id, db_updates)

    # Update stored state in-place
    now_iso = datetime.now(timezone.utc).isoformat()
    stored["last_polled"]      = now_iso
    stored["attachment_ids"]   = sorted(current_ids_set | (stored_ids_set - current_ids_set))
    stored["quote_count"]      = current_qcount
    stored["has_quotes_tab"]   = has_quotes
    stored["bid_opening_date"] = str(data.get("bid_opening_date") or "").strip()
    stored["bid_status"]       = str(data.get("bid_status") or "").strip()
    stored["awarded_vendors"]  = str(data.get("awarded_vendors") or "").strip()
    if changes:
        stored["last_changed"] = now_iso

    # Update tier based on current status
    stored["tier"] = determine_tier(
        stored.get("available_date", ""),
        stored.get("bid_status", ""),
    )

    return changes


# ---------------------------------------------------------------------------
# Init mode
# ---------------------------------------------------------------------------

def init_state(db_path: Path, dry_run: bool = False) -> None:
    """
    Seed commbuys_poll_state.json from all bids in commbuys.db.

    Existing state entries are updated but not overwritten — existing
    `last_polled` / `last_changed` timestamps are preserved so that
    re-running --init is safe and idempotent.
    """
    if not db_path.exists():
        print(f"ERROR: Database not found: {db_path}", file=sys.stderr)
        sys.exit(2)

    bids = load_bids_from_db(db_path)
    state = load_state()
    now_iso = datetime.now(timezone.utc).isoformat()
    added = updated = 0

    for row in bids:
        bid_id = row["bid_id"]
        ids_str = row.get("file_attachment_ids") or ""
        ids_list = [x.strip() for x in ids_str.split(";") if x.strip()]

        tier = determine_tier(
            row.get("available_date") or "",
            row.get("bid_status") or "",
        )

        if bid_id not in state:
            state[bid_id] = {
                "last_polled":     None,
                "last_changed":    None,
                "available_date":  row.get("available_date") or "",
                "bid_opening_date": row.get("bid_opening_date") or "",
                "bid_status":      row.get("bid_status") or "",
                "awarded_vendors": row.get("awarded_vendors") or "",
                "attachment_ids":  ids_list,
                "has_quotes_tab":  bool(row.get("has_quotes_tab")),
                "quote_count":     int(row.get("quote_count") or 0),
                "tier":            tier,
                "seeded_at":       now_iso,
            }
            added += 1
        else:
            # Update mutable fields but keep polling history
            entry = state[bid_id]
            entry["available_date"]  = row.get("available_date") or entry.get("available_date", "")
            entry["bid_opening_date"] = row.get("bid_opening_date") or entry.get("bid_opening_date", "")
            entry["bid_status"]      = row.get("bid_status") or entry.get("bid_status", "")
            entry["awarded_vendors"] = row.get("awarded_vendors") or entry.get("awarded_vendors", "")
            entry["tier"]            = tier
            # Merge attachment IDs (keep union of stored + db)
            merged = sorted(set(entry.get("attachment_ids", [])) | set(ids_list))
            entry["attachment_ids"]  = merged
            updated += 1

    print(f"State initialized from database ({len(bids)} bids): "
          f"{added} added, {updated} updated.")
    print(f"  Tier 1 (active):  {sum(1 for v in state.values() if v.get('tier') == 1)}")
    print(f"  Tier 2 (stale):   {sum(1 for v in state.values() if v.get('tier') == 2)}")
    print(f"  Tier 3 (closed):  {sum(1 for v in state.values() if v.get('tier') == 3)}")

    if not dry_run:
        save_state(state)
        print(f"  Saved to: {STATE_FILE}")
    else:
        print("  DRY RUN — state not saved.")


# ---------------------------------------------------------------------------
# Summary mode
# ---------------------------------------------------------------------------

def print_summary(since_date: Optional[date] = None) -> None:
    """Print change log entries since `since_date` (default: last SUMMARY_DAYS days)."""
    if since_date is None:
        since_date = date.today() - timedelta(days=SUMMARY_DAYS)

    if not CHANGES_CSV.exists():
        print("No change log found (no bids polled yet).")
        return

    rows = []
    with open(CHANGES_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                ts = datetime.fromisoformat(row["detected_at"]).date()
            except (ValueError, KeyError):
                continue
            if ts >= since_date:
                rows.append(row)

    if not rows:
        print(f"No changes detected since {since_date}.")
        return

    print(f"\nChange summary since {since_date} ({len(rows)} change(s)):\n")
    for row in rows:
        ts = row["detected_at"][:19].replace("T", " ")
        print(f"  {ts}  {row['bid_id']:<40}  [{row['change_type']}]")
        if row.get("field"):
            print(f"              {row['field']}: {row['old_value']!r} → {row['new_value']!r}")
        if row.get("notes"):
            print(f"              {row['notes']}")
    print()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(
        description="Poll open COMMBUYS bids for changes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("--init",     action="store_true",
                    help="Seed state from commbuys.db (safe to re-run)")
    ap.add_argument("--summary",  action="store_true",
                    help=f"Print change log from the last {SUMMARY_DAYS} days")
    ap.add_argument("--since",    default=None, metavar="YYYY-MM-DD",
                    help="With --summary: show changes since this date")
    ap.add_argument("--tier",     type=int, choices=[1, 2, 3], default=None,
                    help="Poll only this tier (1=active, 2=stale, 3=closed)")
    ap.add_argument("--bid",      default=None, metavar="BID_ID",
                    help="Poll a single bid by ID")
    ap.add_argument("--dry-run",  action="store_true",
                    help="Detect changes and print them; do not write files or download")
    ap.add_argument("--no-download", action="store_true",
                    help="Detect changes but skip downloading new attachments")
    ap.add_argument("--db",       default=str(DEFAULT_DB), metavar="PATH",
                    help=f"SQLite database path (default: {DEFAULT_DB})")
    ap.add_argument("--verbose",  "-v", action="store_true",
                    help="Print each bid being polled")
    args = ap.parse_args()

    db_path = Path(args.db)

    # ── Summary mode ────────────────────────────────────────────────────────
    if args.summary:
        since = None
        if args.since:
            try:
                y, m, d2 = args.since.split("-")
                since = date(int(y), int(m), int(d2))
            except ValueError:
                print(f"ERROR: --since value {args.since!r} is not YYYY-MM-DD",
                      file=sys.stderr)
                sys.exit(2)
        print_summary(since)
        return

    # ── Init mode ───────────────────────────────────────────────────────────
    if args.init:
        init_state(db_path, dry_run=args.dry_run)
        return

    # ── Poll mode ───────────────────────────────────────────────────────────
    if not db_path.exists():
        print(f"ERROR: Database not found: {db_path}", file=sys.stderr)
        sys.exit(2)

    if not STATE_FILE.exists():
        print("State file not found. Run with --init first to seed it from the database.")
        sys.exit(2)

    state = load_state()

    # Filter bids to poll
    if args.bid:
        if args.bid not in state:
            print(f"Bid {args.bid} not in state. Run --init to add it.")
            sys.exit(2)
        targets = {args.bid: state[args.bid]}
    elif args.tier is not None:
        targets = {k: v for k, v in state.items() if v.get("tier") == args.tier}
    else:
        # Default: poll all tier-1 and tier-2 bids
        targets = {k: v for k, v in state.items() if v.get("tier", 1) in (1, 2)}

    # Exclude tier-3 unless explicitly requested
    if args.tier != 3:
        targets = {k: v for k, v in targets.items() if v.get("tier", 1) != 3}

    if not targets:
        print("No bids to poll in the selected tier(s).")
        return

    print(f"\nCommBuys Poll — {date.today()}")
    print(f"  Bids to poll:  {len(targets)}")
    print(f"  Dry run:       {args.dry_run}")
    print(f"  Download:      {not (args.dry_run or args.no_download)}")
    print()

    total_changes = 0

    for i, (bid_id, stored) in enumerate(targets.items(), 1):
        tier_label = f"T{stored.get('tier', '?')}"
        if args.verbose or True:  # always show bid being polled
            print(f"  [{i:>3}/{len(targets)}] [{tier_label}] {bid_id} ...", end="", flush=True)

        changes = poll_bid(
            bid_id=bid_id,
            stored=stored,
            db_path=db_path,
            dry_run=args.dry_run,
            do_download=not (args.dry_run or args.no_download),
        )

        if changes:
            print(f" {len(changes)} change(s)")
            total_changes += len(changes)
        else:
            print(" no changes")

        if not args.dry_run:
            save_state(state)

        if i < len(targets):
            time.sleep(DELAY_BETWEEN_BIDS)

    print()
    print(f"Poll complete. {len(targets)} bid(s) checked, {total_changes} change(s) detected.")
    if total_changes > 0:
        print(f"  Change log: {CHANGES_CSV}")

    sys.exit(0 if total_changes == 0 else 1)


if __name__ == "__main__":
    main()
