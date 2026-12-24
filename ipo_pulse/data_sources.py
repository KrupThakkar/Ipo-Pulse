"""Pluggable public/authorized data source adapters & CSV parser.

Default live source: The IPO List (https://theipolist.in/ipo-data) — published Indian
IPO facts only, refreshed hourly, FREE to use with attribution ("The IPO List (theipolist.in)"
and link to each source page). Zero GMP data, zero WAF/anti-bot scraping.
"""

from __future__ import annotations

import csv
import io
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import requests

from .config import (
    EXTERNAL_API_KEY,
    EXTERNAL_API_URL,
    LISTED_DETAIL_BACKFILL_LIMIT,
    THEIPOLIST_ATTRIBUTION,
    THEIPOLIST_DETAIL_BASE,
    THEIPOLIST_FEED_URL,
)
from .schemas import IpoCreate


CSV_COLUMNS = [
    "name",
    "symbol",
    "board",
    "sector",
    "status",
    "open_date",
    "close_date",
    "allotment_date",
    "listing_date",
    "price_band_low",
    "price_band_high",
    "issue_price",
    "lot_size",
    "issue_size_cr",
    "fresh_issue_cr",
    "ofs_cr",
    "qib_sub",
    "nii_sub",
    "rii_sub",
    "total_sub",
    "listing_open_price",
    "listing_gain_pct",
    "source_url",
    "notes",
]

REQUEST_HEADERS = {"User-Agent": "IPO-Pulse/1.0 (+personal-local-dashboard)"}


