"""Application configuration and constants."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STATIC_DIR = BASE_DIR / "static"
DB_PATH = Path(os.environ.get("IPO_PULSE_DB_PATH", str(DATA_DIR / "ipo_pulse.db")))

# Default live public Indian IPO feed (published facts only, NO GMP, refreshed hourly)
THEIPOLIST_FEED_URL = os.environ.get(
    "IPO_PULSE_THEIPOLIST_URL", "https://theipolist.in/data/ipos.json"
).strip()
THEIPOLIST_DETAIL_BASE = "https://theipolist.in/data/ipos"
THEIPOLIST_SITE_URL = "https://theipolist.in/ipo-data"
THEIPOLIST_ATTRIBUTION = "The IPO List (theipolist.in)"

# Background auto-sync settings (set IPO_PULSE_AUTO_SYNC=0 in tests/offline mode)
AUTO_SYNC_ENABLED = os.environ.get("IPO_PULSE_AUTO_SYNC", "1").strip() not in {"0", "false", "no"}
SYNC_INTERVAL_MINUTES = max(15, int(os.environ.get("IPO_PULSE_SYNC_MINUTES", "60")))
LISTED_DETAIL_BACKFILL_LIMIT = max(10, int(os.environ.get("IPO_PULSE_BACKFILL_LIMIT", "250")))

# Optional authorized third-party data API configuration (never scrapes blocked sites)
EXTERNAL_API_URL = os.environ.get("IPO_PULSE_API_URL", "").strip()
EXTERNAL_API_KEY = os.environ.get("IPO_PULSE_API_KEY", "").strip()

COMPLIANCE_NOTICE = (
    "This tool uses official/public IPO subscription, issue structure, and listing data "
    "to build statistical listing-range estimates. It does not fetch, display, or promote "
    "unregulated Grey Market Premium (GMP) quotes."
)

# Typical SEBI retail / NII category lot caps (for allotment odds approximation)
RETAIL_MAX_APPLICATION_INR = 200_000
SNII_MIN_INR = 200_000
SNII_MAX_INR = 1_000_000
BNII_MIN_INR = 1_000_000
