# Trading Workspace — Agent Handoff & README

Last updated: `2026-12-23` (`Asia/Kolkata`)
Workspace root: `<repo-root>` (repository root)
OS / Shell: Windows (PowerShell 5.1 — avoid `&&`/`||`, use `;` and check `$LASTEXITCODE`).

This README lets a new agent or developer pick up immediately from where work stopped. For app-specific usage, see [`ipo_pulse/README.md`](ipo_pulse/README.md).

---

## 1. Current State Summary

This workspace covers two user threads:

1. **NautilusTrader in India (Research Complete, Build Not Started)**
   - Repo inspected: `https://github.com/nautechsystems/nautilus_trader` (`develop` branch).
   - **Finding:** No official adapters for Zerodha (Kite Connect), Upstox, Dhan, Angel One, Fyers, or Shoonya (Zerodha RFC `#4757` was closed as `not_planned` on `2026-08-16`). Official adapters are mostly crypto exchanges + Interactive Brokers (`INTERACTIVE_BROKERS`), and IBKR India faces SEBI retail algo/API restrictions (`Error 201` on NSE API orders).
   - **Feasible path:** Works today for Indian backtesting (`INR` currency is built in; cross-venue index option expiry settlement was fixed in PR `#5035`, merged `2026-09-21`) and for personal live trading via an **out-of-tree custom Python / Rust-PyO3 adapter** (`#4694`, `docs/developer_guide/python_adapters.md`).
   - **Gotchas noted:** Open Interest (OI) has no first-class `QuoteTick` field (emit as custom data); single broker spanning NSE/BSE/NFO/BFO/MCX needs `RoutingConfig.venues`; daily OAuth/2FA refresh, static IP, and SEBI algo compliance live in the custom adapter.
   - **Blocker / waiting on user:** Broker choice, target segment (equities / F&O / MCX), and whether to start with backtesting or live adapter.

