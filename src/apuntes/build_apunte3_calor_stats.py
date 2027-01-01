import json
import math
import duckdb
import numpy as np
import pandas as pd
import statsmodels.api as sm
from patsy import dmatrix, build_design_matrices
from scipy.stats import norm, f as f_dist, chi2
from statsmodels.stats.diagnostic import acorr_ljungbox

SCRATCH = r"C:\Users\lucho\.gemini\antigravity\brain\85a12777-a382-46d7-a8c0-bd4316d60ebd\scratch"
DB_PATH = r"C:\Users\lucho\.gemini\antigravity\scratch\sinadef-vigilancia\data\processed\sinadef.duckdb"
METEO_PATH = rf"{SCRATCH}\open_meteo_daily_2024_2026.json"
OUT_PATH = rf"{SCRATCH}\apunte3_calor_stats.json"

TRAIN_START, TRAIN_END = "2024-05-01", "2026-10-31"
FM26_START, FM26_END = "2026-02-01", "2026-03-31"
FM25_START, FM25_END = "2025-02-01", "2025-03-31"
ND26_START, ND26_END = "2026-11-01", "2026-12-28"
ND25_START, ND25_END = "2025-11-01", "2025-12-28"
ND24_START, ND24_END = "2024-11-01", "2024-12-28"

STRATA = ["total", "age_80p", "age_60_79", "age_20_59", "age_80p_dom", "age_80p_eess"]
EXPOSURES = ["temperature_2m_max", "temperature_2m_min", "apparent_temperature_max", "temperature_2m_mean"]
CORE_EXPOSURES = ["temperature_2m_max", "temperature_2m_min", "apparent_temperature_max"]

def r4(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 4)

def r2(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 2)

def r1(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 1)

def rp(p):
    if p is None or (isinstance(p, float) and (math.isnan(p) or math.isinf(p))):
        return None
    return float(f"{p:.4g}")

# ---------------------------------------------------------------------------
# 1. Load Open-Meteo archive weather
# ---------------------------------------------------------------------------
with open(METEO_PATH, "r", encoding="utf-8") as f:
    meteo = json.load(f)

wdfs = {}
for k, loc in meteo["locations"].items():
    df = pd.DataFrame(loc["records"])
    df["date"] = pd.to_datetime(df["time"])
    wdfs[k] = df.set_index("date").sort_index()

# Climate summary & station consistency
climate_summary = {"locations": {}, "lima_station_consistency": {}}
for k, loc in meteo["locations"].items():
    w = wdfs[k]
    w_tr = w.loc[TRAIN_START:TRAIN_END]
    w_fm25 = w.loc[FM25_START:FM25_END]
    w_fm26 = w.loc[FM26_START:FM26_END]
    w_nd24 = w.loc[ND24_START:ND24_END]
    w_nd25 = w.loc[ND25_START:ND25_END]
    w_nd26 = w.loc[ND26_START:ND26_END]
    vstats = {}
    for v in EXPOSURES + ["apparent_temperature_min"]:
        qs = np.quantile(w_tr[v], [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.85, 0.90, 0.95, 0.99])
        tr_max = float(w_tr[v].max())
        nd2425_mean = 0.5 * (float(w_nd24[v].mean()) + float(w_nd25[v].mean()))
        nd26_mean = float(w_nd26[v].mean())
        vstats[v] = {
            "train_min": r2(w_tr[v].min()),
            "train_p01": r2(qs[0]), "train_p05": r2(qs[1]), "train_p10": r2(qs[2]),
            "train_p25": r2(qs[3]), "train_p50": r2(qs[4]), "train_p75": r2(qs[5]),
            "train_p85": r2(qs[6]), "train_p90": r2(qs[7]), "train_p95": r2(qs[8]),
            "train_p99": r2(qs[9]), "train_max": r2(tr_max),
            "fm25_mean": r2(w_fm25[v].mean()), "fm25_max": r2(w_fm25[v].max()),
            "fm26_mean": r2(w_fm26[v].mean()), "fm26_max": r2(w_fm26[v].max()),
            "fm26_days_gt_p85": int((w_fm26[v] > qs[6]).sum()),
            "fm26_days_gt_p90": int((w_fm26[v] > qs[7]).sum()),
            "nd24_mean": r2(w_nd24[v].mean()),
            "nd25_mean": r2(w_nd25[v].mean()),
            "nd2425_mean": r2(nd2425_mean),
            "nd26_mean": r2(nd26_mean),
            "nd26_max": r2(w_nd26[v].max()),
            "nd26_anomaly_vs_nd2425": r2(nd26_mean - nd2425_mean),
            "nd26_days_gt_train_p85": int((w_nd26[v] > qs[6]).sum()),
            "nd26_days_gt_train_p90": int((w_nd26[v] > qs[7]).sum()),
            "nd26_days_gt_train_p99": int((w_nd26[v] > qs[9]).sum()),
            "nd26_days_gt_train_max": int((w_nd26[v] > tr_max).sum()),
        }
    climate_summary["locations"][k] = {
        "name": loc["name"],
        "requested_lat": loc["requested_lat"], "requested_lon": loc["requested_lon"],
        "grid_lat": loc["grid_lat"], "grid_lon": loc["grid_lon"],
        "elevation_m": loc["elevation"],
        "variables": vstats,
    }

w_lm = wdfs["lima_la_molina"].loc[TRAIN_START:ND26_END]
w_lc = wdfs["lima_centro"].loc[TRAIN_START:ND26_END]
for v in EXPOSURES + ["apparent_temperature_min"]:
    climate_summary["lima_station_consistency"][v] = {
        "pearson_r": r4(w_lm[v].corr(w_lc[v])),
        "mean_diff_lamolina_minus_centro_c": r2((w_lm[v] - w_lc[v]).mean()),
    }

# ---------------------------------------------------------------------------
# 2. Extract daily mortality series from DuckDB
# ---------------------------------------------------------------------------
con = duckdb.connect(DB_PATH, read_only=True)

q_prov = """
WITH base AS (
    SELECT fecha_defuncion,
           CASE
             WHEN ubigeo_inei LIKE '1501%' THEN 'lima_metro'
             WHEN ubigeo_inei LIKE '2001%' THEN 'piura_prov'
             WHEN ubigeo_inei LIKE '1401%' THEN 'chiclayo_prov'
             WHEN ubigeo_inei LIKE '1301%' THEN 'trujillo_prov'
             ELSE 'other'
           END AS region,
           edad_anios, tipo_lugar
    FROM sinadef_consolidado
    WHERE fecha_defuncion BETWEEN '2024-05-01' AND '2026-12-28'
      AND ubigeo_match_method <> 'FOREIGN'
      AND record_status <> 'DISAPPEARED'
)
SELECT region, fecha_defuncion AS date,
       COUNT(*) AS total,
       SUM(CASE WHEN edad_anios >= 80 THEN 1 ELSE 0 END) AS age_80p,
       SUM(CASE WHEN edad_anios >= 60 AND edad_anios < 80 THEN 1 ELSE 0 END) AS age_60_79,
       SUM(CASE WHEN edad_anios >= 20 AND edad_anios < 60 THEN 1 ELSE 0 END) AS age_20_59,
       SUM(CASE WHEN edad_anios >= 80 AND tipo_lugar = 'DOMICILIO' THEN 1 ELSE 0 END) AS age_80p_dom,
       SUM(CASE WHEN edad_anios >= 80 AND tipo_lugar = 'EESS' THEN 1 ELSE 0 END) AS age_80p_eess
FROM base
WHERE region <> 'other'
GROUP BY 1, 2 ORDER BY 1, 2
"""
df_prov = con.execute(q_prov).df()
df_prov["date"] = pd.to_datetime(df_prov["date"])

