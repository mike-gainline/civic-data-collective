# Massachusetts Registry of Deeds — Plan & Reference

## What This Is

A third data source for Civic Data Collective: property transaction data from the
21 Massachusetts Registry of Deeds districts.

Complements the existing pipelines:
- **COMMBUYS** tracks government procurement contracts
- **MA Legislature** tracks bills that authorize housing programs
- **Deeds** tracks the ground-truth property transactions that result from those programs

Long-term goal: answer questions like *"Did this affordable housing bill lead to actual
development? Who sold land to whom, and for how much? Are state-funded housing projects
showing up in the deed record?"* — cross-referencing grantors/grantees against COMMBUYS
vendors and CTHRU agency names.

**EOHLC relevance is high**: EOHLC manages HOME, LIHTC, and Chapter 40B programs that
all generate real property transactions. Deed data closes the loop between legislation,
spending, and outcomes.

**Status as of 2026-04-13:** Planning phase. Technical recon complete. No code written yet.

---

## The Landscape: 21 Districts, Two Platforms

Massachusetts has 21 separate Registry of Deeds districts, each independently operated.
There is no statewide bulk download and no public API anywhere. However, the districts
consolidate onto roughly two technical platforms:

### Platform 1: massrods.com (Secretary of State shared platform)
Covers: Suffolk, Middlesex South, Hampshire, Hampden, and likely several others.

- WordPress-based; document search at `/[district]/services/document-search2/`
- **robots.txt**: Disallows most paths. Explicit block on `/refer/`, `/wp-admin/`, `/wp-content/plugins/`
- **Access control**: Direct HTTP requests return 403 Forbidden — the site checks for
  browser session state (cookies) and likely User-Agent headers
- **Implication**: A plain `requests`-based scraper will not work. Requires either
  Playwright/Selenium (headless browser) to establish a real session, or a formal
  data access agreement with the Secretary of State's office

### Platform 2: ALIS (norfolkresearch.org and similar)
Covers: Norfolk, and likely Essex South, Plymouth, and other districts that don't
appear on massrods.com.

- Older server-rendered system ("Automated Land Index System")
- **robots.txt for norfolkdeeds.org**: Fully permissive (`Disallow:` blank)
- Likely more accessible to plain HTTP scraping — needs further recon on the search form
- Search is at: `https://www.norfolkresearch.org/ALIS/WW400R.HTM`

### Independent Sites (lower priority)
Barnstable, Bristol Fall River, Bristol North, Bristol South, Dukes, Nantucket,
Berkshire North/Middle/South, Franklin, Essex North, Middlesex North, Worcester,
Worcester North, Plymouth. Each has its own system; no recon done yet.

### Full District Reference

| District | Website | Email | Platform |
|---|---|---|---|
| Barnstable | barnstabledeeds.org | info@Barnstabledeeds.org | Unknown |
| Berkshire North | berkshirenorthdeeds.com | nbrd@sec.state.ma.us | Unknown |
| Berkshire Middle | berkshiremiddledeeds.com | Patricia.Harris@sec.state.ma.us | Unknown |
| Berkshire South | berkshiresouthdeeds.com | sbrd@sec.state.ma.us | Unknown |
| Bristol Fall River | fallriverdeeds.com | admin@fallriverdeeds.org | Unknown |
| Bristol North | Tauntondeeds.com | registry@Tauntondeeds.com | Unknown |
| Bristol South | newbedforddeeds.com | info@newbedforddeeds.com | Unknown |
| Dukes | dukescountydeeds.com | registry@dukescounty.org | Unknown |
| Essex North | lawrencedeeds.com | northernessexcustomerservice@sec.state.ma.us | Unknown |
| Essex South | salemdeeds.com | southernessexcustomerservice@sec.state.ma.us | Unknown |
| Franklin | franklindeeds.com | franklinrod@sec.state.ma.us | Unknown |
| Hampden | hampdendeeds.com | hcrodsd@sec.state.ma.us | massrods.com |
| Hampshire | massrods.com/hampshire | HampshireReg@sec.state.ma.us | massrods.com |
| Middlesex North | lowelldeeds.com | lowelldeeds@comcast.net | Unknown |
| Middlesex South | middlesexsouthregistry.com | middlesexsouth@sec.state.ma.us | massrods.com |
| Nantucket | nantucket-ma.gov/234/Registry-of-Deeds | jen.ferreira@sec.state.ma.us | Unknown |
| Norfolk | norfolkdeeds.org | registerodonnell@norfolkdeeds.org | ALIS |
| Plymouth | plymouthdeeds.org | buckley@plymouthdeeds.org | Unknown |
| Suffolk | suffolkdeeds.com → massrods.com/suffolk | Suffolk.Deeds@sec.state.ma.us | massrods.com |
| Worcester North | fitchburgdeeds.com | fitchreg@sec.state.ma.us | Unknown |
| Worcester | worcesterdeeds.com | Worcester.Deeds@sec.state.ma.us | Unknown |

