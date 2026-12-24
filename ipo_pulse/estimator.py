"""Multi-tier Huber-robust recency-weighted IPO listing estimator & honest skill analyzer.

Trains strictly on verified **Mainboard** listed IPOs predicting log-return
``log1p(listing_gain_pct / 100)`` with:
  - Exponential recency weighting: ``w_i = 0.5 ** (age_days / half_life_days)``
  - Optional IRLS Huber-robust loss (``loss='huber'``, default ``delta=0.20``) so extreme
    bull-market or surprise-flop outliers don't skew typical IPO estimates.

Evidence-backed model tiers:
  1. `total_1f`  : log1p(total_sub) — largest sample (~240 mainboard IPOs, 2024–2026)
  2. `qib_1f`    : log1p(qib_sub)   — institutional-only signal (beats 3-feature on LOOCV)
  3. `demand_3f` : log1p(qib), log1p(nii), log1p(rii)
  4. `full_5f`   : log1p(qib), log1p(nii), log1p(rii), log1p(issue_size_cr), fresh_ratio

Timing safeguard:
  Still-open IPOs (`status == 'open'`) are mid-bidding (Day 1/2 partial QIB), so
  `estimate_from_suite()` suppresses misleading Final-Day-3 predictions and returns
  `model_tier = 'bidding_open'`. Users can still simulate what-if numbers in Custom Estimator.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from .config import BNII_MIN_INR, RETAIL_MAX_APPLICATION_INR, SNII_MIN_INR

FEATURE_NAMES = ["log_qib", "log_nii", "log_rii", "log_issue_size", "fresh_ratio"]
DEMAND_FEATURE_NAMES = ["log_qib", "log_nii", "log_rii"]
QIB_FEATURE_NAMES = ["log_qib"]
TOTAL_FEATURE_NAMES = ["log_total_sub"]

TOTAL_CURVED_VIX_FEATURE_NAMES = ["log_total_sub", "log_total_sub_sq", "vix_wait_chg"]

FEATURE_LABELS = {
    "log_qib": "QIB demand (log1p)",
    "log_nii": "NII / HNI demand (log1p)",
    "log_rii": "Retail demand (log1p)",
    "log_issue_size": "Issue size (₹ Cr, log1p)",
    "fresh_ratio": "Fresh issue ratio",
    "log_total_sub": "Overall demand (log1p)",
    "log_total_sub_sq": "Demand curve (log1p²)",
    "vix_wait_chg": "India VIX wait-window Δ",
}

MODEL_TIER_LABELS = {
    "full_5f": "Full 5-Factor Model",
    "demand_3f": "Demand Model (QIB+NII+RII)",
    "qib_1f": "QIB-Only Model",
    "total_1f": "Overall-Sub Model",
    "total_curved_vix": "Curved Sub + India VIX",
}

DEFAULT_HALF_LIFE_DAYS = 180.0
DEFAULT_LOSS = "huber"
DEFAULT_HUBER_DELTA = 0.20


def build_feature_vector(
    qib_sub: float,
    nii_sub: float,
    rii_sub: float,
    issue_size_cr: float,
    fresh_issue_cr: float | None = None,
) -> np.ndarray:
    size = max(float(issue_size_cr), 1.0)
    fresh = size if fresh_issue_cr is None else max(min(float(fresh_issue_cr), size), 0.0)
    return np.array(
        [
            math.log1p(max(float(qib_sub), 0.0)),
            math.log1p(max(float(nii_sub), 0.0)),
            math.log1p(max(float(rii_sub), 0.0)),
            math.log1p(size),
            fresh / size,
        ],
        dtype=np.float64,
    )


def _gain_pct_from_row(r: dict[str, Any]) -> float | None:
    if r.get("listing_open_price") is not None and r.get("issue_price") is not None:
        if float(r["issue_price"]) > 0 and float(r["listing_open_price"]) > 0:
            return ((float(r["listing_open_price"]) - float(r["issue_price"])) / float(r["issue_price"])) * 100.0
    if r.get("listing_gain_pct") is not None:
        return float(r["listing_gain_pct"])
    return None


def _parse_iso_date(val: str | None) -> date | None:
    if not val:
        return None
    try:
        return date.fromisoformat(str(val)[:10])
    except ValueError:
        return None


def _average_ranks(arr: np.ndarray) -> np.ndarray:
    n = len(arr)
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and arr[order[j + 1]] == arr[order[i]]:
            j += 1
        avg_rank = 0.5 * (i + j) + 1.0
        ranks[order[i : j + 1]] = avg_rank
        i = j + 1
    return ranks


def _spearman_rho(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 3 or len(a) != len(b):
        return 0.0
    ra = _average_ranks(np.asarray(a, dtype=np.float64))
    rb = _average_ranks(np.asarray(b, dtype=np.float64))
    ra_c = ra - ra.mean()
    rb_c = rb - rb.mean()
    denom = float(np.sqrt(np.sum(ra_c ** 2) * np.sum(rb_c ** 2)))
    if denom < 1e-12:
        return 0.0
    return float(np.sum(ra_c * rb_c) / denom)


def _compute_recency_weights(
    dates: list[date | None],
    half_life_days: float | None,
) -> np.ndarray:
    n = len(dates)
    if half_life_days is None or half_life_days <= 0:
        return np.ones(n, dtype=np.float64)
    valid = [d for d in dates if d is not None]
    if not valid:
        return np.ones(n, dtype=np.float64)
    newest = max(valid)
    weights = np.ones(n, dtype=np.float64)
    for i, d in enumerate(dates):
        if d is None:
            weights[i] = 0.5
        else:
            age = max((newest - d).days, 0)
            weights[i] = 0.5 ** (age / float(half_life_days))
    return weights


def _fit_weighted_ridge(
    X: np.ndarray,
    y: np.ndarray,
    alpha: float,
    sample_weights: np.ndarray | None = None,
    loss: str = DEFAULT_LOSS,
    huber_delta: float = DEFAULT_HUBER_DELTA,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, np.ndarray, float]:
    """Fit weighted standardized Ridge (L2 or IRLS Huber-robust) regression."""
    n, d = X.shape
    base_w = np.ones(n, dtype=np.float64) if sample_weights is None else np.asarray(sample_weights, dtype=np.float64)
    if float(base_w.sum()) <= 1e-12:
        base_w = np.ones(n, dtype=np.float64)

    bn = base_w / float(base_w.sum())
    mean = (bn[:, None] * X).sum(axis=0)
    var = (bn[:, None] * ((X - mean) ** 2)).sum(axis=0)
    std_safe = np.where(np.sqrt(var) < 1e-9, 1.0, np.sqrt(var))
    Xs = (X - mean) / std_safe

    use_huber = loss == "huber" and huber_delta > 0
    iters = 12 if use_huber else 1
    cur_w = base_w.copy()
    intercept = 0.0
    w_std = np.zeros(d, dtype=np.float64)
    A = np.eye(d, dtype=np.float64)

    for _ in range(iters):
        cwn = cur_w / float(cur_w.sum())
        intercept = float((cwn * y).sum())
        yc = y - intercept
        ws = cwn * float(n)
        Xsw = Xs * ws[:, None]
        A = Xsw.T @ Xs + alpha * np.eye(d)
        w_std = np.linalg.solve(A, Xsw.T @ yc)
        if not use_huber:
            break
        res = np.abs(y - (intercept + Xs @ w_std))
        h_mult = np.where(res <= huber_delta, 1.0, huber_delta / np.maximum(res, 1e-9))
        cur_w = base_w * h_mult

    preds = intercept + Xs @ w_std
    # Compute scale using base recency weights so prediction intervals reflect real spread
    ws_base = bn * float(n)
    res_std = float(np.sqrt(np.sum(ws_base * ((y - preds) ** 2)) / max(n - d - 1, 1)))
    if not math.isfinite(res_std):
        res_std = float(np.std(y - preds))
    return mean, std_safe, w_std, intercept, A, res_std


def _predict_from_fit(
    x: np.ndarray,
    mean: np.ndarray,
    std_safe: np.ndarray,
    w_std: np.ndarray,
    intercept: float,
) -> float:
    xs = (x - mean) / std_safe
    return float(intercept + xs @ w_std)


def _summarize_slice(rows: list[dict[str, Any]], label: str) -> dict[str, Any]:
    if not rows:
        return {"label": label, "count": 0}
    y = np.array([r["actual_gain_pct"] for r in rows], dtype=np.float64)
    p = np.array([r["predicted_gain_pct"] for r in rows], dtype=np.float64)
    err = y - p
    abs_err = np.abs(err)
    mae = float(np.mean(abs_err))
    med_y = float(np.median(y))
    naive_mae = float(np.mean(np.abs(y - med_y)))
    mae_skill = float((1.0 - mae / naive_mae) * 100.0) if naive_mae > 1e-9 else 0.0
    always_pos = float(np.mean(y > 0) * 100.0)
    dir_acc = float(np.mean((p > 0) == (y > 0)) * 100.0)
    return {
        "label": label,
        "count": len(rows),
        "mae_pct": round(mae, 2),
        "median_ae_pct": round(float(np.median(abs_err)), 2),
        "naive_median_pct": round(med_y, 2),
        "naive_median_mae_pct": round(naive_mae, 2),
        "mae_skill_pct": round(mae_skill, 1),
        "spearman_rho": round(_spearman_rho(p, y), 3),
        "mean_bias_pct": round(float(np.mean(err)), 2),
        "always_positive_rate_pct": round(always_pos, 1),
        "direction_accuracy_pct": round(dir_acc, 1),
        "in_band_rate_pct": round(
            float(np.mean([r["band_status"] == "inside" for r in rows]) * 100.0), 1
        ),
        "within_15pp_pct": round(float(np.mean(abs_err <= 15.0) * 100.0), 1),
    }


def _compute_bucket_calibration(
    rows: list[dict[str, Any]],
    tier: str,
) -> list[dict[str, Any]]:
    if tier in {"total_1f", "total_curved_vix"}:
        field = "total_sub"
        specs = [
            ("Total < 2x", lambda v: v < 2),
            ("Total 2x–10x", lambda v: 2 <= v < 10),
            ("Total 10x–50x", lambda v: 10 <= v < 50),
            ("Total 50x+", lambda v: v >= 50),
        ]
    else:
        field = "qib_sub"
        specs = [
            ("QIB < 5x", lambda v: v < 5),
            ("QIB 5x–20x", lambda v: 5 <= v < 20),
            ("QIB 20x–100x", lambda v: 20 <= v < 100),
            ("QIB 100x+", lambda v: v >= 100),
        ]
    out: list[dict[str, Any]] = []
    for label, pred in specs:
        items = [r for r in rows if r.get(field) is not None and pred(float(r[field]))]
        if not items:
            out.append({
                "bucket": label,
                "count": 0,
                "mean_pred_pct": None,
                "avg_gain_pct": None,
                "median_gain_pct": None,
                "bias_pct": None,
                "mae_pct": None,
                "hit_rate_pct": None,
            })
            continue
        actuals = np.array([r["actual_gain_pct"] for r in items], dtype=np.float64)
        preds = np.array([r["predicted_gain_pct"] for r in items], dtype=np.float64)
        err = actuals - preds
        out.append({
            "bucket": label,
            "count": len(items),
            "mean_pred_pct": round(float(preds.mean()), 2),
            "avg_gain_pct": round(float(actuals.mean()), 2),
            "median_gain_pct": round(float(np.median(actuals)), 2),
            "bias_pct": round(float(err.mean()), 2),
            "mae_pct": round(float(np.abs(err).mean()), 2),
            "hit_rate_pct": round(float((actuals > 0).mean() * 100.0), 1),
        })
    return out


@dataclass
class FittedModel:
    tier: str
    feature_names: list[str]
    n_samples: int
    n_evaluated: int
    validation_mode: str
    alpha: float
    loss: str
    half_life_days: float | None
    mean: np.ndarray
    std_safe: np.ndarray
    w_std: np.ndarray
    intercept: float
    A_inv: np.ndarray
    loocv_mae: float
    loocv_median_ae: float
    loocv_rmse: float
    loocv_r2: float
    naive_median_mae: float
    mae_skill_pct: float
    spearman_rho: float
    always_positive_rate: float
    mean_bias: float
    direction_accuracy: float
    in_band_rate: float
    within_10pp_rate: float
    within_15pp_rate: float
    within_20pp_rate: float
    avg_price_error_inr: float | None
    residual_std: float
    recent_summary: dict[str, Any]
    current_year_summary: dict[str, Any]
    backtest_rows: list[dict[str, Any]]
    feature_weights: list[dict[str, Any]]
    bucket_stats: list[dict[str, Any]]
    X_raw: np.ndarray
    y_raw: np.ndarray
    names: list[str]
    listed_records: list[dict[str, Any]]

    def to_summary(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "model_label": MODEL_TIER_LABELS.get(self.tier, self.tier),
            "n_samples": self.n_samples,
            "n_evaluated": self.n_evaluated,
            "validation_mode": self.validation_mode,
            "target_space": "log_return",
            "loss": self.loss,
            "alpha": round(self.alpha, 3),
            "half_life_days": self.half_life_days,
            "intercept_pct": round((math.exp(self.intercept) - 1.0) * 100.0, 2),
            "loocv_mae_pct": round(self.loocv_mae, 2),
            "loocv_median_ae_pct": round(self.loocv_median_ae, 2),
            "loocv_rmse_pct": round(self.loocv_rmse, 2),
            "loocv_r2": round(self.loocv_r2, 3),
            "naive_median_mae_pct": round(self.naive_median_mae, 2),
            "mae_skill_pct": round(self.mae_skill_pct, 1),
            "spearman_rho": round(self.spearman_rho, 3),
            "always_positive_rate_pct": round(self.always_positive_rate, 1),
            "mean_bias_pct": round(self.mean_bias, 2),
            "direction_accuracy_pct": round(self.direction_accuracy, 1),
            "in_band_rate_pct": round(self.in_band_rate, 1),
            "within_10pp_pct": round(self.within_10pp_rate, 1),
            "within_15pp_pct": round(self.within_15pp_rate, 1),
            "within_20pp_pct": round(self.within_20pp_rate, 1),
            "avg_price_error_inr": round(self.avg_price_error_inr, 2) if self.avg_price_error_inr is not None else None,
            "residual_std_pct": round(self.residual_std * 100.0, 2),
            "avg_actual_gain_pct": round(float(self.y_raw.mean()), 2),
            "median_actual_gain_pct": round(float(np.median(self.y_raw)), 2),
            "positive_listing_rate_pct": round(float((self.y_raw > 0).mean() * 100.0), 1),
            "recent_15": self.recent_summary,
            "current_year": self.current_year_summary,
            "feature_weights": self.feature_weights,
            "bucket_stats": self.bucket_stats,
            "backtest_rows": self.backtest_rows,
        }


@dataclass
class TrajectoryModel:
    day_label: str
    n_samples: int
    mean: np.ndarray
    std_safe: np.ndarray
    w_std: np.ndarray
    intercept: float

    def predict_final_sub(self, nii: float, rii: float, total: float, qib: float) -> float:
        x = np.array(
            [
                math.log1p(max(float(nii), 0.0)),
                math.log1p(max(float(rii), 0.0)),
                math.log1p(max(float(total), 0.0)),
                math.log1p(max(float(qib), 0.0)),
            ],
            dtype=np.float64,
        )
        xs = (x - self.mean) / self.std_safe
        pred_log = max(min(float(self.intercept + xs @ self.w_std), 6.2), 0.0)
        return round(max(math.expm1(pred_log), 0.0), 2)


@dataclass
class EstimatorSuite:
    full_5f: FittedModel | None
    demand_3f: FittedModel | None
    qib_1f: FittedModel | None
    total_1f: FittedModel | None
    total_curved_vix: FittedModel | None
    day1_proj: TrajectoryModel | None = None
    day2_proj: TrajectoryModel | None = None

    @property
    def primary(self) -> FittedModel | None:
        return self.total_curved_vix or self.total_1f or self.qib_1f or self.full_5f or self.demand_3f


def _fit_tier(
    records: list[dict[str, Any]],
    tier: str,
    feature_names: list[str],
    extractor,
    alpha: float,
    half_life_days: float | None = DEFAULT_HALF_LIFE_DAYS,
    loss: str = DEFAULT_LOSS,
    validation_mode: str = "loocv",
    min_samples: int = 6,
) -> FittedModel | None:
    usable: list[dict[str, Any]] = []
    X_list: list[np.ndarray] = []
    y_pct_list: list[float] = []
    y_log_list: list[float] = []
    date_list: list[date | None] = []

    for r in records:
        if r.get("status") != "listed":
            continue
        if (r.get("board") or "mainboard").lower() != "mainboard":
            continue
        gain_pct = _gain_pct_from_row(r)
        if gain_pct is None or gain_pct <= -95.0:
            continue
        x = extractor(r)
        if x is None:
            continue
        usable.append(r)
        X_list.append(x)
        y_pct_list.append(gain_pct)
        y_log_list.append(math.log1p(gain_pct / 100.0))
        date_list.append(_parse_iso_date(r.get("listing_date") or r.get("close_date")))

    if len(usable) < min_samples:
        return None

    X = np.vstack(X_list)
    y_pct = np.array(y_pct_list, dtype=np.float64)
    y_log = np.array(y_log_list, dtype=np.float64)
    n = len(y_pct)
    weights = _compute_recency_weights(date_list, half_life_days)
    min_band = 0.12 if tier in {"total_1f", "total_curved_vix"} else 0.08

    # Full fit (recency-weighted + Huber or L2)
    mean, std_safe, w_std, intercept, A, _ = _fit_weighted_ridge(
        X, y_log, alpha, weights, loss=loss
    )
    A_inv = np.linalg.inv(A)

    # Validation: LOOCV (all rows) or strict Walk-Forward (past listing_date ONLY!)
    eval_indices: list[int] = []
    loo_log_preds: list[float] = []
    loo_low_pct: list[float] = []
    loo_high_pct: list[float] = []

    if validation_mode == "walk_forward":
        iso_dates = [d.isoformat() if d is not None else "" for d in date_list]
        min_train = max(12, min(25, n // 3))
        order = sorted(range(n), key=lambda idx: iso_dates[idx])
        for i in order:
            d_i = iso_dates[i]
            if not d_i:
                continue
            train_idx = [j for j in order if iso_dates[j] and iso_dates[j] < d_i]
            if len(train_idx) < min_train:
                continue
            mask = np.array(train_idx, dtype=int)
            m_i, s_i, w_i, b_i, A_i, rstd_i = _fit_weighted_ridge(
                X[mask], y_log[mask], alpha, weights[mask], loss=loss
            )
            log_pred = max(min(_predict_from_fit(X[i], m_i, s_i, w_i, b_i), 2.2), -1.5)
            xs_i = (X[i] - m_i) / s_i
            lev_i = float(xs_i @ np.linalg.inv(A_i) @ xs_i)
            se_i = rstd_i * math.sqrt(1.0 + (1.0 / len(train_idx)) + max(lev_i, 0.0))
            half_i = min(max(se_i, min_band), 0.50)
            eval_indices.append(i)
            loo_log_preds.append(log_pred)
            loo_low_pct.append((math.exp(max(log_pred - half_i, -1.5)) - 1.0) * 100.0)
            loo_high_pct.append((math.exp(min(log_pred + half_i, 2.5)) - 1.0) * 100.0)
        if not eval_indices:
            return None
    else:
        for i in range(n):
            mask = np.arange(n) != i
            m_i, s_i, w_i, b_i, A_i, rstd_i = _fit_weighted_ridge(
                X[mask], y_log[mask], alpha, weights[mask], loss=loss
            )
            log_pred = max(min(_predict_from_fit(X[i], m_i, s_i, w_i, b_i), 2.2), -1.5)
            xs_i = (X[i] - m_i) / s_i
            lev_i = float(xs_i @ np.linalg.inv(A_i) @ xs_i)
            se_i = rstd_i * math.sqrt(1.0 + (1.0 / (n - 1)) + max(lev_i, 0.0))
            half_i = min(max(se_i, min_band), 0.50)
            eval_indices.append(i)
            loo_log_preds.append(log_pred)
            loo_low_pct.append((math.exp(max(log_pred - half_i, -1.5)) - 1.0) * 100.0)
            loo_high_pct.append((math.exp(min(log_pred + half_i, 2.5)) - 1.0) * 100.0)

    ev_idx = np.array(eval_indices, dtype=int)
    y_ev_pct = y_pct[ev_idx]
    y_ev_log = y_log[ev_idx]
    loo_log_arr = np.array(loo_log_preds, dtype=np.float64)
    loo_low_arr = np.array(loo_low_pct, dtype=np.float64)
    loo_high_arr = np.array(loo_high_pct, dtype=np.float64)

    loo_pct_preds = (np.exp(np.clip(loo_log_arr, -2.5, 2.5)) - 1.0) * 100.0
    residuals_pct = y_ev_pct - loo_pct_preds
    residuals_log = y_ev_log - loo_log_arr
    abs_err = np.abs(residuals_pct)
    mae = float(np.mean(abs_err))
    med_ae = float(np.median(abs_err))
    rmse = float(np.sqrt(np.mean(residuals_pct ** 2)))
    mean_bias = float(np.mean(residuals_pct))
    med_y = float(np.median(y_ev_pct))
    naive_median_mae = float(np.mean(np.abs(y_ev_pct - med_y)))
    mae_skill_pct = float((1.0 - mae / naive_median_mae) * 100.0) if naive_median_mae > 1e-9 else 0.0
    spearman = _spearman_rho(loo_pct_preds, y_ev_pct)
    always_pos = float(np.mean(y_ev_pct > 0) * 100.0)

    ss_tot = float(np.sum((y_ev_pct - y_ev_pct.mean()) ** 2))
    r2 = float(1.0 - np.sum(residuals_pct ** 2) / ss_tot) if ss_tot > 1e-9 else 0.0
    dof = max(len(ev_idx) - X.shape[1] - 1, 1)
    residual_std = float(np.sqrt(np.sum(residuals_log ** 2) / dof))
    direction_acc = float(np.mean((loo_pct_preds > 0) == (y_ev_pct > 0)) * 100.0)
    in_band_flags = (y_ev_pct >= loo_low_arr) & (y_ev_pct <= loo_high_arr)
    in_band_rate = float(np.mean(in_band_flags) * 100.0)
    w10 = float(np.mean(abs_err <= 10.0) * 100.0)
    w15 = float(np.mean(abs_err <= 15.0) * 100.0)
    w20 = float(np.mean(abs_err <= 20.0) * 100.0)

    backtest_rows = []
    price_errors = []
    for pos, i in enumerate(eval_indices):
        r = usable[i]
        issue_price = float(r["issue_price"]) if r.get("issue_price") else None
        actual_gain = float(y_ev_pct[pos])
        pred_gain = float(loo_pct_preds[pos])
        low_g = float(loo_low_arr[pos])
        high_g = float(loo_high_arr[pos])
        error = actual_gain - pred_gain
        pred_open = round(max(issue_price * (1.0 + pred_gain / 100.0), 0.01), 2) if issue_price else None
        actual_open = (
            round(float(r["listing_open_price"]), 2)
            if r.get("listing_open_price") is not None
            else (round(issue_price * (1.0 + actual_gain / 100.0), 2) if issue_price else None)
        )
        price_diff = round(actual_open - pred_open, 2) if (actual_open is not None and pred_open is not None) else None
        if price_diff is not None:
            price_errors.append(abs(price_diff))

        if actual_gain < low_g:
            band_status = "below"
        elif actual_gain > high_g:
            band_status = "above"
        else:
            band_status = "inside"

        backtest_rows.append({
            "id": r.get("id"),
            "name": r["name"],
            "symbol": r.get("symbol"),
            "sector": r.get("sector"),
            "board": r.get("board") or "mainboard",
            "listing_date": r.get("listing_date"),
            "issue_price": round(issue_price, 2) if issue_price else None,
            "issue_size_cr": round(float(r["issue_size_cr"]), 2) if r.get("issue_size_cr") else None,
            "qib_sub": round(float(r["qib_sub"]), 2) if r.get("qib_sub") is not None else None,
            "nii_sub": round(float(r["nii_sub"]), 2) if r.get("nii_sub") is not None else None,
            "rii_sub": round(float(r["rii_sub"]), 2) if r.get("rii_sub") is not None else None,
            "total_sub": round(float(r["total_sub"]), 2) if r.get("total_sub") is not None else None,
            "actual_open_price": actual_open,
            "actual_gain_pct": round(actual_gain, 2),
            "predicted_open_price": pred_open,
            "predicted_gain_pct": round(pred_gain, 2),
            "predicted_low_pct": round(low_g, 2),
            "predicted_high_pct": round(high_g, 2),
            "band_status": band_status,
            "error_pct": round(error, 2),
            "abs_error_pct": round(abs(error), 2),
            "price_diff_inr": price_diff,
            "direction_hit": bool((pred_gain > 0) == (actual_gain > 0)),
            "source_url": r.get("source_url"),
            "recency_weight": round(float(weights[i]), 3),
        })
    backtest_rows.sort(key=lambda row: row.get("listing_date") or "", reverse=True)

    recent_summary = _summarize_slice(backtest_rows[:15], "Last 15 Listed")
    valid_years = [int(r["listing_date"][:4]) for r in backtest_rows if r.get("listing_date")]
    latest_year = str(max(valid_years)) if valid_years else ""
    year_rows = [r for r in backtest_rows if (r.get("listing_date") or "").startswith(latest_year)] if latest_year else []
    current_year_summary = _summarize_slice(year_rows, f"{latest_year} Only")

    feature_weights = [
        {
            "feature": fname,
            "label": FEATURE_LABELS[fname],
            "standardized_weight": round(float(coef * 100.0), 2),
            "mean": round(float(f_mean), 3),
            "std": round(float(f_std), 3),
        }
        for fname, coef, f_mean, f_std in zip(feature_names, w_std, mean, std_safe)
    ]

    enriched = []
    for i, r in enumerate(usable):
        copy = dict(r)
        copy["listing_gain_pct"] = float(y_pct[i])
        enriched.append(copy)

    return FittedModel(
        tier=tier,
        feature_names=feature_names,
        n_samples=n,
        n_evaluated=len(eval_indices),
        validation_mode=validation_mode,
        alpha=alpha,
        loss=loss,
        half_life_days=half_life_days,
        mean=mean,
        std_safe=std_safe,
        w_std=w_std,
        intercept=intercept,
        A_inv=A_inv,
        loocv_mae=mae,
        loocv_median_ae=med_ae,
        loocv_rmse=rmse,
        loocv_r2=r2,
        naive_median_mae=naive_median_mae,
        mae_skill_pct=mae_skill_pct,
        spearman_rho=spearman,
        always_positive_rate=always_pos,
        mean_bias=mean_bias,
        direction_accuracy=direction_acc,
        in_band_rate=in_band_rate,
        within_10pp_rate=w10,
        within_15pp_rate=w15,
        within_20pp_rate=w20,
        avg_price_error_inr=float(np.mean(price_errors)) if price_errors else None,
        residual_std=residual_std,
        recent_summary=recent_summary,
        current_year_summary=current_year_summary,
        backtest_rows=backtest_rows,
        feature_weights=feature_weights,
        bucket_stats=_compute_bucket_calibration(backtest_rows, tier),
        X_raw=X,
        y_raw=y_pct,
        names=[r["name"] for r in usable],
        listed_records=enriched,
    )


def _extract_full(r: dict[str, Any]) -> np.ndarray | None:
    if (
        r.get("issue_size_cr") is None
        or float(r["issue_size_cr"]) <= 0
        or r.get("qib_sub") is None
        or r.get("nii_sub") is None
        or r.get("rii_sub") is None
    ):
        return None
    fresh = r.get("fresh_issue_cr")
    return build_feature_vector(
        r["qib_sub"],
        r["nii_sub"],
        r["rii_sub"],
        r["issue_size_cr"],
        fresh if fresh is not None else r["issue_size_cr"],
    )


def _extract_demand(r: dict[str, Any]) -> np.ndarray | None:
    if r.get("qib_sub") is None or r.get("nii_sub") is None or r.get("rii_sub") is None:
        return None
    return np.array(
        [
            math.log1p(max(float(r["qib_sub"]), 0.0)),
            math.log1p(max(float(r["nii_sub"]), 0.0)),
            math.log1p(max(float(r["rii_sub"]), 0.0)),
        ],
        dtype=np.float64,
    )


def _extract_qib(r: dict[str, Any]) -> np.ndarray | None:
    if r.get("qib_sub") is None:
        return None
    return np.array([math.log1p(max(float(r["qib_sub"]), 0.0))], dtype=np.float64)


def _extract_total(r: dict[str, Any]) -> np.ndarray | None:
    tot = r.get("total_sub")
    if tot is None:
        return None
    return np.array([math.log1p(max(float(tot), 0.0))], dtype=np.float64)


def _extract_total_curved_vix(r: dict[str, Any]) -> np.ndarray | None:
    tot = r.get("total_sub")
    if tot is None or r.get("vix_wait_chg") is None:
        return None
    lt = math.log1p(max(float(tot), 0.0))
    return np.array([lt, lt * lt, float(r["vix_wait_chg"])], dtype=np.float64)


def _fit_trajectory_tier(
    records: list[dict[str, Any]],
    day: int,
    alpha: float = 2.0,
    min_samples: int = 6,
) -> TrajectoryModel | None:
    """Fit Day-1 or Day-2 NII/RII/Total/QIB -> log1p(final_total_sub) Ridge projector."""
    X_list: list[np.ndarray] = []
    y_list: list[float] = []
    k_nii = "nii_day1" if day == 1 else "nii_day2"
    k_rii = "rii_day1" if day == 1 else "rii_day2"
    k_tot = "total_day1" if day == 1 else "total_day2"
    k_qib = "qib_day1" if day == 1 else "qib_day2"

    for r in records:
        if r.get("status") != "listed" or (r.get("board") or "mainboard").lower() != "mainboard":
            continue
        tot_f = r.get("total_sub")
        tot_d = r.get(k_tot)
        nii_d = r.get(k_nii)
        rii_d = r.get(k_rii)
        if tot_f is None or tot_d is None or nii_d is None or rii_d is None:
            continue
        X_list.append(
            np.array(
                [
                    math.log1p(max(float(nii_d), 0.0)),
                    math.log1p(max(float(rii_d), 0.0)),
                    math.log1p(max(float(tot_d), 0.0)),
                    math.log1p(max(float(r.get(k_qib) or 0.0), 0.0)),
                ],
                dtype=np.float64,
            )
        )
        y_list.append(math.log1p(max(float(tot_f), 0.0)))

    if len(X_list) < min_samples:
        return None
    X = np.vstack(X_list)
    y = np.array(y_list, dtype=np.float64)
    mean, std_safe, w_std, intercept, _, _ = _fit_weighted_ridge(
        X, y, alpha=alpha, loss="huber", huber_delta=0.50
    )
    return TrajectoryModel(
        day_label=f"Day {day} pace",
        n_samples=len(y),
        mean=mean,
        std_safe=std_safe,
        w_std=w_std,
        intercept=intercept,
    )


def fit_suite(
    records: list[dict[str, Any]],
    alpha: float = 2.0,
    half_life_days: float | None = DEFAULT_HALF_LIFE_DAYS,
    loss: str = DEFAULT_LOSS,
    validation_mode: str = "loocv",
) -> EstimatorSuite:
    """Fit all 5 model tiers + Day 1/Day 2 final-demand projectors."""
    kw = {"alpha": alpha, "half_life_days": half_life_days, "loss": loss, "validation_mode": validation_mode}
    return EstimatorSuite(
        full_5f=_fit_tier(records, "full_5f", FEATURE_NAMES, _extract_full, **kw),
        demand_3f=_fit_tier(records, "demand_3f", DEMAND_FEATURE_NAMES, _extract_demand, **kw),
        qib_1f=_fit_tier(records, "qib_1f", QIB_FEATURE_NAMES, _extract_qib, alpha=max(alpha, 1.0), half_life_days=half_life_days, loss=loss, validation_mode=validation_mode),
        total_1f=_fit_tier(records, "total_1f", TOTAL_FEATURE_NAMES, _extract_total, alpha=max(alpha, 1.0), half_life_days=half_life_days, loss=loss, validation_mode=validation_mode),
        total_curved_vix=_fit_tier(records, "total_curved_vix", TOTAL_CURVED_VIX_FEATURE_NAMES, _extract_total_curved_vix, **kw),
        day1_proj=_fit_trajectory_tier(records, day=1, alpha=alpha),
        day2_proj=_fit_trajectory_tier(records, day=2, alpha=alpha),
    )


def fit_and_backtest(
    records: list[dict[str, Any]],
    alpha: float = 2.0,
    half_life_days: float | None = DEFAULT_HALF_LIFE_DAYS,
    loss: str = DEFAULT_LOSS,
) -> FittedModel:
    model = _fit_tier(records, "full_5f", FEATURE_NAMES, _extract_full, alpha=alpha, half_life_days=half_life_days, loss=loss)
    if model is None:
        raise ValueError("Need at least 6 listed mainboard IPO records with issue size and demand breakdown.")
    return model


def _run_model_prediction(
    model: FittedModel,
    x: np.ndarray,
    *,
    issue_price: float,
    lot_size: int | None = None,
    board: str = "mainboard",
    anchor_quality: float = 0.0,
    valuation_edge: float = 0.0,
    market_regime: float = 0.0,
    qib_surge_ratio: float | None = None,
) -> dict[str, Any]:
    xs = (x - model.mean) / model.std_safe
    raw_log_pred = float(model.intercept + xs @ model.w_std)
    raw_log_pred_clamped = max(min(raw_log_pred, 2.2), -1.5)
    raw_pred_pct = (math.exp(raw_log_pred_clamped) - 1.0) * 100.0

    leverage = float(xs @ model.A_inv @ xs)
    pred_se_log = model.residual_std * math.sqrt(1.0 + (1.0 / model.n_samples) + max(leverage, 0.0))
    min_band = 0.12 if model.tier in {"total_1f", "total_curved_vix"} else 0.08
    band_half_log = min(max(pred_se_log, min_band), 0.50)

    overlay_total = float(anchor_quality + valuation_edge + market_regime)
    surge_note = None
    if qib_surge_ratio is not None:
        if qib_surge_ratio >= 5.0:
            surge_note = f"Strong late QIB surge ({qib_surge_ratio:.1f}x vs Day 2)."
        elif qib_surge_ratio >= 2.0:
            surge_note = f"Healthy late QIB follow-through ({qib_surge_ratio:.1f}x vs Day 2)."
        else:
            surge_note = f"Muted late QIB build ({qib_surge_ratio:.1f}x vs Day 2)."

    low_gain_pct = (math.exp(max(raw_log_pred_clamped - band_half_log, -1.5)) - 1.0) * 100.0 + overlay_total
    base_gain_pct = raw_pred_pct + overlay_total
    high_gain_pct = (math.exp(min(raw_log_pred_clamped + band_half_log, 2.5)) - 1.0) * 100.0 + overlay_total
    band_half_approx_pct = (high_gain_pct - low_gain_pct) / 2.0

    def to_price(gain_pct: float) -> float:
        return round(max(issue_price * (1.0 + gain_pct / 100.0), 1.0), 2)

    low_price = to_price(low_gain_pct)
    base_price = to_price(base_gain_pct)
    high_price = to_price(high_gain_pct)

    contributions = []
    for i, fname in enumerate(model.feature_names):
        contrib = float(xs[i] * model.w_std[i] * 100.0)
        contributions.append({
            "label": FEATURE_LABELS[fname],
            "kind": "model",
            "value_pct": round(contrib, 2),
        })
    if anchor_quality:
        contributions.append({"label": "Anchor quality overlay", "kind": "overlay", "value_pct": round(anchor_quality, 2)})
    if valuation_edge:
        contributions.append({"label": "Valuation vs peers overlay", "kind": "overlay", "value_pct": round(valuation_edge, 2)})
    if market_regime:
        contributions.append({"label": "Market regime overlay", "kind": "overlay", "value_pct": round(market_regime, 2)})

    Xs_train = (model.X_raw - model.mean) / model.std_safe
    dists = np.linalg.norm(Xs_train - xs, axis=1)
    top_idx = np.argsort(dists)[:4]
    comparables = []
    for idx in top_idx:
        rec = model.listed_records[int(idx)]
        comparables.append({
            "id": rec.get("id"),
            "name": rec["name"],
            "symbol": rec.get("symbol"),
            "sector": rec.get("sector"),
            "listing_date": rec.get("listing_date"),
            "issue_size_cr": round(float(rec["issue_size_cr"]), 2) if rec.get("issue_size_cr") else None,
            "qib_sub": round(float(rec["qib_sub"]), 2) if rec.get("qib_sub") is not None else None,
            "nii_sub": round(float(rec["nii_sub"]), 2) if rec.get("nii_sub") is not None else None,
            "rii_sub": round(float(rec["rii_sub"]), 2) if rec.get("rii_sub") is not None else None,
            "actual_gain_pct": round(float(rec["listing_gain_pct"]), 2),
            "distance": round(float(dists[int(idx)]), 2),
        })

    if base_gain_pct >= 30:
        conviction = "Strong Demand"
    elif base_gain_pct >= 10:
        conviction = "Constructive"
    elif base_gain_pct >= 0:
        conviction = "Neutral / Modest"
    else:
        conviction = "Cautious"

    lot_pnl = None
    if lot_size and lot_size > 0:
        lot_cost = issue_price * lot_size
        lot_pnl = {
            "lot_size": lot_size,
            "lot_cost_inr": round(lot_cost, 2),
            "low_pnl_inr": round((low_price - issue_price) * lot_size, 2),
            "base_pnl_inr": round((base_price - issue_price) * lot_size, 2),
            "high_pnl_inr": round((high_price - issue_price) * lot_size, 2),
        }

    board_warning = (
        "Estimated using Mainboard historical data — SME IPOs have much higher listing volatility."
        if (board or "mainboard").lower() == "sme"
        else None
    )

    return {
        "disclaimer": (
            "Statistical model estimate derived from historical public subscription and "
            "issue-structure data — NOT a grey market quote or investment advice."
        ),
        "model_tier": model.tier,
        "model_label": MODEL_TIER_LABELS.get(model.tier, model.tier),
        "loss": model.loss,
        "baseline_model_gain_pct": round(raw_pred_pct, 2),
        "overlay_adjustment_pct": round(overlay_total, 2),
        "estimated_gain_pct": {
            "low": round(low_gain_pct, 2),
            "base": round(base_gain_pct, 2),
            "high": round(high_gain_pct, 2),
        },
        "estimated_listing_price_inr": {
            "low": low_price,
            "base": base_price,
            "high": high_price,
        },
        "prediction_band_half_pct": round(band_half_approx_pct, 2),
        "model_intercept_log_pct": round(model.intercept * 100.0, 2),
        "model_intercept_pct": round((math.exp(model.intercept) - 1.0) * 100.0, 2),
        "conviction_label": conviction,
        "out_of_range_warning": bool(np.any(np.abs(xs) > 3.0)),
        "board_warning": board_warning,
        "leverage": round(leverage, 3),
        "qib_surge_note": surge_note,
        "qib_surge_ratio": round(qib_surge_ratio, 2) if qib_surge_ratio is not None else None,
        "contributions": contributions,
        "comparables": comparables,
        "lot_pnl": lot_pnl,
        "model_quality": {
            "n_samples": model.n_samples,
            "half_life_days": model.half_life_days,
            "loss": model.loss,
            "loocv_mae_pct": round(model.loocv_mae, 2),
            "mae_skill_pct": round(model.mae_skill_pct, 1),
            "spearman_rho": round(model.spearman_rho, 3),
            "loocv_rmse_pct": round(model.loocv_rmse, 2),
            "loocv_r2": round(model.loocv_r2, 3),
            "direction_accuracy_pct": round(model.direction_accuracy, 1),
            "in_band_rate_pct": round(model.in_band_rate, 1),
        },
    }


def estimate_listing(
    model: FittedModel,
    *,
    issue_price: float,
    issue_size_cr: float,
    qib_sub: float,
    nii_sub: float,
    rii_sub: float,
    fresh_issue_cr: float | None = None,
    lot_size: int | None = None,
    board: str = "mainboard",
    anchor_quality: float = 0.0,
    valuation_edge: float = 0.0,
    market_regime: float = 0.0,
    qib_surge_ratio: float | None = None,
) -> dict[str, Any]:
    x = build_feature_vector(
        qib_sub=qib_sub,
        nii_sub=nii_sub,
        rii_sub=rii_sub,
        issue_size_cr=issue_size_cr,
        fresh_issue_cr=fresh_issue_cr,
    )
    return _run_model_prediction(
        model,
        x,
        issue_price=issue_price,
        lot_size=lot_size,
        board=board,
        anchor_quality=anchor_quality,
        valuation_edge=valuation_edge,
        market_regime=market_regime,
        qib_surge_ratio=qib_surge_ratio,
    )


def estimate_from_suite(
    suite: EstimatorSuite,
    *,
    issue_price: float | None,
    issue_size_cr: float | None = None,
    fresh_issue_cr: float | None = None,
    qib_sub: float | None = None,
    nii_sub: float | None = None,
    rii_sub: float | None = None,
    total_sub: float | None = None,
    lot_size: int | None = None,
    board: str = "mainboard",
    status: str = "open",
    qib_day1: float | None = None,
    qib_day2: float | None = None,
    nii_day1: float | None = None,
    rii_day1: float | None = None,
    total_day1: float | None = None,
    nii_day2: float | None = None,
    rii_day2: float | None = None,
    total_day2: float | None = None,
    sub_days_count: int | None = None,
    vix_wait_chg: float | None = None,
    anchor_quality: float = 0.0,
    valuation_edge: float = 0.0,
    has_research: bool = False,
    market_regime: float = 0.0,
    qib_surge_ratio: float | None = None,
    allow_partial_open: bool = False,
) -> dict[str, Any] | None:
    """Automatically select the strongest evidence-backed model tier for an IPO."""
    if issue_price is None or float(issue_price) <= 0:
        return None

    has_cat = qib_sub is not None and nii_sub is not None and rii_sub is not None
    any_bid = (
        (has_cat and (float(qib_sub or 0) > 0 or float(nii_sub or 0) > 0 or float(rii_sub or 0) > 0))
        or (qib_sub is not None and float(qib_sub) > 0)
        or (total_sub is not None and float(total_sub) > 0)
    )

    if not any_bid:
        if has_research or valuation_edge != 0.0 or anchor_quality != 0.0:
            base_g = round(float(valuation_edge) + float(anchor_quality) + float(market_regime), 2)
            low_g = round(base_g - 15.0, 2)
            high_g = round(base_g + 15.0, 2)
            p = float(issue_price)
            return {
                "model_tier": "pre_open_research",
                "model_label": "Pre-Open RHP Research",
                "estimated_gain_pct": {"low": low_g, "base": base_g, "high": high_g},
                "estimated_listing_price_inr": {
                    "low": round(max(p * (1.0 + low_g / 100.0), 1.0), 2),
                    "base": round(max(p * (1.0 + base_g / 100.0), 1.0), 2),
                    "high": round(max(p * (1.0 + high_g / 100.0), 1.0), 2),
                },
                "low_pct": low_g, "base_pct": base_g, "high_pct": high_g,
                "low_price_inr": round(max(p * (1.0 + low_g / 100.0), 1.0), 2),
                "base_price_inr": round(max(p * (1.0 + base_g / 100.0), 1.0), 2),
                "high_price_inr": round(max(p * (1.0 + high_g / 100.0), 1.0), 2),
                "conviction_label": (
                    "Attractive Valuation" if base_g >= 4.0 else ("Richly Priced" if base_g <= -2.5 else "Fair / Neutral RHP")
                ),
                "qib_surge_ratio": None,
                "board_warning": "SME IPOs carry higher listing volatility." if (board or "mainboard").lower() == "sme" else None,
                "out_of_range_warning": False,
                "is_partial_open": True,
                "open_note": "Pre-open fundamental estimate from RHP financials/valuation & anchor quality (zero bids yet).",
                "model_quality": {"n_samples": 0},
            }
        return {
            "model_tier": "awaiting_bids",
            "model_label": "Awaiting Day 1 bids" if status == "open" else "Awaiting RHP / bids",
            "low_pct": None, "base_pct": None, "high_pct": None,
            "low_price_inr": None, "base_price_inr": None, "high_price_inr": None,
            "conviction_label": "Awaiting bids",
            "qib_surge_ratio": None, "board_warning": None, "n_samples": 0,
            "is_partial_open": status == "open",
        }

    is_open = status == "open"
    eff_vix_chg = vix_wait_chg if vix_wait_chg is not None else (0.0 if is_open else None)

    # For open IPOs, project final Day-3 demand from Day-1 / Day-2 NII + Retail + Total pace!
    projected_total_sub: float | None = None
    proj_source: str | None = None
    eff_total_sub = float(total_sub) if total_sub is not None else None
    if is_open and not allow_partial_open:
        if (sub_days_count == 2 or total_day2 is not None) and suite.day2_proj is not None:
            proj = suite.day2_proj.predict_final_sub(
                nii=nii_day2 if nii_day2 is not None else (nii_sub or 0.0),
                rii=rii_day2 if rii_day2 is not None else (rii_sub or 0.0),
                total=total_day2 if total_day2 is not None else (total_sub or 0.0),
                qib=qib_day2 if qib_day2 is not None else (qib_sub or 0.0),
            )
            projected_total_sub = max(proj, float(total_sub or 0.0))
            proj_source = f"Day 2 pace (n={suite.day2_proj.n_samples})"
        elif suite.day1_proj is not None and (total_day1 is not None or total_sub is not None):
            proj = suite.day1_proj.predict_final_sub(
                nii=nii_day1 if nii_day1 is not None else (nii_sub or 0.0),
                rii=rii_day1 if rii_day1 is not None else (rii_sub or 0.0),
                total=total_day1 if total_day1 is not None else (total_sub or 0.0),
                qib=qib_day1 if qib_day1 is not None else (qib_sub or 0.0),
            )
            projected_total_sub = max(proj, float(total_sub or 0.0))
            proj_source = f"Day 1 pace (n={suite.day1_proj.n_samples})"
        if projected_total_sub is not None:
            eff_total_sub = projected_total_sub

    surge = qib_surge_ratio
    if surge is None and qib_sub is not None and qib_day2 is not None and float(qib_day2) > 0:
        surge = float(qib_sub) / float(qib_day2)

    def _tag_open(res: dict[str, Any]) -> dict[str, Any]:
        if is_open and not allow_partial_open:
            res["is_partial_open"] = True
            res["projected_total_sub"] = projected_total_sub
            res["proj_source"] = proj_source
            res["open_note"] = (
                f"Projected Day-3 total ~{projected_total_sub:.1f}x ({proj_source}) + RHP fundamentals."
                if projected_total_sub is not None
                else "Preliminary estimate from live bids — Day 3 institutional surge pending."
            )
        else:
            res["is_partial_open"] = False
            res["projected_total_sub"] = None
            res["proj_source"] = None
        return res

    curved_has_coverage = (
        suite.total_curved_vix is not None
        and eff_total_sub is not None
        and eff_total_sub > 0
        and eff_vix_chg is not None
        and (suite.full_5f is None or suite.total_curved_vix.n_samples >= 2 * suite.full_5f.n_samples)
    )
    if curved_has_coverage:
        lt = math.log1p(max(float(eff_total_sub), 0.0))
        x = np.array([lt, lt * lt, float(eff_vix_chg)], dtype=np.float64)
        return _tag_open(_run_model_prediction(
            suite.total_curved_vix,
            x,
            issue_price=float(issue_price),
            lot_size=lot_size,
            board=board,
            anchor_quality=anchor_quality,
            valuation_edge=valuation_edge,
            market_regime=market_regime,
            qib_surge_ratio=surge,
        ))

    if (
        not (is_open and projected_total_sub is not None)
        and has_cat
        and issue_size_cr is not None
        and float(issue_size_cr) > 0
        and suite.full_5f is not None
        and (suite.total_1f is None or suite.full_5f.n_samples * 2 > suite.total_1f.n_samples)
    ):
        return _tag_open(estimate_listing(
            suite.full_5f,
            issue_price=float(issue_price),
            issue_size_cr=float(issue_size_cr),
            qib_sub=float(qib_sub),
            nii_sub=float(nii_sub),
            rii_sub=float(rii_sub),
            fresh_issue_cr=fresh_issue_cr,
            lot_size=lot_size,
            board=board,
            anchor_quality=anchor_quality,
            valuation_edge=valuation_edge,
            market_regime=market_regime,
            qib_surge_ratio=surge,
        ))

    # Secondary `total_curved_vix` path
    if eff_total_sub is not None and eff_total_sub > 0 and eff_vix_chg is not None and suite.total_curved_vix is not None:
        lt = math.log1p(max(float(eff_total_sub), 0.0))
        x = np.array([lt, lt * lt, float(eff_vix_chg)], dtype=np.float64)
        return _tag_open(_run_model_prediction(
            suite.total_curved_vix,
            x,
            issue_price=float(issue_price),
            lot_size=lot_size,
            board=board,
            anchor_quality=anchor_quality,
            valuation_edge=valuation_edge,
            market_regime=market_regime,
            qib_surge_ratio=surge,
        ))

    # For closed IPOs without VIX or curved model, QIB-only beat QIB+NII+RII out-of-sample
    if not (is_open and projected_total_sub is not None) and qib_sub is not None and float(qib_sub) > 0 and suite.qib_1f is not None:
        x = np.array([math.log1p(max(float(qib_sub), 0.0))], dtype=np.float64)
        return _tag_open(_run_model_prediction(
            suite.qib_1f,
            x,
            issue_price=float(issue_price),
            lot_size=lot_size,
            board=board,
            anchor_quality=anchor_quality,
            valuation_edge=valuation_edge,
            market_regime=market_regime,
            qib_surge_ratio=surge,
        ))

    if eff_total_sub is not None and eff_total_sub > 0 and suite.total_1f is not None:
        x = np.array([math.log1p(max(float(eff_total_sub), 0.0))], dtype=np.float64)
        return _tag_open(_run_model_prediction(
            suite.total_1f,
            x,
            issue_price=float(issue_price),
            lot_size=lot_size,
            board=board,
            anchor_quality=anchor_quality,
            valuation_edge=valuation_edge,
            market_regime=market_regime,
            qib_surge_ratio=surge,
        ))

    return None


def calculate_allotment_odds(
    *,
    issue_price: float,
    lot_size: int,
    rii_sub: float,
    snii_sub: float,
    bnii_sub: float,
    retail_applications: int = 1,
    snii_applications: int = 1,
    bnii_applications: int = 1,
) -> dict[str, Any]:
    lot_cost = issue_price * lot_size
    max_retail_lots = max(1, int(RETAIL_MAX_APPLICATION_INR // lot_cost))
    snii_min_lots = max(1, math.ceil(SNII_MIN_INR / lot_cost))
    bnii_min_lots = max(1, math.ceil(BNII_MIN_INR / lot_cost))

    def category_odds(sub: float, apps: int, capital_per_app: float, note: str) -> dict[str, Any]:
        single_p = 1.0 if sub <= 1.0 else min(1.0, 1.0 / sub)
        multi_p = 1.0 - ((1.0 - single_p) ** apps)
        return {
            "subscription_x": round(sub, 2),
            "applications": apps,
            "capital_per_application_inr": round(capital_per_app, 2),
            "total_blocked_capital_inr": round(capital_per_app * apps, 2),
            "single_app_prob_pct": round(single_p * 100.0, 2),
            "at_least_one_prob_pct": round(multi_p * 100.0, 2),
            "expected_allotments": round(single_p * apps, 2),
            "one_in_n": round(1.0 / single_p, 1) if single_p > 0 else None,
            "note": note,
        }

    return {
        "lot_cost_inr": round(lot_cost, 2),
        "retail": category_odds(
            rii_sub, retail_applications, lot_cost,
            f"1 lot (₹{lot_cost:,.0f}) is optimal for lottery odds; max retail cap allows up to {max_retail_lots} lots.",
        ),
        "snii": category_odds(
            snii_sub, snii_applications, snii_min_lots * lot_cost,
            f"Min sNII application ≈ {snii_min_lots} lots (₹{snii_min_lots * lot_cost:,.0f}).",
        ),
        "bnii": category_odds(
            bnii_sub, bnii_applications, bnii_min_lots * lot_cost,
            f"Min bNII application ≈ {bnii_min_lots} lots (₹{bnii_min_lots * lot_cost:,.0f}). Exact odds depend on applicant-vs-value oversubscription.",
        ),
        "methodology_note": (
            "Approximate odds assuming uniform lottery draw using total subscription multiples. "
            "Multiple applications require distinct PAN accounts."
        ),
    }


def compute_allocation_plan(
    suite: EstimatorSuite,
    active_rows: list[dict[str, Any]],
    category: str = "retail",
    applications: int = 1,
) -> list[dict[str, Any]]:
    """Rank active IPOs by Expected Value (Est. P&L per allotment × Allotment Probability)."""
    items: list[dict[str, Any]] = []
    for r in active_rows:
        price = r.get("issue_price")
        lot_size = r.get("lot_size")
        if not price or not lot_size or float(price) <= 0 or int(lot_size) <= 0:
            continue
        price_f = float(price)
        lot_i = int(lot_size)
        lot_cost = price_f * lot_i

        # For open IPOs, compute an explicitly-labeled preliminary EV only for planning preview
        status = r.get("status") or "open"
        est = estimate_from_suite(
            suite,
            issue_price=price_f,
            issue_size_cr=r.get("issue_size_cr"),
            fresh_issue_cr=r.get("fresh_issue_cr"),
            qib_sub=r.get("qib_sub"),
            nii_sub=r.get("nii_sub"),
            rii_sub=r.get("rii_sub"),
            total_sub=r.get("total_sub"),
            lot_size=lot_i,
            board=r.get("board") or "mainboard",
            status=status,
            qib_day1=r.get("qib_day1"),
            qib_day2=r.get("qib_day2"),
            nii_day1=r.get("nii_day1"),
            rii_day1=r.get("rii_day1"),
            total_day1=r.get("total_day1"),
            nii_day2=r.get("nii_day2"),
            rii_day2=r.get("rii_day2"),
            total_day2=r.get("total_day2"),
            sub_days_count=r.get("sub_days_count"),
            vix_wait_chg=r.get("vix_wait_chg"),
            anchor_quality=float(r.get("anchor_quality") or 0.0),
            valuation_edge=float(r.get("valuation_edge") or 0.0),
            has_research=r.get("valuation_edge") is not None or bool(r.get("research_summary")),
        )

        if category == "snii":
            sub = r.get("nii_sub") if r.get("nii_sub") is not None else r.get("total_sub")
            min_lots = max(1, math.ceil(SNII_MIN_INR / lot_cost))
            app_lots = min_lots
            capital_per_app = min_lots * lot_cost
        else:
            sub = r.get("rii_sub") if r.get("rii_sub") is not None else r.get("total_sub")
            app_lots = 1
            capital_per_app = lot_cost

        sub_f = float(sub) if sub is not None else 0.0
        single_p = 1.0 if sub_f <= 1.0 else min(1.0, 1.0 / sub_f)
        multi_p = 1.0 - ((1.0 - single_p) ** max(applications, 1))
        exp_allot = single_p * max(applications, 1)
        total_capital = capital_per_app * max(applications, 1)

        base_gain_pct = None
        low_gain_pct = None
        high_gain_pct = None
        pnl_per_allot = None
        ev_inr = None
        ev_return_pct = None
        model_label = est["model_label"] if est else "No data"

        if est and "estimated_gain_pct" in est:
            base_gain_pct = est["estimated_gain_pct"]["base"]
            low_gain_pct = est["estimated_gain_pct"]["low"]
            high_gain_pct = est["estimated_gain_pct"]["high"]
            # Retail gets 1 lot per win; sNII gets minimum sNII lot block
            pnl_per_allot = round(capital_per_app * (base_gain_pct / 100.0), 2)
            ev_inr = round(pnl_per_allot * exp_allot, 2)
            ev_return_pct = round((ev_inr / total_capital) * 100.0, 2) if total_capital > 0 else 0.0

        items.append({
            "id": r.get("id"),
            "name": r["name"],
            "symbol": r.get("symbol"),
            "board": r.get("board") or "mainboard",
            "status": status,
            "close_date": r.get("close_date"),
            "listing_date": r.get("listing_date"),
            "issue_price": round(price_f, 2),
            "lot_size": lot_i,
            "lots_per_app": app_lots,
            "capital_per_app_inr": round(capital_per_app, 2),
            "total_blocked_capital_inr": round(total_capital, 2),
            "category_sub_x": round(sub_f, 2) if sub is not None else None,
            "allotment_prob_pct": round(multi_p * 100.0, 2),
            "expected_allotments": round(exp_allot, 3),
            "est_low_pct": low_gain_pct,
            "est_base_pct": base_gain_pct,
            "est_high_pct": high_gain_pct,
            "pnl_per_allotment_inr": pnl_per_allot,
            "expected_value_inr": ev_inr,
            "ev_return_on_capital_pct": ev_return_pct,
            "anchor_quality": r.get("anchor_quality"),
            "model_label": model_label,
            "is_actionable": status == "closed" and ev_inr is not None,
            "source_url": r.get("source_url"),
        })

    # Rank actionable closed IPOs with highest EV first, then open/upcoming
    items.sort(
        key=lambda x: (
            0 if x["expected_value_inr"] is not None else 1,
            -(x["expected_value_inr"] if x["expected_value_inr"] is not None else -1e9),
            x["status"],
        )
    )
    return items


def compute_alerts(active_rows: list[dict[str, Any]], today_iso: str) -> list[dict[str, Any]]:
    """Generate actionable milestone alerts for open/closed Indian IPOs."""
    alerts: list[dict[str, Any]] = []
    for r in active_rows:
        status = r.get("status")
        name = r["name"]
        close_d = (r.get("close_date") or "")[:10]
        list_d = (r.get("listing_date") or "")[:10]
        qib = float(r.get("qib_sub") or 0.0)
        tot = float(r.get("total_sub") or 0.0)
        vix_d = r.get("vix_wait_chg")

        if status == "open" and close_d == today_iso:
            alerts.append({
                "severity": "high",
                "kind": "closing_today",
                "ipo_id": r.get("id"),
                "title": f"{name} closes TODAY",
                "message": f"Final Day 3 bidding ({close_d}). Current QIB {qib:.1f}x · Total {tot:.1f}x. Watch 2–3 PM QIB surge.",
            })
        elif status == "open" and (qib >= 20.0 or tot >= 10.0):
            alerts.append({
                "severity": "info",
                "kind": "strong_demand",
                "ipo_id": r.get("id"),
                "title": f"{name}: strong bidding",
                "message": f"Crossed milestone — QIB {qib:.1f}x · Total {tot:.1f}x (closes {close_d or 'TBA'}).",
            })
        if status == "closed" and list_d == today_iso:
            alerts.append({
                "severity": "high",
                "kind": "listing_today",
                "ipo_id": r.get("id"),
                "title": f"{name} lists TODAY",
                "message": "Check listing opening vs your locked pre-listing forecast in Forward Log.",
            })
        if status == "closed" and vix_d is not None and float(vix_d) >= 1.5:
            alerts.append({
                "severity": "warn",
                "kind": "vix_spike",
                "ipo_id": r.get("id"),
                "title": f"{name}: VIX spike during wait",
                "message": f"India VIX rose +{float(vix_d):.1f} since close date — expect softer listing sentiment.",
            })
    return alerts
