"""Historical & live Nifty 50 / India VIX fetcher using public Yahoo Finance chart JSON.

No API key, no anti-bot/WAF bypass. Stores daily closes in SQLite `market_daily` table
so the estimator works offline after syncing. Uses strict pre-listing cutoffs (`< listing_date`)
for historical IPOs so backtests have zero lookahead bias.
"""

from __future__ import annotations

import bisect
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

IST = timezone(timedelta(hours=5, minutes=30))
YAHOO_CHART_BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
SYMBOLS = {
    "NIFTY50": "^NSEI",
    "INDIAVIX": "^INDIAVIX",
}
HEADERS = {"User-Agent": "IPO-Pulse/1.0 (+personal-local-dashboard)"}


def fetch_yahoo_daily_closes(yahoo_symbol: str, range_str: str = "4y") -> list[tuple[str, float]]:
    """Return sorted list of (YYYY-MM-DD in IST, close_price)."""
    quoted = requests.utils.quote(yahoo_symbol, safe="")
    url = f"{YAHOO_CHART_BASE}/{quoted}?range={range_str}&interval=1d"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    result = resp.json()["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    closes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close") or []

    by_date: dict[str, float] = {}
    for ts, close in zip(timestamps, closes):
        if close is None:
            continue
        day = datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d")
        by_date[day] = float(close)
    return sorted(by_date.items())


def fetch_all_indices(range_str: str = "4y") -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for key, sym in SYMBOLS.items():
        out[key] = fetch_yahoo_daily_closes(sym, range_str=range_str)
    return out


def _idx_on_or_before(dates: list[str], target: str, strict_before: bool = False) -> int:
    pos = bisect.bisect_left(dates, target) if strict_before else bisect.bisect_right(dates, target)
    return pos - 1


def compute_wait_window_features(
    rows: list[dict[str, Any]],
    nifty_series: list[tuple[str, float]],
    vix_series: list[tuple[str, float]],
) -> dict[int, dict[str, float | None]]:
    """Compute strictly no-lookahead Nifty/VIX wait-window metrics keyed by IPO `id`.

    - Listed IPOs: close_date -> last trading day STRICTLY BEFORE listing_date.
    - Closed IPOs awaiting listing: close_date -> latest available live trading close.
    - Open / Upcoming: None (not yet in wait window).
    """
    n_dates = [d for d, _ in nifty_series]
    n_vals = [v for _, v in nifty_series]
    v_dates = [d for d, _ in vix_series]
    v_vals = [v for _, v in vix_series]

    updates: dict[int, dict[str, float | None]] = {}
    if not n_dates or not v_dates:
        return updates

    for r in rows:
        ipo_id = r.get("id")
        if ipo_id is None:
            continue
        status = (r.get("status") or "").lower()
        cd = (r.get("close_date") or r.get("listing_date") or "")[:10]
        ld = (r.get("listing_date") or "")[:10]
        if not cd or status in {"upcoming", "coming_soon", "open"}:
            continue

        if status == "listed" and ld:
            n_end = _idx_on_or_before(n_dates, ld, strict_before=True)
            v_end = _idx_on_or_before(v_dates, ld, strict_before=True)
        else:
            # Closed & awaiting listing -> use latest live trading close
            n_end = len(n_dates) - 1
            v_end = len(v_dates) - 1

        n_start = _idx_on_or_before(n_dates, cd, strict_before=False)
        v_start = _idx_on_or_before(v_dates, cd, strict_before=False)

        nifty_wait: float | None = None
        if 0 <= n_start <= n_end < len(n_vals) and n_vals[n_start] > 0:
            nifty_wait = round((n_vals[n_end] / n_vals[n_start] - 1.0) * 100.0, 3)

        vix_wait: float | None = None
        if 0 <= v_start <= v_end < len(v_vals):
            vix_wait = round(v_vals[v_end] - v_vals[v_start], 3)

        updates[int(ipo_id)] = {
            "nifty_wait_ret": nifty_wait,
            "vix_wait_chg": vix_wait,
        }

    return updates
