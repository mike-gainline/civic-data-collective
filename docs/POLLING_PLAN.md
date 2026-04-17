# Polling Plan — Detecting Changes on Open COMMBUYS Bids

**Goal:** Periodically check open bids to detect new or changed content — addenda,
amended deadlines, new vendor quotes, status changes — and capture that data
without re-scraping everything from scratch every time.

---

## What can change on an open bid

COMMBUYS bids are live documents. After the initial post, several things can change
before and after the opening date:

| Change type | When it typically happens | Frequency |
|-------------|--------------------------|-----------|
| New bid file attachment (addendum, Q&A, revised spec) | Days to weeks before opening date | Low but high-value |
| Bid opening date extension | Up to a few days before opening | Occasional |
| Bid status change | At/after opening date | Once per status stage |
| New vendor quote submitted | Up to opening date | Moderate (depends on bid) |
| New vendor quote attachment | Up to opening date | Low |
| Field edits (description, contact, etc.) | Rare, usually early | Rare |

Of these, **new bid attachments** and **bid opening date changes** are the most
operationally important for a transparency/tracking use case.

---

## Change signals available without full re-scrape

A lightweight poll only needs to fetch the bid detail page (one HTTP GET per bid) and
compare a small set of signals against the stored snapshot:

| Signal | How to extract | Cost |
|--------|---------------|------|
| `file_attachment_ids` | Parse `downloadFile('ID')` links | Already in scraper |
| `bid_opening_date` | Parse "Bid Opening Date:" field | Already in scraper |
| `has_quotes_tab` | Check for quotes tab button | Already in scraper |
| `quote_count` | Fetch quotes tab page, count rows | One extra GET |
| Status | Parse bid status from page (not currently extracted) | Needs new field |

> **Note:** COMMBUYS does not expose a "last modified" timestamp on bid detail pages.
> Change detection must be inferred by comparing field values.

---

## Proposed polling frequency

### Tier 1 — Active bids (posted within last 60 days)
**Poll 3× per week (e.g., Mon / Wed / Fri)**

These are the bids most likely to have addenda or quote activity. EOHLC's ~1 new
bid/week means there are typically 4–8 active bids in this tier at any given time.
At ~5 seconds per lightweight check, a full tier-1 poll takes under 3 minutes.

### Tier 2 — Stale open bids (posted > 60 days ago)
**Poll weekly (e.g., Monday)**

Older bids (the BD-18, BD-20, BD-23 bids that COMMBUYS still shows as open) are
unlikely to change but worth checking for status transitions (e.g., finally closed
or awarded). One poll per week is sufficient.

### Tier 3 — Closed / awarded bids
**No polling — archive only**

Once a bid status transitions to Closed, Evaluated, or Intent to Award, stop
polling it and store the final scraped state.

---

## State storage design

A single JSON file (`commbuys_poll_state.json`) tracks the last-known state per bid:

```json
{
  "BD-26-1076-OCDDE-PH005-126796": {
    "last_polled": "2026-03-25T18:00:00",
    "last_changed": "2026-03-20T09:00:00",
    "bid_opening_date": "05/30/2026 14:00:00",
    "status": "Sent",
    "attachment_ids": ["88421", "88422"],
    "attachment_names": ["RFP_EOHLC2026-64.pdf", "Exhibit_A.docx"],
    "has_quotes_tab": false,
    "quote_count": 0,
    "tier": 1
  },
  ...
}
```

Each poll run:
1. Reads the current state for all tracked bids
2. Fetches the bid detail page for each bid (and quotes tab if `has_quotes_tab` is true)
3. Compares current values against stored state
4. On any change: logs the change, updates the state, triggers a targeted re-scrape
5. Writes updated state back to JSON

---

## Change response actions

