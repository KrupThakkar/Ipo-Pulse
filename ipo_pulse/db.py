"""SQLite storage layer for IPO Pulse (v2 schema with live-feed support & safe migration)."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import DB_PATH
from .seed_data import HISTORICAL_IPOS

SCHEMA_V2_SQL = """
CREATE TABLE IF NOT EXISTS ipos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    symbol TEXT,
    slug TEXT UNIQUE,
    board TEXT NOT NULL DEFAULT 'mainboard',
    sector TEXT NOT NULL DEFAULT 'General',
    status TEXT NOT NULL DEFAULT 'open'
        CHECK(status IN ('coming_soon','upcoming','open','closed','listed')),
    open_date TEXT,
    close_date TEXT,
    allotment_date TEXT,
    listing_date TEXT,
    price_band_low REAL,
    price_band_high REAL,
    issue_price REAL,
    lot_size INTEGER,
    issue_size_cr REAL,
    fresh_issue_cr REAL,
    ofs_cr REAL,
    qib_sub REAL,
    nii_sub REAL,
    rii_sub REAL,
    total_sub REAL,
    qib_day1 REAL,
    qib_day2 REAL,
    nii_day1 REAL,
    rii_day1 REAL,
    total_day1 REAL,
    nii_day2 REAL,
    rii_day2 REAL,
    total_day2 REAL,
    sub_days_count INTEGER,
    subscription_updated_at TEXT,
    listing_open_price REAL,
    listing_gain_pct REAL,
    fresh_ratio REAL,
    source_url TEXT,
    prospectus_url TEXT,
    nifty_wait_ret REAL,
    vix_wait_chg REAL,
    anchor_quality REAL,
    anchor_notes TEXT NOT NULL DEFAULT '',
    rev_fy24_cr REAL,
    rev_fy26_cr REAL,
    pat_fy24_cr REAL,
    pat_fy26_cr REAL,
    rev_cagr_pct REAL,
    pat_cagr_pct REAL,
    fy26_eps REAL,
    ronw_pct REAL,
    nav_per_share REAL,
    ipo_pe REAL,
    peer_pe REAL,
    valuation_edge REAL,
    research_summary TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    data_source TEXT NOT NULL DEFAULT 'Manual Entry',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_daily (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    close REAL NOT NULL,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS forecast_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ipo_id INTEGER NOT NULL REFERENCES ipos(id) ON DELETE CASCADE,
    model_tier TEXT NOT NULL,
    loss TEXT NOT NULL DEFAULT 'huber',
    half_life_days REAL,
    issue_price REAL NOT NULL,
    predicted_open_price REAL,
    predicted_gain_pct REAL NOT NULL,
    predicted_low_pct REAL NOT NULL,
    predicted_high_pct REAL NOT NULL,
    conviction_label TEXT NOT NULL DEFAULT '',
    qib_sub REAL,
    nii_sub REAL,
    rii_sub REAL,
    total_sub REAL,
    vix_wait_chg REAL,
    nifty_wait_ret REAL,
    locked_at TEXT NOT NULL,
    UNIQUE(ipo_id)
);

CREATE TABLE IF NOT EXISTS subscription_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ipo_id INTEGER NOT NULL REFERENCES ipos(id) ON DELETE CASCADE,
    snapshot_date TEXT NOT NULL,
    snapshot_at TEXT NOT NULL,
    status TEXT NOT NULL,
    qib_sub REAL,
    nii_sub REAL,
    rii_sub REAL,
    total_sub REAL
);

CREATE INDEX IF NOT EXISTS idx_sub_snap_ipo ON subscription_snapshots(ipo_id, snapshot_date);

CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ipos_status ON ipos(status);
CREATE INDEX IF NOT EXISTS idx_ipos_board ON ipos(board);
CREATE INDEX IF NOT EXISTS idx_ipos_listing_date ON ipos(listing_date);
CREATE INDEX IF NOT EXISTS idx_ipos_slug ON ipos(slug);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_name_key(name: str) -> str:
    s = name.lower().strip()
    s = re.sub(r"\([^)]*\)", "", s)
    s = re.sub(r"\b(limited|ltd|india|technologies|solutions|systems|services|holdings|finance|financial|automation|industries|infrastructure|energy|energies|drugs|pharmaceuticals)\b", "", s)
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def compute_derived_fields(record: dict[str, Any]) -> tuple[float | None, float | None]:
    issue_price = record.get("issue_price")
    issue_size = record.get("issue_size_cr")
    fresh = record.get("fresh_issue_cr")

    fresh_ratio: float | None = None
    if issue_size is not None and float(issue_size) > 0 and fresh is not None:
        fresh_ratio = min(max(float(fresh) / float(issue_size), 0.0), 1.0)

    listing_gain_pct: float | None = record.get("listing_gain_pct")
    listing_open = record.get("listing_open_price")
    if listing_open is not None and issue_price is not None and float(issue_price) > 0:
        listing_gain_pct = ((float(listing_open) - float(issue_price)) / float(issue_price)) * 100.0
    elif listing_gain_pct is not None:
        listing_gain_pct = float(listing_gain_pct)

    return listing_gain_pct, fresh_ratio


