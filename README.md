# IPO Pulse — Live Indian IPO Board & Statistical Listing-Range Estimator

Local-first web application for tracking Indian IPOs, extracting RHP/Abridged Prospectus financials & peer valuation, projecting Day-3 demand from Day 1/2 bidding pace, validating listing-day opening estimates with **strict Walk-Forward backtesting**, ranking allocations by Expected ₹ Value, and calculating SEBI category allotment odds.

> **Compliance Notice:** Following SEBI's November 23, 2026 caution and December 16, 2026 formal advisory barring regulated entities from publishing or promoting unregulated Grey Market Premium (GMP) quotes, **IPO Pulse never scrapes, fetches, or displays GMP**. All projections are transparent statistical model estimates derived from public subscription, issue-structure, prospectus fundamentals, and market volatility data. For personal research only — not investment advice.

---

## Key Features

1. **Live Auto-Synced IPO Board (`Upcoming → Open → Listed → Closed`)**
   - Automatically syncs published Indian IPO data hourly from **[The IPO List (`theipolist.in/ipo-data`)](https://theipolist.in/ipo-data)** (zero GMP, zero API keys, zero WAF scraping).
   - **Pre-QIB Research for Upcoming & Open IPOs:**
     - **Upcoming IPOs** receive `pre_open_research` estimates straight from parsed RHP financials & peer P/E comparisons before Day 1 opens.
     - **Open IPOs (Day 1 / Day 2)** use Huber-robust **Day 1 / Day 2 → Projected Day-3 Subscription** trajectory models trained on multi-day bidding history instead of treating partial Day-1 bids as final close.
   - Displays Day 2 → Final QIB surge ratios, Nifty 50 / India VIX wait-window moves, SME volatility caveats, and one-click RHP parsing.

2. **Safe SEBI RHP / Abridged Prospectus Extractor ([`ipo_pulse/rhp_parser.py`](ipo_pulse/rhp_parser.py))**
   - Supports direct `.pdf` links, `sebi.gov.in/*.html` wrappers, and NSE/BSE `.zip` archives (prefers `RHP*.pdf` over `GID*.pdf`, capped at 25 MB).
   - Extracts cover-page **Issue Size, Fresh Issue, OFS, Price Band** (including `[●]` rupee placeholders via share count × upper price band) plus **Restated Financials / KPIs** (FY24 & FY26 Revenue, PAT, 2-year CAGRs, Basic EPS, RoNW %, NAV) and **Listed Peer P/E** (`Basis for Issue/Offer Price`).
   - Computes a capped, explainable **`valuation_edge` (`-10..+10` pp)** and **`research_summary`**, leaving missing metrics unset rather than guessing.

3. **Huber-Robust Multi-Tier Estimator & Strict Walk-Forward Validation ([`ipo_pulse/estimator.py`](ipo_pulse/estimator.py))**
   - Pure-NumPy standardized Ridge Regression predicting log-return `log1p(listing_gain_pct / 100)` with **180-day exponential recency decay** and **IRLS Huber loss (`delta=0.20`)**.
   - Model tiers include `total_curved_vix` (`log1p(total_sub)`, `log1p(total_sub)²`, `vix_wait_chg` — primary), `total_1f`, `qib_1f`, `demand_3f`, and `full_5f`.
   - Default **`walk_forward`** evaluation fits strictly on past `listing_date < target_date` (zero future leakage), with `loocv` toggle, naive-median baseline comparison, **MAE Skill %**, **Spearman ρ**, per-demand-bucket calibration, and paired SVG charts.

4. **Capital-Allocation Planner, Forward Track Record & Alerts**
   - **Expected Value Planner:** Ranks active IPOs by `Est. P&L per allotment × Allotment probability` for Retail (`1 lot`) or sNII (`₹2L+`) across `1–50` PANs.
   - **Locked Forward Track Record:** Persists immutable pre-listing forecasts once per closed IPO (`forecast_snapshots`) and scores them automatically after listing.
   - **Milestone Alerts & Odds Calculator:** Flags Day-3 close, listing today, strong bidding, and India VIX spikes (`GET /api/alerts` + optional [`check_alerts.ps1`](ipo_pulse/check_alerts.ps1)), alongside multi-PAN SEBI lottery probability math.

---

## Project Structure

```text
├── README.md                         # Project documentation (this file)
├── requirements.txt                  # Python dependencies
├── .gitignore
└── ipo_pulse/
    ├── __init__.py
    ├── config.py                     # Paths, env vars, live feed & SEBI compliance notice
    ├── seed_data.py                  # Verified historical Indian mainboard IPO seed rows
    ├── schemas.py                    # Pydantic v2 request/response schemas
    ├── db.py                         # SQLite WAL storage, migrations, forecast & bid snapshots
    ├── market_data.py                # Yahoo Finance v8 (^NSEI, ^INDIAVIX) zero-lookahead features
    ├── rhp_parser.py                 # SEBI RHP/Abridged Prospectus cover-page & KPI extractor
    ├── estimator.py                  # Ridge/Huber estimator, Walk-Forward/LOOCV, EV planner, alerts
    ├── data_sources.py               # TheIpoListSource, AuthorizedRestApiSource stub, CSV I/O
    ├── app.py                        # FastAPI server (/api/* + static dashboard)
    ├── run.ps1                       # Windows PowerShell launcher
    ├── check_alerts.ps1              # Optional Windows Toast / console alert checker
    ├── sample_import_template.csv    # Bulk CSV import template
    ├── README.md                     # App-specific usage notes
    ├── static/                       # Vanilla HTML/CSS/ES module 7-tab accessible UI
    └── tests/
        └── test_app.py               # 13 offline/mocked unit & API tests
```

---

## Quick Start

### Windows (PowerShell)

```powershell
python -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\ipo_pulse\run.ps1
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn ipo_pulse.app:app --host 127.0.0.1 --port 8000 --reload
```

Open **`http://127.0.0.1:8000`** in your browser (interactive Swagger API docs at **`http://127.0.0.1:8000/docs`**).

### Optional Environment Variables

- `IPO_PULSE_DB_PATH` — Custom SQLite database path (default: `ipo_pulse/data/ipo_pulse.db`).
- `IPO_PULSE_AUTO_SYNC` — Set `0` to disable hourly background live sync (default: `1`).
- `IPO_PULSE_API_URL` / `IPO_PULSE_API_KEY` — Connect an authorized third-party JSON feed via `POST /api/sync/external`.

---

## Testing

```powershell
.\.venv\Scripts\python.exe -m pytest -v
node --check .\ipo_pulse\static\app.js
```

All `13` tests run offline using isolated temporary SQLite databases and mocked network responses.

---

## Key API Endpoints

- `GET /api/health` — Server status, IPO counts, active alerts, market snapshot, sync status
- `GET /api/ipos` — Filtered IPOs (`upcoming → open → listed → closed`) with live statistical estimates
- `POST /api/sync/live` — Trigger manual sync with *The IPO List* & Yahoo Finance market indices
- `POST /api/ipos/{id}/parse-rhp` & `POST /api/rhps/parse-active` — Extract cover-page & RHP KPI/valuation metrics
- `GET /api/accuracy?mode=walk_forward&tier=total_curved_vix` — Out-of-sample Walk-Forward / LOOCV metrics
- `GET /api/allocation?category=retail&applications=1` — Expected-₹-Value ranking
- `GET /api/snapshots/forecasts` & `POST /api/snapshots/lock` — Immutable forward forecast log
- `GET /api/alerts` — Active closing/listing/demand/VIX alerts
- `POST /api/estimate` & `POST /api/allotment` — Interactive estimator and SEBI lottery odds calculators

---

## Attribution & Disclaimer

Live IPO facts are credited to **[The IPO List (theipolist.in)](https://theipolist.in/ipo-data)**. Market index closes (`^NSEI`, `^INDIAVIX`) use Yahoo Finance v8 public chart JSON. This software is provided for personal research and educational analysis only and does not constitute financial or investment advice.
