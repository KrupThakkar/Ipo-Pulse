"""Tests for IPO Pulse v2: multi-tier estimator, live feed sync, migration, CSV, and FastAPI."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ipo_pulse import app as app_mod
from ipo_pulse import db
from ipo_pulse.data_sources import parse_ipo_csv
from ipo_pulse.estimator import (
    calculate_allotment_odds,
    estimate_from_suite,
    estimate_listing,
    fit_and_backtest,
    fit_suite,
)
from ipo_pulse.seed_data import HISTORICAL_IPOS


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    test_db = tmp_path / "test_ipo_pulse.db"
    monkeypatch.setattr(db, "DB_PATH", test_db)
    monkeypatch.setattr(app_mod, "AUTO_SYNC_ENABLED", False)
    db.init_db(db_path=test_db, seed=True)
    return test_db


@pytest.fixture()
def client(isolated_db: Path) -> TestClient:
    with TestClient(app_mod.app) as c:
        yield c


def test_seed_data_integrity() -> None:
    assert len(HISTORICAL_IPOS) >= 20
    names = {r["name"] for r in HISTORICAL_IPOS}
    assert len(names) == len(HISTORICAL_IPOS)
    for row in HISTORICAL_IPOS:
        assert row["status"] == "listed"
        assert row["issue_price"] > 0
        assert row["issue_size_cr"] > 0
        assert row["listing_open_price"] > 0


def test_multi_tier_estimator_and_merge(isolated_db: Path) -> None:
    # Merge live-like IPO without issue_size_cr (must NOT overwrite verified Bajaj Housing size!)
    inserted, updated = db.merge_live_ipos([
        {
            "name": "Bajaj Housing Finance",
            "symbol": "BAJAJHFL",
            "slug": "bajaj-housing-finance",
            "board": "mainboard",
            "status": "listed",
            "listing_date": "2024-09-16",
            "issue_price": 70.0,
            "issue_size_cr": None,
            "fresh_issue_cr": None,
            "ofs_cr": None,
            "qib_sub": None,
            "nii_sub": None,
            "rii_sub": None,
            "total_sub": 67.43,
            "listing_gain_pct": 114.29,
            "source_url": "https://theipolist.in/ipo-details/bajaj-housing-finance",
            "data_source": "The IPO List (theipolist.in)",
        },
        {
            "name": "Demo Live Closed",
            "symbol": "DEMOLIVE",
            "slug": "demo-live-closed",
            "board": "mainboard",
            "status": "closed",
            "issue_price": 500.0,
            "lot_size": 30,
            "issue_size_cr": None,
            "qib_sub": 120.0,
            "nii_sub": 80.0,
            "rii_sub": 20.0,
            "qib_day2": 2.0,
            "total_sub": 65.0,
            "source_url": "https://theipolist.in/ipo-details/demo-live-closed",
            "data_source": "The IPO List (theipolist.in)",
        },
        {
            "name": "Demo Live SME",
            "symbol": "DEMOSME",
            "slug": "demo-live-sme",
            "board": "sme",
            "status": "open",
            "issue_price": 100.0,
            "lot_size": 1200,
            "total_sub": 15.0,
            "data_source": "The IPO List (theipolist.in)",
        },
        {
            "name": "Demo Upcoming",
            "symbol": "DEMOUP",
            "slug": "demo-upcoming",
            "board": "mainboard",
            "status": "upcoming",
            "issue_price": 250.0,
            "total_sub": 0.0,
            "data_source": "The IPO List (theipolist.in)",
        },
    ], db_path=isolated_db)

    assert updated == 1
    assert inserted == 3

    rows = db.list_ipos(db_path=isolated_db)
    bajaj = next(r for r in rows if r["name"] == "Bajaj Housing Finance")
    assert bajaj["issue_size_cr"] == 6560.0  # Preserved!
    assert bajaj["qib_sub"] == 222.05        # Preserved!
    assert bajaj["slug"] == "bajaj-housing-finance"  # Merged!

    suite = fit_suite(rows, alpha=2.0)
    assert suite.full_5f is not None
    assert suite.demand_3f is not None
    assert suite.total_1f is not None

    # Closed live IPO with QIB but no issue size -> qib_1f (beat demand_3f out-of-sample) + QIB surge ratio
    closed_row = next(r for r in rows if r["slug"] == "demo-live-closed")
    est_closed = estimate_from_suite(
        suite,
        issue_price=closed_row["issue_price"],
        issue_size_cr=closed_row["issue_size_cr"],
        qib_sub=closed_row["qib_sub"],
        nii_sub=closed_row["nii_sub"],
        rii_sub=closed_row["rii_sub"],
        total_sub=closed_row["total_sub"],
        qib_day2=closed_row["qib_day2"],
        status="closed",
    )
    assert est_closed["model_tier"] == "qib_1f"
    assert est_closed["qib_surge_ratio"] == pytest.approx(60.0, abs=0.01)
    assert est_closed["estimated_gain_pct"]["base"] > 20.0

    # Open IPO with live bids returns preliminary estimate flagged with is_partial_open
    sme_row = next(r for r in rows if r["slug"] == "demo-live-sme")
    est_open = estimate_from_suite(
        suite,
        issue_price=sme_row["issue_price"],
        total_sub=sme_row["total_sub"],
        board="sme",
        status="open",
    )
    assert est_open["model_tier"] == "total_1f"
    assert est_open["is_partial_open"] is True
    assert est_open["board_warning"] is not None

    # Open IPO with zero bids still shows awaiting_bids
    est_open_zero = estimate_from_suite(suite, issue_price=100.0, total_sub=0.0, status="open")
    assert est_open_zero["model_tier"] == "awaiting_bids"
    assert est_open_zero["base_pct"] is None

    # Default sort order is strictly: upcoming -> open -> listed -> closed
    statuses_seen = [r["status"] for r in db.list_ipos(db_path=isolated_db)]
    rank_map = {"upcoming": 0, "open": 1, "listed": 2, "closed": 3}
    assert statuses_seen == sorted(statuses_seen, key=lambda s: rank_map[s])

    # Upcoming with zero bids -> awaiting_bids
    est_up = estimate_from_suite(suite, issue_price=250.0, total_sub=0.0, status="upcoming")
    assert est_up["model_tier"] == "awaiting_bids"
    assert est_up["base_pct"] is None


def test_fit_backtest_monotonicity(isolated_db: Path) -> None:
    rows = db.list_ipos(db_path=isolated_db)
    model = fit_and_backtest(rows, alpha=2.0)
    summary = model.to_summary()
    assert summary["mae_skill_pct"] > 15.0
    assert summary["spearman_rho"] > 0.65
    model_l2 = fit_and_backtest(rows, alpha=2.0, half_life_days=None, loss="l2")
    assert model_l2.to_summary()["loocv_r2"] > 0.35

    weak = estimate_listing(model, issue_price=500, issue_size_cr=8000, qib_sub=2.0, nii_sub=0.5, rii_sub=0.8, fresh_issue_cr=0.0)
    strong = estimate_listing(model, issue_price=500, issue_size_cr=800, qib_sub=180.0, nii_sub=200.0, rii_sub=50.0, fresh_issue_cr=800.0)
    assert strong["estimated_gain_pct"]["base"] > weak["estimated_gain_pct"]["base"]


def test_allotment_odds_math() -> None:
    res = calculate_allotment_odds(
        issue_price=500, lot_size=30, rii_sub=10.0, snii_sub=20.0, bnii_sub=0.5,
        retail_applications=2, snii_applications=1, bnii_applications=1,
    )
    assert res["lot_cost_inr"] == 15000.0
    assert res["retail"]["at_least_one_prob_pct"] == pytest.approx(19.0, abs=0.01)
    assert res["bnii"]["single_app_prob_pct"] == 100.0


def test_csv_parser_valid_and_invalid_rows() -> None:
    csv_text = (
        "name,symbol,sector,status,issue_price,issue_size_cr,fresh_issue_cr,ofs_cr,qib_sub,nii_sub,rii_sub,listing_open_price\n"
        "Good IPO,GOOD,Tech,listed,200,500,300,200,35,20,8,260\n"
        "Bad Listed,BAD,Tech,listed,200,500,300,200,10,5,3,\n"
        "Active IPO,ACTV,Auto,open,150,900,900,0,5,3,2,\n"
    )
    valid, errors = parse_ipo_csv(csv_text)
    assert len(valid) == 2
    assert len(errors) == 1


def test_api_endpoints_and_mocked_live_sync(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["listed_ipos"] == len(HISTORICAL_IPOS)

    # Mock live sync & market index fetch so pytest stays deterministic & offline
    monkeypatch.setattr(app_mod, "fetch_all_indices", lambda range_str="4y": {"NIFTY50": [("2026-12-22", 25300.0)], "INDIAVIX": [("2026-12-22", 13.5)]})
    monkeypatch.setattr(
        app_mod.TheIpoListSource,
        "fetch_ipos",
        lambda self, existing_complete_slugs=None: [
            {
                "name": "Mock Live Mainboard",
                "symbol": "MOCKMB",
                "slug": "mock-live-mainboard",
                "board": "mainboard",
                "sector": "General",
                "status": "closed",
                "issue_price": 400.0,
                "lot_size": 37,
                "issue_size_cr": None,
                "qib_sub": 90.0,
                "nii_sub": 45.0,
                "rii_sub": 12.0,
                "qib_day2": 3.0,
                "total_sub": 52.0,
                "source_url": "https://theipolist.in/ipo-details/mock-live-mainboard",
                "data_source": "The IPO List (theipolist.in)",
            }
        ],
    )
    s = client.post("/api/sync/live")
    assert s.status_code == 200
    assert s.json()["inserted"] == 1

    active = client.get("/api/ipos?status=active")
    assert active.status_code == 200
    items = active.json()["items"]
    assert len(items) == 1
    assert items[0]["estimate"]["model_tier"] == "qib_1f"
    assert items[0]["estimate"]["qib_surge_ratio"] == pytest.approx(30.0, abs=0.01)

    # Estimate endpoint works WITHOUT issue_size_cr (uses qib_1f)
    est = client.post("/api/estimate", json={
        "issue_price": 400, "qib_sub": 90, "nii_sub": 45, "rii_sub": 12, "lot_size": 37,
    })
    assert est.status_code == 200
    assert est.json()["model_tier"] == "qib_1f"

    # Model summary returns tier breakdown including qib_1f and honest skill metrics
    ms = client.get("/api/model/summary?tier=qib_1f&half_life_days=180&loss=huber")
    assert ms.status_code == 200
    assert "tiers" in ms.json()
    assert "qib_1f" in ms.json()["tiers"]
    assert "total_1f" in ms.json()["tiers"]

    # Accuracy endpoint compares out-of-sample estimate vs actual opening & naive baselines
    acc = client.get("/api/accuracy?tier=total_1f&half_life_days=180&loss=huber")
    assert acc.status_code == 200
    acc_data = acc.json()
    assert acc_data["overall"]["n_samples"] == len(HISTORICAL_IPOS)
    assert "naive_median_mae_pct" in acc_data["overall"]
    assert "mae_skill_pct" in acc_data["overall"]
    assert "spearman_rho" in acc_data["overall"]
    assert "always_positive_rate_pct" in acc_data["overall"]
    assert "current_year" in acc_data
    assert "bucket_stats" in acc_data
    assert 0.0 <= acc_data["overall"]["in_band_rate_pct"] <= 100.0
    sample_row = acc_data["rows"][0]
    assert sample_row["band_status"] in {"inside", "above", "below"}
    assert sample_row["price_diff_inr"] is not None

    # CSV import + export
    csv_bytes = (
        "name,symbol,sector,status,issue_price,issue_size_cr,qib_sub,nii_sub,rii_sub\n"
        "Imported Demo IPO,IMPDEMO,Pharma,upcoming,250,600,0,0,0\n"
    ).encode("utf-8")
    imp = client.post("/api/import/csv", files={"file": ("demo.csv", io.BytesIO(csv_bytes), "text/csv")})
    assert imp.status_code == 200
    assert imp.json()["inserted"] == 1

    exp = client.get("/api/export/csv")
    assert exp.status_code == 200
    assert "Imported Demo IPO" in exp.text


def test_market_wait_window_no_lookahead() -> None:
    from ipo_pulse.market_data import compute_wait_window_features

    nifty = [("2026-12-10", 25000.0), ("2026-12-11", 25250.0), ("2026-12-14", 25500.0), ("2026-12-15", 26000.0)]
    vix = [("2026-12-10", 14.0), ("2026-12-11", 13.5), ("2026-12-14", 15.0), ("2026-12-15", 20.0)]
    rows = [
        {"id": 1, "status": "listed", "close_date": "2026-12-11", "listing_date": "2026-12-15"},
        {"id": 2, "status": "closed", "close_date": "2026-12-11", "listing_date": "2026-12-18"},
        {"id": 3, "status": "open", "close_date": "2026-12-16", "listing_date": "2026-12-22"},
    ]
    out = compute_wait_window_features(rows, nifty, vix)
    # Listed on 12-15 must stop strictly at 12-14 (NOT 12-15!)
    assert out[1]["nifty_wait_ret"] == pytest.approx((25500.0 / 25250.0 - 1.0) * 100.0, abs=0.01)
    assert out[1]["vix_wait_chg"] == pytest.approx(1.5, abs=0.01)
    # Closed awaiting listing uses latest live close (12-15)
    assert out[2]["vix_wait_chg"] == pytest.approx(6.5, abs=0.01)
    # Open excluded
    assert 3 not in out


def test_walk_forward_strict_no_future_leakage(isolated_db: Path) -> None:
    rows = db.list_ipos(db_path=isolated_db)
    wf = fit_suite(rows, alpha=2.0, validation_mode="walk_forward")
    loo = fit_suite(rows, alpha=2.0, validation_mode="loocv")

    assert wf.total_1f is not None and loo.total_1f is not None
    # Walk-forward skips the initial warmup window, so n_evaluated < n_samples
    assert 0 < wf.total_1f.n_evaluated < wf.total_1f.n_samples
    assert wf.total_1f.validation_mode == "walk_forward"
    assert loo.total_1f.n_evaluated == loo.total_1f.n_samples

    # Mutating a strictly FUTURE IPO's listing gain must NOT alter an earlier IPO's WF prediction
    sorted_rows = sorted(
        [r for r in rows if r.get("status") == "listed" and r.get("listing_date")],
        key=lambda r: r["listing_date"],
    )
    newest_id = sorted_rows[-1]["id"]
    earliest_eval_name = wf.total_1f.backtest_rows[-1]["name"]
    earliest_before = next(r["predicted_gain_pct"] for r in wf.total_1f.backtest_rows if r["name"] == earliest_eval_name)

    tampered = [dict(r) for r in rows]
    for r in tampered:
        if r["id"] == newest_id:
            r["listing_open_price"] = None
            r["listing_gain_pct"] = 400.0
    wf_tampered = fit_suite(tampered, alpha=2.0, validation_mode="walk_forward")
    assert wf_tampered.total_1f is not None
    earliest_after = next(r["predicted_gain_pct"] for r in wf_tampered.total_1f.backtest_rows if r["name"] == earliest_eval_name)
    assert earliest_after == pytest.approx(earliest_before, abs=1e-6)


def test_snapshots_immutability_and_sub_dedup(isolated_db: Path) -> None:
    ipo = db.create_ipo({
        "name": "Snapshot Test IPO",
        "symbol": "SNAPT",
        "board": "mainboard",
        "status": "closed",
        "close_date": "2026-12-20",
        "listing_date": "2026-12-24",
        "issue_price": 100.0,
        "lot_size": 150,
        "issue_size_cr": 500.0,
        "qib_sub": 40.0,
        "nii_sub": 20.0,
        "rii_sub": 8.0,
        "total_sub": 25.0,
    }, db_path=isolated_db)

    snap1 = {
        "ipo_id": ipo["id"],
        "model_tier": "total_curved_vix",
        "loss": "huber",
        "half_life_days": 180.0,
        "issue_price": 100.0,
        "predicted_open_price": 115.0,
        "predicted_gain_pct": 15.0,
        "predicted_low_pct": 2.0,
        "predicted_high_pct": 28.0,
        "conviction_label": "Constructive",
    }
    snap2 = dict(snap1, predicted_gain_pct=55.0, predicted_open_price=155.0)
    assert db.save_forecast_snapshot_if_unlocked(snap1, db_path=isolated_db) is True
    assert db.save_forecast_snapshot_if_unlocked(snap2, db_path=isolated_db) is False

    # Mark IPO listed and confirm original locked forecast stays 15.0% and error computes cleanly
    db.update_ipo(ipo["id"], {"status": "listed", "listing_open_price": 125.0}, db_path=isolated_db)
    snaps = db.list_forecast_snapshots(db_path=isolated_db)
    assert len(snaps) == 1
    assert snaps[0]["predicted_gain_pct"] == 15.0
    assert snaps[0]["actual_gain_pct"] == pytest.approx(25.0, abs=0.01)
    assert snaps[0]["error_pct"] == pytest.approx(10.0, abs=0.01)
    assert snaps[0]["band_status"] == "inside"

    # Subscription snapshots deduplicate identical same-day readings
    open_ipo = db.create_ipo({
        "name": "Vel Test IPO",
        "status": "open",
        "issue_price": 200.0,
        "issue_size_cr": 300.0,
        "qib_sub": 1.5,
        "nii_sub": 2.0,
        "rii_sub": 3.0,
        "total_sub": 2.2,
    }, db_path=isolated_db)
    assert db.record_subscription_snapshots([open_ipo], db_path=isolated_db) == 1
    assert db.record_subscription_snapshots([open_ipo], db_path=isolated_db) == 0
    changed = dict(open_ipo, qib_sub=12.0, total_sub=6.5)
    assert db.record_subscription_snapshots([changed], db_path=isolated_db) == 1
    hist = db.get_subscription_history(open_ipo["id"], db_path=isolated_db)
    assert len(hist) == 2
    assert hist[-1]["qib_sub"] == 12.0


def test_rhp_parser_million_and_placeholder_patterns() -> None:
    from ipo_pulse.rhp_parser import parse_cover_page_text

    # Pattern 1: SEBI Abridged Prospectus style (millions table)
    anjali_text = (
        "DETAILS OF THE OFFER Fresh Issue: Up to 1,23,33,333 Equity Shares aggregating up to ₹ 9,250.00 million "
        "Offer for Sale: Up to 23,33,333 Equity Shares aggregating up to ₹ 1,750.00 million "
        "Total Offer Size: ₹ 11,000.00 million ELIGIBILITY FOR THE OFFER"
    )
    p1 = parse_cover_page_text(anjali_text, fallback_issue_price=750.0)
    assert p1["fresh_issue_cr"] == pytest.approx(925.0, abs=0.01)
    assert p1["ofs_cr"] == pytest.approx(175.0, abs=0.01)
    assert p1["issue_size_cr"] == pytest.approx(1100.0, abs=0.01)

    # Pattern 2: SME RHP with [●] rupee placeholder + price band + Not Applicable OFS (Pure Fresh)
    apar_text = (
        "PRICE BAND: ₹ 71.00 - ₹ 75.00 PER EQUITY SHARE. "
        "DETAILS OF THE ISSUE TYPE FRESH ISSUE SIZE OFFER FOR SALE SIZE TOTAL ISSUE SIZE ELIGIBILITY "
        "Fresh Issue 24,99,200 Equity Shares of face value of ₹ 10 each aggregating up to ₹ [●] Lakhs. "
        "Not Applicable 24,99,200 Equity Shares aggregating up to ₹ [●] Lakhs. "
        "The Issue is being made pursuant to Regulation 229(1)"
    )
    p2 = parse_cover_page_text(apar_text, fallback_issue_price=75.0)
    assert p2["price_band_low"] == 71.0
    assert p2["price_band_high"] == 75.0
    assert p2["issue_size_cr"] == pytest.approx(18.74, abs=0.02)
    assert p2["fresh_issue_cr"] == pytest.approx(18.74, abs=0.02)
    assert p2["ofs_cr"] == 0.0

    # Pattern 3: Pure Offer for Sale ("Not Applicable" Fresh Issue must NOT invert!)
    transline_text = (
        "DETAILS OF THE OFFER TO THE PUBLIC TYPE FRESH ISSUE SIZE SIZE OF THE OFFER FOR SALE TOTAL OFFER SIZE "
        "ELIGIBILITY AND RESERVATION AMONG QIBs, NIIs AND RIIs "
        "Offer for Sale Not Applicable Up to 16,191,500 Equity Shares of face value of ₹2 each aggregating up to ₹[●] million "
        "Initial public offer of up to 16,191,500 equity shares aggregating up to ₹[●] million. "
        "The Offer is being made in terms of Regulation 6(1)"
    )
    p3 = parse_cover_page_text(transline_text, fallback_issue_price=265.0)
    assert p3["fresh_issue_cr"] == 0.0
    assert p3["ofs_cr"] == pytest.approx(429.07, abs=0.02)
    assert p3["issue_size_cr"] == pytest.approx(429.07, abs=0.02)

    # Pattern 4: Both Fresh + OFS with 3 share counts adding up cleanly
    ujin_text = (
        "DETAILS OF THE OFFER TO THE PUBLIC TYPE FRESH ISSUE SIZE OFFER FOR SALE SIZE TOTAL OFFER SIZE ELIGIBILITY AND RESERVATIONS "
        "Fresh Issue and Offer for Sale Up to 11,869,100 Equity Shares aggregating up to ₹[●] million "
        "Up to 7,282,300 Equity Shares aggregating up to ₹[●] million "
        "Up to 19,151,400 Equity Shares aggregating up to ₹[●] million This Offer is being made"
    )
    p4 = parse_cover_page_text(ujin_text, fallback_issue_price=153.0)
    assert p4["fresh_issue_cr"] == pytest.approx(181.60, abs=0.05)
    assert p4["ofs_cr"] == pytest.approx(111.42, abs=0.05)
    assert p4["issue_size_cr"] == pytest.approx(293.02, abs=0.05)

    # Pattern 5: Pure Fresh with rupee amount and word-split "Not applicabl e"
    supreet_text = (
        "DETAILS OF THE ISSUE TO THE PUBLIC Type Fresh Issue size# Offer for Sale size Total Issue size "
        "Eligibility and Reservations among QIBs, NIIs and RIBs "
        "Fresh Issue Up to [●] Equity Shares aggregating up to ₹ 4,000.00 million "
        "Not applicabl e Up to [●] Equity Shares aggregating up to ₹ 4,000.00 million "
        "The Issue is being made pursuant to Regulation 6(1)"
    )
    p5 = parse_cover_page_text(supreet_text, fallback_issue_price=142.0)
    assert p5["fresh_issue_cr"] == 400.0
    assert p5["ofs_cr"] == 0.0
    assert p5["issue_size_cr"] == 400.0

    # Pattern 6: ZIP archive containing GID.pdf and RHP.pdf picks RHP.pdf
    import io
    import zipfile
    from ipo_pulse.rhp_parser import _pick_zip_pdf

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("RHP_DEMO/GID_DEMO.pdf", b"%PDF-gid" * 100)
        zf.writestr("RHP_DEMO/RHP_DEMO.pdf", b"%PDF-rhp" * 10)
    buf.seek(0)
    with zipfile.ZipFile(buf, "r") as zf:
        assert _pick_zip_pdf(zf) == "RHP_DEMO/RHP_DEMO.pdf"


def test_allocation_plan_and_alerts_unit(isolated_db: Path) -> None:
    from ipo_pulse.estimator import compute_alerts, compute_allocation_plan

    rows = db.list_ipos(db_path=isolated_db)
    suite = fit_suite(rows, alpha=2.0)
    active = [
        {
            "id": 101,
            "name": "Closed Strong IPO",
            "board": "mainboard",
            "status": "closed",
            "listing_date": "2026-12-23",
            "issue_price": 500.0,
            "lot_size": 30,
            "issue_size_cr": 1000.0,
            "qib_sub": 90.0,
            "nii_sub": 40.0,
            "rii_sub": 8.0,
            "total_sub": 45.0,
            "vix_wait_chg": 2.1,
        },
        {
            "id": 102,
            "name": "Open Day 3 IPO",
            "board": "mainboard",
            "status": "open",
            "close_date": "2026-12-23",
            "issue_price": 200.0,
            "lot_size": 75,
            "qib_sub": 25.0,
            "rii_sub": 5.0,
            "total_sub": 14.0,
        },
    ]
    plan = compute_allocation_plan(suite, active, category="retail", applications=2)
    assert len(plan) == 2
    assert plan[0]["name"] == "Closed Strong IPO"
    assert plan[0]["is_actionable"] is True
    assert plan[0]["expected_value_inr"] is not None
    assert plan[0]["total_blocked_capital_inr"] == 30000.0
    assert plan[1]["is_actionable"] is False

    alerts = compute_alerts(active, "2026-12-23")
    kinds = {a["kind"] for a in alerts}
    assert "listing_today" in kinds
    assert "vix_spike" in kinds
    assert "closing_today" in kinds


def test_v23_api_endpoints_and_mocked_rhp(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    created = client.post("/api/ipos", json={
        "name": "API v23 Closed IPO",
        "symbol": "V23IPO",
        "board": "mainboard",
        "status": "closed",
        "close_date": "2026-12-20",
        "listing_date": "2026-12-24",
        "issue_price": 400.0,
        "lot_size": 37,
        "issue_size_cr": 800.0,
        "qib_sub": 75.0,
        "nii_sub": 30.0,
        "rii_sub": 9.0,
        "total_sub": 38.0,
        "prospectus_url": "https://www.sebi.gov.in/example-rhp.pdf",
        "anchor_quality": 2.5,
        "anchor_notes": "Marquee domestic MFs",
    })
    assert created.status_code == 201
    ipo_id = created.json()["id"]

    # Lock forecast + verify idempotency
    lock1 = client.post("/api/snapshots/lock")
    assert lock1.status_code == 200
    assert lock1.json()["locked_new"] == 1
    lock2 = client.post("/api/snapshots/lock")
    assert lock2.json()["locked_new"] == 0

    snaps = client.get("/api/snapshots/forecasts")
    assert snaps.status_code == 200
    assert snaps.json()["summary"]["total_locked"] == 1

    # Allocation + alerts + history
    alloc = client.get("/api/allocation?category=snii&applications=1")
    assert alloc.status_code == 200
    assert alloc.json()["count"] == 1
    assert alloc.json()["items"][0]["capital_per_app_inr"] >= 200000.0

    alerts = client.get("/api/alerts")
    assert alerts.status_code == 200
    assert "alerts" in alerts.json()

    hist = client.get(f"/api/ipos/{ipo_id}/history")
    assert hist.status_code == 200
    assert hist.json()["ipo_id"] == ipo_id

    # Walk-forward accuracy endpoint
    wf_acc = client.get("/api/accuracy?tier=total_1f&mode=walk_forward")
    assert wf_acc.status_code == 200
    assert wf_acc.json()["validation_mode"] == "walk_forward"
    assert wf_acc.json()["overall"]["n_evaluated"] < wf_acc.json()["overall"]["n_samples"]

    # Anchor quality clearing via PATCH null
    cleared = client.patch(f"/api/ipos/{ipo_id}", json={"anchor_quality": None})
    assert cleared.status_code == 200
    assert cleared.json()["anchor_quality"] is None

    # Mocked RHP parse endpoint applies parsed fields cleanly
    monkeypatch.setattr(
        app_mod,
        "fetch_and_parse_rhp",
        lambda url, fallback_issue_price=None: {
            "issue_size_cr": 1100.0,
            "fresh_issue_cr": 925.0,
            "ofs_cr": 175.0,
            "price_band_low": 720.0,
            "price_band_high": 750.0,
            "resolved_pdf_url": url,
            "total_pages": 17,
            "warnings": [],
        },
    )
    rhp_res = client.post(f"/api/ipos/{ipo_id}/parse-rhp")
    assert rhp_res.status_code == 200
    assert rhp_res.json()["ipo"]["issue_size_cr"] == 1100.0
    assert rhp_res.json()["ipo"]["fresh_issue_cr"] == 925.0
    assert rhp_res.json()["ipo"]["ofs_cr"] == 175.0

    batch_rhp = client.post("/api/rhps/parse-active?reparse=true")
    assert batch_rhp.status_code == 200
    assert batch_rhp.json()["parsed_ok"] >= 1


def test_rhp_fundamentals_and_trajectory_projector(isolated_db: Path) -> None:
    from ipo_pulse.rhp_parser import parse_fundamentals_text

    ap_text = (
        "6. Summary of Restated Consolidated Financial Information "
        "(in ₹ in lakhs, unless otherwise stated) "
        "Particulars For the three months period ended June 30, 2026 Fiscal 2026 2025 2024 "
        "Revenue from Operations 2,750.26 14,400.00 11,500.00 10,000.00 "
        "Profit After Tax 332.98 1,500.00 1,100.00 800.00 "
        "Earnings Per Share - Basic (₹) 2.50 12.00 8.80 6.40 "
        "Return on Net Worth (%) 5.00% 28.00% 25.00% 22.00% "
        "Net Asset Value Per Equity Share (₹) 72.00 68.00 50.00 40.00 "
        "BASIS FOR ISSUE PRICE "
        "Listed peers "
        "Alpha Peer Limited Consolidated 12,000.00 10 420.00 42.00 10.00 10.00 18.00% 100.00 "
        "Beta Peer Ltd Standalone 15,000.00 10 380.00 38.00 10.00 10.00 15.00% 90.00 "
    )
    f = parse_fundamentals_text(ap_text, issue_price=240.0)
    assert f["rev_fy26_cr"] == pytest.approx(144.0, abs=0.01)
    assert f["rev_fy24_cr"] == pytest.approx(100.0, abs=0.01)
    assert f["rev_cagr_pct"] == pytest.approx(20.0, abs=0.1)
    assert f["fy26_eps"] == pytest.approx(12.0, abs=0.01)
    assert f["ipo_pe"] == pytest.approx(20.0, abs=0.01)
    assert f["peer_pe"] == pytest.approx(40.0, abs=0.01)
    assert f["ronw_pct"] == pytest.approx(28.0, abs=0.01)
    assert f["valuation_edge"] is not None and f["valuation_edge"] > 5.0
    assert "Peers 40.0x" in f["research_summary"]

    # Insert 7 multi-day listed IPOs so Day-1 and Day-2 projectors fit cleanly
    for i in range(7):
        mult = 1.0 + i * 1.5
        db.create_ipo({
            "name": f"Traj IPO {i}",
            "board": "mainboard",
            "status": "listed",
            "listing_date": f"2026-12-0{i+1}",
            "issue_price": 100.0,
            "issue_size_cr": 500.0,
            "qib_sub": 2.0 * mult,
            "nii_sub": 3.0 * mult,
            "rii_sub": 2.0 * mult,
            "total_sub": 3.0 * (mult ** 1.5),
            "qib_day1": 0.1 * mult,
            "nii_day1": 0.3 * mult,
            "rii_day1": 0.4 * mult,
            "total_day1": 0.3 * mult,
            "qib_day2": 0.5 * mult,
            "nii_day2": 2.0 * mult,
            "rii_day2": 1.8 * mult,
            "total_day2": 1.5 * mult,
            "listing_open_price": 100.0 + 3.0 * i,
        }, db_path=isolated_db)

    rows = db.list_ipos(db_path=isolated_db)
    suite = fit_suite(rows, alpha=2.0)
    assert suite.day1_proj is not None
    assert suite.day2_proj is not None

    # Open Day-2 IPO gets a projected Day-3 demand much higher than raw Day-2 bids
    est_open = estimate_from_suite(
        suite,
        issue_price=200.0,
        status="open",
        qib_sub=0.8,
        nii_sub=8.0,
        rii_sub=6.0,
        total_sub=4.5,
        sub_days_count=2,
        total_day2=4.5,
        nii_day2=8.0,
        rii_day2=6.0,
        qib_day2=0.8,
        valuation_edge=3.0,
        has_research=True,
    )
    assert est_open is not None
    assert est_open["is_partial_open"] is True
    assert est_open["projected_total_sub"] is not None
    assert est_open["projected_total_sub"] >= 4.5

    # Upcoming IPO with RHP valuation edge gets pre_open_research estimate even with 0 bids
    est_up = estimate_from_suite(
        suite,
        issue_price=240.0,
        status="upcoming",
        total_sub=0.0,
        valuation_edge=f["valuation_edge"],
        has_research=True,
    )
    assert est_up is not None
    assert est_up["model_tier"] == "pre_open_research"
    assert est_up["base_pct"] == pytest.approx(f["valuation_edge"], abs=0.01)
