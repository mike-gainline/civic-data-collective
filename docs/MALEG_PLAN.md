# MA Legislature Bill Scraper — Plan & Reference

## What This Is

A second data source for Civic Data Collective: Massachusetts Legislature bill data
from malegislature.gov for the 194th General Court (2025–2026 session).

Complements the COMMBUYS procurement pipeline. Long-term goal: cross-reference
legislation that authorizes spending with the contracts that execute it.

**Status as of 2026-04-04:** Phase 0 complete. Scraper built and verified against
live site. Two parsing bugs fixed (Presenters label, nav h2 skip list). Ready for
broader scraping runs.

---

## Site Structure

### URL Patterns
```
Bill page:     https://malegislature.gov/Bills/194/{H|S}{number}
Bill PDF:      https://malegislature.gov/Bills/194/{H|S}{number}.pdf
Bill text:     https://malegislature.gov/Bills/194/{H|S}{number}/House/Bill/Text
Bill history:  https://malegislature.gov/Bills/194/{H|S}{number}/BillHistory
```

### Key Facts
- Server-rendered HTML (ASP.NET MVC) — plain HTTP GET, no JavaScript needed
- robots.txt is wide open — `Disallow:` with nothing (everything allowed)
- No authentication required
- Bill history loads inline on the main page — one GET per bill captures everything
- Response time: ~0.5s per page

### Bill Number Ranges (194th Session)
| Chamber | Prefix | Max (as of 2026-04-04) |
|---------|--------|------------------------|
| House   | H      | H5335                  |
| Senate  | S      | S3044                  |

Update `HOUSE_MAX` and `SENATE_MAX` in `maleg_scraper.py` as the session progresses.

---

## Fields Extracted (15 per bill)

| Field | Example |
|-------|---------|
| `bill_id` | H22 |
| `chamber` | House |
| `session` | 194 |
| `title` | An Act providing for statement of financial interest... |
| `description` | So much of the recommendations... |
| `sponsor` | Public Employee Retirement Admin Commission |
| `status` | Referred to House Committee on Ways and Means |
| `pdf_url` | https://malegislature.gov/Bills/194/H22.pdf |
| `text_url` | https://malegislature.gov/Bills/194/H22/House/Bill/Text |
| `bill_url` | https://malegislature.gov/Bills/194/H22 |
| `has_emergency_preamble` | yes / no |
| `emergency_preamble_text` | Whereas, The deferred... |
| `similar_bills` | H1984; H3294; H2720 |
| `history_count` | 4 |
| `history_json` | JSON array of {date, branch, action} |

---

## Known Parsing Edge Cases

### Blank title bills
Committee resolves and some orders have no bill title `<h2>` in the main content
area. The `title` field will be blank — this is correct, not a parsing error.
Examples: H5331, S3041.

### Sponsor label varies by bill age
Older bills use `Sponsor:` as the `<dt>` label. Newer bills switched to
`Presenters:`. Both are mapped to the `sponsor` CSV column. If a third label
appears in future, add it to the check in `parse_bill_page()`:
```python
if "sponsor" in label.lower() or "presenter" in label.lower():
```

### Nav h2s on every page
The site includes several `<h2>` elements in the nav/footer that appear on every
page and must be excluded from title parsing. Current skip list in `NAV_H2S`:
- "MyLegislature"
- "Search the Legislature"
- "Site Information & Links"
- "Similar Bills"
- "Bill History"
- Any h2 matching `^FY \d{4}` (e.g. "FY 2027 Budget")

If the site adds new section headings that bleed into title parsing, update
`NAV_H2S` in `parse_bill_page()`.

---

## CLI Usage

```bash
# Proof-of-concept: one known bill
python3 maleg_scraper.py --bills H22

# 5 most recent per chamber (default)
python3 maleg_scraper.py --count 5

# 10 most recent, House only
python3 maleg_scraper.py --count 10 --chamber house

# Specific bills
python3 maleg_scraper.py --bills H22 H100 S50 S197

# Start discovery from a specific number
python3 maleg_scraper.py --start H5335
```

Outputs:
- `maleg_bills.csv` — one row per bill
- `maleg_bills_report.html` — formatted HTML report

---

## Phases

### Phase 0 — PoC (complete)
- [x] Build scraper with 15 fields
- [x] Verify against live H22 page
- [x] Run 5-most-recent discovery (10 bills, both chambers)
- [x] Fix Presenters label bug
- [x] Fix nav h2 title bleed bug

### Phase 1 — Incremental & PDFs (complete 2026-04-04)
- [x] `--append` mode: skip already-scraped bills, append only new rows
- [x] Download PDFs to `downloads/maleg/{bill_id}/{bill_id}.pdf` (default in append/full modes; disable with `--no-pdf`)
- [x] Detect history changes on previously-scraped bills → `maleg_changes.csv`
- [x] `--full` mode: scrape all H1–H5335 and S1–S3044 with resume support (`maleg_full_progress.json`)
- [ ] Tab scraping: CommitteeVote, Cosponsor, HearingAttendance, CommitteeSummary (Phase 2)

### Phase 2 — Full Corpus
- [ ] Scrape all ~8,400 bills (H1–H5335 + S1–S3044)
- [ ] Estimated runtime: ~5 hours at 2s/request with gaps
- [ ] Resume support (save progress, restart from last successful bill)
- [ ] Add `maleg_bills` table to `commbuys.db` (or separate `maleg.db`)

### Phase 3 — Cross-referencing
- [ ] Link bills → procurement categories via UNSPSC or keyword matching
- [ ] Link CTHRU spending → authorizing legislation
- [ ] Surface connections in the public data explorer

---

## Comparison with COMMBUYS Scraping

| Aspect | COMMBUYS | MA Legislature |
|--------|----------|----------------|
| Auth needed? | No (open bids) | No |
| Session/cookies? | File downloads need CSRF | Not needed |
| Response speed | ~0.7s per page | ~0.5s per page |
| JavaScript? | No | No |
| robots.txt | Blocks /craft only | Wide open |
| Volume | ~10 open EOHLC bids | ~8,400 bills per session |
| Courtesy delay | 5 seconds | 2 seconds |