# Department-level Costa Norte for sensitivity check
q_dep = """
WITH base AS (
    SELECT fecha_defuncion,
           CASE
             WHEN departamento_inei = 'PIURA' THEN 'piura_dep'
             WHEN departamento_inei = 'LAMBAYEQUE' THEN 'lambayeque_dep'
             WHEN departamento_inei = 'LA LIBERTAD' THEN 'lalibertad_dep'
             ELSE 'other'
           END AS region,
           edad_anios, tipo_lugar
    FROM sinadef_consolidado
    WHERE fecha_defuncion BETWEEN '2024-05-01' AND '2026-12-28'
      AND ubigeo_match_method <> 'FOREIGN'
      AND record_status <> 'DISAPPEARED'
)
SELECT region, fecha_defuncion AS date,
       COUNT(*) AS total,
       SUM(CASE WHEN edad_anios >= 80 THEN 1 ELSE 0 END) AS age_80p,
       SUM(CASE WHEN edad_anios >= 60 AND edad_anios < 80 THEN 1 ELSE 0 END) AS age_60_79,
       SUM(CASE WHEN edad_anios >= 20 AND edad_anios < 60 THEN 1 ELSE 0 END) AS age_20_59,
       SUM(CASE WHEN edad_anios >= 80 AND tipo_lugar = 'DOMICILIO' THEN 1 ELSE 0 END) AS age_80p_dom,
       SUM(CASE WHEN edad_anios >= 80 AND tipo_lugar = 'EESS' THEN 1 ELSE 0 END) AS age_80p_eess
FROM base
WHERE region <> 'other'
GROUP BY 1, 2 ORDER BY 1, 2
"""
df_dep = con.execute(q_dep).df()
df_dep["date"] = pd.to_datetime(df_dep["date"])
con.close()

df_all_mort = pd.concat([df_prov, df_dep], ignore_index=True)

def build_panel(region_name, weather_key):
    idx = pd.date_range(TRAIN_START, ND26_END, freq="D")
    sub = df_all_mort[df_all_mort["region"] == region_name].set_index("date").reindex(idx, fill_value=0)
    sub.index.name = "date"
    w = wdfs[weather_key]
    cols = {}
    for v in EXPOSURES + ["apparent_temperature_min"]:
        for lag in range(0, 22):
            cols[f"{v}_lag{lag}"] = w[v].shift(lag).reindex(idx).values
    cols["t"] = np.arange(len(sub))
    cols["doy"] = idx.day_of_year
    cols["dow"] = idx.day_of_week
    return pd.concat([sub, pd.DataFrame(cols, index=idx)], axis=1)

panels = {
    "lima_metro": build_panel("lima_metro", "lima_la_molina"),
    "lima_centro": build_panel("lima_metro", "lima_centro"),
    "piura_prov": build_panel("piura_prov", "piura"),
    "chiclayo_prov": build_panel("chiclayo_prov", "chiclayo"),
    "trujillo_prov": build_panel("trujillo_prov", "trujillo"),
    "piura_dep": build_panel("piura_dep", "piura"),
    "lambayeque_dep": build_panel("lambayeque_dep", "chiclayo"),
    "lalibertad_dep": build_panel("lalibertad_dep", "trujillo"),
}

# Mortality descriptive table
mortality_summary = {}
for reg in ["lima_metro", "piura_prov", "chiclayo_prov", "trujillo_prov"]:
    p = panels[reg]
    mortality_summary[reg] = {}
    for wname, s, e in [
        ("train_914d", TRAIN_START, TRAIN_END),
        ("fm25_59d", FM25_START, FM25_END),
        ("fm26_59d", FM26_START, FM26_END),
        ("nd24_58d", ND24_START, ND24_END),
        ("nd25_58d", ND25_START, ND25_END),
        ("nd26_58d", ND26_START, ND26_END),
    ]:
        sub = p.loc[s:e]
        mortality_summary[reg][wname] = {
            "n_days": int(len(sub)),
            "totals": {c: int(sub[c].sum()) for c in STRATA},
            "daily_means": {c: r2(sub[c].mean()) for c in STRATA},
        }

# ---------------------------------------------------------------------------
# 3. Core Modeling Engines (Quasi-Poisson Hinge DLNM + Non-linear Cross-Basis)
# ---------------------------------------------------------------------------
def build_confounder_X(df, spec="fourier3"):
    X = pd.DataFrame(index=df.index)
    X["const"] = 1.0
    if spec.startswith("fourier"):
        k_max = int(spec.split("_")[0].replace("fourier", ""))
        for k in range(1, k_max + 1):
            X[f"sin{k}"] = np.sin(2 * np.pi * k * df["doy"] / 365.25)
            X[f"cos{k}"] = np.cos(2 * np.pi * k * df["doy"] / 365.25)
        if "trend" in spec:
            X["t_yr"] = df["t"] / 365.25
    elif spec.startswith("ns_time_"):
        df_t = int(spec.split("_")[-1])
        ns_t = dmatrix(f"cr(t, df={df_t}) - 1", {"t": df["t"].values}, return_type="dataframe")
        ns_t.index = df.index
        X = pd.concat([X, ns_t.iloc[:, 1:]], axis=1)
    for d in range(1, 7):
        X[f"dow{d}"] = (df["dow"] == d).astype(float)
    return X

def fit_hinge_dlnm(panel, y_col, temp_var, pct_thr=0.85, max_lag=7, spec="fourier3", lag_basis="unconstrained"):
    df_tr = panel.loc[TRAIN_START:TRAIN_END]
    thr = float(np.quantile(df_tr[f"{temp_var}_lag0"], pct_thr))
    p50 = float(np.quantile(df_tr[f"{temp_var}_lag0"], 0.50))
    p99 = float(np.quantile(df_tr[f"{temp_var}_lag0"], 0.99))

    if lag_basis == "unconstrained":
        C = np.eye(max_lag + 1)
    elif lag_basis == "strata21":
        assert max_lag == 21
        C = np.zeros((22, 6))
        C[0, 0] = 1.0
        C[1, 1] = 1.0
        C[2:4, 2] = 1.0
        C[4:8, 3] = 1.0
        C[8:15, 4] = 1.0
        C[15:22, 5] = 1.0
    elif lag_basis == "strata7":
        assert max_lag == 7
        C = np.zeros((8, 4))
        C[0, 0] = 1.0
        C[1, 1] = 1.0
        C[2:4, 2] = 1.0
        C[4:8, 3] = 1.0

    def make_X(df, zero_heat=False):
        X = build_confounder_X(df, spec)
        H = np.column_stack([np.maximum(0.0, df[f"{temp_var}_lag{l}"].values - thr) for l in range(max_lag + 1)])
        if zero_heat:
            H[:] = 0.0
        Z = H @ C
        lag_cols = [f"h_z{j}" for j in range(C.shape[1])]
        return pd.concat([X, pd.DataFrame(Z, index=df.index, columns=lag_cols)], axis=1), lag_cols

    X_tr, lag_cols = make_X(df_tr, zero_heat=False)
    X_null = build_confounder_X(df_tr, spec)
    y_tr = df_tr[y_col].values.astype(float)

    res0 = sm.GLM(y_tr, X_null, family=sm.families.Poisson()).fit()
    res = sm.GLM(y_tr, X_tr, family=sm.families.Poisson()).fit()
    res_hac = sm.GLM(y_tr, X_tr, family=sm.families.Poisson()).fit(cov_type="HAC", cov_kwds={"maxlags": 7})

    phi = float(res.pearson_chi2 / res.df_resid)
    phi0 = float(res0.pearson_chi2 / res0.df_resid)
    cov_qp = res.cov_params().values * phi
    cov_hac = res_hac.cov_params().values

    d_dev = float(res0.deviance - res.deviance)
    df_diff = len(lag_cols)
    f_stat = (d_dev / df_diff) / phi if phi > 0 else np.nan
    p_qf = float(1.0 - f_dist.cdf(f_stat, df_diff, res.df_resid)) if not math.isnan(f_stat) else np.nan

    pres = res.resid_pearson
    acf1 = float(np.corrcoef(pres[:-1], pres[1:])[0, 1])
    lb_p = float(acorr_ljungbox(pres, lags=[7], return_df=True)["lb_pvalue"].iloc[0])

    idx_lags = [X_tr.columns.get_loc(c) for c in lag_cols]
    beta_z = res.params.values[idx_lags]
    beta_lag = C @ beta_z
    cov_lag_qp = C @ cov_qp[np.ix_(idx_lags, idx_lags)] @ C.T
    cov_lag_hac = C @ cov_hac[np.ix_(idx_lags, idx_lags)] @ C.T

    def cum_est(L0, L1, delta_c=1.0):
        w = np.zeros(max_lag + 1)
        w[L0:L1 + 1] = delta_c
        b = float(w @ beta_lag)
        se_qp = float(np.sqrt(max(w @ cov_lag_qp @ w, 1e-18)))
        se_hac = float(np.sqrt(max(w @ cov_lag_hac @ w, 1e-18)))
        p_qp = float(2.0 * (1.0 - norm.cdf(abs(b / se_qp))))
        p_hac = float(2.0 * (1.0 - norm.cdf(abs(b / se_hac))))
        return {
            "log_rr": r4(b), "se_qp": r4(se_qp),
            "rr": r4(np.exp(b)),
            "ci95_qp": [r4(np.exp(b - 1.96 * se_qp)), r4(np.exp(b + 1.96 * se_qp))],
            "p_qp": rp(p_qp),
            "ci95_hac": [r4(np.exp(b - 1.96 * se_hac)), r4(np.exp(b + 1.96 * se_hac))],
            "p_hac": rp(p_hac),
        }

    lag_profile = []
    for l in range(max_lag + 1):
        b = float(beta_lag[l])
        se = float(np.sqrt(max(cov_lag_qp[l, l], 1e-18)))
        lag_profile.append({
            "lag": l,
            "rr": r4(np.exp(b)),
            "ci95": [r4(np.exp(b - 1.96 * se)), r4(np.exp(b + 1.96 * se))],
            "p_qp": rp(float(2.0 * (1.0 - norm.cdf(abs(b / se))))),
        })

    delta_p99 = max(0.0, p99 - thr)
    summary = {
        "temp_var": temp_var, "pct_thr": int(round(pct_thr * 100)),
        "threshold_c": r2(thr), "p50_c": r2(p50), "p99_c": r2(p99), "delta_p99_minus_thr_c": r2(delta_p99),
        "spec": spec, "lag_basis": lag_basis, "n_train_days": int(len(df_tr)),
        "phi": r4(phi), "null_phi": r4(phi0),
        "deviance": r2(res.deviance), "deviance_reduction": r2(d_dev),
        "quasi_f_stat": r4(f_stat), "quasi_f_p": rp(p_qf),
        "qaic_common_phi0": r2(-2.0 * float(res.llf) / phi0 + 2.0 * len(res.params)),
        "resid_acf1": r4(acf1), "ljung_box_lag7_p": rp(lb_p),
        "rr_0_3_per_1c": cum_est(0, min(3, max_lag), 1.0),
        "rr_0_7_per_1c": cum_est(0, min(7, max_lag), 1.0),
        "rr_0_7_p99_vs_thr": cum_est(0, min(7, max_lag), delta_p99),
        "lag_profile": lag_profile,
    }
    if max_lag == 21:
        summary["rr_8_21_per_1c"] = cum_est(8, 21, 1.0)
        summary["rr_0_21_per_1c"] = cum_est(0, 21, 1.0)
        summary["rr_0_21_p99_vs_thr"] = cum_est(0, 21, delta_p99)

    return summary, res, cov_qp, make_X, thr