@contextmanager
def get_conn(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    path = db_path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_v1_if_needed(conn: sqlite3.Connection) -> None:
    """Safely migrate v1 `ipos` table (missing board/slug/source_url or NOT NULL issue_size_cr)."""
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "ipos" not in tables:
        conn.executescript(SCHEMA_V2_SQL)
        return

    cols = {r["name"] for r in conn.execute("PRAGMA table_info(ipos)").fetchall()}
    if "board" in cols and "slug" in cols and "source_url" in cols:
        conn.executescript(SCHEMA_V2_SQL)
        # Non-destructive column upgrades (keeps all synced IPO rows intact)
        extra_cols = [
            ("nifty_wait_ret", "REAL"),
            ("vix_wait_chg", "REAL"),
            ("anchor_quality", "REAL"),
            ("anchor_notes", "TEXT NOT NULL DEFAULT ''"),
            ("nii_day1", "REAL"),
            ("rii_day1", "REAL"),
            ("total_day1", "REAL"),
            ("nii_day2", "REAL"),
            ("rii_day2", "REAL"),
            ("total_day2", "REAL"),
            ("sub_days_count", "INTEGER"),
            ("rev_fy24_cr", "REAL"),
            ("rev_fy26_cr", "REAL"),
            ("pat_fy24_cr", "REAL"),
            ("pat_fy26_cr", "REAL"),
            ("rev_cagr_pct", "REAL"),
            ("pat_cagr_pct", "REAL"),
            ("fy26_eps", "REAL"),
            ("ronw_pct", "REAL"),
            ("nav_per_share", "REAL"),
            ("ipo_pe", "REAL"),
            ("peer_pe", "REAL"),
            ("valuation_edge", "REAL"),
            ("research_summary", "TEXT NOT NULL DEFAULT ''"),
        ]
        for cname, cdef in extra_cols:
            if cname not in cols:
                conn.execute(f"ALTER TABLE ipos ADD COLUMN {cname} {cdef}")
        return

    # Copy existing rows to v2 schema cleanly
    old_rows = [dict(r) for r in conn.execute("SELECT * FROM ipos").fetchall()]
    conn.execute("DROP TABLE ipos")
    conn.executescript(SCHEMA_V2_SQL)
    for row in old_rows:
        row.setdefault("board", "mainboard")
        _insert_row(conn, row, ignore_duplicate=True)


def init_db(db_path: Path | None = None, seed: bool = True) -> int:
    """Create/migrate schema and optionally seed verified historical IPOs if empty."""
    with get_conn(db_path) as conn:
        _migrate_v1_if_needed(conn)
        count = conn.execute("SELECT COUNT(*) FROM ipos").fetchone()[0]
        if seed and count == 0:
            inserted = 0
            for item in HISTORICAL_IPOS:
                rec = dict(item)
                rec.setdefault("board", "mainboard")
                _insert_row(conn, rec, ignore_duplicate=True)
                inserted += 1
            return inserted
        return 0


def _insert_row(
    conn: sqlite3.Connection,
    data: dict[str, Any],
    ignore_duplicate: bool = False,
) -> int | None:
    now = _utc_now()
    listing_gain_pct, fresh_ratio = compute_derived_fields(data)
    verb = "INSERT OR IGNORE" if ignore_duplicate else "INSERT"
    cur = conn.execute(
        f"""
        {verb} INTO ipos (
            name, symbol, slug, board, sector, status,
            open_date, close_date, allotment_date, listing_date,
            price_band_low, price_band_high, issue_price, lot_size,
            issue_size_cr, fresh_issue_cr, ofs_cr,
            qib_sub, nii_sub, rii_sub, total_sub,
            qib_day1, qib_day2,
            nii_day1, rii_day1, total_day1,
            nii_day2, rii_day2, total_day2, sub_days_count,
            subscription_updated_at,
            listing_open_price, listing_gain_pct, fresh_ratio,
            source_url, prospectus_url,
            anchor_quality, anchor_notes, valuation_edge, research_summary,
            notes, data_source, created_at, updated_at
        ) VALUES (
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?, ?,
            ?, ?, ?,
            ?, ?, ?, ?,
            ?,
            ?, ?, ?,
            ?, ?,
            ?, ?, ?, ?,
            ?, ?, ?, ?
        )
        """,
        (
            data["name"].strip(),
            (data.get("symbol") or "").strip().upper() or None,
            (data.get("slug") or "").strip().lower() or None,
            (data.get("board") or "mainboard").strip().lower(),
            (data.get("sector") or "General").strip(),
            data.get("status", "open"),
            data.get("open_date") or None,
            data.get("close_date") or None,
            data.get("allotment_date") or None,
            data.get("listing_date") or None,
            data.get("price_band_low"),
            data.get("price_band_high"),
            data.get("issue_price"),
            data.get("lot_size"),
            data.get("issue_size_cr"),
            data.get("fresh_issue_cr"),
            data.get("ofs_cr"),
            data.get("qib_sub"),
            data.get("nii_sub"),
            data.get("rii_sub"),
            data.get("total_sub"),
            data.get("qib_day1"),
            data.get("qib_day2"),
            data.get("nii_day1"),
            data.get("rii_day1"),
            data.get("total_day1"),
            data.get("nii_day2"),
            data.get("rii_day2"),
            data.get("total_day2"),
            data.get("sub_days_count"),
            data.get("subscription_updated_at"),
            data.get("listing_open_price"),
            listing_gain_pct,
            fresh_ratio,
            data.get("source_url") or None,
            data.get("prospectus_url") or None,
            data.get("anchor_quality"),
            (data.get("anchor_notes") or "").strip(),
            data.get("valuation_edge"),
            (data.get("research_summary") or "").strip(),
            (data.get("notes") or "").strip(),
            (data.get("data_source") or "Manual Entry").strip(),
            data.get("created_at") or now,
            now,
        ),
    )
    if cur.rowcount == 0:
        return None
    return int(cur.lastrowid)


def list_ipos(
    status: str | None = None,
    board: str | None = None,
    search: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if status == "active":
        clauses.append("status IN ('open', 'closed', 'upcoming')")
    elif status and status != "all":
        clauses.append("status = ?")
        params.append(status)
    if board and board != "all":
        clauses.append("board = ?")
        params.append(board)
    if search:
        like = f"%{search.strip()}%"
        clauses.append("(name LIKE ? OR COALESCE(symbol, '') LIKE ? OR sector LIKE ?)")
        params.extend([like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT * FROM ipos
        {where}
        ORDER BY
            CASE status
                WHEN 'upcoming' THEN 0
                WHEN 'open' THEN 1
                WHEN 'listed' THEN 2
                WHEN 'closed' THEN 3
                WHEN 'coming_soon' THEN 4
                ELSE 5
            END,
            COALESCE(close_date, listing_date, open_date, created_at) DESC,
            id DESC
    """
    with get_conn(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]


def get_ipo(ipo_id: int, db_path: Path | None = None) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM ipos WHERE id = ?", (ipo_id,)).fetchone()
        return dict(row) if row else None


def get_existing_slugs_with_complete_details(db_path: Path | None = None) -> set[str]:
    """Return slugs of listed IPOs that already have full category breakdown stored."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT slug FROM ipos
            WHERE slug IS NOT NULL
              AND status = 'listed'
              AND qib_sub IS NOT NULL
              AND nii_sub IS NOT NULL
              AND rii_sub IS NOT NULL
              AND listing_gain_pct IS NOT NULL
              AND (qib_day1 IS NULL OR total_day1 IS NOT NULL)
            """
        ).fetchall()
        return {r[0] for r in rows}


def create_ipo(data: dict[str, Any], db_path: Path | None = None) -> dict[str, Any]:
    with get_conn(db_path) as conn:
        new_id = _insert_row(conn, data)
        row = conn.execute("SELECT * FROM ipos WHERE id = ?", (new_id,)).fetchone()
        return dict(row)


def merge_live_ipos(records: list[dict[str, Any]], db_path: Path | None = None) -> tuple[int, int]:
    """Merge live-feed IPO rows cleanly without overwriting verified manual/seed fields with nulls."""
    inserted = 0
    updated = 0
    now = _utc_now()

    with get_conn(db_path) as conn:
        existing_rows = [dict(r) for r in conn.execute("SELECT * FROM ipos").fetchall()]
        by_slug = {r["slug"]: r for r in existing_rows if r.get("slug")}
        by_name = {r["name"].lower().strip(): r for r in existing_rows}
        by_symbol_date = {
            (r["symbol"].upper(), r.get("listing_date") or r.get("close_date") or ""): r
            for r in existing_rows
            if r.get("symbol") and (r.get("listing_date") or r.get("close_date"))
        }

        for incoming in records:
            slug = (incoming.get("slug") or "").strip().lower() or None
            name_low = incoming["name"].lower().strip()
            sym = (incoming.get("symbol") or "").strip().upper() or None
            key_date = incoming.get("listing_date") or incoming.get("close_date") or ""

            match = None
            if slug and slug in by_slug:
                match = by_slug[slug]
            elif name_low in by_name:
                match = by_name[name_low]
            elif sym and key_date and (sym, key_date) in by_symbol_date:
                match = by_symbol_date[(sym, key_date)]

            if match is None:
                # Handle rare unique-slug / unique-name collisions cleanly
                try:
                    new_id = _insert_row(conn, incoming)
                    if new_id is not None:
                        inserted += 1
                        row_dict = dict(incoming)
                        row_dict["id"] = new_id
                        if slug:
                            by_slug[slug] = row_dict
                        by_name[name_low] = row_dict
                except sqlite3.IntegrityError:
                    continue
                continue

            # Merge: only fill/update fields that the live feed actually supplies (never null out verified fields!)
            merged = dict(match)
            fill_or_update = [
                "slug", "board", "status", "open_date", "close_date", "allotment_date",
                "listing_date", "price_band_low", "price_band_high", "lot_size",
                "source_url", "prospectus_url", "subscription_updated_at",
            ]
            for f in fill_or_update:
                val = incoming.get(f)
                if val is not None and val != "":
                    merged[f] = val

            # Symbol/issue_price/issue_size/fresh/ofs: preserve existing verified values if present
            for f in ["symbol", "issue_price", "issue_size_cr", "fresh_issue_cr", "ofs_cr", "sector"]:
                val = incoming.get(f)
                if merged.get(f) in (None, "", "General") and val not in (None, ""):
                    merged[f] = val

            # Subscription figures: update live for active IPOs, or backfill when missing on listed IPOs
            is_active_incoming = incoming.get("status") in {"open", "closed", "upcoming"}
            for f in [
                "qib_sub", "nii_sub", "rii_sub", "total_sub",
                "qib_day1", "qib_day2",
                "nii_day1", "rii_day1", "total_day1",
                "nii_day2", "rii_day2", "total_day2", "sub_days_count",
            ]:
                val = incoming.get(f)
                if val is not None and (is_active_incoming or merged.get(f) is None):
                    merged[f] = val

            # Listing open/gain: preserve existing verified price if present, else adopt live feed
            if merged.get("listing_open_price") is None and incoming.get("listing_open_price") is not None:
                merged["listing_open_price"] = incoming["listing_open_price"]
            if merged.get("listing_gain_pct") is None and incoming.get("listing_gain_pct") is not None:
                merged["listing_gain_pct"] = incoming["listing_gain_pct"]

            # Never overwrite seed/manual `data_source` label when only adding slug/links
            if match.get("data_source") in (None, "", "Manual Entry") and incoming.get("data_source"):
                merged["data_source"] = incoming["data_source"]

            listing_gain_pct, fresh_ratio = compute_derived_fields(merged)
            conn.execute(
                """
                UPDATE ipos SET
                    symbol = ?, slug = ?, board = ?, sector = ?, status = ?,
                    open_date = ?, close_date = ?, allotment_date = ?, listing_date = ?,
                    price_band_low = ?, price_band_high = ?, issue_price = ?, lot_size = ?,
                    issue_size_cr = ?, fresh_issue_cr = ?, ofs_cr = ?,
                    qib_sub = ?, nii_sub = ?, rii_sub = ?, total_sub = ?,
                    qib_day1 = ?, qib_day2 = ?,
                    nii_day1 = ?, rii_day1 = ?, total_day1 = ?,
                    nii_day2 = ?, rii_day2 = ?, total_day2 = ?, sub_days_count = ?,
                    subscription_updated_at = ?,
                    listing_open_price = ?, listing_gain_pct = ?, fresh_ratio = ?,
                    source_url = ?, prospectus_url = ?,
                    data_source = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    merged.get("symbol"),
                    merged.get("slug"),
                    merged.get("board") or "mainboard",
                    merged.get("sector") or "General",
                    merged.get("status") or "open",
                    merged.get("open_date"),
                    merged.get("close_date"),
                    merged.get("allotment_date"),
                    merged.get("listing_date"),
                    merged.get("price_band_low"),
                    merged.get("price_band_high"),
                    merged.get("issue_price"),
                    merged.get("lot_size"),
                    merged.get("issue_size_cr"),
                    merged.get("fresh_issue_cr"),
                    merged.get("ofs_cr"),
                    merged.get("qib_sub"),
                    merged.get("nii_sub"),
                    merged.get("rii_sub"),
                    merged.get("total_sub"),
                    merged.get("qib_day1"),
                    merged.get("qib_day2"),
                    merged.get("nii_day1"),
                    merged.get("rii_day1"),
                    merged.get("total_day1"),
                    merged.get("nii_day2"),
                    merged.get("rii_day2"),
                    merged.get("total_day2"),
                    merged.get("sub_days_count"),
                    merged.get("subscription_updated_at"),
                    merged.get("listing_open_price"),
                    listing_gain_pct,
                    fresh_ratio,
                    merged.get("source_url"),
                    merged.get("prospectus_url"),
                    merged.get("data_source") or "Manual Entry",
                    now,
                    match["id"],
                ),
            )
            updated += 1
    return inserted, updated


def upsert_ipos(records: list[dict[str, Any]], db_path: Path | None = None) -> tuple[int, int]:
    """Insert or update IPO records matched by exact name (case-insensitive)."""
    inserted = 0
    updated = 0
    now = _utc_now()
    with get_conn(db_path) as conn:
        for data in records:
            existing = conn.execute(
                "SELECT id FROM ipos WHERE LOWER(name) = LOWER(?)",
                (data["name"].strip(),),
            ).fetchone()
            if existing is None:
                _insert_row(conn, data)
                inserted += 1
            else:
                listing_gain_pct, fresh_ratio = compute_derived_fields(data)
                conn.execute(
                    """
                    UPDATE ipos SET
                        symbol = ?, board = ?, sector = ?, status = ?,
                        open_date = ?, close_date = ?, allotment_date = ?, listing_date = ?,
                        price_band_low = ?, price_band_high = ?,
                        issue_price = ?, lot_size = ?,
                        issue_size_cr = ?, fresh_issue_cr = ?, ofs_cr = ?,
                        qib_sub = ?, nii_sub = ?, rii_sub = ?, total_sub = ?,
                        qib_day1 = ?, qib_day2 = ?,
                        listing_open_price = ?, listing_gain_pct = ?, fresh_ratio = ?,
                        source_url = COALESCE(?, source_url),
                        prospectus_url = COALESCE(?, prospectus_url),
                        notes = ?, data_source = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        (data.get("symbol") or "").strip().upper() or None,
                        (data.get("board") or "mainboard").strip().lower(),
                        (data.get("sector") or "General").strip(),
                        data.get("status", "open"),
                        data.get("open_date") or None,
                        data.get("close_date") or None,
                        data.get("allotment_date") or None,
                        data.get("listing_date") or None,
                        data.get("price_band_low"),
                        data.get("price_band_high"),
                        data.get("issue_price"),
                        data.get("lot_size"),
                        data.get("issue_size_cr"),
                        data.get("fresh_issue_cr"),
                        data.get("ofs_cr"),
                        data.get("qib_sub"),
                        data.get("nii_sub"),
                        data.get("rii_sub"),
                        data.get("total_sub"),
                        data.get("qib_day1"),
                        data.get("qib_day2"),
                        data.get("listing_open_price"),
                        listing_gain_pct,
                        fresh_ratio,
                        data.get("source_url"),
                        data.get("prospectus_url"),
                        (data.get("notes") or "").strip(),
                        (data.get("data_source") or "CSV Import").strip(),
                        now,
                        existing["id"],
                    ),
                )
                updated += 1
    return inserted, updated


def update_ipo(
    ipo_id: int,
    patch: dict[str, Any],
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT * FROM ipos WHERE id = ?", (ipo_id,)).fetchone()
        if not row:
            return None
        merged = dict(row)
        for k, v in patch.items():
            if v is not None or k in {"anchor_quality", "valuation_edge"}:
                merged[k] = v
        if (
            merged["status"] == "listed"
            and merged.get("listing_open_price") is None
            and merged.get("listing_gain_pct") is None
        ):
            raise ValueError("listing_open_price is required when status is 'listed'.")
        listing_gain_pct, fresh_ratio = compute_derived_fields(merged)
        now = _utc_now()
        conn.execute(
            """
            UPDATE ipos SET
                name = ?, symbol = ?, board = ?, sector = ?, status = ?,
                open_date = ?, close_date = ?, allotment_date = ?, listing_date = ?,
                price_band_low = ?, price_band_high = ?,
                issue_price = ?, lot_size = ?,
                issue_size_cr = ?, fresh_issue_cr = ?, ofs_cr = ?,
                qib_sub = ?, nii_sub = ?, rii_sub = ?, total_sub = ?,
                qib_day1 = ?, qib_day2 = ?,
                listing_open_price = ?, listing_gain_pct = ?, fresh_ratio = ?,
                anchor_quality = ?, anchor_notes = ?,
                rev_fy24_cr = ?, rev_fy26_cr = ?, pat_fy24_cr = ?, pat_fy26_cr = ?,
                rev_cagr_pct = ?, pat_cagr_pct = ?, fy26_eps = ?, ronw_pct = ?,
                nav_per_share = ?, ipo_pe = ?, peer_pe = ?, valuation_edge = ?,
                research_summary = ?,
                notes = ?, data_source = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                merged["name"].strip(),
                (merged.get("symbol") or "").strip().upper() or None,
                (merged.get("board") or "mainboard").strip().lower(),
                (merged.get("sector") or "General").strip(),
                merged["status"],
                merged.get("open_date") or None,
                merged.get("close_date") or None,
                merged.get("allotment_date") or None,
                merged.get("listing_date") or None,
                merged.get("price_band_low"),
                merged.get("price_band_high"),
                merged.get("issue_price"),
                merged.get("lot_size"),
                merged.get("issue_size_cr"),
                merged.get("fresh_issue_cr"),
                merged.get("ofs_cr"),
                merged.get("qib_sub"),
                merged.get("nii_sub"),
                merged.get("rii_sub"),
                merged.get("total_sub"),
                merged.get("qib_day1"),
                merged.get("qib_day2"),
                merged.get("listing_open_price"),
                listing_gain_pct,
                fresh_ratio,
                merged.get("anchor_quality"),
                (merged.get("anchor_notes") or "").strip(),
                merged.get("rev_fy24_cr"),
                merged.get("rev_fy26_cr"),
                merged.get("pat_fy24_cr"),
                merged.get("pat_fy26_cr"),
                merged.get("rev_cagr_pct"),
                merged.get("pat_cagr_pct"),
                merged.get("fy26_eps"),
                merged.get("ronw_pct"),
                merged.get("nav_per_share"),
                merged.get("ipo_pe"),
                merged.get("peer_pe"),
                merged.get("valuation_edge"),
                (merged.get("research_summary") or "").strip(),
                (merged.get("notes") or "").strip(),
                (merged.get("data_source") or "Manual Entry").strip(),
                now,
                ipo_id,
            ),
        )
        updated = conn.execute("SELECT * FROM ipos WHERE id = ?", (ipo_id,)).fetchone()
        return dict(updated)


def delete_ipo(ipo_id: int, db_path: Path | None = None) -> bool:
    with get_conn(db_path) as conn:
        cur = conn.execute("DELETE FROM ipos WHERE id = ?", (ipo_id,))
        return cur.rowcount > 0


def reset_seed_data(db_path: Path | None = None) -> int:
    """Restore missing seed records without deleting user-added or synced IPOs."""
    with get_conn(db_path) as conn:
        restored = 0
        for item in HISTORICAL_IPOS:
            rec = dict(item)
            rec.setdefault("board", "mainboard")
            if _insert_row(conn, rec, ignore_duplicate=True) is not None:
                restored += 1
        return restored


def set_sync_meta(values: dict[str, str], db_path: Path | None = None) -> None:
    now = _utc_now()
    with get_conn(db_path) as conn:
        for k, v in values.items():
            conn.execute(
                """
                INSERT INTO sync_meta (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (k, str(v), now),
            )


def get_sync_meta(db_path: Path | None = None) -> dict[str, str]:
    with get_conn(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM sync_meta").fetchall()
        return {r["key"]: r["value"] for r in rows}


def upsert_market_daily(
    series_by_symbol: dict[str, list[tuple[str, float]]],
    db_path: Path | None = None,
) -> int:
    count = 0
    with get_conn(db_path) as conn:
        for symbol, pairs in series_by_symbol.items():
            conn.executemany(
                """
                INSERT INTO market_daily (symbol, date, close)
                VALUES (?, ?, ?)
                ON CONFLICT(symbol, date) DO UPDATE SET close = excluded.close
                """,
                [(symbol, d, float(c)) for d, c in pairs],
            )
            count += len(pairs)
    return count


def get_market_series(symbol: str, db_path: Path | None = None) -> list[tuple[str, float]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            "SELECT date, close FROM market_daily WHERE symbol = ? ORDER BY date ASC",
            (symbol,),
        ).fetchall()
        return [(r["date"], float(r["close"])) for r in rows]


def get_latest_market_snapshot(db_path: Path | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    with get_conn(db_path) as conn:
        for sym in ("NIFTY50", "INDIAVIX"):
            rows = conn.execute(
                "SELECT date, close FROM market_daily WHERE symbol = ? ORDER BY date DESC LIMIT 2",
                (sym,),
            ).fetchall()
            if rows:
                latest = rows[0]
                prev = rows[1] if len(rows) > 1 else None
                chg_pct = ((latest["close"] / prev["close"]) - 1.0) * 100.0 if (prev and prev["close"]) else None
                chg_abs = latest["close"] - prev["close"] if prev else None
                out[sym] = {
                    "date": latest["date"],
                    "close": round(float(latest["close"]), 2),
                    "change_pct": round(float(chg_pct), 2) if chg_pct is not None else None,
                    "change_abs": round(float(chg_abs), 2) if chg_abs is not None else None,
                }
    return out


def apply_market_features(
    updates: dict[int, dict[str, float | None]],
    db_path: Path | None = None,
) -> int:
    if not updates:
        return 0
    now = _utc_now()
    with get_conn(db_path) as conn:
        conn.executemany(
            """
            UPDATE ipos
            SET nifty_wait_ret = ?, vix_wait_chg = ?, updated_at = ?
            WHERE id = ?
            """,
            [
                (vals.get("nifty_wait_ret"), vals.get("vix_wait_chg"), now, ipo_id)
                for ipo_id, vals in updates.items()
            ],
        )
    return len(updates)


def record_subscription_snapshots(
    rows: list[dict[str, Any]],
    db_path: Path | None = None,
) -> int:
    """Append timestamped subscription snapshots for active IPOs when values change."""
    now = _utc_now()
    today = now[:10]
    added = 0
    with get_conn(db_path) as conn:
        for r in rows:
            if r.get("status") not in {"open", "closed"}:
                continue
            if r.get("total_sub") is None and r.get("qib_sub") is None:
                continue
            last = conn.execute(
                """
                SELECT snapshot_date, qib_sub, nii_sub, rii_sub, total_sub
                FROM subscription_snapshots
                WHERE ipo_id = ?
                ORDER BY id DESC LIMIT 1
                """,
                (r["id"],),
            ).fetchone()
            if last is not None:
                same_day = last["snapshot_date"] == today
                same_vals = (
                    last["qib_sub"] == r.get("qib_sub")
                    and last["nii_sub"] == r.get("nii_sub")
                    and last["rii_sub"] == r.get("rii_sub")
                    and last["total_sub"] == r.get("total_sub")
                )
                if same_day and same_vals:
                    continue
            conn.execute(
                """
                INSERT INTO subscription_snapshots (
                    ipo_id, snapshot_date, snapshot_at, status,
                    qib_sub, nii_sub, rii_sub, total_sub
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["id"], today, now, r["status"],
                    r.get("qib_sub"), r.get("nii_sub"), r.get("rii_sub"), r.get("total_sub"),
                ),
            )
            added += 1
    return added


def get_subscription_history(ipo_id: int, db_path: Path | None = None) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT snapshot_date, snapshot_at, status, qib_sub, nii_sub, rii_sub, total_sub
            FROM subscription_snapshots
            WHERE ipo_id = ?
            ORDER BY id ASC
            """,
            (ipo_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def save_forecast_snapshot_if_unlocked(
    snapshot: dict[str, Any],
    db_path: Path | None = None,
) -> bool:
    """Persist an IMMUTABLE pre-listing forecast once per closed IPO (never overwrites)."""
    now = _utc_now()
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO forecast_snapshots (
                ipo_id, model_tier, loss, half_life_days,
                issue_price, predicted_open_price,
                predicted_gain_pct, predicted_low_pct, predicted_high_pct,
                conviction_label, qib_sub, nii_sub, rii_sub, total_sub,
                vix_wait_chg, nifty_wait_ret, locked_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot["ipo_id"],
                snapshot["model_tier"],
                snapshot.get("loss", "huber"),
                snapshot.get("half_life_days"),
                snapshot["issue_price"],
                snapshot.get("predicted_open_price"),
                snapshot["predicted_gain_pct"],
                snapshot["predicted_low_pct"],
                snapshot["predicted_high_pct"],
                snapshot.get("conviction_label", ""),
                snapshot.get("qib_sub"),
                snapshot.get("nii_sub"),
                snapshot.get("rii_sub"),
                snapshot.get("total_sub"),
                snapshot.get("vix_wait_chg"),
                snapshot.get("nifty_wait_ret"),
                now,
            ),
        )
        return cur.rowcount > 0


def list_forecast_snapshots(db_path: Path | None = None) -> list[dict[str, Any]]:
    """Join immutable locked pre-listing forecasts with current IPO status & actual listing."""
    with get_conn(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                f.*,
                i.name, i.symbol, i.board, i.status,
                i.close_date, i.listing_date,
                i.listing_open_price AS actual_open_price,
                i.listing_gain_pct AS actual_gain_pct,
                i.source_url
            FROM forecast_snapshots f
            JOIN ipos i ON i.id = f.ipo_id
            ORDER BY COALESCE(i.listing_date, f.locked_at) DESC, f.id DESC
            """
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            if d.get("actual_gain_pct") is not None:
                diff = float(d["actual_gain_pct"]) - float(d["predicted_gain_pct"])
                d["error_pct"] = round(diff, 2)
                d["abs_error_pct"] = round(abs(diff), 2)
                d["direction_hit"] = bool((d["predicted_gain_pct"] > 0) == (d["actual_gain_pct"] > 0))
                if d["actual_gain_pct"] < d["predicted_low_pct"]:
                    d["band_status"] = "below"
                elif d["actual_gain_pct"] > d["predicted_high_pct"]:
                    d["band_status"] = "above"
                else:
                    d["band_status"] = "inside"
            else:
                d["error_pct"] = None
                d["abs_error_pct"] = None
                d["direction_hit"] = None
                d["band_status"] = "pending"
            out.append(d)
        return out