class IpoDataSource(ABC):
    """Interface for legitimate, authorized IPO data providers."""

    name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if this provider has credentials/configuration."""

    @abstractmethod
    def fetch_ipos(self) -> list[dict[str, Any]]:
        """Return normalized IPO records ready for merge/upsert."""


class TheIpoListSource(IpoDataSource):
    """Public Indian IPO facts adapter for The IPO List (theipolist.in).

    License requirement: credit "The IPO List (theipolist.in)" and link to source pages.
    """

    name = THEIPOLIST_ATTRIBUTION

    def __init__(
        self,
        feed_url: str = THEIPOLIST_FEED_URL,
        detail_base: str = THEIPOLIST_DETAIL_BASE,
        backfill_listed_limit: int = LISTED_DETAIL_BACKFILL_LIMIT,
        include_sse: bool = False,
        max_workers: int = 6,
    ):
        self.feed_url = feed_url
        self.detail_base = detail_base.rstrip("/")
        self.backfill_listed_limit = backfill_listed_limit
        self.include_sse = include_sse
        self.max_workers = max_workers

    def is_configured(self) -> bool:
        return bool(self.feed_url)

    def _fetch_detail(self, slug: str) -> dict[str, Any] | None:
        try:
            resp = requests.get(
                f"{self.detail_base}/{slug}.json",
                headers=REQUEST_HEADERS,
                timeout=12,
            )
            if resp.status_code != 200:
                return None
            return resp.json()
        except Exception:
            return None

    def fetch_ipos(
        self,
        existing_complete_slugs: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch master feed + daily QIB/NII/RII breakdowns for active & recent mainboard IPOs."""
        known_complete = existing_complete_slugs or set()
        resp = requests.get(self.feed_url, headers=REQUEST_HEADERS, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
        raw_items = payload.get("ipos", []) if isinstance(payload, dict) else []
        if not isinstance(raw_items, list):
            raise ValueError("Unexpected payload format from The IPO List feed.")

        # Select active IPOs + recent listed IPOs (excluding SSE charity trusts by default)
        selected: list[dict[str, Any]] = []
        listed_candidates: list[dict[str, Any]] = []
        for item in raw_items:
            board = (item.get("board") or "mainboard").lower()
            if not self.include_sse and board == "sse":
                continue
            status = (item.get("status") or "").lower()
            if status in {"open", "closed", "upcoming"}:
                selected.append(item)
            elif status == "listed" and item.get("listing_gain_percent") is not None:
                if item.get("subscription_times") is not None and board == "mainboard":
                    listed_candidates.append(item)

        # Keep recent mainboard listed IPOs with published subscription & listing gain
        listed_candidates.sort(key=lambda x: x.get("listing_date") or "", reverse=True)
        listed_subset = listed_candidates[: self.backfill_listed_limit]
        selected.extend(listed_subset)

        # Fetch detail JSONs concurrently for active IPOs + un-backfilled listed IPOs
        slugs_to_fetch: list[str] = []
        for item in selected:
            slug = item.get("slug")
            if not slug:
                continue
            status = (item.get("status") or "").lower()
            if status in {"open", "closed", "upcoming"} or slug not in known_complete:
                slugs_to_fetch.append(slug)

        details_by_slug: dict[str, dict[str, Any]] = {}
        if slugs_to_fetch:
            with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                fut_map = {pool.submit(self._fetch_detail, s): s for s in slugs_to_fetch}
                for fut in as_completed(fut_map):
                    slug = fut_map[fut]
                    det = fut.result()
                    if det:
                        details_by_slug[slug] = det

        normalized: list[dict[str, Any]] = []
        for item in selected:
            slug = (item.get("slug") or "").strip().lower() or None
            detail = details_by_slug.get(slug or "")
            p_low = item.get("price_band_min_inr")
            p_high = item.get("price_band_max_inr")
            issue_price = p_high if p_high not in (None, 0) else (p_low if p_low not in (None, 0) else None)
            listing_gain = item.get("listing_gain_percent")
            listing_open = None
            if listing_gain is not None and issue_price is not None and float(issue_price) > 0:
                listing_open = round(float(issue_price) * (1.0 + float(listing_gain) / 100.0), 2)

            qib_sub = None
            nii_sub = None
            rii_sub = None
            qib_day1 = None
            qib_day2 = None
            nii_day1 = None
            nii_day2 = None
            rii_day1 = None
            rii_day2 = None
            total_day1 = None
            total_day2 = None
            sub_days_count = None
            sub_updated_at = None
            prospectus_url = None
            total_sub = item.get("subscription_times")

            if detail:
                sub_updated_at = detail.get("subscription_last_updated")
                docs = detail.get("documents") or {}
                prospectus_url = docs.get("rhp") or docs.get("prospectus") or docs.get("drhp")
                days = detail.get("subscription_by_day") or []
                if days:
                    sub_days_count = len(days)
                    last = days[-1]
                    if last.get("qib_times") is not None:
                        qib_sub = float(last["qib_times"])
                    if last.get("nii_times") is not None:
                        nii_sub = float(last["nii_times"])
                    if last.get("retail_times") is not None:
                        rii_sub = float(last["retail_times"])
                    if last.get("total_times") is not None:
                        total_sub = float(last["total_times"])
                    d1 = days[0]
                    if d1.get("qib_times") is not None:
                        qib_day1 = float(d1["qib_times"])
                    if d1.get("nii_times") is not None:
                        nii_day1 = float(d1["nii_times"])
                    if d1.get("retail_times") is not None:
                        rii_day1 = float(d1["retail_times"])
                    if d1.get("total_times") is not None:
                        total_day1 = float(d1["total_times"])
                    if len(days) >= 2:
                        d2_idx = -2 if (item.get("status") or "").lower() == "listed" or len(days) >= 3 else -1
                        d2 = days[d2_idx]
                        if d2.get("qib_times") is not None:
                            qib_day2 = float(d2["qib_times"])
                        if d2.get("nii_times") is not None:
                            nii_day2 = float(d2["nii_times"])
                        if d2.get("retail_times") is not None:
                            rii_day2 = float(d2["retail_times"])
                        if d2.get("total_times") is not None:
                            total_day2 = float(d2["total_times"])

            board = (item.get("board") or "mainboard").lower()
            normalized.append({
                "name": item["name"].strip(),
                "symbol": (item.get("symbol") or "").strip().upper() or None,
                "slug": slug,
                "board": board if board in {"mainboard", "sme", "sse"} else "mainboard",
                "sector": "General",
                "status": (item.get("status") or "open").lower(),
                "open_date": item.get("open_date"),
                "close_date": item.get("close_date"),
                "allotment_date": item.get("allotment_date"),
                "listing_date": item.get("listing_date"),
                "price_band_low": float(p_low) if p_low is not None else None,
                "price_band_high": float(p_high) if p_high is not None else None,
                "issue_price": float(issue_price) if issue_price is not None else None,
                "lot_size": int(item["lot_size_shares"]) if item.get("lot_size_shares") else None,
                "issue_size_cr": None,  # Feed does not publish issue size — never fabricate
                "fresh_issue_cr": None,
                "ofs_cr": None,
                "qib_sub": qib_sub,
                "nii_sub": nii_sub,
                "rii_sub": rii_sub,
                "total_sub": float(total_sub) if total_sub is not None else None,
                "qib_day1": qib_day1,
                "qib_day2": qib_day2,
                "nii_day1": nii_day1,
                "rii_day1": rii_day1,
                "total_day1": total_day1,
                "nii_day2": nii_day2,
                "rii_day2": rii_day2,
                "total_day2": total_day2,
                "sub_days_count": sub_days_count,
                "subscription_updated_at": sub_updated_at,
                "listing_open_price": listing_open,
                "listing_gain_pct": float(listing_gain) if listing_gain is not None else None,
                "source_url": item.get("url"),
                "prospectus_url": prospectus_url,
                "notes": "",
                "data_source": self.name,
            })

        return normalized


class AuthorizedRestApiSource(IpoDataSource):
    """Generic REST adapter for a licensed Indian financial data API.

    Configure via environment variables:
      - IPO_PULSE_API_URL: JSON endpoint returning a list of IPO objects (or {"data": [...]})
      - IPO_PULSE_API_KEY: Optional Bearer token / API key
    """

    name = "Authorized REST API"

    def __init__(self, api_url: str = EXTERNAL_API_URL, api_key: str = EXTERNAL_API_KEY):
        self.api_url = api_url
        self.api_key = api_key

    def is_configured(self) -> bool:
        return bool(self.api_url)

    def fetch_ipos(self) -> list[dict[str, Any]]:
        if not self.is_configured():
            raise RuntimeError(
                "No external API configured. Set IPO_PULSE_API_URL (and optionally IPO_PULSE_API_KEY), "
                "or use the built-in Live Sync (The IPO List) / CSV import."
            )
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        resp = requests.get(self.api_url, headers=headers, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
        raw_items = payload.get("data", []) if isinstance(payload, dict) else payload
        if not isinstance(raw_items, list):
            raise ValueError("Expected JSON list or {'data': [...]} from external API.")
        normalized: list[dict[str, Any]] = []
        for item in raw_items:
            model = IpoCreate(**{
                **item,
                "data_source": item.get("data_source") or self.name,
            })
            normalized.append(model.model_dump())
        return normalized


def _parse_opt_float(val: str | None) -> float | None:
    if val is None:
        return None
    s = val.strip().replace(",", "").replace("₹", "")
    if not s:
        return None
    return float(s)


def _parse_opt_int(val: str | None) -> int | None:
    f = _parse_opt_float(val)
    return int(round(f)) if f is not None else None


def parse_ipo_csv(csv_text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Parse and validate CSV rows into normalized IPO dicts."""
    text = csv_text.lstrip("\ufeff").strip()
    if not text:
        return [], ["CSV file is empty."]

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], ["CSV header row is missing."]

    required = {"name", "issue_price", "issue_size_cr"}
    headers = {h.strip().lower() for h in reader.fieldnames if h}
    missing = required - headers
    if missing:
        return [], [f"Missing required CSV columns: {', '.join(sorted(missing))}"]

    valid: list[dict[str, Any]] = []
    errors: list[str] = []

    for row_num, raw in enumerate(reader, start=2):
        row = {(k.strip().lower() if k else ""): (v.strip() if v else "") for k, v in raw.items()}
        if not any(row.values()):
            continue
        try:
            payload = {
                "name": row.get("name", ""),
                "symbol": row.get("symbol") or None,
                "board": (row.get("board") or "mainboard").lower(),
                "sector": row.get("sector") or "General",
                "status": (row.get("status") or ("listed" if row.get("listing_open_price") else "open")).lower(),
                "open_date": row.get("open_date") or None,
                "close_date": row.get("close_date") or None,
                "allotment_date": row.get("allotment_date") or None,
                "listing_date": row.get("listing_date") or None,
                "price_band_low": _parse_opt_float(row.get("price_band_low")),
                "price_band_high": _parse_opt_float(row.get("price_band_high")),
                "issue_price": _parse_opt_float(row.get("issue_price")),
                "lot_size": _parse_opt_int(row.get("lot_size")),
                "issue_size_cr": _parse_opt_float(row.get("issue_size_cr")),
                "fresh_issue_cr": _parse_opt_float(row.get("fresh_issue_cr")) or 0.0,
                "ofs_cr": _parse_opt_float(row.get("ofs_cr")) or 0.0,
                "qib_sub": _parse_opt_float(row.get("qib_sub")) or 0.0,
                "nii_sub": _parse_opt_float(row.get("nii_sub")) or 0.0,
                "rii_sub": _parse_opt_float(row.get("rii_sub")) or 0.0,
                "total_sub": _parse_opt_float(row.get("total_sub")) or 0.0,
                "listing_open_price": _parse_opt_float(row.get("listing_open_price")),
                "listing_gain_pct": _parse_opt_float(row.get("listing_gain_pct")),
                "source_url": row.get("source_url") or None,
                "notes": row.get("notes", ""),
                "data_source": row.get("data_source") or "CSV Import",
            }
            validated = IpoCreate(**payload)
            valid.append(validated.model_dump())
        except Exception as exc:
            errors.append(f"Row {row_num} ({row.get('name', '?')}): {exc}")

    return valid, errors


def build_csv_export(records: list[dict[str, Any]]) -> str:
    """Serialize IPO records into CSV text."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for r in records:
        writer.writerow({col: ("" if r.get(col) is None else r.get(col)) for col in CSV_COLUMNS})
    return buf.getvalue()