def eval_window_mc(panel, y_col, res, cov_qp, make_X, start_date, end_date, emp_base_deaths=None, n_mc=2500, seed=2026):
    df_win = panel.loc[start_date:end_date]
    X_act, _ = make_X(df_win, zero_heat=False)
    X_base, _ = make_X(df_win, zero_heat=True)
    y_obs = df_win[y_col].values.astype(float)
    obs = float(y_obs.sum())

    beta_hat = res.params.values
    mu_act = np.exp(X_act.values @ beta_hat)
    mu_base = np.exp(X_base.values @ beta_hat)
    eta_heat = (X_act.values - X_base.values) @ beta_hat
    rr_daily = np.exp(eta_heat)

    pred_act = float(mu_act.sum())
    pred_base = float(mu_base.sum())
    heat_pred = pred_act - pred_base
    an_obs_af = float((y_obs * (1.0 - 1.0 / rr_daily)).sum())

    rng = np.random.default_rng(seed)
    draws = rng.multivariate_normal(beta_hat, cov_qp, size=n_mc)
    mu_act_mc = np.exp(X_act.values @ draws.T)
    mu_base_mc = np.exp(X_base.values @ draws.T)
    sum_act_mc = mu_act_mc.sum(axis=0)
    sum_base_mc = mu_base_mc.sum(axis=0)
    heat_pred_mc = sum_act_mc - sum_base_mc
    eta_mc = (X_act.values - X_base.values) @ draws.T
    an_af_mc = (y_obs[:, None] * (1.0 - np.exp(-eta_mc))).sum(axis=0)

    obs_exc_mod = obs - pred_base
    unexpl_mod = obs_exc_mod - heat_pred
    unexpl_mc = (obs - sum_base_mc) - heat_pred_mc

    pct_expl_mod = 100.0 * heat_pred / obs_exc_mod if obs_exc_mod > 0 else np.nan
    # Denominator obs - sum_base_mc can vary slightly; compute ratio safely
    denom_mc = obs - sum_base_mc
    pct_expl_mod_mc = np.where(denom_mc > 1.0, 100.0 * heat_pred_mc / denom_mc, np.nan)

    out = {
        "window": f"{start_date}..{end_date}",
        "n_days": int(len(df_win)),
        "observed_deaths": int(round(obs)),
        "model_no_heat_baseline": r1(pred_base),
        "model_no_heat_baseline_ci95": [r1(np.quantile(sum_base_mc, 0.025)), r1(np.quantile(sum_base_mc, 0.975))],
        "model_with_heat_predicted": r1(pred_act),
        "model_with_heat_ci95": [r1(np.quantile(sum_act_mc, 0.025)), r1(np.quantile(sum_act_mc, 0.975))],
        "observed_excess_vs_model_base": r1(obs_exc_mod),
        "observed_excess_pct_vs_model_base": r1(100.0 * obs_exc_mod / pred_base) if pred_base > 0 else None,
        "heat_predicted_excess_deaths": r1(heat_pred),
        "heat_predicted_excess_ci95": [r1(np.quantile(heat_pred_mc, 0.025)), r1(np.quantile(heat_pred_mc, 0.975))],
        "heat_attributable_obs_af_deaths": r1(an_obs_af),
        "heat_attributable_obs_af_ci95": [r1(np.quantile(an_af_mc, 0.025)), r1(np.quantile(an_af_mc, 0.975))],
        "af_of_observed_total_pct": r2(100.0 * an_obs_af / obs) if obs > 0 else None,
        "pct_excess_explained_vs_model_base": r1(pct_expl_mod),
        "pct_excess_explained_ci95": [r1(np.nanquantile(pct_expl_mod_mc, 0.025)), r1(np.nanquantile(pct_expl_mod_mc, 0.975))] if obs_exc_mod > 0 else [None, None],
        "unexplained_excess_deaths": r1(unexpl_mod),
        "unexplained_excess_ci95": [r1(np.quantile(unexpl_mc, 0.025)), r1(np.quantile(unexpl_mc, 0.975))],
        "pct_excess_unexplained": r1(100.0 - pct_expl_mod) if not math.isnan(pct_expl_mod) else None,
        "mean_daily_heat_rr": r4(rr_daily.mean()),
        "max_daily_heat_rr": r4(rr_daily.max()),
    }
    if emp_base_deaths is not None:
        obs_exc_emp = obs - emp_base_deaths
        out["empirical_baseline_deaths"] = r1(emp_base_deaths)
        out["observed_excess_vs_empirical"] = r1(obs_exc_emp)
        out["observed_excess_pct_vs_empirical"] = r1(100.0 * obs_exc_emp / emp_base_deaths) if emp_base_deaths > 0 else None
        out["pct_excess_explained_vs_empirical"] = r1(100.0 * heat_pred / obs_exc_emp) if obs_exc_emp > 0 else None
        out["pct_excess_explained_vs_empirical_ci95"] = [
            r1(np.quantile(100.0 * heat_pred_mc / obs_exc_emp, 0.025)),
            r1(np.quantile(100.0 * heat_pred_mc / obs_exc_emp, 0.975)),
        ] if obs_exc_emp > 0 else [None, None]

    # Daily prediction arrays for plotting if needed
    daily_pred = {
        "base": mu_base,
        "pred": mu_act,
        "pred_lo": np.quantile(mu_act_mc, 0.025, axis=1),
        "pred_hi": np.quantile(mu_act_mc, 0.975, axis=1),
    }
    return out, daily_pred

