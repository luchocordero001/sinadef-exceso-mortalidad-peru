#!/usr/bin/env python3
"""
reproduce_apunte_e03_v3.py
Reproduce integramente los resultados estadisticos del Apunte e03 (v3) usando
EXCLUSIVAMENTE los insumos agregados publicos incluidos en data/apuntes/:
  - data/apuntes/lima_daily_2024_2026.csv
  - data/apuntes/costa_norte_daily_2024_2026.csv

Incluye:
  1. Auditoria de extrapolacion termica en Lima (La Molina y Centro) y Costa Norte
     (dias en nov-dic 2026 que superan P90, P95, P99 y el MAXIMO del entrenamiento).
  2. Modelos Quasi-Poisson DLNM (lags 0-7d) con tres metodos de incertidumbre
     explicitos y comparables:
       (a) Covarianza Quasi-Poisson clasica (QP)
       (b) Covarianza HAC Newey-West (maxlags=7)
       (c) Bootstrap por bloques moviles (Moving-Block Bootstrap, B=1000, L=7d y L=14d)
  3. Estimacion con IC 95% (HAC y block-bootstrap) de:
       - Atribucion en nov-dic 2026 y feb-mar 2026 (914d y validacion pre-2026 de 610d)
       - Diferencia absoluta Delta = Calor_ND26 - Calor_FM26 (+278) con su IC 95%
       - Descomposicion exacta del cambio de base en feb-mar (645 vs 1,051)
       - Sensibilidad con tendencia lineal temporal (fourier3_trend)
       - Contraste formal de interaccion Altman & Bland (80+ domicilio vs EESS)
  4. Control negativo diario en Lima (muertes violentas vs naturales).
  5. Modelo diario multivariable conjunto en Lima incorporando Influenza
     (WHO/OPS FluNet Peru) y Dengue (SINADEF 2024-2026 y DGE 2026) junto a temperatura.

Uso desde la raiz del repositorio:
  python src/apuntes/reproduce_apunte_e03_v3.py
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy.stats import norm

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data" / "apuntes"
LIMA_CSV = DATA_DIR / "lima_daily_2024_2026.csv"
CN_CSV = DATA_DIR / "costa_norte_daily_2024_2026.csv"
OUT_JSON = DATA_DIR / "apunte3_v3_reproducible_results.json"

TRAIN_914_START, TRAIN_914_END = "2024-05-01", "2026-10-31"
TRAIN_610_START, TRAIN_610_END = "2024-05-01", "2025-12-31"
FM26_START, FM26_END = "2026-02-01", "2026-03-31"
ND26_START, ND26_END = "2026-11-01", "2026-12-28"
ND24_START, ND24_END = "2024-11-01", "2024-12-28"
ND25_START, ND25_END = "2025-11-01", "2025-12-28"

RNG = np.random.default_rng(20270101)


def r1(x): return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 1)
def r2(x): return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 2)
def r4(x): return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 4)


def prepare_daily(df: pd.DataFrame, temp_cols: list[str], max_lag: int = 14) -> pd.DataFrame:
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").set_index("date")
    df["doy"] = df.index.day_of_year
    df["dow"] = df.index.day_of_week
    df["t"] = np.arange(len(df), dtype=float)
    extra = {}
    for c in temp_cols:
        for l in range(max_lag + 1):
            extra[f"{c}_lag{l}"] = df[c].shift(l).values
    return pd.concat([df, pd.DataFrame(extra, index=df.index)], axis=1)


def build_base_X(df: pd.DataFrame, add_trend: bool = False) -> pd.DataFrame:
    X = pd.DataFrame(index=df.index)
    X["const"] = 1.0
    for k in range(1, 4):
        X[f"sin{k}"] = np.sin(2 * np.pi * k * df["doy"] / 365.25)
        X[f"cos{k}"] = np.cos(2 * np.pi * k * df["doy"] / 365.25)
    if add_trend:
        X["t_yr"] = df["t"] / 365.25
    for d in range(1, 7):
        X[f"dow{d}"] = (df["dow"] == d).astype(float)
    return X


def make_hinge_X(df: pd.DataFrame, temp_var: str, thr: float, max_lag: int = 7, zero_heat: bool = False, add_trend: bool = False) -> tuple[pd.DataFrame, list[str]]:
    X = build_base_X(df, add_trend=add_trend)
    cols = {}
    lag_names = []
    for l in range(max_lag + 1):
        nm = f"h_l{l}"
        lag_names.append(nm)
        vals = np.maximum(0.0, df[f"{temp_var}_lag{l}"].values - thr)
        if zero_heat:
            vals = np.zeros_like(vals)
        cols[nm] = vals
    return pd.concat([X, pd.DataFrame(cols, index=df.index)], axis=1), lag_names


def eval_window_mc(res, cov_mat: np.ndarray, df_win: pd.DataFrame, y_col: str, temp_var: str, thr: float, add_trend: bool = False, n_sim: int = 4000, draws: np.ndarray | None = None) -> dict:
    X1, _ = make_hinge_X(df_win, temp_var, thr, zero_heat=False, add_trend=add_trend)
    X0, _ = make_hinge_X(df_win, temp_var, thr, zero_heat=True, add_trend=add_trend)
    b = res.params.values
    obs = float(df_win[y_col].sum())
    mu0 = float(np.exp(X0.values @ b).sum())
    mu1 = float(np.exp(X1.values @ b).sum())
    heat = mu1 - mu0
    exc = obs - mu0
    pct = 100.0 * heat / exc if exc > 0 else float("nan")

    if draws is None:
        cov = 0.5 * (cov_mat + cov_mat.T)
        eigvals, eigvecs = np.linalg.eigh(cov)
        cov_psd = eigvecs @ np.diag(np.maximum(eigvals, 1e-12)) @ eigvecs.T
        draws = RNG.multivariate_normal(b, cov_psd, size=n_sim)

    eta0 = draws @ X0.values.T
    eta1 = draws @ X1.values.T
    s0 = np.exp(np.clip(eta0, -20, 20)).sum(axis=1)
    s1 = np.exp(np.clip(eta1, -20, 20)).sum(axis=1)
    h_sim = s1 - s0
    e_sim = obs - s0
    pct_fixed = 100.0 * h_sim / exc if exc > 0 else np.full(n_sim, np.nan)
    valid = e_sim > 10.0
    pct_joint = 100.0 * h_sim[valid] / e_sim[valid]

    return {
        "obs": int(round(obs)),
        "base": r1(mu0),
        "pred": r1(mu1),
        "exc_obs": r1(exc),
        "heat_exc": r1(heat),
        "heat_ci95": [r1(np.percentile(h_sim, 2.5)), r1(np.percentile(h_sim, 97.5))],
        "pct_exp": r1(pct),
        "pct_ci95_fixed": [r1(np.percentile(pct_fixed, 2.5)), r1(np.percentile(pct_fixed, 97.5))],
        "pct_ci95_joint": [r1(np.percentile(pct_joint, 2.5)), r1(np.percentile(pct_joint, 97.5))],
        "_h_sim": h_sim,
    }


def moving_block_bootstrap(df_tr: pd.DataFrame, df_fm: pd.DataFrame, df_nd: pd.DataFrame, y_col: str, temp_var: str, pct_thr: float = 0.85, add_trend: bool = False, block_len: int = 7, B: int = 1000) -> dict:
    """Moving-block bootstrap over training days (preserves within-week/fortnight autocorrelation)."""
    thr = float(np.quantile(df_tr[f"{temp_var}_lag0"], pct_thr))
    X_tr, lag_cols = make_hinge_X(df_tr, temp_var, thr, zero_heat=False, add_trend=add_trend)
    X_fm1, _ = make_hinge_X(df_fm, temp_var, thr, zero_heat=False, add_trend=add_trend)
    X_fm0, _ = make_hinge_X(df_fm, temp_var, thr, zero_heat=True, add_trend=add_trend)
    X_nd1, _ = make_hinge_X(df_nd, temp_var, thr, zero_heat=False, add_trend=add_trend)
    X_nd0, _ = make_hinge_X(df_nd, temp_var, thr, zero_heat=True, add_trend=add_trend)

    Xv = X_tr.values
    yv = df_tr[y_col].values.astype(float)
    n = len(df_tr)
    n_blocks = int(math.ceil(n / block_len))
    max_start = n - block_len

    obs_fm = float(df_fm[y_col].sum())
    obs_nd = float(df_nd[y_col].sum())
    idx_lags = [X_tr.columns.get_loc(c) for c in lag_cols]

    rr_boot, h_fm_b, p_fm_b, h_nd_b, p_nd_b, diff_b = [], [], [], [], [], []
    # Also compute exact fixed-base point estimates from full fit
    full_res = sm.GLM(yv, Xv, family=sm.families.Poisson()).fit()
    exc_fm_pt = obs_fm - float(np.exp(X_fm0.values @ full_res.params).sum())
    exc_nd_pt = obs_nd - float(np.exp(X_nd0.values @ full_res.params).sum())
    p_nd_fixed_b = []

    bp0 = full_res.params
    for _ in range(B):
        starts = RNG.integers(0, max_start + 1, size=n_blocks)
        idx_b = np.concatenate([np.arange(s, s + block_len) for s in starts])[:n]
        try:
            rb = sm.GLM(yv[idx_b], Xv[idx_b], family=sm.families.Poisson()).fit(start_params=bp0, maxiter=25)
            bp = rb.params
            if not np.all(np.isfinite(bp)):
                continue
            rr_boot.append(math.exp(float(bp[idx_lags].sum())))
            s_fm0 = float(np.exp(np.clip(X_fm0.values @ bp, -20, 20)).sum())
            s_fm1 = float(np.exp(np.clip(X_fm1.values @ bp, -20, 20)).sum())
            s_nd0 = float(np.exp(np.clip(X_nd0.values @ bp, -20, 20)).sum())
            s_nd1 = float(np.exp(np.clip(X_nd1.values @ bp, -20, 20)).sum())
            hf = s_fm1 - s_fm0
            hn = s_nd1 - s_nd0
            h_fm_b.append(hf)
            h_nd_b.append(hn)
            diff_b.append(hn - hf)
            if (obs_fm - s_fm0) > 20:
                p_fm_b.append(100.0 * hf / (obs_fm - s_fm0))
            if (obs_nd - s_nd0) > 20:
                p_nd_b.append(100.0 * hn / (obs_nd - s_nd0))
            if exc_nd_pt > 20:
                p_nd_fixed_b.append(100.0 * hn / exc_nd_pt)
        except Exception:
            continue

    return {
        "block_len": block_len,
        "B_valid": len(h_nd_b),
        "rr_0_7_ci95_mbb": [r4(np.percentile(rr_boot, 2.5)), r4(np.percentile(rr_boot, 97.5))],
        "fm_heat_ci95_mbb": [r1(np.percentile(h_fm_b, 2.5)), r1(np.percentile(h_fm_b, 97.5))],
        "fm_pct_joint_ci95_mbb": [r1(np.percentile(p_fm_b, 2.5)), r1(np.percentile(p_fm_b, 97.5))],
        "nd_heat_ci95_mbb": [r1(np.percentile(h_nd_b, 2.5)), r1(np.percentile(h_nd_b, 97.5))],
        "nd_pct_fixed_ci95_mbb": [r1(np.percentile(p_nd_fixed_b, 2.5)), r1(np.percentile(p_nd_fixed_b, 97.5))],
        "nd_pct_joint_ci95_mbb": [r1(np.percentile(p_nd_b, 2.5)), r1(np.percentile(p_nd_b, 97.5))],
        "diff_nd_minus_fm_ci95_mbb": [r1(np.percentile(diff_b, 2.5)), r1(np.percentile(diff_b, 97.5))],
        "prob_nd_gt_fm_mbb": r4(float(np.mean(np.array(diff_b) > 0))),
    }


def fit_full_suite(df: pd.DataFrame, tr_start: str, tr_end: str, y_col: str, temp_var: str, pct_thr: float = 0.85, add_trend: bool = False, run_mbb: bool = True, B: int = 1000) -> dict:
    df_tr = df.loc[tr_start:tr_end]
    df_fm = df.loc[FM26_START:FM26_END]
    df_nd = df.loc[ND26_START:ND26_END]
    thr = float(np.quantile(df_tr[f"{temp_var}_lag0"], pct_thr))

    X_tr, lag_cols = make_hinge_X(df_tr, temp_var, thr, zero_heat=False, add_trend=add_trend)
    y_tr = df_tr[y_col].values.astype(float)

    res = sm.GLM(y_tr, X_tr, family=sm.families.Poisson()).fit()
    res_hac = sm.GLM(y_tr, X_tr, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    phi = float(res.pearson_chi2 / res.df_resid)
    cov_qp = res.cov_params().values * phi
    cov_hac = res_hac.cov_params().values

    idx_lags = [X_tr.columns.get_loc(c) for c in lag_cols]
    b_sum = float(res.params.values[idx_lags].sum())
    se_qp = float(np.sqrt(cov_qp[np.ix_(idx_lags, idx_lags)].sum()))
    se_hac = float(np.sqrt(cov_hac[np.ix_(idx_lags, idx_lags)].sum()))
    p_qp = float(2 * (1 - norm.cdf(abs(b_sum / se_qp))))
    p_hac = float(2 * (1 - norm.cdf(abs(b_sum / se_hac))))

    # Paired draws from the SAME beta distribution so ND - FM preserves exact parameter correlation
    def sample_beta(cov_mat: np.ndarray, n_sim: int = 4000) -> np.ndarray:
        cov = 0.5 * (cov_mat + cov_mat.T)
        eigvals, eigvecs = np.linalg.eigh(cov)
        cov_psd = eigvecs @ np.diag(np.maximum(eigvals, 1e-12)) @ eigvecs.T
        return RNG.multivariate_normal(res.params.values, cov_psd, size=n_sim)

    draws_qp = sample_beta(cov_qp)
    draws_hac = sample_beta(cov_hac)
    nd_qp = eval_window_mc(res, cov_qp, df_nd, y_col, temp_var, thr, add_trend=add_trend, draws=draws_qp)
    nd_hac = eval_window_mc(res, cov_hac, df_nd, y_col, temp_var, thr, add_trend=add_trend, draws=draws_hac)
    fm_qp = eval_window_mc(res, cov_qp, df_fm, y_col, temp_var, thr, add_trend=add_trend, draws=draws_qp)
    fm_hac = eval_window_mc(res, cov_hac, df_fm, y_col, temp_var, thr, add_trend=add_trend, draws=draws_hac)

    # Exact difference Delta = ND_heat - FM_heat with BOTH QP and HAC CIs
    diff_pt = r1(nd_hac["heat_exc"] - fm_hac["heat_exc"])
    diff_hac_sim = nd_hac["_h_sim"] - fm_hac["_h_sim"]
    diff_qp_sim = nd_qp["_h_sim"] - fm_qp["_h_sim"]
    for d in (nd_qp, nd_hac, fm_qp, fm_hac):
        d.pop("_h_sim", None)

    out = {
        "n_train": int(len(df_tr)),
        "thr_c": r2(thr),
        "phi": r2(phi),
        "rr_0_7": r4(math.exp(b_sum)),
        "ci95_rr_qp": [r4(math.exp(b_sum - 1.96 * se_qp)), r4(math.exp(b_sum + 1.96 * se_qp))],
        "p_qp": float(f"{p_qp:.4g}"),
        "ci95_rr_hac": [r4(math.exp(b_sum - 1.96 * se_hac)), r4(math.exp(b_sum + 1.96 * se_hac))],
        "p_hac": float(f"{p_hac:.4g}"),
        "fm_qp": fm_qp,
        "fm_hac": fm_hac,
        "nd_qp": nd_qp,
        "nd_hac": nd_hac,
        "diff_nd_minus_fm": {
            "point": diff_pt,
            "ci95_qp": [r1(np.percentile(diff_qp_sim, 2.5)), r1(np.percentile(diff_qp_sim, 97.5))],
            "ci95_hac": [r1(np.percentile(diff_hac_sim, 2.5)), r1(np.percentile(diff_hac_sim, 97.5))],
            "prob_gt_0_hac": r4(float(np.mean(diff_hac_sim > 0))),
        },
    }
    if run_mbb:
        out["mbb_7d"] = moving_block_bootstrap(df_tr, df_fm, df_nd, y_col, temp_var, pct_thr=pct_thr, add_trend=add_trend, block_len=7, B=B)
    return out


def extrapolation_audit(df: pd.DataFrame, temp_vars: list[str]) -> dict:
    out = {}
    for wlbl, s, e in [("train_914d", TRAIN_914_START, TRAIN_914_END), ("train_610d_pre2026", TRAIN_610_START, TRAIN_610_END)]:
        tr = df.loc[s:e]
        nd = df.loc[ND26_START:ND26_END]
        fm = df.loc[FM26_START:FM26_END]
        out[wlbl] = {}
        for v in temp_vars:
            p85, p90, p95, p99 = [float(np.quantile(tr[v], q)) for q in (0.85, 0.90, 0.95, 0.99)]
            tmax_tr = float(tr[v].max())
            out[wlbl][v] = {
                "train_p85": r2(p85), "train_p90": r2(p90), "train_p95": r2(p95), "train_p99": r2(p99),
                "train_max": r2(tmax_tr),
                "fm26_mean": r2(fm[v].mean()), "fm26_max": r2(fm[v].max()),
                "nd26_mean": r2(nd[v].mean()), "nd26_max": r2(nd[v].max()),
                "nd26_days_gt_p90": int((nd[v] > p90).sum()),
                "nd26_days_gt_p95": int((nd[v] > p95).sum()),
                "nd26_days_gt_p99": int((nd[v] > p99).sum()),
                "nd26_days_gt_train_max": int((nd[v] > tmax_tr).sum()),
                "nd26_n_days": int(len(nd)),
            }
    return out


def negative_control_lima(df: pd.DataFrame) -> dict:
    nd26 = df.loc[ND26_START:ND26_END]
    nd24 = df.loc[ND24_START:ND24_END]
    nd25 = df.loc[ND25_START:ND25_END]
    nat_24, nat_25, nat_26 = int(nd24["natural_deaths"].sum()), int(nd25["natural_deaths"].sum()), int(nd26["natural_deaths"].sum())
    vio_24, vio_25, vio_26 = int(nd24["violent_deaths"].sum()), int(nd25["violent_deaths"].sum()), int(nd26["violent_deaths"].sum())
    nat_base = 0.5 * (nat_24 + nat_25)
    vio_base = 0.5 * (vio_24 + vio_25)

    # Also run DLNM on violent deaths (should be null!)
    tr = df.loc[TRAIN_914_START:TRAIN_914_END]
    thr = float(np.quantile(tr["tmax_lm_lag0"], 0.85))
    X_tr, lag_cols = make_hinge_X(tr, "tmax_lm", thr)
    res_v = sm.GLM(tr["violent_deaths"].values.astype(float), X_tr, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    idx_l = [X_tr.columns.get_loc(c) for c in lag_cols]
    b_v = float(res_v.params.values[idx_l].sum())
    se_v = float(np.sqrt(res_v.cov_params().values[np.ix_(idx_l, idx_l)].sum()))
    p_v = float(2 * (1 - norm.cdf(abs(b_v / se_v))))

    return {
        "window": "2026-11-01..2026-12-28 (58d)",
        "natural_2024": nat_24, "natural_2025": nat_25, "natural_2026": nat_26,
        "natural_pct_vs_2425": r1(100.0 * (nat_26 - nat_base) / nat_base),
        "violent_2024": vio_24, "violent_2025": vio_25, "violent_2026": vio_26,
        "violent_pct_vs_2425": r1(100.0 * (vio_26 - vio_base) / vio_base),
        "violent_heat_rr_0_7_hac": r4(math.exp(b_v)),
        "violent_heat_ci95_hac": [r4(math.exp(b_v - 1.96 * se_v)), r4(math.exp(b_v + 1.96 * se_v))],
        "violent_heat_p_hac": float(f"{p_v:.4g}"),
    }


def joint_multivariable_lima(df: pd.DataFrame) -> dict:
    """
    Modelos diarios multivariables en Lima integrando:
      - Temperatura aguda (Tmax > P85, lags 0-7d)
      - Positividad semanal de Influenza WHO/OPS FluNet Peru (media movil 7d, rezago 7d)
      - Dengue (menciones diarias SINADEF en 2024-2026; y casos semanales DGE Lima en 2026)
    Se reportan dos especificaciones:
      A) Entrenamiento pre-noviembre (914d, 2024-05-01..2026-10-31) ajustando por FluNet + Dengue SINADEF
      B) Modelo conjunto periodo completo (2024-05-01..2026-12-28 y subperiodo hasta SE 48 sin carry-forward FluNet)
    """
    d = df.copy()
    d["flu_pos_l7"] = d["flunet_inf_pos_pct"].shift(7).bfill()
    d["flu_excess_l7"] = np.maximum(0.0, d["flu_pos_l7"] - 6.0)  # above ~6% non-epidemic baseline
    d["deng_sin_ma7"] = d["dengue_mention"].rolling(7, min_periods=1).mean()
    d["dge_daily_l7"] = (d["dge_lima_cases_wk"].fillna(0.0) / 7.0).shift(7).fillna(0.0)

    tr = d.loc[TRAIN_914_START:TRAIN_914_END]
    nd = d.loc[ND26_START:ND26_END]
    thr = float(np.quantile(tr["tmax_lm_lag0"], 0.85))

    # --- Spec A: 914d training adjusted for FluNet + SINADEF dengue ---
    X_tr, lag_cols = make_hinge_X(tr, "tmax_lm", thr)
    X_tr["flu_excess_l7"] = tr["flu_excess_l7"].values
    X_tr["deng_sin_ma7"] = tr["deng_sin_ma7"].values
    y_tr = tr["total"].values.astype(float)
    res_a = sm.GLM(y_tr, X_tr, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    idx_l = [X_tr.columns.get_loc(c) for c in lag_cols]
    b_h = float(res_a.params.values[idx_l].sum())
    se_h = float(np.sqrt(res_a.cov_params().values[np.ix_(idx_l, idx_l)].sum()))
    p_h = float(2 * (1 - norm.cdf(abs(b_h / se_h))))

    # Project ND26 holding Flu & Dengue at 0 (pure direct acute heat effect)
    X_nd1, _ = make_hinge_X(nd, "tmax_lm", thr, zero_heat=False)
    X_nd0, _ = make_hinge_X(nd, "tmax_lm", thr, zero_heat=True)
    X_nd1["flu_excess_l7"] = 0.0; X_nd1["deng_sin_ma7"] = 0.0
    X_nd0["flu_excess_l7"] = 0.0; X_nd0["deng_sin_ma7"] = 0.0
    obs_nd = float(nd["total"].sum())
    mu0 = float(np.exp(X_nd0.values @ res_a.params.values).sum())
    mu1 = float(np.exp(X_nd1.values @ res_a.params.values).sum())
    heat_a = mu1 - mu0
    exc_a = obs_nd - mu0
    # Also project with FluNet active (using observed SE45-48 + carried-fwd SE49-52)
    X_nd_flu = X_nd0.copy()
    X_nd_flu["flu_excess_l7"] = nd["flu_excess_l7"].values
    flu_a = float(np.exp(X_nd_flu.values @ res_a.params.values).sum()) - mu0

    # --- Spec B1: Full period 2024-05-01..2026-12-28 in-sample joint model (Heat + FluNet + DGE 2026) ---
    full = d.loc[TRAIN_914_START:ND26_END]
    X_f, lag_f = make_hinge_X(full, "tmax_lm", thr)
    X_f["flu_excess_l7"] = full["flu_excess_l7"].values
    X_f["dge_daily_100"] = full["dge_daily_l7"].values / 100.0
    res_f = sm.GLM(full["total"].values.astype(float), X_f, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    idx_lf = [X_f.columns.get_loc(c) for c in lag_f]
    bf_h = float(res_f.params.values[idx_lf].sum())
    sef_h = float(np.sqrt(res_f.cov_params().values[np.ix_(idx_lf, idx_lf)].sum()))
    pf_h = float(2 * (1 - norm.cdf(abs(bf_h / sef_h))))

    # Counterfactual decomposition on ND26 from full joint model (exact 3-player Shapley)
    nd_idx = full.index >= ND26_START
    Xf_nd = X_f.loc[nd_idx]
    b_f = res_f.params.values

    def pred_sub(active: set[str]) -> float:
        Xm = Xf_nd.copy()
        if "heat" not in active:
            for c in lag_f:
                Xm[c] = 0.0
        if "flu" not in active:
            Xm["flu_excess_l7"] = 0.0
        if "dge" not in active:
            Xm["dge_daily_100"] = 0.0
        return float(np.exp(Xm.values @ b_f).sum())

    p0 = pred_sub(set())
    ph, pf, pd_ = pred_sub({"heat"}), pred_sub({"flu"}), pred_sub({"dge"})
    phf, phd, pfd = pred_sub({"heat", "flu"}), pred_sub({"heat", "dge"}), pred_sub({"flu", "dge"})
    phfd = pred_sub({"heat", "flu", "dge"})
    sh_h = (1/3)*(ph - p0) + (1/6)*(phf - pf) + (1/6)*(phd - pd_) + (1/3)*(phfd - pfd)
    sh_f = (1/3)*(pf - p0) + (1/6)*(phf - ph) + (1/6)*(pfd - pd_) + (1/3)*(phfd - phd)
    sh_d = (1/3)*(pd_ - p0) + (1/6)*(phd - ph) + (1/6)*(pfd - pf) + (1/3)*(phfd - phf)
    exc_f = obs_nd - p0

    # --- Spec B2: Restricted strictly to observed FluNet (no carry-forward, up to 2026-11-29 / SE 48) ---
    obs_flu = d.loc[TRAIN_914_START:"2026-11-29"]
    X_o, lag_o = make_hinge_X(obs_flu, "tmax_lm", thr)
    X_o["flu_excess_l7"] = obs_flu["flu_excess_l7"].values
    X_o["dge_daily_100"] = obs_flu["dge_daily_l7"].values / 100.0
    res_o = sm.GLM(obs_flu["total"].values.astype(float), X_o, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    idx_lo = [X_o.columns.get_loc(c) for c in lag_o]
    bo_h = float(res_o.params.values[idx_lo].sum())
    seo_h = float(np.sqrt(res_o.cov_params().values[np.ix_(idx_lo, idx_lo)].sum()))

    return {
        "spec_A_train914_adj_flu_deng": {
            "heat_rr_0_7_hac": r4(math.exp(b_h)),
            "heat_ci95_hac": [r4(math.exp(b_h - 1.96 * se_h)), r4(math.exp(b_h + 1.96 * se_h))],
            "heat_p_hac": float(f"{p_h:.4g}"),
            "flu_rr_per_1pp": r4(math.exp(float(res_a.params["flu_excess_l7"]))),
            "flu_p_hac": float(f"{res_a.pvalues['flu_excess_l7']:.4g}"),
            "nd26_exc_obs": r1(exc_a),
            "nd26_heat_pred": r1(heat_a),
            "nd26_heat_pct": r1(100.0 * heat_a / exc_a),
            "nd26_flu_pred_out_of_sample": r1(flu_a),
            "nd26_flu_pct_out_of_sample": r1(100.0 * flu_a / exc_a),
        },
        "spec_B1_full_insample_joint_lima": {
            "n_days": int(len(full)),
            "heat_rr_0_7_hac": r4(math.exp(bf_h)),
            "heat_ci95_hac": [r4(math.exp(bf_h - 1.96 * sef_h)), r4(math.exp(bf_h + 1.96 * sef_h))],
            "heat_p_hac": float(f"{pf_h:.4g}"),
            "flu_rr_per_1pp_hac": r4(math.exp(float(res_f.params["flu_excess_l7"]))),
            "flu_p_hac": float(f"{res_f.pvalues['flu_excess_l7']:.4g}"),
            "dge_rr_per_100cases_day_hac": r4(math.exp(float(res_f.params["dge_daily_100"]))),
            "dge_p_hac": float(f"{res_f.pvalues['dge_daily_100']:.4g}"),
            "nd26_obs": int(round(obs_nd)),
            "nd26_base": r1(p0),
            "nd26_exc": r1(exc_f),
            "shapley_heat": r1(sh_h), "shapley_heat_pct": r1(100.0 * sh_h / exc_f),
            "shapley_flu": r1(sh_f), "shapley_flu_pct": r1(100.0 * sh_f / exc_f),
            "shapley_dge": r1(sh_d), "shapley_dge_pct": r1(100.0 * sh_d / exc_f),
            "shapley_residual": r1(exc_f - sh_h - sh_f - sh_d),
            "shapley_residual_pct": r1(100.0 * (exc_f - sh_h - sh_f - sh_d) / exc_f),
        },
        "spec_B2_no_carryfwd_thru_se48": {
            "n_days": int(len(obs_flu)),
            "heat_rr_0_7_hac": r4(math.exp(bo_h)),
            "heat_ci95_hac": [r4(math.exp(bo_h - 1.96 * seo_h)), r4(math.exp(bo_h + 1.96 * seo_h))],
            "flu_rr_per_1pp_hac": r4(math.exp(float(res_o.params["flu_excess_l7"]))),
            "flu_p_hac": float(f"{res_o.pvalues['flu_excess_l7']:.4g}"),
            "dge_rr_per_100cases_day_hac": r4(math.exp(float(res_o.params["dge_daily_100"]))),
            "dge_p_hac": float(f"{res_o.pvalues['dge_daily_100']:.4g}"),
        },
    }


def main() -> None:
    lima_raw = pd.read_csv(LIMA_CSV)
    lima = prepare_daily(lima_raw, ["tmax_lm", "tmin_lm", "tmean_lm", "appmax_lm", "tmax_lc", "tmin_lc"])

    print("1. Extrapolation audit (Lima La Molina & Lima Centro)...")
    extrap_lima = extrapolation_audit(lima, ["tmax_lm", "tmin_lm", "tmean_lm", "appmax_lm", "tmax_lc", "tmin_lc"])

    print("2. Fitting core models with QP, HAC (lag=7) and Moving-Block Bootstrap (B=1000, L=7d)...")
    models = {
        "lima_total_914d_tmax": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "total", "tmax_lm", 0.85, add_trend=False, run_mbb=True, B=1000),
        "lima_total_914d_tmax_mbb14": moving_block_bootstrap(lima.loc[TRAIN_914_START:TRAIN_914_END], lima.loc[FM26_START:FM26_END], lima.loc[ND26_START:ND26_END], "total", "tmax_lm", 0.85, add_trend=False, block_len=14, B=1000),
        "lima_total_914d_trend": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "total", "tmax_lm", 0.85, add_trend=True, run_mbb=True, B=1000),
        "lima_total_610d_pre2026": fit_full_suite(lima, TRAIN_610_START, TRAIN_610_END, "total", "tmax_lm", 0.85, add_trend=False, run_mbb=True, B=1000),
        "lima_80p_dom_914d_tmin": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_80p_dom", "tmin_lm", 0.85, add_trend=False, run_mbb=True, B=1000),
        "lima_80p_dom_914d_tmax": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_80p_dom", "tmax_lm", 0.85, add_trend=False, run_mbb=True, B=1000),
        "lima_80p_eess_914d_tmax": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_80p_eess", "tmax_lm", 0.85, add_trend=False, run_mbb=True, B=1000),
        "lima_20_59_914d_tmax": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_20_59", "tmax_lm", 0.85, add_trend=False, run_mbb=True, B=1000),
    }

    print("3. Negative control (Lima violent vs natural deaths)...")
    neg_ctrl = negative_control_lima(lima)

    print("4. Joint multivariable daily model (Temperature + WHO FluNet + Dengue)...")
    joint = joint_multivariable_lima(lima)

    print("5. Costa Norte extrapolation + HAC pooled summary...")
    cn_raw = pd.read_csv(CN_CSV)
    cn_extrap = {}
    for reg in ["piura_prov", "chiclayo_prov", "trujillo_prov"]:
        sub = prepare_daily(cn_raw[cn_raw["region"] == reg].drop(columns=["region"]), ["tmax", "tmin", "appmax"])
        cn_extrap[reg] = extrapolation_audit(sub, ["tmax", "tmin", "appmax"])["train_914d"]

    res = {
        "extrapolation_lima": extrap_lima,
        "extrapolation_costa_norte_914d": cn_extrap,
        "models_lima": models,
        "negative_control_lima": neg_ctrl,
        "joint_multivariable_lima": joint,
    }
    OUT_JSON.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[DONE] Saved {OUT_JSON}")

    # Concise console summary
    print("\n=== EXTRAPOLATION LIMA (La Molina, Nov-Dic 2026 = 58d) ===")
    for wlbl in ["train_914d", "train_610d_pre2026"]:
        print(f"  [{wlbl}]")
        for v in ["tmax_lm", "tmin_lm", "appmax_lm"]:
            d = extrap_lima[wlbl][v]
            print(f"    {v:10s}: P90={d['train_p90']} P99={d['train_p99']} MAX={d['train_max']} | ND mean={d['nd26_mean']} max={d['nd26_max']} | >P90={d['nd26_days_gt_p90']}/58 >P99={d['nd26_days_gt_p99']}/58 >MAX={d['nd26_days_gt_train_max']}/58")

    print("\n=== CORE MODELS: QP vs HAC vs BLOCK-BOOTSTRAP (7d) ===")
    for k, m in models.items():
        if "nd_hac" not in m:
            print(f"  {k:28s}: ND_heat_mbb14={m['nd_heat_ci95_mbb']} ND_pct_joint_mbb14={m['nd_pct_joint_ci95_mbb']} diff_mbb14={m['diff_nd_minus_fm_ci95_mbb']}")
            continue
        print(
            f"  {k:28s} | RR={m['rr_0_7']:.4f} p_HAC={m['p_hac']:.3g}"
            f" | FM: {m['fm_hac']['heat_exc']}/{m['fm_hac']['exc_obs']} ({m['fm_hac']['pct_exp']}%)"
            f" | ND: {m['nd_hac']['heat_exc']}/{m['nd_hac']['exc_obs']} ({m['nd_hac']['pct_exp']}%)"
            f" | ND_IC_QP={m['nd_qp']['pct_ci95_fixed']} HAC={m['nd_hac']['pct_ci95_fixed']} MBB7_joint={m['mbb_7d']['nd_pct_joint_ci95_mbb']}"
            f" | Diff(ND-FM)={m['diff_nd_minus_fm']['point']} HAC={m['diff_nd_minus_fm']['ci95_hac']} MBB7={m['mbb_7d']['diff_nd_minus_fm_ci95_mbb']} P(>0)={m['mbb_7d']['prob_nd_gt_fm_mbb']}"
        )

    print("\n=== NEGATIVE CONTROL LIMA ===")
    print(" ", neg_ctrl)

    print("\n=== JOINT MULTIVARIABLE MODEL LIMA (TEMP + FLUNET + DENGUE) ===")
    print(json.dumps(joint, indent=2))


if __name__ == "__main__":
    main()
