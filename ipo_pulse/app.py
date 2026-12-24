"""FastAPI application serving IPO Pulse API, live sync, snapshots, RHP parser, and UI."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, db
from .config import (
    AUTO_SYNC_ENABLED,
    COMPLIANCE_NOTICE,
    STATIC_DIR,
    SYNC_INTERVAL_MINUTES,
    THEIPOLIST_ATTRIBUTION,
    THEIPOLIST_SITE_URL,
)
from .data_sources import (
    AuthorizedRestApiSource,
    TheIpoListSource,
    build_csv_export,
    parse_ipo_csv,
)
from .estimator import (
    DEFAULT_HALF_LIFE_DAYS,
    DEFAULT_LOSS,
    calculate_allotment_odds,
    compute_alerts,
    compute_allocation_plan,
    estimate_from_suite,
    fit_suite,
)
from .market_data import compute_wait_window_features, fetch_all_indices
from .rhp_parser import fetch_and_parse_rhp
from .schemas import AllotmentRequest, EstimateRequest, IpoCreate, IpoUpdate

IST = timezone(timedelta(hours=5, minutes=30))
_sync_lock = asyncio.Lock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_ist_iso() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d")


def _compact_estimate(est: dict[str, Any] | None) -> dict[str, Any] | None:
    if est is None:
        return None
    if "estimated_gain_pct" not in est:
        return est
    return {
        "model_tier": est["model_tier"],
        "model_label": est["model_label"],
        "low_pct": est["estimated_gain_pct"]["low"],
        "base_pct": est["estimated_gain_pct"]["base"],
        "high_pct": est["estimated_gain_pct"]["high"],
        "low_price_inr": est["estimated_listing_price_inr"]["low"],
        "base_price_inr": est["estimated_listing_price_inr"]["base"],
        "high_price_inr": est["estimated_listing_price_inr"]["high"],
        "conviction_label": est["conviction_label"],
        "qib_surge_ratio": est.get("qib_surge_ratio"),
        "board_warning": est.get("board_warning"),
        "out_of_range_warning": est.get("out_of_range_warning", False),
        "is_partial_open": est.get("is_partial_open", False),
        "projected_total_sub": est.get("projected_total_sub"),
        "proj_source": est.get("proj_source"),
        "open_note": est.get("open_note"),
        "n_samples": est["model_quality"]["n_samples"],
    }


def lock_closed_forecasts(
    alpha: float = 2.0,
    half_life_days: float | None = DEFAULT_HALF_LIFE_DAYS,
    loss: str = DEFAULT_LOSS,
) -> int:
    """Persist immutable pre-listing forecasts for any closed IPO not yet locked."""
    all_rows = db.list_ipos()
    suite = fit_suite(all_rows, alpha=alpha, half_life_days=half_life_days, loss=loss)
    if suite.primary is None:
        return 0
    locked = 0
    for r in all_rows:
        if r.get("status") != "closed" or r.get("issue_price") is None:
            continue
        est = estimate_from_suite(
            suite,
            issue_price=r.get("issue_price"),
            issue_size_cr=r.get("issue_size_cr"),
            fresh_issue_cr=r.get("fresh_issue_cr"),
            qib_sub=r.get("qib_sub"),
            nii_sub=r.get("nii_sub"),
            rii_sub=r.get("rii_sub"),
            total_sub=r.get("total_sub"),
            lot_size=r.get("lot_size"),
            board=r.get("board") or "mainboard",
            status="closed",
            qib_day1=r.get("qib_day1"),
            qib_day2=r.get("qib_day2"),
            vix_wait_chg=r.get("vix_wait_chg"),
            anchor_quality=float(r.get("anchor_quality") or 0.0),
            valuation_edge=float(r.get("valuation_edge") or 0.0),
            has_research=r.get("valuation_edge") is not None or bool(r.get("research_summary")),
        )
        if not est or "estimated_gain_pct" not in est:
            continue
        saved = db.save_forecast_snapshot_if_unlocked({
            "ipo_id": r["id"],
            "model_tier": est["model_tier"],
            "loss": est.get("loss", loss),
            "half_life_days": half_life_days,
            "issue_price": float(r["issue_price"]),
            "predicted_open_price": est["estimated_listing_price_inr"]["base"],
            "predicted_gain_pct": est["estimated_gain_pct"]["base"],
            "predicted_low_pct": est["estimated_gain_pct"]["low"],
            "predicted_high_pct": est["estimated_gain_pct"]["high"],
            "conviction_label": est["conviction_label"],
            "qib_sub": r.get("qib_sub"),
            "nii_sub": r.get("nii_sub"),
            "rii_sub": r.get("rii_sub"),
            "total_sub": r.get("total_sub"),
            "vix_wait_chg": r.get("vix_wait_chg"),
            "nifty_wait_ret": r.get("nifty_wait_ret"),
        })
        if saved:
            locked += 1
    return locked


def _sync_live_blocking() -> dict[str, Any]:
    src = TheIpoListSource()
    complete_slugs = db.get_existing_slugs_with_complete_details()
    records = src.fetch_ipos(existing_complete_slugs=complete_slugs)
    inserted, updated = db.merge_live_ipos(records)

    market_points = 0
    market_updated = 0
    market_error = ""
    try:
        series_map = fetch_all_indices(range_str="4y")
        market_points = db.upsert_market_daily(series_map)
        all_rows = db.list_ipos()
        feats = compute_wait_window_features(
            all_rows,
            series_map.get("NIFTY50", []),
            series_map.get("INDIAVIX", []),
        )
        market_updated = db.apply_market_features(feats)
    except Exception as exc:
        market_error = str(exc)[:200]

    # Log bidding velocity snapshots + lock immutable pre-listing forecasts
    all_rows_after = db.list_ipos()
    sub_snaps_added = db.record_subscription_snapshots(all_rows_after)
    forecasts_locked = lock_closed_forecasts()

    now = _utc_now_iso()
    summary = {
        "source": src.name,
        "source_url": THEIPOLIST_SITE_URL,
        "fetched": len(records),
        "inserted": inserted,
        "updated": updated,
        "market_points": market_points,
        "market_ipos_updated": market_updated,
        "market_error": market_error or None,
        "subscription_snapshots_added": sub_snaps_added,
        "forecasts_locked": forecasts_locked,
        "synced_at": now,
    }
    db.set_sync_meta({
        "last_sync_at": now,
        "last_sync_status": "ok",
        "last_sync_source": src.name,
        "last_sync_fetched": str(len(records)),
        "last_sync_inserted": str(inserted),
        "last_sync_updated": str(updated),
        "last_sync_error": market_error,
    })
    return summary


async def run_live_sync() -> dict[str, Any]:
    async with _sync_lock:
        try:
            return await asyncio.to_thread(_sync_live_blocking)
        except Exception as exc:
            db.set_sync_meta({
                "last_sync_status": "error",
                "last_sync_error": str(exc)[:300],
            })
            raise


def _is_sync_stale() -> bool:
    meta = db.get_sync_meta()
    last = meta.get("last_sync_at")
    if not last:
        return True
    try:
        last_dt = datetime.fromisoformat(last)
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        age_sec = (datetime.now(timezone.utc) - last_dt).total_seconds()
        return age_sec >= SYNC_INTERVAL_MINUTES * 60
    except ValueError:
        return True


async def _auto_sync_loop() -> None:
    try:
        if _is_sync_stale():
            await run_live_sync()
        else:
            await asyncio.to_thread(lock_closed_forecasts)
    except Exception:
        pass
    while True:
        await asyncio.sleep(SYNC_INTERVAL_MINUTES * 60)
        try:
            await run_live_sync()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db(seed=True)
    sync_task = None
    if AUTO_SYNC_ENABLED:
        sync_task = asyncio.create_task(_auto_sync_loop())
    try:
        yield
    finally:
        if sync_task is not None:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="IPO Pulse",
    version=__version__,
    description=(
        "Personal Indian IPO demand board, auto-synced live tracker, Huber-robust "
        "estimator, walk-forward backtester, RHP extractor, forward snapshots, "
        "EV allocation planner, and allotment odds calculator."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8000",
        "http://localhost:8000",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)


def _get_sync_status() -> dict[str, Any]:
    meta = db.get_sync_meta()
    return {
        "auto_sync_enabled": AUTO_SYNC_ENABLED,
        "sync_interval_minutes": SYNC_INTERVAL_MINUTES,
        "source_name": THEIPOLIST_ATTRIBUTION,
        "source_url": THEIPOLIST_SITE_URL,
        "last_sync_at": meta.get("last_sync_at") or None,
        "last_sync_status": meta.get("last_sync_status") or "never",
        "last_sync_fetched": int(meta["last_sync_fetched"]) if meta.get("last_sync_fetched") else 0,
        "last_sync_inserted": int(meta["last_sync_inserted"]) if meta.get("last_sync_inserted") else 0,
        "last_sync_updated": int(meta["last_sync_updated"]) if meta.get("last_sync_updated") else 0,
        "last_sync_error": meta.get("last_sync_error") or None,
        "sync_in_progress": _sync_lock.locked(),
    }


@app.get("/api/health")
def health() -> dict[str, Any]:
    api_src = AuthorizedRestApiSource()
    all_rows = db.list_ipos()
    counts = {"open": 0, "closed": 0, "upcoming": 0, "listed": 0, "coming_soon": 0}
    for r in all_rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    active = [r for r in all_rows if r["status"] in {"open", "closed", "upcoming"}]
    return {
        "status": "ok",
        "version": __version__,
        "total_ipos": len(all_rows),
        "listed_ipos": counts["listed"],
        "counts": counts,
        "alert_count": len(compute_alerts(active, _today_ist_iso())),
        "locked_forecasts": len(db.list_forecast_snapshots()),
        "market": db.get_latest_market_snapshot(),
        "external_api_configured": api_src.is_configured(),
        "sync": _get_sync_status(),
        "compliance_notice": COMPLIANCE_NOTICE,
    }


@app.get("/api/sync/status")
def sync_status_endpoint() -> dict[str, Any]:
    return _get_sync_status()


@app.post("/api/sync/live")
async def sync_live_endpoint() -> dict[str, Any]:
    try:
        return await run_live_sync()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Live IPO feed sync failed: {exc}")


@app.get("/api/ipos")
def list_ipos_endpoint(
    status: str = Query(
        default="all",
        pattern="^(all|active|coming_soon|upcoming|open|closed|listed)$",
    ),
    board: str = Query(default="all", pattern="^(all|mainboard|sme|sse)$"),
    search: str | None = Query(default=None, max_length=100),
    alpha: float = Query(default=2.0, gt=0.0, le=100.0),
    half_life_days: float = Query(default=DEFAULT_HALF_LIFE_DAYS, ge=0.0, le=3650.0),
    loss: str = Query(default=DEFAULT_LOSS, pattern="^(huber|l2)$"),
) -> dict[str, Any]:
    hl = None if half_life_days <= 0 else half_life_days
    all_rows = db.list_ipos()
    suite = fit_suite(all_rows, alpha=alpha, half_life_days=hl, loss=loss)
    filtered = db.list_ipos(status=status, board=board, search=search)

    items = []
    for row in filtered:
        enriched = dict(row)
        est = estimate_from_suite(
            suite,
            issue_price=row.get("issue_price"),
            issue_size_cr=row.get("issue_size_cr"),
            fresh_issue_cr=row.get("fresh_issue_cr"),
            qib_sub=row.get("qib_sub"),
            nii_sub=row.get("nii_sub"),
            rii_sub=row.get("rii_sub"),
            total_sub=row.get("total_sub"),
            lot_size=row.get("lot_size"),
            board=row.get("board") or "mainboard",
            status=row.get("status") or "open",
            qib_day1=row.get("qib_day1"),
            qib_day2=row.get("qib_day2"),
            nii_day1=row.get("nii_day1"),
            rii_day1=row.get("rii_day1"),
            total_day1=row.get("total_day1"),
            nii_day2=row.get("nii_day2"),
            rii_day2=row.get("rii_day2"),
            total_day2=row.get("total_day2"),
            sub_days_count=row.get("sub_days_count"),
            vix_wait_chg=row.get("vix_wait_chg"),
            anchor_quality=float(row.get("anchor_quality") or 0.0),
            valuation_edge=float(row.get("valuation_edge") or 0.0),
            has_research=row.get("valuation_edge") is not None or bool(row.get("research_summary")),
        )
        enriched["estimate"] = _compact_estimate(est)
        items.append(enriched)

    return {
        "items": items,
        "count": len(items),
        "model_ready": suite.primary is not None,
        "models": {
            "total_curved_vix_samples": suite.total_curved_vix.n_samples if suite.total_curved_vix else 0,
            "full_5f_samples": suite.full_5f.n_samples if suite.full_5f else 0,
            "demand_3f_samples": suite.demand_3f.n_samples if suite.demand_3f else 0,
            "qib_1f_samples": suite.qib_1f.n_samples if suite.qib_1f else 0,
            "total_1f_samples": suite.total_1f.n_samples if suite.total_1f else 0,
        },
        "market": db.get_latest_market_snapshot(),
        "sync": _get_sync_status(),
    }


@app.get("/api/ipos/{ipo_id}")
def get_ipo_endpoint(ipo_id: int) -> dict[str, Any]:
    row = db.get_ipo(ipo_id)
    if not row:
        raise HTTPException(status_code=404, detail="IPO not found.")
    return row


@app.get("/api/ipos/{ipo_id}/history")
def get_ipo_history_endpoint(ipo_id: int) -> dict[str, Any]:
    row = db.get_ipo(ipo_id)
    if not row:
        raise HTTPException(status_code=404, detail="IPO not found.")
    return {
        "ipo_id": ipo_id,
        "name": row["name"],
        "snapshots": db.get_subscription_history(ipo_id),
    }


def _build_rhp_patch(row: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    for fld in (
        "issue_size_cr", "fresh_issue_cr", "ofs_cr",
        "rev_fy24_cr", "rev_fy26_cr", "pat_fy24_cr", "pat_fy26_cr",
        "rev_cagr_pct", "pat_cagr_pct", "fy26_eps", "ronw_pct",
        "nav_per_share", "ipo_pe", "peer_pe", "valuation_edge", "research_summary",
    ):
        val = parsed.get(fld)
        if val is not None and val != "":
            patch[fld] = val
    if row.get("price_band_low") is None and parsed.get("price_band_low") is not None:
        patch["price_band_low"] = parsed["price_band_low"]
    if row.get("price_band_high") is None and parsed.get("price_band_high") is not None:
        patch["price_band_high"] = parsed["price_band_high"]
    return patch


@app.post("/api/ipos/{ipo_id}/parse-rhp")
async def parse_ipo_rhp_endpoint(ipo_id: int) -> dict[str, Any]:
    row = db.get_ipo(ipo_id)
    if not row:
        raise HTTPException(status_code=404, detail="IPO not found.")
    url = row.get("prospectus_url")
    if not url:
        raise HTTPException(status_code=400, detail="This IPO has no linked SEBI RHP/Prospectus URL.")
    try:
        parsed = await asyncio.to_thread(fetch_and_parse_rhp, url, row.get("issue_price"))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"RHP parse failed: {exc}")

    patch = _build_rhp_patch(row, parsed)
    updated = db.update_ipo(ipo_id, patch) if patch else row
    return {"parsed": parsed, "applied_fields": list(patch.keys()), "ipo": updated}


@app.post("/api/rhps/parse-active")
async def parse_active_rhps_endpoint(
    reparse: bool = Query(default=False, description="Also re-parse IPOs that already have issue_size_cr populated"),
) -> dict[str, Any]:
    """Batch-extract cover-page metadata & fundamentals for active IPOs."""
    active = db.list_ipos(status="active")
    results: list[dict[str, Any]] = []
    parsed_ok = 0
    failed = 0
    skipped = 0

    for row in active:
        url = row.get("prospectus_url")
        if not url:
            skipped += 1
            continue
        if (
            not reparse
            and row.get("issue_size_cr") is not None
            and row.get("fresh_issue_cr") is not None
            and row.get("research_summary")
        ):
            skipped += 1
            continue
        try:
            parsed = await asyncio.to_thread(fetch_and_parse_rhp, url, row.get("issue_price"))
        except Exception as exc:
            failed += 1
            results.append({"id": row["id"], "name": row["name"], "status": "error", "error": str(exc)[:180]})
            continue

        patch = _build_rhp_patch(row, parsed)
        if patch:
            db.update_ipo(row["id"], patch)
            parsed_ok += 1
        results.append({
            "id": row["id"],
            "name": row["name"],
            "status": "ok" if patch else "no_match",
            "applied_fields": list(patch.keys()),
            "issue_size_cr": parsed.get("issue_size_cr"),
            "fresh_issue_cr": parsed.get("fresh_issue_cr"),
            "ofs_cr": parsed.get("ofs_cr"),
            "valuation_edge": parsed.get("valuation_edge"),
            "research_summary": parsed.get("research_summary"),
            "warnings": parsed.get("warnings") or [],
        })

    return {
        "total_active": len(active),
        "parsed_ok": parsed_ok,
        "failed": failed,
        "skipped": skipped,
        "results": results,
    }


@app.post("/api/ipos", status_code=201)
def create_ipo_endpoint(payload: IpoCreate) -> dict[str, Any]:
    try:
        return db.create_ipo(payload.model_dump())
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409,
            detail=f"An IPO named '{payload.name.strip()}' already exists.",
        )


@app.patch("/api/ipos/{ipo_id}")
def update_ipo_endpoint(ipo_id: int, payload: IpoUpdate) -> dict[str, Any]:
    try:
        updated = db.update_ipo(ipo_id, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="An IPO with that name already exists.")
    if not updated:
        raise HTTPException(status_code=404, detail="IPO not found.")
    return updated


@app.delete("/api/ipos/{ipo_id}")
def delete_ipo_endpoint(ipo_id: int) -> dict[str, Any]:
    deleted = db.delete_ipo(ipo_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="IPO not found.")
    return {"deleted": True, "id": ipo_id}


@app.post("/api/estimate")
def estimate_endpoint(payload: EstimateRequest) -> dict[str, Any]:
    all_rows = db.list_ipos()
    hl = None if payload.half_life_days <= 0 else payload.half_life_days
    suite = fit_suite(all_rows, alpha=payload.use_sample_alpha, half_life_days=hl, loss=payload.loss)
    if suite.primary is None:
        raise HTTPException(status_code=400, detail="Not enough listed mainboard IPOs to fit the estimator.")

    est = estimate_from_suite(
        suite,
        issue_price=payload.issue_price,
        issue_size_cr=payload.issue_size_cr,
        fresh_issue_cr=payload.fresh_issue_cr,
        qib_sub=payload.qib_sub,
        nii_sub=payload.nii_sub,
        rii_sub=payload.rii_sub,
        total_sub=payload.total_sub,
        lot_size=payload.lot_size,
        board=payload.board,
        status="closed",
        vix_wait_chg=payload.vix_wait_chg,
        anchor_quality=payload.anchor_quality,
        valuation_edge=payload.valuation_edge,
        market_regime=payload.market_regime,
        qib_surge_ratio=payload.qib_surge_ratio,
    )
    if est is None or "estimated_gain_pct" not in est:
        raise HTTPException(status_code=400, detail="Provide demand multiples to estimate listing range.")
    return est


@app.get("/api/model/summary")
def model_summary_endpoint(
    alpha: float = Query(default=2.0, gt=0.0, le=100.0),
    tier: str = Query(default="total_curved_vix", pattern="^(full_5f|demand_3f|qib_1f|total_1f|total_curved_vix)$"),
    half_life_days: float = Query(default=DEFAULT_HALF_LIFE_DAYS, ge=0.0, le=3650.0),
    loss: str = Query(default=DEFAULT_LOSS, pattern="^(huber|l2)$"),
    mode: str = Query(default="walk_forward", pattern="^(walk_forward|loocv)$"),
) -> dict[str, Any]:
    hl = None if half_life_days <= 0 else half_life_days
    all_rows = db.list_ipos()
    suite = fit_suite(all_rows, alpha=alpha, half_life_days=hl, loss=loss, validation_mode=mode)
    selected = getattr(suite, tier) or suite.primary
    if selected is None:
        raise HTTPException(status_code=400, detail="Need enough listed mainboard IPOs for selected validation mode.")

    summary = selected.to_summary()
    summary["tiers"] = {
        k: {
            "tier": k,
            "n_samples": m.n_samples,
            "n_evaluated": m.n_evaluated,
            "validation_mode": m.validation_mode,
            "loocv_mae_pct": round(m.loocv_mae, 2),
            "loocv_median_ae_pct": round(m.loocv_median_ae, 2),
            "naive_median_mae_pct": round(m.naive_median_mae, 2),
            "mae_skill_pct": round(m.mae_skill_pct, 1),
            "spearman_rho": round(m.spearman_rho, 3),
            "loocv_rmse_pct": round(m.loocv_rmse, 2),
            "loocv_r2": round(m.loocv_r2, 3),
            "mean_bias_pct": round(m.mean_bias, 2),
            "always_positive_rate_pct": round(m.always_positive_rate, 1),
            "direction_accuracy_pct": round(m.direction_accuracy, 1),
            "in_band_rate_pct": round(m.in_band_rate, 1),
            "within_15pp_pct": round(m.within_15pp_rate, 1),
            "recent_15": m.recent_summary,
            "current_year": m.current_year_summary,
        }
        for k, m in [
            ("total_curved_vix", suite.total_curved_vix),
            ("total_1f", suite.total_1f),
            ("qib_1f", suite.qib_1f),
            ("demand_3f", suite.demand_3f),
            ("full_5f", suite.full_5f),
        ]
        if m is not None
    }
    return summary


@app.get("/api/accuracy")
def accuracy_endpoint(
    alpha: float = Query(default=2.0, gt=0.0, le=100.0),
    tier: str = Query(default="total_curved_vix", pattern="^(full_5f|demand_3f|qib_1f|total_1f|total_curved_vix)$"),
    half_life_days: float = Query(default=DEFAULT_HALF_LIFE_DAYS, ge=0.0, le=3650.0),
    loss: str = Query(default=DEFAULT_LOSS, pattern="^(huber|l2)$"),
    mode: str = Query(default="walk_forward", pattern="^(walk_forward|loocv)$"),
) -> dict[str, Any]:
    """Compare out-of-sample estimates (walk-forward or LOOCV) vs actual listing opening & naive baselines."""
    summary = model_summary_endpoint(
        alpha=alpha, tier=tier, half_life_days=half_life_days, loss=loss, mode=mode
    )
    return {
        "tier": summary["tier"],
        "model_label": summary["model_label"],
        "loss": summary["loss"],
        "validation_mode": summary["validation_mode"],
        "alpha": summary["alpha"],
        "half_life_days": summary["half_life_days"],
        "overall": {
            "n_samples": summary["n_samples"],
            "n_evaluated": summary["n_evaluated"],
            "mae_pct": summary["loocv_mae_pct"],
            "median_ae_pct": summary["loocv_median_ae_pct"],
            "rmse_pct": summary["loocv_rmse_pct"],
            "r2": summary["loocv_r2"],
            "naive_median_mae_pct": summary["naive_median_mae_pct"],
            "mae_skill_pct": summary["mae_skill_pct"],
            "spearman_rho": summary["spearman_rho"],
            "always_positive_rate_pct": summary["always_positive_rate_pct"],
            "mean_bias_pct": summary["mean_bias_pct"],
            "direction_accuracy_pct": summary["direction_accuracy_pct"],
            "in_band_rate_pct": summary["in_band_rate_pct"],
            "within_10pp_pct": summary["within_10pp_pct"],
            "within_15pp_pct": summary["within_15pp_pct"],
            "within_20pp_pct": summary["within_20pp_pct"],
            "avg_price_error_inr": summary["avg_price_error_inr"],
        },
        "recent_15": summary["recent_15"],
        "current_year": summary["current_year"],
        "bucket_stats": summary["bucket_stats"],
        "tiers": summary["tiers"],
        "rows": summary["backtest_rows"],
    }


@app.get("/api/snapshots/forecasts")
def list_forecasts_endpoint() -> dict[str, Any]:
    rows = db.list_forecast_snapshots()
    settled = [r for r in rows if r.get("actual_gain_pct") is not None]
    summary = {
        "total_locked": len(rows),
        "pending_listing": len(rows) - len(settled),
        "settled": len(settled),
        "mae_pct": round(sum(r["abs_error_pct"] for r in settled) / len(settled), 2) if settled else None,
        "in_band_rate_pct": round(
            sum(1 for r in settled if r["band_status"] == "inside") / len(settled) * 100.0, 1
        ) if settled else None,
    }
    return {"summary": summary, "items": rows}


@app.post("/api/snapshots/lock")
def lock_forecasts_endpoint() -> dict[str, Any]:
    locked = lock_closed_forecasts()
    return {"locked_new": locked, "total_locked": len(db.list_forecast_snapshots())}


@app.get("/api/allocation")
def allocation_endpoint(
    category: str = Query(default="retail", pattern="^(retail|snii)$"),
    applications: int = Query(default=1, ge=1, le=50),
    alpha: float = Query(default=2.0, gt=0.0, le=100.0),
    half_life_days: float = Query(default=DEFAULT_HALF_LIFE_DAYS, ge=0.0, le=3650.0),
    loss: str = Query(default=DEFAULT_LOSS, pattern="^(huber|l2)$"),
) -> dict[str, Any]:
    hl = None if half_life_days <= 0 else half_life_days
    all_rows = db.list_ipos()
    suite = fit_suite(all_rows, alpha=alpha, half_life_days=hl, loss=loss)
    active = [r for r in all_rows if r["status"] in {"closed", "open", "upcoming"}]
    plan = compute_allocation_plan(suite, active, category=category, applications=applications)
    return {
        "category": category,
        "applications": applications,
        "count": len(plan),
        "items": plan,
    }


@app.get("/api/alerts")
def alerts_endpoint() -> dict[str, Any]:
    active = db.list_ipos(status="active")
    alerts = compute_alerts(active, _today_ist_iso())
    return {"date_ist": _today_ist_iso(), "count": len(alerts), "alerts": alerts}


@app.post("/api/allotment")
def allotment_endpoint(payload: AllotmentRequest) -> dict[str, Any]:
    return calculate_allotment_odds(
        issue_price=payload.issue_price,
        lot_size=payload.lot_size,
        rii_sub=payload.rii_sub,
        snii_sub=payload.snii_sub,
        bnii_sub=payload.bnii_sub,
        retail_applications=payload.retail_applications,
        snii_applications=payload.snii_applications,
        bnii_applications=payload.bnii_applications,
    )


@app.post("/api/import/csv")
async def import_csv_endpoint(file: UploadFile = File(...)) -> dict[str, Any]:
    if file.size and file.size > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CSV file exceeds 5 MB limit.")
    raw_bytes = await file.read()
    try:
        csv_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        csv_text = raw_bytes.decode("latin-1")
    valid, errors = parse_ipo_csv(csv_text)
    if not valid:
        raise HTTPException(
            status_code=422,
            detail={"message": "No valid rows found in CSV.", "errors": errors[:20]},
        )
    inserted, updated = db.upsert_ipos(valid)
    return {
        "inserted": inserted,
        "updated": updated,
        "valid_rows": len(valid),
        "error_count": len(errors),
        "errors": errors[:20],
    }


@app.get("/api/export/csv")
def export_csv_endpoint() -> PlainTextResponse:
    rows = db.list_ipos()
    csv_text = build_csv_export(rows)
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="ipo_pulse_export.csv"'},
    )


@app.post("/api/sync/external")
def sync_external_endpoint() -> dict[str, Any]:
    src = AuthorizedRestApiSource()
    if not src.is_configured():
        raise HTTPException(
            status_code=400,
            detail=(
                "No external API configured. Set IPO_PULSE_API_URL (and optional IPO_PULSE_API_KEY) "
                "to connect a licensed Indian market data feed, or use Sync Live IPOs."
            ),
        )
    try:
        records = src.fetch_ipos()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"External API fetch failed: {exc}")
    inserted, updated = db.upsert_ipos(records)
    return {"source": src.name, "inserted": inserted, "updated": updated}


@app.post("/api/seed/restore")
def restore_seed_endpoint() -> dict[str, Any]:
    restored = db.reset_seed_data()
    return {"restored": restored}


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Dashboard UI not found.")
    return FileResponse(str(index_path))