2. **IPO Pulse v2.3 — Live Auto-Synced Indian IPO Board, Walk-Forward Estimator, RHP Extractor & Allocation Planner (Built & Verified)**
   - Built in response to SEBI's **Nov 23, 2026** caution and **Dec 16, 2026** formal advisory barring regulated entities from publishing/promoting unregulated IPO Grey Market Premium (GMP) data.
   - **Auto-syncs live Indian IPOs hourly** from **[The IPO List (`theipolist.in/ipo-data`)](https://theipolist.in/ipo-data)** — free, published facts only, zero GMP, zero API key, zero WAF scraping. *(License requirement: keep the credit `"The IPO List (theipolist.in)"` and source links visible in UI/footer.)*
   - **Live DB snapshot (`ipo_pulse/data/ipo_pulse.db`):** `258` IPOs (`6 open`, `10 closed`, `2 upcoming`, `240 mainboard listed`: `2024: 22`, `2025: 86`, `2026: 132`), `44` with QIB/NII/RII breakdown, `1,964` `market_daily` bars (`NIFTY50`, `INDIAVIX`), **`10` immutable locked pre-listing forecasts**.
   - **Market Regime Integration ([`ipo_pulse/market_data.py`](ipo_pulse/market_data.py)):** Fetches daily **Nifty 50 (`^NSEI`)** and **India VIX (`^INDIAVIX`)** closes from Yahoo Finance v8 public chart JSON. Wait-window features use **strict pre-listing cutoff (`< listing_date`)** for listed IPOs (zero lookahead) and latest close for closed IPOs awaiting listing.
   - **Multi-tier Huber-robust (`delta=0.20`) recency-weighted (`180d` half-life) log-return Ridge Estimator ([`ipo_pulse/estimator.py`](ipo_pulse/estimator.py)):**
     - Default validation mode: **Strict Walk-Forward (`listing_date` strictly past → future, zero future leakage)**; `LOOCV` also selectable.
     - **`total_curved_vix` (`log_tot`, `log_tot²`, `vix_wait_chg`, default):**
       - **Walk-Forward (`n=214/240`):** MAE **`11.16 pp`** vs `14.10 pp` naive (**Skill `+20.8%`**), Med AE `8.09 pp`, RMSE `15.86 pp`, **R² `0.431`**, **ρ `0.685`**, Mean Bias **`+0.09 pp`**, Dir **`72.9%` vs `68.7%` always-pos**, In-Band **`79.9%`**, avg diff `₹35.22`.
       - **Walk-Forward 2026 (`n=132`):** MAE **`10.89 pp`** vs `15.17 pp` naive (**Skill `+28.2%`**), **ρ `0.727`**, Dir **`73.5%` vs `68.9%`**, In-Band **`81.8%`**, Bias `+2.77 pp`.
       - **Walk-Forward Last 15:** MAE **`5.84 pp`** vs `10.01 pp` naive (**Skill `+41.7%`**), **ρ `0.639`**, In-Band **`93.3%`**, Bias `+1.70 pp`.
       - **LOOCV (`n=240`):** MAE **`12.39 pp`** vs `16.38 pp` naive (**Skill `+24.4%`**), **ρ `0.718`**, Dir **`76.2%` vs `70.0%`**, In-Band **`75.8%`** (2026: MAE `10.70 pp`, Skill `+29.5%`, ρ `0.735`).
     - Beats `total_1f` (Walk-Forward MAE `11.50 pp`, Skill `+18.4%`) and `qib_1f` (`n=30/44`, MAE `12.46 pp`, Skill `+15.8%`).
     - `bidding_open` safeguard suppresses misleading Day 1/2 partial predictions on still-open IPOs (`Final QIB pending`).
   - **New in v2.3:**
     1. **Immutable Forward Forecast Log (`forecast_snapshots`)** — locks closed IPO forecasts automatically once (`INSERT OR IGNORE`, zero hindsight) during startup/sync or via `POST /api/snapshots/lock`, and scores them automatically once listed.
     2. **Bidding History (`subscription_snapshots`)** — records timestamped intraday/daily subscription snapshots for active IPOs (deduplicated per day/values); exposed via `GET /api/ipos/{id}/history`.
     3. **Strict Walk-Forward Validation** (`mode=walk_forward`, default) alongside `mode=loocv` on `/api/model/summary` and `/api/accuracy`.
     4. **Safe SEBI RHP / Abridged Prospectus Extractor & Pre-QIB Research Engine ([`ipo_pulse/rhp_parser.py`](ipo_pulse/rhp_parser.py), [`ipo_pulse/estimator.py`](ipo_pulse/estimator.py))** — extracts cover-page issue size, fresh, OFS, price band, **Restated Financials & KPIs (FY24/FY26 Revenue CAGR, PAT CAGR, Basic EPS, RoNW %, NAV, IPO P/E)**, and **Listed Peer P/E** (`Basis for Issue/Offer Price`) from `.pdf`, `sebi.gov.in/*.html`, or NSE/BSE `.zip` archives. Computes a capped, transparent `valuation_edge` (`[-10..+10]`) + `research_summary` so **Upcoming** IPOs receive `pre_open_research` estimates with zero bids, and fits **Day 1 / Day 2 → Projected Day 3 Demand** trajectory models from historical `subscription_by_day` so **Open** IPOs project final demand before Day-3 QIB lands. Also includes `anchor_quality` (`-10..+10`) and `anchor_notes`.
     5. **Capital-Allocation Planner (Expected ₹ Value)** — ranks active IPOs by `Est. P&L per allotment × Allotment probability` for Retail (`1 lot`) or sNII (`₹2L+`) across `1–50` PANs (`GET /api/allocation`).
     6. **Milestone Alerts + Windows Toast script ([`ipo_pulse/check_alerts.ps1`](ipo_pulse/check_alerts.ps1))** — flags closing today (Day 3), listing today, strong bidding milestones, and India VIX wait-window spikes (`GET /api/alerts`).
   - **7-tab dashboard** at `http://127.0.0.1:8000`: `Live IPO Board`, `Planner & Forward Log`, `Estimate vs Actual`, `Custom Estimator`, `All IPOs Table`, `Backtest`, `Allotment Odds`.

---

## 2. Directory Layout

```text
<repo-root>\
├── .venv\                            # Python 3.12.6 venv (--system-site-packages)
│                                     # Installed: fastapi, uvicorn[standard], pydantic, python-multipart, httpx, pytest, pypdf
│                                     # Inherited: numpy 2.1.1, pandas 3.1.1, requests 2.34.2
├── README.md                         # This handoff guide
└── ipo_pulse\
    ├── __init__.py                   # Version (1.0.0)
    ├── config.py                     # Paths, env vars, THEIPOLIST_FEED_URL, auto-sync interval, SEBI notice
    ├── seed_data.py                  # 26 verified Indian mainboard IPOs (2024–2025) from public filings
    ├── schemas.py                    # Pydantic v2 request/response schemas (incl. anchor_quality/anchor_notes)
    ├── db.py                         # SQLite WAL schema, safe migration, forecast_snapshots, subscription_snapshots
    ├── market_data.py                # Yahoo Finance v8 (^NSEI, ^INDIAVIX) fetcher + zero-lookahead wait-window features
    ├── rhp_parser.py                 # Conservative SEBI RHP / Abridged Prospectus cover-page PDF/HTML/ZIP parser
    ├── estimator.py                  # 5-tier Huber recency-weighted Ridge, Walk-Forward/LOOCV, EV planner, alerts, odds
    ├── data_sources.py               # TheIpoListSource, AuthorizedRestApiSource stub, CSV import/export
    ├── app.py                        # FastAPI server (/api/*, live sync, snapshot locking, RHP parse, static UI)
    ├── run.ps1                       # One-command Windows PowerShell launcher
    ├── check_alerts.ps1              # Optional Windows Toast / console alert checker (poll GET /api/alerts)
    ├── sample_import_template.csv    # CSV schema template for bulk import
    ├── README.md                     # App-focused documentation
    ├── data\
    │   └── ipo_pulse.db              # Live SQLite DB (258 IPOs, 1,964 market bars, 10 locked forecasts)
    ├── static\
    │   ├── index.html                # 7-tab dashboard + alerts strip + native <dialog> modals
    │   ├── styles.css                # light-dark() tokens, forced-colors safe, sticky/responsive @container tables
    │   └── app.js                    # ES module frontend (SVG charts, EV planner, Forward Log, RHP button, sorting)
    └── tests\
        └── test_app.py               # 12 pytest tests covering v2 + v2.3 features end-to-end (offline/mocked)
```

---

## 3. Commands to Resume Quickly

Run from the repository root:

```powershell
# Start the dashboard server (reloads on code edits)
.\ipo_pulse\run.ps1

# Check alerts (add -Toast for Windows notification; schedulable via Task Scheduler)
.\ipo_pulse\check_alerts.ps1
.\ipo_pulse\check_alerts.ps1 -Toast

# Run unit + API tests
.\.venv\Scripts\python.exe -m pytest -v

# Check JS syntax
node --check .\ipo_pulse\static\app.js

# Quick live checks (when server is running)
Invoke-RestMethod http://127.0.0.1:8000/api/health
Invoke-RestMethod "http://127.0.0.1:8000/api/accuracy?tier=total_curved_vix&mode=walk_forward"
Invoke-RestMethod "http://127.0.0.1:8000/api/allocation?category=retail&applications=1"
Invoke-RestMethod http://127.0.0.1:8000/api/snapshots/forecasts
```

---

## 4. Verification Completed (`2026-12-23`, v2.3)

- `node --check .\ipo_pulse\static\app.js`: **OK**
- `pytest -v`: **12 passed** (includes strict Walk-Forward no-future-leakage check, `forecast_snapshots` immutability, `subscription_snapshots` dedup, `rhp_parser` million & `[●]` placeholder patterns, EV allocation ranking, alerts, mocked RHP endpoint, live-sync merge, market wait-window no-lookahead).
- Live HTTP smoke checks on `http://127.0.0.1:8000`: `/`, `/static/styles.css`, `/static/app.js` (`200 OK`), `/api/health`, `/api/snapshots/lock`, `/api/snapshots/forecasts` (`10` closed IPOs locked), `/api/accuracy` (`walk_forward` vs `loocv`), `/api/allocation` (`retail` & `snii`), `/api/alerts`, and `.\ipo_pulse\check_alerts.ps1` all succeeded.
- Live **RHP batch extraction (`POST /api/rhps/parse-active?reparse=true`)**: **16 / 17** active IPOs with linked prospectus URLs parsed cleanly (**14** with exact Fresh/OFS splits, including `Anjali LabTech` `₹1,100 Cr` [`925/175`], `Svatantra Microfin` `₹2,115 Cr` [`1365/750`], `Carlsberg India` `₹3,672.8 Cr` [`0/3672.8` OFS], `Transline Technologies` `₹429.07 Cr` [`0/429.07` OFS], `APPL Containers` `₹306.72 Cr` [`100.74/205.98`], `Ujin Pharma` `₹293.02 Cr` [`181.6/111.42`], `Supreet Chemicals` `₹400 Cr` [`400/0`], `Harit Industries` `₹70 Cr` [`70/0`]); only `NDR InvIT Trust` exceeded the 25 MB download cap (`Sagar Defence Engineering` has no prospectus URL yet).
- Live EV ranking example (Retail, 1 PAN): `Carlsberg India` ranked #1 (`+₹384.78` EV, `+2.59%` EV/cap) ahead of `Anjali LabTech` (`+₹155.06`, `+1.07%`) because `12.76%` allotment odds beat `3.97%` despite a lower est. gain (`+20.28%` vs `+26.85%`).

---

## 5. What Is Pending / Not Done Yet

1. **Visual browser UI verification:** Chrome remote debugging (`DevToolsActivePort`) was unavailable; once enabled at `chrome://inspect/#remote-debugging`, visually inspect all 7 tabs, light/dark toggle, charts, sorting, narrow-screen card stacking, and `<dialog>` modals.
2. **Forward track record accumulation:** 10 closed forecasts are locked as of `2026-12-23`; check `Planner & Forward Log` after they list (`2026-12-23`–`2026-12-31`) to track true out-of-time MAE/in-band rate.
3. **Optional Windows Task Scheduler job:** Schedule `.\ipo_pulse\check_alerts.ps1 -Toast` hourly during market hours (10:00–16:00 IST) if desired.
4. **RHP parser Fresh/OFS coverage:** Can expand regex patterns for additional SME/NSE `.zip` cover-page layouts as encountered.
5. **NautilusTrader Indian broker adapter (separate track):** Waiting on user to specify broker (Zerodha / Dhan / Upstox / Fyers / Angel One), segment (equities / F&O / MCX), and priority (backtest vs live adapter).

---

## 6. Constraints & Guardrails

- **No GMP:** Never scrape, fetch, fabricate, display, or promote unregulated Grey Market Premium quotes.
- **No anti-bot / WAF bypass:** Never bypass Cloudflare/Akamai/CAPTCHA protections on NSE/BSE sites.
- **No fabricated financial data:** Keep estimates labeled as statistical model estimates and keep `"The IPO List (theipolist.in)"` credit + links visible.
- **Keep `.venv` & localhost defaults:** Reuse `.venv` and bind `uvicorn` to `127.0.0.1:8000`.
- **Modern Web / Security:** Semantic HTML, native `<dialog>`, `:user-invalid` + ARIA sync, `light-dark()` tokens, no inline event handlers, safe DOM (`textContent` / `createElement`).
