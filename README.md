# Amazon.in Organic Rank Tracker by PIN Code

An automated browser-based rank tracker built with Python and Playwright that measures **pure organic search rankings** on `amazon.in` per keyword and 6-digit Indian PIN code, without logging into any Amazon account and without counting sponsored placements.

---

## Features

- **Real shopper browser workflow**: Opens `amazon.in` in Chromium (unauthenticated), changes delivery location via the **Deliver to** popover, confirms the header location matches the PIN, and types each keyword into the search bar.
- **Location isolation**: Launches a fresh Playwright browser context (`browser.new_context()`) per PIN code so cookies and location state never leak across cities.
- **ASIN extraction & brand verification**: Supports long Amazon URLs with tracking parameters as well as `amzn.in` short links. Verifies the brand shown on the product page matches `brand` in `inputs.json` and stops with a clear error if they differ.
- **Pure organic ranking**: Scopes to standard results inside `div.s-main-slot`, strips sponsored placements, carousels, and ad banners, and counts organic rank continuously across pages.
- **Variant detection**: Extracts sibling variant ASINs from the product page and logs a note in `Notes` if another size/pack of the same listing appears organically.
- **Resilient logging & append-only Google Sheets sync**: Saves every search immediately to `test_results.json` and appends one row per keyword per PIN code to the `Results` tab in Google Sheets—including `Blocked` (CAPTCHA) or `Error` rows so there are never silent gaps.
- **Screenshot evidence**: Captures PNG screenshots locally under `screenshots/` and optionally uploads them to Google Drive with shareable view links.

---

## Project Structure

```text
amazon-organic-rank-tracker/
├── main.py                               # CLI entry point
├── tracker/
│   ├── __init__.py
│   ├── config.py                         # Input loading & validation
│   ├── amazon_client.py                  # ASIN/brand checks, PIN switching, ranking logic
│   ├── google_sync.py                    # Google Sheets (append-only) & Drive upload
│   └── storage.py                        # IST timestamps, checkpointing, Sheet row formatting
├── tests/
│   └── test_tracker.py                   # Unit tests for URL parsing, ranking, config & IST schema
├── inputs.json                           # Non-coder editable run configuration
├── inputs.example.json                   # Safe template configuration
├── credentials.example.json              # Service account template (for Google Sheets)
├── drive_oauth_credentials.example.json  # OAuth desktop client template (for Google Drive)
├── requirements.txt
└── .gitignore
```

---

## Setup Instructions

### 1. Install Python dependencies & Playwright browser