def fit_nonlinear_crossbasis(panel, y_col, temp_var, spec="fourier3", knots_q=(0.25, 0.50, 0.75, 0.90)):
    df_tr = panel.loc[TRAIN_START:TRAIN_END]
    x_tr = df_tr[f"{temp_var}_lag0"].values
    knots = list(np.quantile(x_tr, knots_q))
    bmin, bmax = float(np.min(x_tr)), float(np.max(x_tr))
    p50 = float(np.quantile(x_tr, 0.50))
    p99 = float(np.quantile(x_tr, 0.99))

    formula_var = f"cr(x, knots={knots}, lower_bound={bmin}, upper_bound={bmax}) - 1"
    B0_raw = dmatrix(formula_var, {"x": x_tr}, return_type="dataframe")
    design_info = B0_raw.design_info
    B_ref = np.asarray(build_design_matrices([design_info], {"x": np.array([p50])})[0])

    def eval_var_basis(x_vec):
        # Clamp strictly to [bmin, bmax] or let cr extrapolate linearly? patsy cr extrapolates linearly outside bounds!
        B = np.asarray(build_design_matrices([design_info], {"x": np.asarray(x_vec, dtype=float)})[0])
        return (B - B_ref)[:, 1:]

    # Lag strata: 0-1, 2-3, 4-7 (3 df)
    C_lag = np.zeros((8, 3))
    C_lag[0:2, 0] = 1.0
    C_lag[2:4, 1] = 1.0
    C_lag[4:8, 2] = 1.0
    p_v = eval_var_basis(x_tr[:1]).shape[1]
    p_l = C_lag.shape[1]

    def build_cb(df, const_T=None):
        n_obs = len(df)
        CB = np.zeros((n_obs, p_v * p_l))
        for l in range(8):
            xv = np.full(n_obs, const_T) if const_T is not None else df[f"{temp_var}_lag{l}"].values
            Bv = eval_var_basis(xv)
            for j in range(p_l):
                if C_lag[l, j] != 0:
                    CB[:, j * p_v:(j + 1) * p_v] += Bv * C_lag[l, j]
        return CB

    CB_tr = build_cb(df_tr)
    X_base_tr = build_confounder_X(df_tr, spec)
    cb_cols = [f"cb_{i}" for i in range(CB_tr.shape[1])]
    X_tr = pd.concat([X_base_tr, pd.DataFrame(CB_tr, index=df_tr.index, columns=cb_cols)], axis=1)

    y_tr = df_tr[y_col].values.astype(float)
    res = sm.GLM(y_tr, X_tr, family=sm.families.Poisson()).fit()
    phi = float(res.pearson_chi2 / res.df_resid)
    cov_qp = res.cov_params().values * phi

    idx_cb = [X_tr.columns.get_loc(c) for c in cb_cols]
    beta_cb = res.params.values[idx_cb]
    cov_cb = cov_qp[np.ix_(idx_cb, idx_cb)]
    lag_sum = C_lag.sum(axis=0)

    def predict_curve(T_grid, ref_T):
        Bv_diff = eval_var_basis(T_grid) - eval_var_basis(np.array([ref_T]))
        M = np.hstack([Bv_diff * lag_sum[j] for j in range(p_l)])
        log_rr = M @ beta_cb
        se = np.sqrt(np.maximum(np.einsum("ij,jk,ik->i", M, cov_cb, M), 1e-18))
        pvals = 2.0 * (1.0 - norm.cdf(np.abs(log_rr / se)))
        return np.exp(log_rr), np.exp(log_rr - 1.96 * se), np.exp(log_rr + 1.96 * se), pvals

    # Search MMT between P5 and P90
    search_grid = np.linspace(float(np.quantile(x_tr, 0.05)), float(np.quantile(x_tr, 0.90)), 171)
    rr_s, _, _, _ = predict_curve(search_grid, ref_T=p50)
    mmt = float(search_grid[int(np.argmin(rr_s))])

    rr99_p50, lo1, hi1, p1 = predict_curve(np.array([p99]), ref_T=p50)
    rr99_mmt, lo2, hi2, p2 = predict_curve(np.array([p99]), ref_T=mmt)

    # Curve points for plotting (P1 to P99 in 0.5 C steps)
    plot_T = np.arange(math.floor(np.quantile(x_tr, 0.01) * 2) / 2.0, math.ceil(p99 * 2) / 2.0 + 0.01, 0.5)
    rr_m, lo_m, hi_m, _ = predict_curve(plot_T, ref_T=mmt)
    rr_5, lo_5, hi_5, _ = predict_curve(plot_T, ref_T=p50)
    curve_pts = [
        {
            "temp_c": r2(t),
            "rr_vs_mmt": r4(rm), "ci95_mmt": [r4(lm), r4(hm)],
            "rr_vs_p50": r4(r5), "ci95_p50": [r4(l5), r4(h5)],
        }
        for t, rm, lm, hm, r5, l5, h5 in zip(plot_T, rr_m, lo_m, hi_m, rr_5, lo_5, hi_5)
    ]

    # Evaluate Nov-Dec 2026 counterfactual using non-linear DLNM (comparing actual T vs clamped-at-MMT for heat > MMT)
    def make_X_nl(df, zero_heat=False):
        Xb = build_confounder_X(df, spec)
        if zero_heat:
            # Replace temperatures > mmt with mmt (pure heat counterfactual!)
            df_c = df.copy()
            for l in range(8):
                df_c[f"{temp_var}_lag{l}"] = np.minimum(df_c[f"{temp_var}_lag{l}"].values, mmt)
            CB = build_cb(df_c)
        else:
            CB = build_cb(df)
        return pd.concat([Xb, pd.DataFrame(CB, index=df.index, columns=cb_cols)], axis=1), cb_cols

    nd_emp = 0.5 * (float(panel.loc[ND24_START:ND24_END, y_col].sum()) + float(panel.loc[ND25_START:ND25_END, y_col].sum()))
    nd_cf, _ = eval_window_mc(panel, y_col, res, cov_qp, make_X_nl, ND26_START, ND26_END, emp_base_deaths=nd_emp, n_mc=1500)
    fm_cf, _ = eval_window_mc(panel, y_col, res, cov_qp, make_X_nl, FM26_START, FM26_END, emp_base_deaths=float(panel.loc[FM25_START:FM25_END, y_col].sum()), n_mc=1500)

    return {
        "temp_var": temp_var, "spec": spec, "knots_c": [r2(k) for k in knots],
        "p50_c": r2(p50), "mmt_c": r2(mmt), "p99_c": r2(p99), "phi": r4(phi),
        "rr_p99_vs_p50": {"rr": r4(rr99_p50[0]), "ci95": [r4(lo1[0]), r4(hi1[0])], "p_qp": rp(p1[0])},
        "rr_p99_vs_mmt": {"rr": r4(rr99_mmt[0]), "ci95": [r4(lo2[0]), r4(hi2[0])], "p_qp": rp(p2[0])},
        "curve_points": curve_pts,
        "fm26_heat_attribution": fm_cf,
        "nd26_counterfactual": nd_cf,
    }

# ---------------------------------------------------------------------------
# 4. Run Lima Metropolitana Comprehensive Analysis
# ---------------------------------------------------------------------------
print("Running Lima Metropolitana models...")
lima = panels["lima_metro"]
lima_hinge = {}
lima_fm26 = {}
lima_nd26 = {}

for y_col in STRATA:
    lima_hinge[y_col] = {}
    lima_fm26[y_col] = {}
    lima_nd26[y_col] = {}
    fm25_emp = float(lima.loc[FM25_START:FM25_END, y_col].sum())
    nd2425_emp = 0.5 * (float(lima.loc[ND24_START:ND24_END, y_col].sum()) + float(lima.loc[ND25_START:ND25_END, y_col].sum()))

    for tvar in EXPOSURES:
        lima_hinge[y_col][tvar] = {}
        for pct in [0.75, 0.85, 0.90]:
            pkey = f"P{int(pct*100)}"
            summ, res, cov_qp, make_X, _ = fit_hinge_dlnm(lima, y_col, tvar, pct_thr=pct, max_lag=7, spec="fourier3")
            lima_hinge[y_col][tvar][pkey] = summ
            if tvar in CORE_EXPOSURES and pct in (0.75, 0.85, 0.90):
                fm_ev, _ = eval_window_mc(lima, y_col, res, cov_qp, make_X, FM26_START, FM26_END, emp_base_deaths=fm25_emp)
                nd_ev, _ = eval_window_mc(lima, y_col, res, cov_qp, make_X, ND26_START, ND26_END, emp_base_deaths=nd2425_emp)
                lima_fm26[y_col][f"{tvar}_{pkey}"] = fm_ev
                lima_nd26[y_col][f"{tvar}_{pkey}"] = nd_ev

