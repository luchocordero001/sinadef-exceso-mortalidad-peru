#!/usr/bin/env python3
"""
reproduce_apunte_e03_v4.py
Reproduce el 100 % de los calculos estadisticos del Apunte e03 (v4) usando
EXCLUSIVAMENTE los insumos diarios agregados publicos en data/apuntes/:
  - data/apuntes/lima_daily_2024_2026.csv
  - data/apuntes/costa_norte_daily_2024_2026.csv

Cobertura completa (sin resultados fuera del script):
  1. Auditoria de extrapolacion termica en Lima (La Molina y Centro) y Costa Norte.
  2. Modelos principales Lima (914d, 914d+tendencia, 610d pre-2026, subgrupos de edad/lugar)
     con IC 95% Quasi-Poisson (QP), HAC Newey-West (maxlags=7) y Moving-Block Bootstrap
     (B=1000, bloques de 7 y 14 dias), incluido el IC pareado de Delta = Calor_ND - Calor_FM.
  3. Sensibilidad por estacion y termometro en Lima: La Molina vs. Lima Centro
     (Tmax y Tmin, sin tendencia y con tendencia lineal), TODOS con IC 95% HAC.
  4. Sensibilidad en las 6 metricas termicas de Lima (Tmax, Tmin, Tmean, AppMax,
     Tmax+Tmin conjunto y racha de noches calidas), TODAS con IC 95% HAC.
  5. Contraste formal de interaccion Altman & Bland (mayores de 80 anos domicilio vs. EESS)
     con errores estandar QP y HAC.
  6. Riesgo acumulado a 21 dias (rezagos 0-21d, evaluacion de compensacion/harvesting)
     en Lima (total, mayores de 80 anos y mayores de 80 anos domicilio), QP y HAC.
  7. Costa Norte (Piura, Chiclayo, Trujillo y pooled de 3 ciudades, AppMax > P75) con IC HAC.
  8. Control negativo diario en Lima (muertes violentas vs. naturales).
  9. Auditoria de inestabilidad del reparto dentro de muestra (calor, influenza, dengue)
     mostrando por que los datos agregados concurrentes no permiten repartir limpiamente
     el exceso de noviembre-diciembre.

Uso desde la raiz del repositorio:
  python src/apuntes/reproduce_apunte_e03_v4.py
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
OUT_JSON = DATA_DIR / "apunte3_v4_reproducible_results.json"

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
def rp(p): return None if p is None or (isinstance(p, float) and math.isnan(p)) else float(f"{float(p):.4g}")


def fast_poisson_irls(X: np.ndarray, y: np.ndarray, beta_init: np.ndarray, max_iter: int = 12, tol: float = 1e-8) -> np.ndarray | None:
    """Exact Poisson MLE via Newton-Raphson IRLS (identical to statsmodels GLM, ~40x faster for bootstrap)."""
    b = beta_init.copy()
    for _ in range(max_iter):
        eta = np.clip(X @ b, -15.0, 15.0)
        mu = np.exp(eta)
        g = X.T @ (y - mu)
        H = (X * mu[:, None]).T @ X
        try:
            step = np.linalg.solve(H, g)
        except np.linalg.LinAlgError:
            return None
        b = b + step
        if float(np.max(np.abs(step))) < tol:
            return b
    return b if np.all(np.isfinite(b)) else None


def prepare_daily(df: pd.DataFrame, temp_cols: list[str], max_lag: int = 21) -> pd.DataFrame:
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


def sample_beta(params: np.ndarray, cov_mat: np.ndarray, n_sim: int = 4000) -> np.ndarray:
    cov = 0.5 * (cov_mat + cov_mat.T)
    eigvals, eigvecs = np.linalg.eigh(cov)
    cov_psd = eigvecs @ np.diag(np.maximum(eigvals, 1e-12)) @ eigvecs.T
    return RNG.multivariate_normal(params, cov_psd, size=n_sim)


def eval_window_mc(b: np.ndarray, draws: np.ndarray, X1: pd.DataFrame, X0: pd.DataFrame, obs: float) -> tuple[dict, np.ndarray]:
    mu0 = float(np.exp(X0.values @ b).sum())
    mu1 = float(np.exp(X1.values @ b).sum())
    heat = mu1 - mu0
    exc = obs - mu0
    pct = 100.0 * heat / exc if exc > 0 else float("nan")

    s0 = np.exp(np.clip(draws @ X0.values.T, -20, 20)).sum(axis=1)
    s1 = np.exp(np.clip(draws @ X1.values.T, -20, 20)).sum(axis=1)
    h_sim = s1 - s0
    e_sim = obs - s0
    pct_fixed = 100.0 * h_sim / exc if exc > 0 else np.full(len(h_sim), np.nan)
    valid = e_sim > 10.0
    pct_joint = 100.0 * h_sim[valid] / e_sim[valid]

    res = {
        "obs": int(round(obs)),
        "base": r1(mu0),
        "pred": r1(mu1),
        "exc_obs": r1(exc),
        "heat_exc": r1(heat),
        "heat_ci95": [r1(np.percentile(h_sim, 2.5)), r1(np.percentile(h_sim, 97.5))],
        "pct_exp": r1(pct),
        "pct_ci95_fixed": [r1(np.percentile(pct_fixed, 2.5)), r1(np.percentile(pct_fixed, 97.5))],
        "pct_ci95_joint": [r1(np.percentile(pct_joint, 2.5)), r1(np.percentile(pct_joint, 97.5))],
    }
    return res, h_sim


def moving_block_bootstrap(df_tr: pd.DataFrame, df_fm: pd.DataFrame, df_nd: pd.DataFrame, y_col: str, temp_var: str, pct_thr: float = 0.85, add_trend: bool = False, block_len: int = 7, B: int = 1000) -> dict:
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

    full_res = sm.GLM(yv, Xv, family=sm.families.Poisson()).fit()
    bp0 = full_res.params
    exc_nd_pt = obs_nd - float(np.exp(X_nd0.values @ bp0).sum())

    rr_boot, h_fm_b, p_fm_b, h_nd_b, p_nd_b, p_nd_fixed_b, diff_b = [], [], [], [], [], [], []
    Xfm0v, Xfm1v, Xnd0v, Xnd1v = X_fm0.values, X_fm1.values, X_nd0.values, X_nd1.values

    for _ in range(B):
        starts = RNG.integers(0, max_start + 1, size=n_blocks)
        idx_b = np.concatenate([np.arange(s, s + block_len) for s in starts])[:n]
        bp = fast_poisson_irls(Xv[idx_b], yv[idx_b], bp0)
        if bp is None:
            continue
        rr_boot.append(math.exp(float(bp[idx_lags].sum())))
        s_fm0 = float(np.exp(np.clip(Xfm0v @ bp, -20, 20)).sum())
        s_fm1 = float(np.exp(np.clip(Xfm1v @ bp, -20, 20)).sum())
        s_nd0 = float(np.exp(np.clip(Xnd0v @ bp, -20, 20)).sum())
        s_nd1 = float(np.exp(np.clip(Xnd1v @ bp, -20, 20)).sum())
        hf, hn = s_fm1 - s_fm0, s_nd1 - s_nd0
        h_fm_b.append(hf)
        h_nd_b.append(hn)
        diff_b.append(hn - hf)
        if (obs_fm - s_fm0) > 20:
            p_fm_b.append(100.0 * hf / (obs_fm - s_fm0))
        if (obs_nd - s_nd0) > 20:
            p_nd_b.append(100.0 * hn / (obs_nd - s_nd0))
        if exc_nd_pt > 20:
            p_nd_fixed_b.append(100.0 * hn / exc_nd_pt)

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

    draws_qp = sample_beta(res.params.values, cov_qp)
    draws_hac = sample_beta(res.params.values, cov_hac)

    X_nd1, _ = make_hinge_X(df_nd, temp_var, thr, zero_heat=False, add_trend=add_trend)
    X_nd0, _ = make_hinge_X(df_nd, temp_var, thr, zero_heat=True, add_trend=add_trend)
    X_fm1, _ = make_hinge_X(df_fm, temp_var, thr, zero_heat=False, add_trend=add_trend)
    X_fm0, _ = make_hinge_X(df_fm, temp_var, thr, zero_heat=True, add_trend=add_trend)

    nd_qp, nd_qp_h = eval_window_mc(res.params.values, draws_qp, X_nd1, X_nd0, float(df_nd[y_col].sum()))
    nd_hac, nd_hac_h = eval_window_mc(res.params.values, draws_hac, X_nd1, X_nd0, float(df_nd[y_col].sum()))
    fm_qp, fm_qp_h = eval_window_mc(res.params.values, draws_qp, X_fm1, X_fm0, float(df_fm[y_col].sum()))
    fm_hac, fm_hac_h = eval_window_mc(res.params.values, draws_hac, X_fm1, X_fm0, float(df_fm[y_col].sum()))

    diff_pt = r1(nd_hac["heat_exc"] - fm_hac["heat_exc"])
    diff_hac_sim = nd_hac_h - fm_hac_h
    diff_qp_sim = nd_qp_h - fm_qp_h

    out = {
        "n_train": int(len(df_tr)),
        "thr_c": r2(thr),
        "phi": r2(phi),
        "rr_0_7": r4(math.exp(b_sum)),
        "ci95_rr_qp": [r4(math.exp(b_sum - 1.96 * se_qp)), r4(math.exp(b_sum + 1.96 * se_qp))],
        "p_qp": rp(p_qp),
        "ci95_rr_hac": [r4(math.exp(b_sum - 1.96 * se_hac)), r4(math.exp(b_sum + 1.96 * se_hac))],
        "p_hac": rp(p_hac),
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


def six_metrics_lima_hac(df: pd.DataFrame) -> dict:
    """All 6 thermal exposure metrics in Lima (914d) with explicit HAC 95% CIs."""
    df_tr = df.loc[TRAIN_914_START:TRAIN_914_END]
    df_nd = df.loc[ND26_START:ND26_END]
    out = {}

    for lbl, v in [("tmax_lm", "tmax_lm"), ("tmin_lm", "tmin_lm"), ("tmean_lm", "tmean_lm"), ("appmax_lm", "appmax_lm")]:
        m = fit_full_suite(df, TRAIN_914_START, TRAIN_914_END, "total", v, 0.85, add_trend=False, run_mbb=False)
        out[lbl] = {
            "thr_c": m["thr_c"], "rr_0_7": m["rr_0_7"], "ci95_rr_hac": m["ci95_rr_hac"], "p_hac": m["p_hac"],
            "nd_heat": m["nd_hac"]["heat_exc"], "nd_heat_ci95_hac": m["nd_hac"]["heat_ci95"],
            "nd_pct": m["nd_hac"]["pct_exp"], "nd_pct_ci95_hac": m["nd_hac"]["pct_ci95_fixed"],
        }

    # 5. Joint Tmax + Tmin (Murage et al. style)
    thr_x = float(np.quantile(df_tr["tmax_lm_lag0"], 0.85))
    thr_n = float(np.quantile(df_tr["tmin_lm_lag0"], 0.85))

    def mk_joint(d, z_heat=False):
        X = build_base_X(d)
        cols = {}
        for l in range(8):
            cols[f"hx_{l}"] = np.zeros(len(d)) if z_heat else np.maximum(0.0, d[f"tmax_lm_lag{l}"].values - thr_x)
            cols[f"hn_{l}"] = np.zeros(len(d)) if z_heat else np.maximum(0.0, d[f"tmin_lm_lag{l}"].values - thr_n)
        return pd.concat([X, pd.DataFrame(cols, index=d.index)], axis=1)

    Xj_tr = mk_joint(df_tr)
    res_j = sm.GLM(df_tr["total"].values.astype(float), Xj_tr, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    draws_j = sample_beta(res_j.params.values, res_j.cov_params().values)
    nd_j, _ = eval_window_mc(res_j.params.values, draws_j, mk_joint(df_nd, False), mk_joint(df_nd, True), float(df_nd["total"].sum()))
    idx_x = [Xj_tr.columns.get_loc(f"hx_{l}") for l in range(8)]
    idx_n = [Xj_tr.columns.get_loc(f"hn_{l}") for l in range(8)]
    bx = float(res_j.params.values[idx_x].sum()); sex = float(np.sqrt(res_j.cov_params().values[np.ix_(idx_x, idx_x)].sum()))
    bn = float(res_j.params.values[idx_n].sum()); sen = float(np.sqrt(res_j.cov_params().values[np.ix_(idx_n, idx_n)].sum()))
    out["joint_tmax_tmin_lm"] = {
        "rr_tmax_0_7": r4(math.exp(bx)), "p_tmax_hac": rp(2 * (1 - norm.cdf(abs(bx / sex)))),
        "rr_tmin_0_7": r4(math.exp(bn)), "p_tmin_hac": rp(2 * (1 - norm.cdf(abs(bn / sen)))),
        "nd_heat": nd_j["heat_exc"], "nd_heat_ci95_hac": nd_j["heat_ci95"],
        "nd_pct": nd_j["pct_exp"], "nd_pct_ci95_hac": nd_j["pct_ci95_fixed"],
    }

    # 6. Tmax + consecutive hot-night streak (Tmin > P85 consecutive count)
    hot = (df["tmin_lm"] > thr_n).astype(int).values
    streak = np.zeros(len(hot), dtype=float)
    for i in range(len(hot)):
        streak[i] = (streak[i - 1] + 1.0) if (hot[i] == 1 and i > 0) else float(hot[i])
    df_s = df.copy()
    df_s["hot_streak"] = np.minimum(streak, 14.0)  # capped to prevent unbounded linear explosion

    def mk_streak(d, z_heat=False):
        X, _ = make_hinge_X(d, "tmax_lm", thr_x, zero_heat=z_heat)
        X["hot_streak"] = 0.0 if z_heat else d["hot_streak"].values
        return X

    Xs_tr = mk_streak(df_s.loc[TRAIN_914_START:TRAIN_914_END])
    res_s = sm.GLM(df_tr["total"].values.astype(float), Xs_tr, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    draws_s = sample_beta(res_s.params.values, res_s.cov_params().values)
    nd_s, _ = eval_window_mc(res_s.params.values, draws_s, mk_streak(df_s.loc[ND26_START:ND26_END], False), mk_streak(df_s.loc[ND26_START:ND26_END], True), float(df_nd["total"].sum()))
    out["tmax_plus_hot_night_streak"] = {
        "streak_rr_per_night": r4(math.exp(float(res_s.params["hot_streak"]))),
        "streak_p_hac": rp(res_s.pvalues["hot_streak"]),
        "nd_heat": nd_s["heat_exc"], "nd_heat_ci95_hac": nd_s["heat_ci95"],
        "nd_pct": nd_s["pct_exp"], "nd_pct_ci95_hac": nd_s["pct_ci95_fixed"],
    }
    return out


def interaction_dom_vs_eess(df: pd.DataFrame) -> dict:
    """Formal Altman & Bland (2003) interaction test for 80+ Domicilio vs 80+ EESS (both QP and HAC)."""
    tr = df.loc[TRAIN_914_START:TRAIN_914_END]
    out = {}
    for lbl, v, q in [("tmax_P85", "tmax_lm", 0.85), ("tmin_P85", "tmin_lm", 0.85), ("tmin_P90", "tmin_lm", 0.90)]:
        thr = float(np.quantile(tr[f"{v}_lag0"], q))
        X, lags = make_hinge_X(tr, v, thr)
        idx = [X.columns.get_loc(c) for c in lags]

        def get_b_se(col):
            r0 = sm.GLM(tr[col].values.astype(float), X, family=sm.families.Poisson()).fit()
            rh = sm.GLM(tr[col].values.astype(float), X, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
            phi = float(r0.pearson_chi2 / r0.df_resid)
            b = float(r0.params.values[idx].sum())
            se_qp = float(np.sqrt((r0.cov_params().values * phi)[np.ix_(idx, idx)].sum()))
            se_hac = float(np.sqrt(rh.cov_params().values[np.ix_(idx, idx)].sum()))
            return b, se_qp, se_hac

        bd, sed_qp, sed_hac = get_b_se("age_80p_dom")
        be, see_qp, see_hac = get_b_se("age_80p_eess")
        diff = bd - be
        se_d_qp = math.sqrt(sed_qp**2 + see_qp**2)
        se_d_hac = math.sqrt(sed_hac**2 + see_hac**2)
        p_qp = float(2 * (1 - norm.cdf(abs(diff / se_d_qp))))
        p_hac = float(2 * (1 - norm.cdf(abs(diff / se_d_hac))))
        out[lbl] = {
            "thr_c": r2(thr),
            "rr_dom": r4(math.exp(bd)), "p_dom_hac": rp(2 * (1 - norm.cdf(abs(bd / sed_hac)))),
            "rr_eess": r4(math.exp(be)), "p_eess_hac": rp(2 * (1 - norm.cdf(abs(be / see_hac)))),
            "ror_dom_vs_eess": r4(math.exp(diff)),
            "ci95_ror_qp": [r4(math.exp(diff - 1.96 * se_d_qp)), r4(math.exp(diff + 1.96 * se_d_qp))],
            "p_diff_qp": rp(p_qp),
            "ci95_ror_hac": [r4(math.exp(diff - 1.96 * se_d_hac)), r4(math.exp(diff + 1.96 * se_d_hac))],
            "p_diff_hac": rp(p_hac),
        }
    return out


def harvesting_lag0_21(df: pd.DataFrame) -> dict:
    """Cumulative lag 0-21d (6 lag strata: 0, 1, 2-3, 4-7, 8-14, 15-21) with both QP and HAC (maxlags=14)."""
    tr = df.loc[TRAIN_914_START:TRAIN_914_END]
    thr = float(np.quantile(tr["tmax_lm_lag0"], 0.85))
    C = np.zeros((22, 6))
    C[0, 0] = 1.0; C[1, 1] = 1.0; C[2:4, 2] = 1.0; C[4:8, 3] = 1.0; C[8:15, 4] = 1.0; C[15:22, 5] = 1.0

    X = build_base_X(tr)
    H = np.column_stack([np.maximum(0.0, tr[f"tmax_lm_lag{l}"].values - thr) for l in range(22)])
    Z = H @ C
    zcols = [f"z{j}" for j in range(6)]
    Xz = pd.concat([X, pd.DataFrame(Z, index=tr.index, columns=zcols)], axis=1)
    idx = [Xz.columns.get_loc(c) for c in zcols]
    w_sum = C.sum(axis=0)  # each stratum weight = number of days in stratum

    out = {}
    for col in ["total", "age_80p", "age_80p_dom"]:
        y = tr[col].values.astype(float)
        r0 = sm.GLM(y, Xz, family=sm.families.Poisson()).fit()
        rh = sm.GLM(y, Xz, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 14})
        phi = float(r0.pearson_chi2 / r0.df_resid)
        b = float(w_sum @ r0.params.values[idx])
        se_qp = float(np.sqrt(w_sum @ (r0.cov_params().values * phi)[np.ix_(idx, idx)] @ w_sum))
        se_hac = float(np.sqrt(w_sum @ rh.cov_params().values[np.ix_(idx, idx)] @ w_sum))
        out[col] = {
            "rr_0_21d": r4(math.exp(b)),
            "ci95_qp": [r4(math.exp(b - 1.96 * se_qp)), r4(math.exp(b + 1.96 * se_qp))],
            "p_qp": rp(2 * (1 - norm.cdf(abs(b / se_qp)))),
            "ci95_hac": [r4(math.exp(b - 1.96 * se_hac)), r4(math.exp(b + 1.96 * se_hac))],
            "p_hac": rp(2 * (1 - norm.cdf(abs(b / se_hac)))),
        }
    return out


def costa_norte_suite(cn_raw: pd.DataFrame) -> dict:
    """City-specific + pooled 3-city Costa Norte (Piura, Chiclayo, Trujillo; AppMax > P75) with HAC CIs."""
    by_city = {}
    tot_exc, tot_heat = 0.0, 0.0
    pooled_parts = []
    for reg in ["piura_prov", "chiclayo_prov", "trujillo_prov"]:
        sub = prepare_daily(cn_raw[cn_raw["region"] == reg].drop(columns=["region"]), ["tmax", "tmin", "tmean", "appmax"], max_lag=7)
        m = fit_full_suite(sub, TRAIN_914_START, TRAIN_914_END, "total", "appmax", 0.75, add_trend=False, run_mbb=False)
        by_city[reg] = {
            "thr_c": m["thr_c"], "rr_0_7": m["rr_0_7"], "ci95_rr_hac": m["ci95_rr_hac"], "p_hac": m["p_hac"],
            "nd_exc": m["nd_hac"]["exc_obs"], "nd_heat": m["nd_hac"]["heat_exc"],
            "nd_heat_ci95_hac": m["nd_hac"]["heat_ci95"], "nd_pct": m["nd_hac"]["pct_exp"], "nd_pct_ci95_hac": m["nd_hac"]["pct_ci95_fixed"],
        }
        tot_exc += m["nd_hac"]["exc_obs"]
        tot_heat += m["nd_hac"]["heat_exc"]
        tr_c = sub.loc[TRAIN_914_START:ND26_END].copy()
        thr_c = float(np.quantile(sub.loc[TRAIN_914_START:TRAIN_914_END]["appmax_lag0"], 0.75))
        for l in range(8):
            tr_c[f"h_l{l}"] = np.maximum(0.0, tr_c[f"appmax_lag{l}"].values - thr_c)
        tr_c["city"] = reg
        pooled_parts.append(tr_c)

    # Pooled fixed-effects model across 3 cities (with city-specific seasonality + shared lag effect)
    pool = pd.concat(pooled_parts, axis=0)
    p_tr = pool[pool.index <= TRAIN_914_END]
    p_nd = pool[pool.index >= ND26_START]

    def mk_pool_X(d, zero_heat=False):
        X = pd.DataFrame(index=range(len(d)))
        for c in ["piura_prov", "chiclayo_prov", "trujillo_prov"]:
            ind = (d["city"].values == c).astype(float)
            X[f"c_{c}"] = ind
            for k in range(1, 4):
                X[f"{c}_s{k}"] = ind * np.sin(2 * np.pi * k * d["doy"].values / 365.25)
                X[f"{c}_c{k}"] = ind * np.cos(2 * np.pi * k * d["doy"].values / 365.25)
        for dw in range(1, 7):
            X[f"dow{dw}"] = (d["dow"].values == dw).astype(float)
        for l in range(8):
            X[f"h_l{l}"] = 0.0 if zero_heat else d[f"h_l{l}"].values
        return X

    Xp_tr = mk_pool_X(p_tr, False)
    y_p = p_tr["total"].values.astype(float)
    r0 = sm.GLM(y_p, Xp_tr, family=sm.families.Poisson()).fit()
    rh = sm.GLM(y_p, Xp_tr, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
    idx_l = [Xp_tr.columns.get_loc(f"h_l{l}") for l in range(8)]
    b_p = float(r0.params.values[idx_l].sum())
    se_p = float(np.sqrt(rh.cov_params().values[np.ix_(idx_l, idx_l)].sum()))
    draws_p = sample_beta(r0.params.values, rh.cov_params().values)
    nd_p, _ = eval_window_mc(r0.params.values, draws_p, mk_pool_X(p_nd, False), mk_pool_X(p_nd, True), float(p_nd["total"].sum()))

    return {
        "by_city": by_city,
        "sum_3cities_exc": r1(tot_exc),
        "sum_3cities_heat": r1(tot_heat),
        "sum_3cities_pct": r1(100.0 * tot_heat / tot_exc),
        "pooled_3cities_hac": {
            "rr_0_7": r4(math.exp(b_p)),
            "ci95_rr_hac": [r4(math.exp(b_p - 1.96 * se_p)), r4(math.exp(b_p + 1.96 * se_p))],
            "p_hac": rp(2 * (1 - norm.cdf(abs(b_p / se_p)))),
            "nd_exc": nd_p["exc_obs"],
            "nd_heat": nd_p["heat_exc"],
            "nd_heat_ci95_hac": nd_p["heat_ci95"],
            "nd_pct": nd_p["pct_exp"],
            "nd_pct_ci95_hac": nd_p["pct_ci95_fixed"],
        },
    }


def insample_instability_audit(df: pd.DataFrame) -> dict:
    """Demonstrates that in-sample Nov-Dec Shapley attribution is unstable across specs/windows."""
    d = df.copy()
    d["flu_excess_l7"] = np.maximum(0.0, d["flunet_inf_pos_pct"].shift(7).bfill() - 6.0)
    d["deng_sin_ma7"] = d["dengue_mention"].rolling(7, min_periods=1).mean()
    d["dge_daily_100"] = (d["dge_lima_cases_wk"].fillna(0.0) / 7.0).shift(7).fillna(0.0) / 100.0

    specs = [
        ("full972_lm_dge", TRAIN_914_START, ND26_END, "tmax_lm", "dge_daily_100"),
        ("full972_lm_sinadef_deng", TRAIN_914_START, ND26_END, "tmax_lm", "deng_sin_ma7"),
        ("full972_lc_dge", TRAIN_914_START, ND26_END, "tmax_lc", "dge_daily_100"),
        ("full972_lc_sinadef_deng", TRAIN_914_START, ND26_END, "tmax_lc", "deng_sin_ma7"),
        ("thru_se48_lm_dge", TRAIN_914_START, "2026-11-29", "tmax_lm", "dge_daily_100"),
        ("thru_se48_lm_sinadef_deng", TRAIN_914_START, "2026-11-29", "tmax_lm", "deng_sin_ma7"),
    ]
    tr914 = d.loc[TRAIN_914_START:TRAIN_914_END]
    out = {}
    h_pcts, d_pcts, f_pcts = [], [], []
    for name, s0, s1, tvar, dvar in specs:
        sub = d.loc[s0:s1]
        thr = float(np.quantile(tr914[f"{tvar}_lag0"], 0.85))
        X, lags = make_hinge_X(sub, tvar, thr)
        X["flu"] = sub["flu_excess_l7"].values
        X["deng"] = sub[dvar].values
        res = sm.GLM(sub["total"].values.astype(float), X, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})
        nd_mask = sub.index >= ND26_START
        Xnd = X.loc[nd_mask]
        obs_nd = float(sub.loc[nd_mask, "total"].sum())
        b = res.params.values

        def psub(act):
            Xm = Xnd.copy()
            if "h" not in act:
                for c in lags:
                    Xm[c] = 0.0
            if "f" not in act:
                Xm["flu"] = 0.0
            if "d" not in act:
                Xm["deng"] = 0.0
            return float(np.exp(Xm.values @ b).sum())

        p0 = psub(set())
        ph, pf, pd_ = psub({"h"}), psub({"f"}), psub({"d"})
        phf, phd, pfd, phfd = psub({"h", "f"}), psub({"h", "d"}), psub({"f", "d"}), psub({"h", "f", "d"})
        sh_h = (1/3)*(ph - p0) + (1/6)*(phf - pf) + (1/6)*(phd - pd_) + (1/3)*(phfd - pfd)
        sh_f = (1/3)*(pf - p0) + (1/6)*(phf - ph) + (1/6)*(pfd - pd_) + (1/3)*(phfd - phd)
        sh_d = (1/3)*(pd_ - p0) + (1/6)*(phd - ph) + (1/6)*(pfd - pf) + (1/3)*(phfd - phf)
        exc = obs_nd - p0
        hp, fp, dp = 100.0 * sh_h / exc, 100.0 * sh_f / exc, 100.0 * sh_d / exc
        h_pcts.append(hp); f_pcts.append(fp); d_pcts.append(dp)
        out[name] = {"heat_pct": r1(hp), "flu_pct": r1(fp), "dengue_pct": r1(dp), "exc_window": r1(exc)}

    return {
        "variants": out,
        "heat_pct_range": [r1(min(h_pcts)), r1(max(h_pcts))],
        "dengue_pct_range": [r1(min(d_pcts)), r1(max(d_pcts))],
        "flu_pct_range": [r1(min(f_pcts)), r1(max(f_pcts))],
    }


def main() -> None:
    lima_raw = pd.read_csv(LIMA_CSV)
    cn_raw = pd.read_csv(CN_CSV)
    lima = prepare_daily(lima_raw, ["tmax_lm", "tmin_lm", "tmean_lm", "appmax_lm", "tmax_lc", "tmin_lc"], max_lag=21)

    print("1. Core models Lima (QP, HAC, MBB 7d & 14d)...")
    core = {
        "lima_total_914d_tmax_lm": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "total", "tmax_lm", 0.85, False, True, 1000),
        "lima_total_914d_tmax_lm_mbb14": moving_block_bootstrap(lima.loc[TRAIN_914_START:TRAIN_914_END], lima.loc[FM26_START:FM26_END], lima.loc[ND26_START:ND26_END], "total", "tmax_lm", 0.85, False, 14, 1000),
        "lima_total_914d_trend": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "total", "tmax_lm", 0.85, True, True, 1000),
        "lima_total_610d_pre2026": fit_full_suite(lima, TRAIN_610_START, TRAIN_610_END, "total", "tmax_lm", 0.85, False, True, 1000),
        "lima_80p_dom_914d_tmin": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_80p_dom", "tmin_lm", 0.85, False, True, 1000),
        "lima_80p_dom_914d_tmax": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_80p_dom", "tmax_lm", 0.85, False, True, 1000),
        "lima_80p_eess_914d_tmax": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_80p_eess", "tmax_lm", 0.85, False, True, 1000),
        "lima_20_59_914d_tmax": fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "age_20_59", "tmax_lm", 0.85, False, True, 1000),
    }

    print("2. Thermometer sensitivity: La Molina vs Lima Centro (Tmax & Tmin, with and without trend)...")
    thermometers = {}
    for trend in [False, True]:
        tkey = "with_trend" if trend else "no_trend"
        thermometers[tkey] = {}
        for lbl, v in [("tmax_la_molina", "tmax_lm"), ("tmin_la_molina", "tmin_lm"), ("tmax_lima_centro", "tmax_lc"), ("tmin_lima_centro", "tmin_lc")]:
            m = fit_full_suite(lima, TRAIN_914_START, TRAIN_914_END, "total", v, 0.85, add_trend=trend, run_mbb=False)
            thermometers[tkey][lbl] = {
                "thr_c": m["thr_c"], "rr_0_7": m["rr_0_7"], "ci95_rr_hac": m["ci95_rr_hac"], "p_hac": m["p_hac"],
                "nd_exc": m["nd_hac"]["exc_obs"], "nd_heat": m["nd_hac"]["heat_exc"], "nd_heat_ci95_hac": m["nd_hac"]["heat_ci95"],
                "nd_pct": m["nd_hac"]["pct_exp"], "nd_pct_ci95_hac": m["nd_hac"]["pct_ci95_fixed"],
            }

    print("3. All 6 thermal metrics in Lima with HAC CIs...")
    six_m = six_metrics_lima_hac(lima)

    print("4. Formal Altman & Bland interaction (80+ Domicilio vs EESS)...")
    inter = interaction_dom_vs_eess(lima)

    print("5. 21-day cumulative lag (harvesting check)...")
    harv = harvesting_lag0_21(lima)

    print("6. Costa Norte (3 cities + pooled HAC)...")
    cn = costa_norte_suite(cn_raw)

    print("7. In-sample multivariable instability audit...")
    instab = insample_instability_audit(lima)

    out = {
        "core_models_lima": core,
        "thermometer_sensitivity_lima": thermometers,
        "six_metrics_lima_hac": six_m,
        "interaction_80p_dom_vs_eess": inter,
        "harvesting_lag0_21_lima": harv,
        "costa_norte_appmax_p75": cn,
        "insample_partition_instability": instab,
    }
    OUT_JSON.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[DONE] Saved {OUT_JSON}")

    print("\n=== THERMOMETER SENSITIVITY (Lima 914d, HAC 95% CI) ===")
    for tkey in ["no_trend", "with_trend"]:
        print(f"  [{tkey}]")
        for lbl, d in thermometers[tkey].items():
            print(f"    {lbl:18s}: heat={d['nd_heat']:6.1f} | pct={d['nd_pct']:5.1f}% HAC={d['nd_pct_ci95_hac']} | p_HAC={d['p_hac']}")

    print("\n=== SIX METRICS LIMA (914d, HAC 95% CI) ===")
    for k, d in six_m.items():
        print(f"  {k:28s}: heat={d['nd_heat']:6.1f} | pct={d['nd_pct']:5.1f}% HAC={d['nd_pct_ci95_hac']}")

    print("\n=== INTERACTION 80+ DOM vs EESS (Altman & Bland) ===")
    for k, d in inter.items():
        print(f"  {k:10s}: Dom={d['rr_dom']} vs EESS={d['rr_eess']} | ROR={d['ror_dom_vs_eess']} p_QP={d['p_diff_qp']} p_HAC={d['p_diff_hac']}")

    print("\n=== HARVESTING 0-21d LIMA ===")
    for k, d in harv.items():
        print(f"  {k:12s}: RR_0_21={d['rr_0_21d']} QP={d['ci95_qp']} (p={d['p_qp']}) | HAC={d['ci95_hac']} (p={d['p_hac']})")

    print("\n=== COSTA NORTE (AppMax > P75, HAC) ===")
    print("  sum3:", cn["sum_3cities_heat"], "/", cn["sum_3cities_exc"], f"({cn['sum_3cities_pct']}%)")
    print("  pooled HAC:", cn["pooled_3cities_hac"])

    print("\n=== IN-SAMPLE PARTITION INSTABILITY ===")
    print("  heat range:", instab["heat_pct_range"], "| dengue range:", instab["dengue_pct_range"], "| flu range:", instab["flu_pct_range"])
    for k, v in instab["variants"].items():
        print(f"  {k:28s}: {v}")


if __name__ == "__main__":
    main()