Python 3.11+ is recommended.

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
playwright install chromium
```

### 2. Configure Google Sheets (Service Account)

1. Create a Google Cloud project and enable the **Google Sheets API** (and **Google Drive API** if uploading screenshots).
2. Create a Service Account, download its JSON key, and save it in the project root as `credentials.json` (see `credentials.example.json`).
3. Share your target Google Sheet as **Editor** with the service account's `client_email`.
4. Put the Google Sheet ID in `inputs.json` under `"spreadsheet_id"`.

### 3. Configure Google Drive screenshot uploads (Optional, OAuth 2.0)

Service accounts do not have personal My Drive storage quota, so screenshot uploads use a standard Google OAuth 2.0 Desktop client:

1. In Google Cloud Console, create an **OAuth 2.0 Client ID (Desktop app)** and download it as `drive_oauth_credentials.json` (see `drive_oauth_credentials.example.json`).
2. Put your target Drive folder ID in `inputs.json` under `"drive_folder_id"`.
3. On the first run, a browser window opens once to authorize Drive access and saves `drive_token.json` locally.

> To run locally without Google Sheets or Drive (saving to `test_results.json` and `screenshots/` only), set `"enable_sheets_sync": false` and `"enable_drive_upload": false` in `inputs.json` or pass `--no-sheets --no-drive`.

---

## Changing Inputs (No Coding Required)

Edit `inputs.json` in any text editor:

```json
{
  "product_url": "https://www.amazon.in/gp/product/B0HFG8XJZM?th=1",
  "brand": "SOLARSQUARE",
  "keywords": [
    "Solar Panel",
    "Solar Panel 1 KW for Home",
    "Solar Pannel"
  ],
  "pin_codes": [
    {"city": "Meerut", "pin": "250001"},
    {"city": "Haridwar", "pin": "249401"},
    {"city": "New Delhi", "pin": "110001"},
    {"city": "Mumbai", "pin": "400001"},
    {"city": "Bengaluru", "pin": "560001"}
  ],
  "pages_to_scan": 3,
  "search_delay_seconds": 2.5,
  "tracking_mode": "fresh",
  "headless": false,
  "spreadsheet_id": "YOUR_GOOGLE_SHEET_ID",
  "worksheet_name": "Results",
  "drive_folder_id": "YOUR_GOOGLE_DRIVE_FOLDER_ID",
  "enable_sheets_sync": true,
  "enable_drive_upload": true
}
```

- **Product link (`product_url`)**: Paste any full `amazon.in` link or `amzn.in` short link.
- **Brand (`brand`)**: Must match the brand shown on the product page (e.g. `SOLARSQUARE`).
- **Keywords (`keywords`)**: Add or remove strings in the list.
- **PIN codes (`pin_codes`)**: Add/remove 6-digit Indian PIN codes either as `{"city": "Meerut", "pin": "250001"}` or simple strings like `"250001"`.
- **Pages (`pages_to_scan`)**: Defaults to `3`.

---

## Running the Tracker & Tests

Run the tracker:
```bash
python main.py
```

Useful CLI options:
- `python main.py --mode resume` — Resume an interrupted run without re-running completed `(PIN, keyword)` pairs from `test_results.json`.
- `python main.py --no-sheets --no-drive` — Run locally without Google credentials.
- `python main.py --non-interactive` — Exit automatically when finished (for scheduled runs).

Run the unit test suite:
```bash
python -m unittest discover -s tests -v
```

---

## Google Sheet Output Schema (`Results` tab)

Rows are **only ever appended** in the exact 15-column order below:

| Column | Format |
| :--- | :--- |
| `Run date` | `YYYY-MM-DD` (IST) |
| `Run time` | `HH:MM` (IST) |
| `Keyword` | Exact keyword searched |
| `Pin code` | 6-digit Indian PIN |
| `Location shown by Amazon` | Header text read after setting PIN |
| `Brand` | Expected brand from config |
| `ASIN` | 10-character ASIN extracted from link |
| `Product title` | Title read from the product page |
| `Organic rank` | Continuous organic rank (blank if not found) |
| `Page` | Page number where found (blank if not found) |
| `Organic position on page` | Organic rank within that page |
| `Organic results scanned` | Total organic results scanned for the keyword |
| `Status` | `Found`, `Not in top 3 pages`, `Blocked`, or `Error` |
| `Screenshot` | Google Drive link (or local path if offline) |
| `Notes` | Variant matches, CAPTCHA, or error diagnostics |

---

## Engineering Note: Sponsored Detection, Debugging & Scaling

### 1. Separating Sponsored vs. Organic Results (and Handling Layout Changes)
To avoid counting ads or carousels, extraction is scoped strictly to visible `div.s-main-slot [data-component-type="s-search-result"]` elements while explicitly filtering out anything inside carousels (`.a-carousel-container`, `[data-component-type="s-carousel"]`) or top/video ad slots (`.s-shopping-ad`, `.sbv-ad`). Each remaining card is flagged as **sponsored** if any of five independent signals match:
1. The container carries Amazon's `.AdHolder` CSS class.
2. Known sponsored badge selectors exist (`.puis-sponsored-label-text`, `.s-sponsored-label-text`, `.s-sponsored-info-icon`, `[data-component-type="s-sponsored-label"]`).
3. An element inside the card has `aria-label` containing `"Sponsored"`.
4. Any anchor link routes through Amazon's sponsored click tracker (`a[href*="/sspa/click"]`).
5. Any visible line of card text equals `"Sponsored"` or `"Sponsored ad"`.

**When Amazon changes labels or layout:** Relying on both structural signals (`/sspa/click` URLs and `.AdHolder`) and text/ARIA signals prevents a single CSS class rename from breaking organic counts. If Amazon introduces a new ad wrapper or localizes the label, I would: (a) keep all DOM selectors isolated in `extract_search_cards()`, (b) add an automated sanity check alerting if `sponsored_skipped == 0` across a full page of competitive keywords (a strong indicator of selector drift), and (c) update the selector list in one place and verify against a saved HTML snapshot in unit tests.

### 2. What Broke While Building & How It Was Fixed
- **Google Drive Service Account quota error:** Uploading screenshots via the Google Sheets service account failed because personal Google Drive folders do not grant storage quota to service accounts. **Fix:** Split authentication—kept the Service Account for Google Sheets (`credentials.json`) and added an OAuth 2.0 user flow (`drive_oauth_credentials.json`) for Drive screenshot uploads, with graceful fallback to local screenshots if Drive is offline.
- **Amazon PIN confirmation race conditions:** Clicking Update in the `"Deliver to"` modal does not always refresh the header immediately; some PINs trigger a secondary `#GLUXConfirmClose` modal or silent validation error. **Fix:** Added a polling loop checking `#glow-ingress-line2` for the 6-digit PIN, handling `#GLUXConfirmClose`, capturing dialog error selectors, and verifying input value before submitting.
- **Stale pagination DOM:** Clicking Next occasionally resolved `domcontentloaded` before the new search cards rendered. **Fix:** Added an ASIN-signature check (`visited_signatures` + `wait_for_function`) comparing the first 10 ASINs before advancing `page_number`.

### 3. Scaling Daily to 50 Keywords × 20 PIN Codes (1,000 Searches/Day)
- **Distributed Queue & Parallelism:** Split the 20 PIN codes into independent jobs on a task queue (e.g., Cloud Tasks / Celery + Redis) running in containerized headless Chromium workers, keeping **one browser session per PIN code** so location state stays isolated while processing PINs concurrently.
- **Anti-Bot & Proxy Hygiene:** Route each PIN worker through regional Indian residential proxies with randomized pacing (`3–6s` jitter) and automatic exponential backoff/cooldown if `Blocked` rate exceeds ~5%.
- **Storage & Observability:** Write raw daily runs to PostgreSQL/BigQuery for fast trend queries and anomaly alerts (rank drops, selector drift, CAPTCHA spikes), while pushing a clean daily summary view to Google Sheets for stakeholders.