print("Running Lima non-linear cross-basis DLNMs...")
lima_nonlinear = {}
for y_col in STRATA:
    lima_nonlinear[y_col] = {}
    for tvar in CORE_EXPOSURES:
        lima_nonlinear[y_col][tvar] = fit_nonlinear_crossbasis(lima, y_col, tvar, spec="fourier3")

print("Running Lima harvesting (lag 0-21), joint Tmax+Tmin, and sensitivity checks...")
lima_harvesting = {}
for y_col in STRATA:
    lima_harvesting[y_col] = {}
    for tvar in CORE_EXPOSURES:
        lima_harvesting[y_col][tvar] = {}
        for spec in ["fourier3", "ns_time_18"]:
            for pct in [0.75, 0.85]:
                s, _, _, _, _ = fit_hinge_dlnm(lima, y_col, tvar, pct_thr=pct, max_lag=21, spec=spec, lag_basis="strata21")
                lima_harvesting[y_col][tvar][f"{spec}_P{int(pct*100)}"] = {
                    "threshold_c": s["threshold_c"], "phi": s["phi"],
                    "rr_0_3_per_1c": s["rr_0_3_per_1c"],
                    "rr_0_7_per_1c": s["rr_0_7_per_1c"],
                    "rr_8_21_per_1c": s["rr_8_21_per_1c"],
                    "rr_0_21_per_1c": s["rr_0_21_per_1c"],
                    "rr_0_21_p99_vs_thr": s["rr_0_21_p99_vs_thr"],
                    "lag_strata_profile": [
                        {"stratum": "lag_0", **s["lag_profile"][0]},
                        {"stratum": "lag_1", **s["lag_profile"][1]},
                        {"stratum": "lag_2_3_per_day", **s["lag_profile"][2]},
                        {"stratum": "lag_4_7_per_day", **s["lag_profile"][4]},
                        {"stratum": "lag_8_14_per_day", **s["lag_profile"][8]},
                        {"stratum": "lag_15_21_per_day", **s["lag_profile"][15]},
                    ],
                }

# Joint Tmax + Tmin model in Lima
lima_joint = {}
df_tr_lima = lima.loc[TRAIN_START:TRAIN_END]
for y_col in ["total", "age_80p", "age_60_79", "age_80p_dom", "age_80p_eess", "age_20_59"]:
    lima_joint[y_col] = {}
    for pct in [0.75, 0.85]:
        X = build_confounder_X(df_tr_lima, "fourier3")
        C = np.zeros((8, 4)); C[0,0]=1; C[1,1]=1; C[2:4,2]=1; C[4:8,3]=1
        thr_max = float(np.quantile(df_tr_lima["temperature_2m_max_lag0"], pct))
        thr_min = float(np.quantile(df_tr_lima["temperature_2m_min_lag0"], pct))
        Hmax = np.column_stack([np.maximum(0.0, df_tr_lima[f"temperature_2m_max_lag{l}"].values - thr_max) for l in range(8)]) @ C
        Hmin = np.column_stack([np.maximum(0.0, df_tr_lima[f"temperature_2m_min_lag{l}"].values - thr_min) for l in range(8)]) @ C
        for j in range(4): X[f"tmax_{j}"] = Hmax[:, j]
        for j in range(4): X[f"tmin_{j}"] = Hmin[:, j]
        res = sm.GLM(df_tr_lima[y_col].values.astype(float), X, family=sm.families.Poisson()).fit()
        phi = float(res.pearson_chi2 / res.df_resid)
        cov = res.cov_params().values * phi
        w_s = C.sum(axis=0)
        entry = {"phi": r4(phi), "thr_tmax_c": r2(thr_max), "thr_tmin_c": r2(thr_min)}
        for nm, pref in [("tmax", "tmax_"), ("tmin", "tmin_")]:
            idx = [X.columns.get_loc(f"{pref}{j}") for j in range(4)]
            b = float(w_s @ res.params.values[idx])
            se = float(np.sqrt(w_s @ cov[np.ix_(idx, idx)] @ w_s))
            entry[f"{nm}_rr_0_7"] = {"rr": r4(np.exp(b)), "ci95": [r4(np.exp(b-1.96*se)), r4(np.exp(b+1.96*se))], "p_qp": rp(float(2*(1-norm.cdf(abs(b/se)))))}
        lima_joint[y_col][f"P{int(pct*100)}"] = entry

# Sensitivity checks in Lima: ns_time_15, ns_time_18, fourier4, fourier3_trend, and lima_centro
lima_sensitivity = {"confounder_specs": {}, "lima_centro_station": {}, "trend_upper_bound_nd26": {}}
for y_col in ["total", "age_80p", "age_80p_dom", "age_80p_eess", "age_20_59"]:
    lima_sensitivity["confounder_specs"][y_col] = {}
    for spec in ["fourier3", "fourier4", "fourier3_trend", "ns_time_15", "ns_time_18"]:
        s85, res85, cov85, mx85, _ = fit_hinge_dlnm(lima, y_col, "temperature_2m_max", pct_thr=0.85, max_lag=7, spec=spec)
        s75, _, _, _, _ = fit_hinge_dlnm(lima, y_col, "temperature_2m_max", pct_thr=0.75, max_lag=7, spec=spec)
        lima_sensitivity["confounder_specs"][y_col][spec] = {
            "tmax_P85_rr_0_3": s85["rr_0_3_per_1c"],
            "tmax_P85_rr_0_7": s85["rr_0_7_per_1c"],
            "tmax_P75_rr_0_7": s75["rr_0_7_per_1c"],
            "phi": s85["phi"],
        }
        if spec == "fourier3_trend":
            nd_emp = 0.5 * (float(lima.loc[ND24_START:ND24_END, y_col].sum()) + float(lima.loc[ND25_START:ND25_END, y_col].sum()))
            nd_tr85, _ = eval_window_mc(lima, y_col, res85, cov85, mx85, ND26_START, ND26_END, emp_base_deaths=nd_emp)
            _, res75t, cov75t, mx75t, _ = fit_hinge_dlnm(lima, y_col, "temperature_2m_max", pct_thr=0.75, max_lag=7, spec="fourier3_trend")
            nd_tr75, _ = eval_window_mc(lima, y_col, res75t, cov75t, mx75t, ND26_START, ND26_END, emp_base_deaths=nd_emp)
            lima_sensitivity["trend_upper_bound_nd26"][y_col] = {"tmax_P85": nd_tr85, "tmax_P75": nd_tr75}

    # Lima centro consistency
    lima_c = panels["lima_centro"]
    lima_sensitivity["lima_centro_station"][y_col] = {}
    nd_emp = 0.5 * (float(lima_c.loc[ND24_START:ND24_END, y_col].sum()) + float(lima_c.loc[ND25_START:ND25_END, y_col].sum()))
    for tvar in CORE_EXPOSURES:
        sc, resc, covc, mxc, _ = fit_hinge_dlnm(lima_c, y_col, tvar, pct_thr=0.85, max_lag=7, spec="fourier3")
        ndc, _ = eval_window_mc(lima_c, y_col, resc, covc, mxc, ND26_START, ND26_END, emp_base_deaths=nd_emp)
        lima_sensitivity["lima_centro_station"][y_col][tvar] = {
            "threshold_c": sc["threshold_c"], "rr_0_3_per_1c": sc["rr_0_3_per_1c"], "rr_0_7_per_1c": sc["rr_0_7_per_1c"],
            "nd26_heat_pred": ndc["heat_predicted_excess_deaths"],
            "nd26_pct_explained": ndc["pct_excess_explained_vs_model_base"],
        }

# ---------------------------------------------------------------------------
# 5. Costa Norte: City-specific + Two-Stage Meta-Analysis + Counterfactuals
# ---------------------------------------------------------------------------
print("Running Costa Norte models & two-stage meta-analysis...")
CN_CITY_SPECS = [
    ("piura_prov", "piura", "fourier3_trend"),
    ("chiclayo_prov", "chiclayo", "fourier3_trend"),
    ("trujillo_prov", "trujillo", "fourier3"),
]