---

## Data Model

Each deed index record (the metadata, not the document image) typically contains:

| Field | Notes |
|---|---|
| `district` | Registry district name |
| `doc_type` | Deed, Mortgage, Lis Pendens, Assignment, Release, Affordable Housing Restriction, etc. |
| `grantor` | Seller / party granting the interest |
| `grantee` | Buyer / party receiving the interest |
| `address` | Street address (not always present; parcel address) |
| `city` / `town` | Municipality within the district |
| `consideration` | Sale price — often $0 or nominal; MA does not require disclosure |
| `date_recorded` | Date the document was filed at the registry |
| `book` | Registry book number |
| `page` | Registry page number |
| `doc_number` | Some districts use a sequential document number instead of book/page |
| `scraped_at` | Timestamp of when we collected this record |

Document images (the actual PDFs) are secondary — the index records above are
sufficient for analytical cross-referencing. Images are sometimes paywalled.

### Two Land Record Systems
Every district maintains two separate indexes — they must be searched separately:
- **Recorded Land** (~95% of all properties): Standard deeds, mortgages, liens
- **Registered Land** (Land Court): Properties with title abstracts/disputes; separate index

Start with Recorded Land only.

### High-Value Document Types (capture these first)
1. **Deed** — property transfer; most common; contains grantor, grantee, consideration
2. **Lis Pendens** — foreclosure notice; housing stress indicator
3. **Affordable Housing Restriction** — deed restriction accompanying LIHTC/40B projects;
   directly connects to EOHLC programs
4. **Order of Taking** — eminent domain; government acquiring private land

---

## Access Strategy

### Option A: Playwright headless browser (massrods.com)
massrods.com requires a real browser session. Playwright (Python) can launch a headless
Chromium instance, navigate to the search page, fill the form, and parse results.

**Pros:** Works without any agreement; mirrors what a human does in a browser
**Cons:** Slower and heavier than `requests`; fragile if the site changes; massrods.com
robots.txt is restrictive (though the search pages are not explicitly disallowed)
**Courtesy rate:** 5–10 seconds between searches minimum
**Dependency to add:** `playwright` (Python package + `playwright install chromium`)

### Option B: Formal data agreement (preferred for production)
The Secretary of State's office operates massrods.com. Because these are public records
by Massachusetts statute (MGL c.36), they have an interest in broad access. A written
request for a data feed or bulk export may be granted — other states provide this.

**Pros:** Clean, stable, potentially bulk data rather than page-by-page scraping
**Cons:** Takes time; no guarantee of response; may involve fees
**Contact:** The SoS Records Division at cis@sec.state.ma.us or the individual district
registers (emails in the table above)

### Option C: ALIS scraping (Norfolk first, plain requests)
Norfolk's ALIS system (`norfolkresearch.org/ALIS/WW400R.HTM`) has a permissive robots.txt
and is a plain server-rendered form. This is the most immediately buildable path.

**Pros:** Standard `requests` + BeautifulSoup should work; robots.txt is permissive
**Cons:** Only covers Norfolk and a few other ALIS districts; smaller total coverage
**Recommended pilot district:** Norfolk (covers Quincy, Braintree, Dedham, Needham,
Wellesley, Wrentham — suburban Boston, high housing activity)

### Recommended sequence
1. **Start with Option C** — build `deeds_scraper.py` against Norfolk/ALIS; validate
   data model and pipeline without browser automation complexity
2. **Explore Option B in parallel** — send a data access inquiry to the SoS office;
   costs nothing and may unlock massrods.com bulk access cleanly
3. **Add Option A** only if Option B produces no result after 4–6 weeks

---

## Phase Roadmap

### Phase 0: Norfolk ALIS Pilot (build this first)
**Goal:** Prove out the scraper, data model, and pipeline against one district.

**Tasks:**
1. Recon ALIS form structure: `norfolkresearch.org/ALIS/WW400R.HTM`
   - Fetch the page and inspect form fields, hidden inputs, POST action
   - Submit a test search (e.g., grantor name = "Commonwealth") manually in browser;
     observe the results URL/POST parameters
2. Build `deeds_scraper.py`:
   - Search by date range (e.g., last 30 days) and document type
   - Parse results table into structured rows
   - Respect 5s delay between requests
