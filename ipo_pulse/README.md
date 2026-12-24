# IPO Pulse — Live Indian IPO Board & Listing Estimator

Personal, local-first dashboard for tracking live Indian IPO demand, ranking allocations by Expected ₹ Value, locking immutable pre-listing forecasts, parsing SEBI RHP cover pages, validating listing-range estimates with strict **Walk-Forward** backtesting, and calculating SEBI category allotment odds.

> **Compliance Notice:** Following SEBI's November 23, 2026 caution and December 16, 2026 formal advisory against publishing or promoting unregulated Grey Market Premium (GMP) quotes, **IPO Pulse never fetches, displays, or scrapes GMP**. All estimates are transparent statistical projections derived from public subscription, issue-structure, and market volatility data. This is not investment advice.

## Features

1. **Live IPO Board** (auto-synced hourly from [The IPO List (`theipolist.in/ipo-data`)](https://theipolist.in/ipo-data))
   - Automatically attaches **Low / Base / High** listing-range estimates to every closed IPO (`bidding_open` safeguard suppresses misleading Day 1/2 partial predictions).
   - Displays Day 2 → Final QIB surge ratios, Nifty 50 / India VIX wait-window moves, SME volatility caveats, and one-click **Parse RHP** button.
2. **Planner & Forward Log**
   - **Capital-Allocation Planner:** Ranks active IPOs by **Expected ₹ Value** (`Est. P&L per allotment × Allotment probability`) for Retail (`1 lot`) or sNII (`₹2L+`) across `1–50` PANs.
   - **Locked Forward Track Record:** Persists immutable pre-listing forecasts (`forecast_snapshots`, `INSERT OR IGNORE`) once per closed IPO and scores them automatically once listed.
3. **Estimate vs Actual & Backtest**
   - Default validation mode: **Strict Walk-Forward** (`listing_date` strictly past → future, zero leakage), with `LOOCV` toggle.
   - Huber-robust (`delta=0.20`) recency-weighted (`180d` half-life) **log-return Ridge Regression** suite across 5 tiers (`total_curved_vix` default, `total_1f`, `qib_1f`, `demand_3f`, `full_5f`).
   - Compares against naive median and always-positive baselines, with **MAE Skill %**, **Spearman ρ**, per-demand-bucket calibration, paired SVG bar chart, scatter plot, and sortable diff tables.
4. **Custom Estimator & All IPOs Table**
   - Interactive what-if simulator with factor contributions, nearest historical comparables, single-lot P&L, and optional overlays (including `anchor_quality` & `anchor_notes` persisted in Add/Edit).
   - Full searchable/sortable SQLite CRUD table with CSV import/export (`sample_import_template.csv`).
5. **Allotment Odds & Alerts**
   - Approximate lottery probabilities for **Retail**, **sNII (₹2L–₹10L)**, and **bNII (>₹10L)** across multiple PANs.
   - Active milestone alerts strip (closing today, listing today, strong bidding, VIX spike) + optional Windows Toast script (`check_alerts.ps1`).
6. **Safe SEBI RHP / Abridged Prospectus Parser (`rhp_parser.py`)**
   - Conservative cover-page extractor handling direct `.pdf`, `sebi.gov.in/*.html` wrappers, and `.zip` archives (25 MB cap, pages 1–3 only). Returns `None` + warnings rather than guessing missing fields.

## Quick Start (Windows PowerShell)

```powershell
# From the repository root
python -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\ipo_pulse\run.ps1
```

Open `http://127.0.0.1:8000` in your browser. Interactive API docs are at `http://127.0.0.1:8000/docs`.

## Checking Alerts & Running Tests

```powershell
# Console alerts (add -Toast for Windows notification)
.\ipo_pulse\check_alerts.ps1
.\ipo_pulse\check_alerts.ps1 -Toast

# Unit + API tests (12 tests, offline/mocked)
.\.venv\Scripts\python.exe -m pytest -v
```

## Optional Authorized API Integration

To pull IPOs from a licensed JSON API returning a list (or `{"data": [...]}`) matching `sample_import_template.csv`:

```powershell
$env:IPO_PULSE_API_URL = "https://your-licensed-provider.example/v1/ipos"
$env:IPO_PULSE_API_KEY = "your-api-key"
.\ipo_pulse\run.ps1
```

Then call `POST /api/sync/external`.

## Attribution & Disclaimer

Live IPO facts are credited to **[The IPO List (theipolist.in)](https://theipolist.in/ipo-data)**. Market closes (`^NSEI`, `^INDIAVIX`) come from Yahoo Finance v8 public chart JSON. All projections are backward-looking statistical estimates for personal research only.