cn_cities = {}
cn_fm26 = {}
cn_nd26 = {}
# Store fit objects for pooled counterfactual & weekly series
cn_fits = {}

for reg, wkey, spec in CN_CITY_SPECS:
    pan = panels[reg]
    cn_cities[reg] = {"primary_spec": spec, "models": {}}
    cn_fm26[reg] = {}
    cn_nd26[reg] = {}
    cn_fits[reg] = {}
    for y_col in STRATA:
        cn_cities[reg]["models"][y_col] = {}
        cn_fm26[reg][y_col] = {}
        cn_nd26[reg][y_col] = {}
        fm25_emp = float(pan.loc[FM25_START:FM25_END, y_col].sum())
        nd2425_emp = 0.5 * (float(pan.loc[ND24_START:ND24_END, y_col].sum()) + float(pan.loc[ND25_START:ND25_END, y_col].sum()))
        for tvar in CORE_EXPOSURES:
            cn_cities[reg]["models"][y_col][tvar] = {}
            for pct in [0.75, 0.85]:
                pkey = f"P{int(pct*100)}"
                s, res, cov, mx, thr = fit_hinge_dlnm(pan, y_col, tvar, pct_thr=pct, max_lag=7, spec=spec)
                cn_cities[reg]["models"][y_col][tvar][pkey] = s
                if pct == 0.75:
                    fm_ev, _ = eval_window_mc(pan, y_col, res, cov, mx, FM26_START, FM26_END, emp_base_deaths=fm25_emp)
                    nd_ev, _ = eval_window_mc(pan, y_col, res, cov, mx, ND26_START, ND26_END, emp_base_deaths=nd2425_emp)
                    cn_fm26[reg][y_col][f"{tvar}_P75"] = fm_ev
                    cn_nd26[reg][y_col][f"{tvar}_P75"] = nd_ev
                    if y_col == "total":
                        cn_fits[reg][tvar] = (res, cov, mx, thr)

# Two-stage Gasparrini inverse-variance meta-analysis across the 3 Costa Norte cities
cn_meta = {}
def run_meta(ests):
    # ests: list of (log_rr, se)
    bs = np.array([e[0] for e in ests], dtype=float)
    vs = np.array([e[1]**2 for e in ests], dtype=float)
    w_fe = 1.0 / vs
    b_fe = float(np.sum(w_fe * bs) / np.sum(w_fe))
    se_fe = float(np.sqrt(1.0 / np.sum(w_fe)))
    Q = float(np.sum(w_fe * (bs - b_fe)**2))
    df_q = len(bs) - 1
    p_q = float(1.0 - chi2.cdf(Q, df_q)) if df_q > 0 else 1.0
    I2 = max(0.0, (Q - df_q) / Q * 100.0) if Q > 0 else 0.0
    C_dl = float(np.sum(w_fe) - np.sum(w_fe**2) / np.sum(w_fe))
    tau2 = max(0.0, (Q - df_q) / C_dl) if C_dl > 0 else 0.0
    w_re = 1.0 / (vs + tau2)
    b_re = float(np.sum(w_re * bs) / np.sum(w_re))
    se_re = float(np.sqrt(1.0 / np.sum(w_re)))
    return {
        "fe": {
            "log_rr": r4(b_fe), "se": r4(se_fe), "rr": r4(np.exp(b_fe)),
            "ci95": [r4(np.exp(b_fe - 1.96 * se_fe)), r4(np.exp(b_fe + 1.96 * se_fe))],
            "p": rp(float(2 * (1 - norm.cdf(abs(b_fe / se_fe))))),
        },
        "re": {
            "log_rr": r4(b_re), "se": r4(se_re), "rr": r4(np.exp(b_re)),
            "ci95": [r4(np.exp(b_re - 1.96 * se_re)), r4(np.exp(b_re + 1.96 * se_re))],
            "p": rp(float(2 * (1 - norm.cdf(abs(b_re / se_re))))),
        },
        "heterogeneity": {"Q": r2(Q), "df": df_q, "p_Q": rp(p_q), "I2_pct": r1(I2), "tau2": r4(tau2)},
    }

for y_col in STRATA:
    cn_meta[y_col] = {}
    for tvar in CORE_EXPOSURES:
        cn_meta[y_col][tvar] = {}
        for pkey in ["P75", "P85"]:
            e03 = [(cn_cities[r]["models"][y_col][tvar][pkey]["rr_0_3_per_1c"]["log_rr"],
                    cn_cities[r]["models"][y_col][tvar][pkey]["rr_0_3_per_1c"]["se_qp"]) for r, _, _ in CN_CITY_SPECS]
            e07 = [(cn_cities[r]["models"][y_col][tvar][pkey]["rr_0_7_per_1c"]["log_rr"],
                    cn_cities[r]["models"][y_col][tvar][pkey]["rr_0_7_per_1c"]["se_qp"]) for r, _, _ in CN_CITY_SPECS]
            cn_meta[y_col][tvar][pkey] = {
                "rr_0_3_per_1c": run_meta(e03),
                "rr_0_7_per_1c": run_meta(e07),
            }

# Costa Norte 3-city combined counterfactual (sum of city-specific models + borrowing-strength meta-analytic RR sensitivity!)
cn_combined_nd26 = {}
cn_combined_fm26 = {}
for y_col in ["total", "age_80p", "age_80p_dom", "age_20_59"]:
    cn_combined_nd26[y_col] = {}
    cn_combined_fm26[y_col] = {}
    for tvar in CORE_EXPOSURES:
        k = f"{tvar}_P75"
        # Sum of city-specific
        obs_nd = sum(cn_nd26[r][y_col][k]["observed_deaths"] for r, _, _ in CN_CITY_SPECS)
        emp_nd = sum(cn_nd26[r][y_col][k]["empirical_baseline_deaths"] for r, _, _ in CN_CITY_SPECS)
        base_nd = sum(cn_nd26[r][y_col][k]["model_no_heat_baseline"] for r, _, _ in CN_CITY_SPECS)
        heat_nd = sum(cn_nd26[r][y_col][k]["heat_predicted_excess_deaths"] for r, _, _ in CN_CITY_SPECS)
        exc_nd = obs_nd - base_nd

        obs_fm = sum(cn_fm26[r][y_col][k]["observed_deaths"] for r, _, _ in CN_CITY_SPECS)
        base_fm = sum(cn_fm26[r][y_col][k]["model_no_heat_baseline"] for r, _, _ in CN_CITY_SPECS)
        heat_fm = sum(cn_fm26[r][y_col][k]["heat_predicted_excess_deaths"] for r, _, _ in CN_CITY_SPECS)

        # Borrowing-strength sensitivity: apply pooled Costa Norte FE/RE RR(0-7) uniformly across lag 0..7 to each city's actual excess degrees above P75!
        b_pool = cn_meta[y_col][tvar]["P75"]["rr_0_7_per_1c"]["re"]["log_rr"]
        se_pool = cn_meta[y_col][tvar]["P75"]["rr_0_7_per_1c"]["re"]["se"]
        pool_heat_nd = 0.0
        pool_heat_nd_lo = 0.0
        pool_heat_nd_hi = 0.0
        for reg, _, spec in CN_CITY_SPECS:
            pan = panels[reg]
            thr = cn_cities[reg]["models"][y_col][tvar]["P75"]["threshold_c"]
            # Base daily prediction from city-specific no-heat model
            _, res_c, _, mx_c, _ = fit_hinge_dlnm(pan, y_col, tvar, pct_thr=0.75, max_lag=7, spec=spec)
            df_w = pan.loc[ND26_START:ND26_END]
            Xb, _ = mx_c(df_w, zero_heat=True)
            mu_b = np.exp(Xb.values @ res_c.params.values)
            mean_exc_deg = np.mean(np.column_stack([np.maximum(0.0, df_w[f"{tvar}_lag{l}"].values - thr) for l in range(8)]), axis=1)
            pool_heat_nd += float(np.sum(mu_b * (np.exp(b_pool * mean_exc_deg) - 1.0)))
            pool_heat_nd_lo += float(np.sum(mu_b * (np.exp((b_pool - 1.96 * se_pool) * mean_exc_deg) - 1.0)))
            pool_heat_nd_hi += float(np.sum(mu_b * (np.exp((b_pool + 1.96 * se_pool) * mean_exc_deg) - 1.0)))

        cn_combined_nd26[y_col][k] = {
            "observed_deaths": int(obs_nd),
            "empirical_nd2425_baseline": r1(emp_nd),
            "model_no_heat_baseline": r1(base_nd),
            "observed_excess_vs_model_base": r1(exc_nd),
            "city_specific_heat_predicted_excess": r1(heat_nd),
            "city_specific_pct_explained": r1(100.0 * heat_nd / exc_nd) if exc_nd > 0 else None,
            "pooled_re_rr_sensitivity_heat_excess": r1(pool_heat_nd),
            "pooled_re_rr_sensitivity_ci95": [r1(pool_heat_nd_lo), r1(pool_heat_nd_hi)],
            "pooled_re_rr_sensitivity_pct_explained": r1(100.0 * pool_heat_nd / exc_nd) if exc_nd > 0 else None,
        }
        cn_combined_fm26[y_col][k] = {
            "observed_deaths": int(obs_fm),
            "model_no_heat_baseline": r1(base_fm),
            "city_specific_heat_predicted_excess": r1(heat_fm),
        }