3. Initialize `data/deeds.db` (SQLite) with `deed_records` table
4. Run pilot: last 90 days of Deed + Lis Pendens + Affordable Housing Restriction filings
   for Norfolk district
5. Validate output: spot-check 10 records against the live site

**Expected output files:**
```
deeds_scraper.py            # scraper (ALIS + eventually massrods)
deeds_init_db.py            # SQLite schema for deeds.db
data/deeds.db               # SQLite: deed_records table
data/deeds.csv              # CSV export
```

### Phase 1: Cross-Reference Layer
**Goal:** Join deed grantors/grantees against existing CDC datasets.

**Joins to build:**
- `grantee` LIKE '%Commonwealth%' OR '%EOHLC%' OR '%Housing Authority%' → flag as
  government transaction
- `grantee` fuzzy-match against `commbuys_mbpo.vendor_name` → did a COMMBUYS vendor
  also acquire property?
- `grantor`/`grantee` against `cthru_spending.department_name` → state agency land activity
- Deed address → MA Legislature sponsor district (requires a town→district lookup table)

**Output:** `data/deed_xref.csv` — cross-referenced records with match flags

### Phase 2: massrods.com Expansion (pending Option B/C decision)
**Goal:** Add Suffolk, Middlesex South, Hampshire, Hampden districts.

If Option B (data agreement) succeeds: adapt scraper to consume bulk feed format.
If Option A (Playwright) required: add `playwright` dependency and headless browser
search session; wrap in same interface as ALIS scraper.

### Phase 3: Site Integration
Add a Deeds page to civicdatacollective.org showing:
- Recent high-value transactions (government grantees, large consideration amounts)
- Foreclosure trends by district (Lis Pendens count over time)
- Affordable Housing Restriction filings (Chapter 40B project completions)

---

## Technical Notes

### Rate Limiting
- Minimum 5-second delay between all requests (same as COMMBUYS standard)
- For Playwright sessions: additional 2–3 second wait after page load before parsing
- Norfolk ALIS appears to be a lightly loaded system — be conservative anyway

### Volume Management
Do NOT try to capture all historical records. Focus on:
- **Rolling window:** Last 90–180 days, updated weekly
- **Filtered document types:** Only the 4 high-value types listed above
- **Government grantee filter:** If the system allows filtering by grantor/grantee,
  focus on transactions involving public entities

A full historical pull for even one district would be millions of records and take weeks.

### Consideration Amount Caveat
Massachusetts does not require sale price disclosure on deeds. Many deeds will show
$0, $1, or "nominal consideration." Do not treat the consideration field as a reliable
sale price. It's useful when present but missing in a significant fraction of records.

### Name Matching Complexity
Government entities appear under many names in deed records:
- "Commonwealth of Massachusetts"
- "Executive Office of Housing and Livable Communities"
- "Massachusetts Housing Finance Agency" (MassHousing)
- "[Town Name] Housing Authority"
- "Affordable Housing Trust Fund"
- Developer LLCs funded by state programs (no obvious flag)

The cross-reference layer will need a curated list of known entity name patterns,
plus fuzzy matching for variations.

### Playwright Setup (if needed for Phase 2)
```bash
pip install playwright
playwright install chromium
```

Basic pattern for massrods.com:
```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto("https://massrods.com/middlesex-south/services/document-search2/")
    # fill form fields, submit, parse results table
    browser.close()
```

---

## Starting Prompt for Next Session

When resuming this work, paste the following to Claude:

> I want to start building the Registry of Deeds scraper for Civic Data Collective.
> The plan is in `docs/DEEDS_PLAN.md`. Start with Phase 0: recon the Norfolk ALIS form
> at `norfolkresearch.org/ALIS/WW400R.HTM`, then build `deeds_scraper.py` targeting
> that system. Use the existing code patterns from `commbuys_scraper.py` and
> `maleg_scraper.py` as reference for style, error handling, and rate limiting.

---

## Open Questions

- [ ] Does norfolkresearch.org allow date-range searches, or only name/book-page searches?
      (If only name search, a targeted government-entity scrape is easy; bulk date-range
      scrape may not be possible without knowing names in advance)
- [ ] What document types are available in the ALIS dropdown? Are "Affordable Housing
      Restriction" and "Lis Pendens" separately selectable?
- [ ] Does the SoS office provide bulk data feeds under Chapter 66 public records requests?
      Worth a quick email before investing in scraping infrastructure.
- [ ] Should deeds data go into `commbuys.db` (a new table) or a separate `deeds.db`?
      Recommend separate, consistent with the `maleg.db` precedent.
- [ ] Nantucket uses `nantucket-ma.gov` — likely a completely different system.
      Low priority given small volume.