| Change detected | Action |
|-----------------|--------|
| New attachment ID(s) | Download new files to `downloads/{bid_id}/bid/`, update CSV row, log change |
| Attachment removed | Log the removal (don't delete the already-downloaded file) |
| Bid opening date changed | Update CSV field, log old vs. new date |
| Status changed | Update CSV field; if status → Closed/Evaluated, move bid to tier 3 |
| Quote count increased | Re-scrape quotes tab, fetch new quote detail pages, download new attachments |
| New quote submitted | Add new row to `commbuys_quotes.csv`, download any attachments |

In all cases, a change entry is appended to a `commbuys_changes.csv` audit log
(see schema below) so there is a full history of what changed and when.

---

## Change log schema (`commbuys_changes.csv`)

| Column | Description |
|--------|-------------|
| `detected_at` | Timestamp when the change was detected |
| `bid_id` | Bid that changed |
| `change_type` | `new_attachment` / `attachment_removed` / `opening_date_changed` / `status_changed` / `new_quote` / `field_changed` |
| `field` | Which field changed (for `field_changed` type) |
| `old_value` | Previous value |
| `new_value` | New value |
| `notes` | Filename (for attachments), quote ID (for quotes), etc. |

---

## Implementation outline

### New script: `commbuys_poll.py`

```
python3 commbuys_poll.py                  # poll all tracked bids
python3 commbuys_poll.py --tier 1         # only active bids
python3 commbuys_poll.py --init           # seed state from commbuys_results.csv
python3 commbuys_poll.py --bid BD-26-...  # poll a single bid
python3 commbuys_poll.py --dry-run        # detect changes but don't write/download
python3 commbuys_poll.py --summary        # print change log since last poll
```

### Phases of implementation

**Step 1 — State initialization**
Write `--init` mode: read `commbuys_results.csv` and `commbuys_quotes.csv`, build the
initial `commbuys_poll_state.json` snapshot from already-scraped data. Assign tier
based on `available_date` (< 60 days → tier 1, else tier 2).

**Step 2 — Lightweight poll loop**
For each bid in state, fetch the bid detail page (reuse `get_with_retry` and
`extract_all_bid` from `commbuys_scraper.py`). Compare attachment IDs, opening date,
and has_quotes_tab to stored state. Log any differences.

**Step 3 — Status field**
Add `status` to `HEADER_FIELDS` in `commbuys_scraper.py` so it's captured in both
the initial scrape and during polls. Status appears as a labeled field on the bid
detail page (values: Sent, Opened, Closed, Evaluated, etc.).

**Step 4 — Change response**
On change detected: download new attachments (reuse `download_bid_files`), update
the matching row in `commbuys_results.csv`, append to `commbuys_changes.csv`.

**Step 5 — Quote polling**
If `has_quotes_tab` is true (or becomes true), fetch the quotes tab and compare
quote count. On increase: fetch new quote detail pages and run the existing
`scrape_quotes` logic for the new ones only. Append to `commbuys_quotes.csv`.

**Step 6 — Tier management**
After each poll, update `tier` in state:
- Bid opened (past `bid_opening_date`) → move to tier 2
- Status is Closed/Evaluated/Intent To Award → move to tier 3 (stop polling)

### Additions to existing scripts

- `commbuys_scraper.py`: Add `status` to `HEADER_FIELDS` (one line)
- `commbuys_discover.py`: Optionally call `--init` on first run to seed state
- `commbuys_results.csv`: Add `status` column, `last_polled` column

---

## Suggested cron schedule

```cron
# Discover + scrape new bids — daily at 7am
0 7 * * * cd /path/to/civic-data-collective && python3 commbuys_scraper.py --bids $(python3 commbuys_discover.py) --append --skip-known >> commbuys_daily.log 2>&1

# Poll tier-1 bids (active) — Mon/Wed/Fri at 8am
0 8 * * 1,3,5 cd /path/to/civic-data-collective && python3 commbuys_poll.py --tier 1 >> commbuys_poll.log 2>&1

# Poll tier-2 bids (stale) + full summary — Monday at 8:30am
30 8 * * 1 cd /path/to/civic-data-collective && python3 commbuys_poll.py --tier 2 --summary >> commbuys_poll.log 2>&1
```

---

## Open questions / decisions needed

1. **How far back do we poll?**
   COMMBUYS still shows bids from 2018 as "open." Do we poll BD-18/BD-20/BD-23 bids,
   or set a cutoff (e.g., only poll bids from the current fiscal year)?

2. **Change notifications**
   Should the poll script send any kind of alert (email, log file, Slack) when
   a meaningful change is detected? Or is the `commbuys_changes.csv` log sufficient?

3. **Re-scrape granularity**
   On a new attachment: download the file and update the CSV row.
   On a new quote: append to quotes CSV.
   Should we also regenerate `commbuys_report.html` on each change, or only on the
   daily scrape run?

4. **Concurrent or sequential poll?**
   With ~10 open bids and 5s/bid, a sequential poll takes under a minute. No need
   for concurrency for EOHLC volume, but worth noting if we expand to more orgs.

5. **Status field**
   The status values on the search results page are: Sent, Opened, Closed, Evaluated,
   Intent to Award, Bid to PO, Approved. We should verify these same values appear
   on the bid detail page (they may use different labels).