# Department-level Costa Norte sensitivity check (Total & 80+)
cn_dep_sensitivity = {}
for reg, wkey, spec in [("piura_dep", "piura", "fourier3_trend"), ("lambayeque_dep", "chiclayo", "fourier3_trend"), ("lalibertad_dep", "trujillo", "fourier3")]:
    pan = panels[reg]
    cn_dep_sensitivity[reg] = {}
    for y_col in ["total", "age_80p"]:
        s, res, cov, mx, _ = fit_hinge_dlnm(pan, y_col, "apparent_temperature_max", pct_thr=0.75, max_lag=7, spec=spec)
        nd_emp = 0.5 * (float(pan.loc[ND24_START:ND24_END, y_col].sum()) + float(pan.loc[ND25_START:ND25_END, y_col].sum()))
        nd_ev, _ = eval_window_mc(pan, y_col, res, cov, mx, ND26_START, ND26_END, emp_base_deaths=nd_emp, n_mc=1000)
        cn_dep_sensitivity[reg][y_col] = {
            "apparent_max_P75_rr_0_7": s["rr_0_7_per_1c"],
            "nd26_observed": nd_ev["observed_deaths"],
            "nd26_excess": nd_ev["observed_excess_vs_model_base"],
            "nd26_heat_pred": nd_ev["heat_predicted_excess_deaths"],
            "nd26_pct_explained": nd_ev["pct_excess_explained_vs_model_base"],
        }

# ---------------------------------------------------------------------------
# 6. Build Ready-to-Plot Daily & Weekly Counterfactual Series
# ---------------------------------------------------------------------------
print("Building ready-to-plot daily & weekly counterfactual series...")
plot_series = {}

# Primary Lima model for daily/weekly plotting: Tmax > P85 (highest deviance reduction & tightest CI in Lima)
# AND also include Tmax > P75 & Tmin > P85 predictions for Total & 80+ Dom!
lima_daily_preds = {}
for y_col in ["total", "age_80p", "age_80p_dom", "age_80p_eess", "age_20_59"]:
    _, res_p85, cov_p85, mx_p85, _ = fit_hinge_dlnm(lima, y_col, "temperature_2m_max", pct_thr=0.85, max_lag=7, spec="fourier3")
    _, dp = eval_window_mc(lima, y_col, res_p85, cov_p85, mx_p85, TRAIN_START, ND26_END, n_mc=1500, seed=101)
    lima_daily_preds[y_col] = dp

# Daily frame for Lima (full 2024-05-01..2026-12-28)
dates = lima.index
daily_df = pd.DataFrame({
    "date": dates.strftime("%Y-%m-%d"),
    "is_counterfactual": (dates >= ND26_START),
    "tmax": np.round(lima["temperature_2m_max_lag0"].values, 2),
    "tmin": np.round(lima["temperature_2m_min_lag0"].values, 2),
    "apparent_max": np.round(lima["apparent_temperature_max_lag0"].values, 2),
    "obs_total": lima["total"].values.astype(int),
    "base_total": np.round(lima_daily_preds["total"]["base"], 2),
    "pred_total": np.round(lima_daily_preds["total"]["pred"], 2),
    "pred_total_lo": np.round(lima_daily_preds["total"]["pred_lo"], 2),
    "pred_total_hi": np.round(lima_daily_preds["total"]["pred_hi"], 2),
    "obs_80p": lima["age_80p"].values.astype(int),
    "base_80p": np.round(lima_daily_preds["age_80p"]["base"], 2),
    "pred_80p": np.round(lima_daily_preds["age_80p"]["pred"], 2),
    "obs_80p_dom": lima["age_80p_dom"].values.astype(int),
    "base_80p_dom": np.round(lima_daily_preds["age_80p_dom"]["base"], 2),
    "pred_80p_dom": np.round(lima_daily_preds["age_80p_dom"]["pred"], 2),
    "obs_80p_eess": lima["age_80p_eess"].values.astype(int),
    "base_80p_eess": np.round(lima_daily_preds["age_80p_eess"]["base"], 2),
    "pred_80p_eess": np.round(lima_daily_preds["age_80p_eess"]["pred"], 2),
    "obs_20_59": lima["age_20_59"].values.astype(int),
    "base_20_59": np.round(lima_daily_preds["age_20_59"]["base"], 2),
    "pred_20_59": np.round(lima_daily_preds["age_20_59"]["pred"], 2),
})
# 7-day centered/trailing rolling averages for smooth plots
for col in ["obs_total", "base_total", "pred_total", "obs_80p_dom", "pred_80p_dom", "obs_20_59", "pred_20_59", "tmax", "tmin"]:
    daily_df[f"{col}_ma7"] = np.round(daily_df[col].rolling(7, min_periods=1).mean(), 2)

# Weekly 2026 counterfactual table for Lima (complete ISO weeks W01..W52 of 2026!)
df_2026 = daily_df[daily_df["date"] >= "2025-12-29"].copy()
dt_2026 = pd.to_datetime(df_2026["date"])
iso = dt_2026.dt.isocalendar()
df_2026["iso_year"] = iso.year.astype(int)
df_2026["iso_week"] = iso.week.astype(int)
df_2026 = df_2026[df_2026["iso_year"] == 2026]
wk_lima = df_2026.groupby("iso_week").agg(
    week_start=("date", "min"),
    week_end=("date", "max"),
    n_days=("date", "count"),
    tmax_mean=("tmax", "mean"),
    tmin_mean=("tmin", "mean"),
    apparent_max_mean=("apparent_max", "mean"),
    obs_total=("obs_total", "sum"),
    base_total=("base_total", "sum"),
    pred_total=("pred_total", "sum"),
    pred_total_lo=("pred_total_lo", "sum"),
    pred_total_hi=("pred_total_hi", "sum"),
    obs_80p=("obs_80p", "sum"),
    base_80p=("base_80p", "sum"),
    pred_80p=("pred_80p", "sum"),
    obs_80p_dom=("obs_80p_dom", "sum"),
    base_80p_dom=("base_80p_dom", "sum"),
    pred_80p_dom=("pred_80p_dom", "sum"),
    obs_80p_eess=("obs_80p_eess", "sum"),
    base_80p_eess=("base_80p_eess", "sum"),
    pred_80p_eess=("pred_80p_eess", "sum"),
    obs_20_59=("obs_20_59", "sum"),
    base_20_59=("base_20_59", "sum"),
    pred_20_59=("pred_20_59", "sum"),
).reset_index()
wk_lima = wk_lima[wk_lima["n_days"] == 7]  # complete 7-day ISO weeks (W01..W52 up to 2026-12-27!)
for c in wk_lima.columns:
    if c not in ("iso_week", "week_start", "week_end", "n_days") and not c.startswith("obs_"):
        wk_lima[c] = np.round(wk_lima[c], 2)

# Weekly 2026 counterfactual table for Costa Norte 3 cities (using Apparent Max P75)
cn_wk_dict = {}
for reg, _, _ in CN_CITY_SPECS:
    pan = panels[reg]
    res_c, cov_c, mx_c, _ = cn_fits[reg]["apparent_temperature_max"]
    _, dp_c = eval_window_mc(pan, "total", res_c, cov_c, mx_c, TRAIN_START, ND26_END, n_mc=1000, seed=303)
    dfc = pd.DataFrame({
        "date": pan.index.strftime("%Y-%m-%d"),
        "tmax": pan["temperature_2m_max_lag0"].values,
        "tmin": pan["temperature_2m_min_lag0"].values,
        "apparent_max": pan["apparent_temperature_max_lag0"].values,
        "obs_total": pan["total"].values.astype(int),
        "base_total": dp_c["base"],
        "pred_total": dp_c["pred"],
        "pred_total_lo": dp_c["pred_lo"],
        "pred_total_hi": dp_c["pred_hi"],
    })
    dfc = dfc[dfc["date"] >= "2025-12-29"].copy()
    iso_c = pd.to_datetime(dfc["date"]).dt.isocalendar()
    dfc["iso_year"] = iso_c.year.astype(int)
    dfc["iso_week"] = iso_c.week.astype(int)
    dfc = dfc[dfc["iso_year"] == 2026]
    wdf = dfc.groupby("iso_week").agg(
        week_start=("date", "min"), week_end=("date", "max"), n_days=("date", "count"),
        tmax_mean=("tmax", "mean"), tmin_mean=("tmin", "mean"), apparent_max_mean=("apparent_max", "mean"),
        obs_total=("obs_total", "sum"), base_total=("base_total", "sum"),
        pred_total=("pred_total", "sum"), pred_total_lo=("pred_total_lo", "sum"), pred_total_hi=("pred_total_hi", "sum"),
    ).reset_index()
    wdf = wdf[wdf["n_days"] == 7]
    for c in ["tmax_mean", "tmin_mean", "apparent_max_mean", "base_total", "pred_total", "pred_total_lo", "pred_total_hi"]:
        wdf[c] = np.round(wdf[c], 2)
    cn_wk_dict[reg] = wdf.to_dict(orient="records")

plot_series = {
    "lima_daily_2024_2026_tmax_P85": daily_df.to_dict(orient="records"),
    "lima_weekly_2026_tmax_P85": wk_lima.to_dict(orient="records"),
    "costa_norte_weekly_2026_apparent_max_P75": cn_wk_dict,
}

# ---------------------------------------------------------------------------
# 7. Assemble & Save JSON
# ---------------------------------------------------------------------------
final_json = {
    "metadata": {
        "title": "Apunte #3 — Modelo Quasi-Poisson DLNM Temperatura–Mortalidad y Prueba Contrafactual Nov–Dic 2026",
        "sources": {
            "mortality": "SINADEF consolidado (sinadef.duckdb, sinadef_consolidado, ubigeo_match_method <> 'FOREIGN', record_status <> 'DISAPPEARED')",
            "climate": "Open-Meteo Historical Weather API (ERA5 Reanalysis, archive-api.open-meteo.com, timezone America/Lima)",
        },
        "windows": {
            "train_strict_post_dnie": f"{TRAIN_START}..{TRAIN_END} (914 days; excludes Jan–Apr 2024 pre-DNIe and holds out Nov–Dec 2026)",
            "summer_record_eval": f"{FM26_START}..{FM26_END} (59 days)",
            "counterfactual_validation": f"{ND26_START}..{ND26_END} (58 days; excludes Dec 29–30 to prevent 2-day registration right-truncation)",
        },
        "primary_specifications": {
            "lima_metro": "Quasi-Poisson GLM, Fourier(doy, k=3) + DOW (no linear trend, validated against Gasparrini ns(t, df=15..18) to avoid spurious downward slope from severe 2024 winter vs mild 2026 winter); primary exposure Tmax > P85 (27.10 C) and P75 (25.80 C) at La Molina, lags 0–7d unconstrained + 0–21d harvesting strata + non-linear natural cubic spline cross-basis.",
            "costa_norte": "City-specific Quasi-Poisson GLMs for Piura (2001%), Chiclayo (1401%), Trujillo (1301%) with Fourier(k=3) + DOW (+ linear trend in Piura & Chiclayo for genuine post-DNIe provincial upward drift; no trend in Trujillo), combined via Gasparrini two-stage fixed/random-effects inverse-variance meta-analysis.",
        },
        "geographic_definitions": {
            "lima_metro": "ubigeo_inei LIKE '1501%' (Lima Metropolitana, 43 districts)",
            "piura_prov": "ubigeo_inei LIKE '2001%' (Provincia de Piura)",
            "chiclayo_prov": "ubigeo_inei LIKE '1401%' (Provincia de Chiclayo)",
            "trujillo_prov": "ubigeo_inei LIKE '1301%' (Provincia de Trujillo)",
        },
        "age_definitions": {
            "total": "All ages (including missing age)",
            "age_80p": "edad_anios >= 80",
            "age_60_79": "60 <= edad_anios < 80",
            "age_20_59": "20 <= edad_anios < 60",
            "age_80p_dom": "edad_anios >= 80 AND tipo_lugar = 'DOMICILIO'",
            "age_80p_eess": "edad_anios >= 80 AND tipo_lugar = 'EESS'",
        },
    },
    "climate_summary": climate_summary,
    "mortality_summary": mortality_summary,
    "lima_dlnm": {
        "hinge_models_lag0_7": lima_hinge,
        "nonlinear_crossbasis_lag0_7": lima_nonlinear,
        "joint_tmax_tmin_model": lima_joint,
        "harvesting_lag0_21": lima_harvesting,
        "sensitivity_checks": lima_sensitivity,
    },
    "costa_norte_dlnm": {
        "city_models_lag0_7": cn_cities,
        "two_stage_meta_analysis": cn_meta,
        "department_sensitivity": cn_dep_sensitivity,
    },
    "feb_mar_2026_attribution": {
        "lima_metro": lima_fm26,
        "costa_norte_cities": cn_fm26,
        "costa_norte_3city_combined": cn_combined_fm26,
    },
    "nov_dec_2026_counterfactual": {
        "lima_metro": lima_nd26,
        "costa_norte_cities": cn_nd26,
        "costa_norte_3city_combined": cn_combined_nd26,
    },
    "plot_series": plot_series,
}

with open(OUT_PATH, "w", encoding="utf-8") as f:
    json.dump(final_json, f, ensure_ascii=False, indent=2)

print(f"\nDONE! Saved {OUT_PATH} ({len(json.dumps(final_json)) / 1024:.1f} KB)")

# Print concise verification summary
print("\n=== VERIFICATION SUMMARY: LIMA NOV-DEC 2026 COUNTERFACTUAL (Primary: Tmax P85 & P75, Fourier k=3) ===")
for y_col in STRATA:
    for mkey in ["temperature_2m_max_P85", "temperature_2m_max_P75", "temperature_2m_min_P85", "apparent_temperature_max_P85"]:
        ev = lima_nd26[y_col][mkey]
        print(f"  {y_col:12s} | {mkey:28s} | obs={ev['observed_deaths']:5d} base={ev['model_no_heat_baseline']:6.1f} obsExc={ev['observed_excess_vs_model_base']:+6.1f} | heat={ev['heat_predicted_excess_deaths']:+6.1f} {ev['heat_predicted_excess_ci95']} | expl={ev['pct_excess_explained_vs_model_base']}% {ev['pct_excess_explained_ci95']}")

print("\n=== VERIFICATION SUMMARY: COSTA NORTE 3-CITY COMBINED NOV-DEC 2026 ===")
for y_col in ["total", "age_80p", "age_80p_dom", "age_20_59"]:
    for tvar in CORE_EXPOSURES:
        c = cn_combined_nd26[y_col][f"{tvar}_P75"]
        print(f"  CN3 {y_col:11s} | {tvar:24s} | obs={c['observed_deaths']:4d} base={c['model_no_heat_baseline']:6.1f} obsExc={c['observed_excess_vs_model_base']:+6.1f} | citySum={c['city_specific_heat_predicted_excess']:+6.1f} ({c['city_specific_pct_explained']}%) | poolRE={c['pooled_re_rr_sensitivity_heat_excess']:+6.1f} ({c['pooled_re_rr_sensitivity_pct_explained']}%)")
