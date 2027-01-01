import json, math
from pathlib import Path
import duckdb
import numpy as np
import pandas as pd
import statsmodels.api as sm

S = Path(r"C:\Users\lucho\.gemini\antigravity\brain\85a12777-a382-46d7-a8c0-bd4316d60ebd\scratch")
DB = Path(r"C:\Users\lucho\.gemini\antigravity\scratch\sinadef-vigilancia\data\processed\sinadef.duckdb")

# 1. Load cached Open-Meteo daily weather & inspect metadata
om = json.loads((S / "open_meteo_daily_2024_2026.json").read_text(encoding="utf-8"))
print("[META] Open-Meteo meta:", om.get("meta"))
locs = om["locations"]
lima_key = next(k for k in locs.keys() if "molina" in k.lower() or "lima" in k.lower())
print("[META] Lima key:", lima_key, "all locs:", list(locs.keys()))
lima_raw = locs[lima_key]["records"]
clim = pd.DataFrame(lima_raw)
clim["dt"] = pd.to_datetime(clim["time"])
clim = clim.sort_values("dt").reset_index(drop=True)
print("[META] Clim dates:", clim["dt"].min().date(), "to", clim["dt"].max().date(), "rows:", len(clim), "cols:", list(clim.columns))

# 2. Load Lima Metro daily deaths from sinadef.duckdb (2024-05-01 .. 2026-12-28)
con = duckdb.connect(str(DB), read_only=True)
mort = con.execute("""
SELECT
  fecha_defuncion AS dt,
  COUNT(*) AS total,
  SUM(CASE WHEN edad_anios >= 80 AND edad_anios <= 120 THEN 1 ELSE 0 END) AS age_80p,
  SUM(CASE WHEN edad_anios >= 80 AND edad_anios <= 120 AND UPPER(COALESCE(tipo_lugar,''))='DOMICILIO' THEN 1 ELSE 0 END) AS age_80p_dom,
  SUM(CASE WHEN edad_anios >= 80 AND edad_anios <= 120 AND UPPER(COALESCE(tipo_lugar,''))='EESS' THEN 1 ELSE 0 END) AS age_80p_eess,
  SUM(CASE WHEN edad_anios >= 60 AND edad_anios < 80 THEN 1 ELSE 0 END) AS age_60_79,
  SUM(CASE WHEN edad_anios >= 20 AND edad_anios < 60 THEN 1 ELSE 0 END) AS age_20_59
FROM sinadef_consolidado
WHERE ubigeo_inei LIKE '1501%'
  AND ubigeo_match_method <> 'FOREIGN'
  AND record_status <> 'DISAPPEARED'
  AND fecha_defuncion BETWEEN DATE '2024-04-01' AND DATE '2026-12-28'
GROUP BY 1 ORDER BY 1
""").fetchdf()
con.close()
mort["dt"] = pd.to_datetime(mort["dt"])
df = clim.merge(mort, on="dt", how="inner").sort_values("dt").reset_index(drop=True)
df["doy"] = df["dt"].dt.dayofyear.astype(float)
df["dow"] = df["dt"].dt.dayofweek.astype(int)

# Consecutive hot nights indicator (streak of days with Tmin > P85 of pre-2026 or full train)
def build_base_X(d):
    cols = [np.ones(len(d))]
    for k in (1, 2, 3):
        ang = 2.0 * math.pi * k * d["doy"].values / 365.25
        cols.append(np.sin(ang))
        cols.append(np.cos(ang))
    for wd in range(1, 7):
        cols.append((d["dow"].values == wd).astype(float))
    return np.column_stack(cols)

def lag_matrix_hinge(series_vals, thresh, max_lag=7):
    ex = np.maximum(0.0, series_vals - thresh)
    n = len(ex)
    cols = []
    for L in range(max_lag + 1):
        arr = np.zeros(n, dtype=float)
        if L == 0:
            arr[:] = ex
        else:
            arr[L:] = ex[:-L]
        cols.append(arr)
    return np.column_stack(cols)

def fit_and_project(train_end_str, metric_specs, outcome="total", max_lag=7, q_pct=85):
    """Fit Quasi-Poisson lag 0..max_lag on 2024-05-01..train_end_str and project BOTH Feb-Mar 2026 & Nov-Dec 2026."""
    m_tr = (df["dt"] >= "2024-05-01") & (df["dt"] <= train_end_str)
    X_base = build_base_X(df)
    n_base = X_base.shape[1]

    blocks = [X_base]
    block_slices = {}
    col_cursor = n_base
    thresholds = {}
    for m_name in metric_specs:
        if m_name == "hot_night_streak":
            # Count of consecutive nights with Tmin > P85 (capped at 7)
            th_tn = float(np.percentile(df.loc[m_tr, "temperature_2m_min"], q_pct))
            thresholds[m_name] = th_tn
            hot = (df["temperature_2m_min"].values > th_tn).astype(int)
            streak = np.zeros(len(df), dtype=float)
            c = 0
            for i, h in enumerate(hot):
                c = min(7, c + 1) if h else 0
                streak[i] = float(c)
            # Single lag 0..3 average streak
            M = lag_matrix_hinge(streak, 0.0, max_lag=3)
        else:
            vals = df[m_name].values.astype(float)
            th = float(np.percentile(df.loc[m_tr, m_name], q_pct))
            thresholds[m_name] = round(th, 2)
            M = lag_matrix_hinge(vals, th, max_lag=max_lag)
        blocks.append(M)
        block_slices[m_name] = slice(col_cursor, col_cursor + M.shape[1])
        col_cursor += M.shape[1]

    X_all = np.column_stack(blocks)
    y = df[outcome].values.astype(float)
    res = sm.GLM(y[m_tr], X_all[m_tr], family=sm.families.Poisson()).fit(maxiter=60)
    df_r = max(1, int(m_tr.sum()) - X_all.shape[1])
    phi = min(25.0, max(1.0, float(res.pearson_chi2 / df_r)))
    beta = res.params
    cov = res.cov_params() * phi

    # Cumulative beta & SE per metric
    cum_stats = {}
    for m_name, sl in block_slices.items():
        b_s = float(np.sum(beta[sl]))
        v_s = float(np.sum(cov[sl, sl]))
        se_s = math.sqrt(max(1e-12, v_s))
        z = b_s / se_s
        from math import erfc
        pval = erfc(abs(z) / math.sqrt(2.0))
        cum_stats[m_name] = {
            "thresh": thresholds[m_name],
            "beta_cum": b_s, "se_cum": se_s,
            "rr": round(math.exp(b_s), 4),
            "ci95": [round(math.exp(b_s - 1.96*se_s), 4), round(math.exp(b_s + 1.96*se_s), 4)],
            "p": round(pval, 5),
        }

    # Projections via parametric bootstrap (3000 draws from MVN(beta, cov)) for exact joint CI on excess & % explained!
    rng = np.random.default_rng(42)
    draws = rng.multivariate_normal(beta, cov, size=3000)
    X_noheat = X_all.copy()
    X_noheat[:, n_base:] = 0.0

    def eval_win(d0, d1):
        mw = (df["dt"] >= d0) & (df["dt"] <= d1)
        obs = float(y[mw].sum())
        mu_base = float(np.exp(X_noheat[mw] @ beta).sum())
        mu_heat = float(np.exp(X_all[mw] @ beta).sum())
        exc_obs = obs - mu_base
        exc_heat = mu_heat - mu_base
        # Draws
        mu_b_d = np.exp(X_noheat[mw] @ draws.T).sum(axis=0)
        mu_h_d = np.exp(X_all[mw] @ draws.T).sum(axis=0)
        eh_d = mu_h_d - mu_b_d
        # Fixed observed excess ratio & joint baseline-uncertain ratio
        pct_fixed = 100.0 * exc_heat / max(1.0, exc_obs)
        pct_d_fixed = 100.0 * eh_d / max(1.0, exc_obs)
        pct_d_joint = 100.0 * eh_d / np.maximum(1.0, obs - mu_b_d)
        return {
            "obs": int(round(obs)), "base": round(mu_base, 1),
            "exc_obs": round(exc_obs, 1),
            "heat_exc": round(exc_heat, 1),
            "heat_ci95": [round(float(np.percentile(eh_d, 2.5)), 1), round(float(np.percentile(eh_d, 97.5)), 1)],
            "pct_exp": round(pct_fixed, 1),
            "pct_ci95_fixed": [round(float(np.percentile(pct_d_fixed, 2.5)), 1), round(float(np.percentile(pct_d_fixed, 97.5)), 1)],
            "pct_ci95_joint": [round(float(np.percentile(pct_d_joint, 2.5)), 1), round(float(np.percentile(pct_d_joint, 97.5)), 1)],
        }

    return {
        "phi": round(phi, 3), "n_train": int(m_tr.sum()),
        "cum": cum_stats,
        "feb_mar_2026": eval_win("2026-02-01", "2026-03-31"),
        "nov_dec_2026": eval_win("2026-11-01", "2026-12-28"),
    }

print("\n=== TEST 1: STRICT PRE-2026 OUT-OF-SAMPLE (train 2024-05-01..2025-12-31, 610d) vs FULL (914d) ===")
out_summary = {"pre_2026_oos": {}, "full_914d_sensitivity": {}, "formal_dom_vs_eess_tests": {}}

for label, train_end, bucket in [
    ("PRE-2026 OOS (610d)", "2025-12-31", "pre_2026_oos"),
    ("FULL (914d)", "2026-10-31", "full_914d_sensitivity"),
]:
    print(f"\n--- {label} · LIMA TOTAL ---")
    for name, specs, q in [
        ("Tmax_P85", ["temperature_2m_max"], 85),
        ("Tmin_P85", ["temperature_2m_min"], 85),
        ("Tmean_P85", ["temperature_2m_mean"], 85),
        ("AppMax_P85", ["apparent_temperature_max"], 85),
        ("Joint_Tmax_Tmin_P85", ["temperature_2m_max", "temperature_2m_min"], 85),
        ("Tmax_P85_plus_HotNightStreak", ["temperature_2m_max", "hot_night_streak"], 85),
    ]:
        r = fit_and_project(train_end, specs, "total", max_lag=7, q_pct=q)
        out_summary[bucket][name] = r
        fm, nd = r["feb_mar_2026"], r["nov_dec_2026"]
        rr_str = ", ".join(f"{k}:RR={v['rr']}[{v['ci95'][0]}-{v['ci95'][1]}] p={v['p']}" for k,v in r["cum"].items())
        print(f"  {name:28s} | {rr_str}")
        print(f"     FM26: exc={fm['exc_obs']:+6.0f} | heat={fm['heat_exc']:+5.0f} {fm['heat_ci95']} ({fm['pct_exp']:+5.1f}% CI_joint={fm['pct_ci95_joint']})")
        print(f"     ND26: exc={nd['exc_obs']:+6.0f} | heat={nd['heat_exc']:+5.0f} {nd['heat_ci95']} ({nd['pct_exp']:+5.1f}% CI_joint={nd['pct_ci95_joint']})")

print("\n=== TEST 2: PRE-2026 OOS BY AGE & PLACE (Tmax > P85) ===")
out_summary["pre_2026_by_stratum"] = {}
for strat in ("total", "age_80p", "age_80p_dom", "age_80p_eess", "age_60_79", "age_20_59"):
    r = fit_and_project("2025-12-31", ["temperature_2m_max"], strat, max_lag=7, q_pct=85)
    out_summary["pre_2026_by_stratum"][strat] = r
    fm, nd = r["feb_mar_2026"], r["nov_dec_2026"]
    c = r["cum"]["temperature_2m_max"]
    print(f"  {strat:14s} | RR={c['rr']} {c['ci95']} p={c['p']} | FM26: {fm['heat_exc']:+5.0f}/{fm['exc_obs']:+5.0f} ({fm['pct_exp']:+5.1f}%) | ND26: {nd['heat_exc']:+5.0f}/{nd['exc_obs']:+5.0f} ({nd['pct_exp']:+5.1f}%, CI_j={nd['pct_ci95_joint']})")

print("\n=== TEST 3: FORMAL WALD INTERACTION TEST (80+ Domicilio vs 80+ EESS, Altman & Bland 2003) ===")
for m_lbl, m_col, q in [("Tmax > P85", "temperature_2m_max", 85), ("Tmin > P90", "temperature_2m_min", 90), ("Tmin > P85", "temperature_2m_min", 85)]:
    r_dom = fit_and_project("2026-10-31", [m_col], "age_80p_dom", max_lag=7, q_pct=q)
    r_eess = fit_and_project("2026-10-31", [m_col], "age_80p_eess", max_lag=7, q_pct=q)
    cd, ce = r_dom["cum"][m_col], r_eess["cum"][m_col]
    diff = cd["beta_cum"] - ce["beta_cum"]
    se_diff = math.sqrt(cd["se_cum"]**2 + ce["se_cum"]**2)
    z_diff = diff / se_diff
    p_diff = math.erfc(abs(z_diff) / math.sqrt(2.0))
    ror = math.exp(diff)
    ror_ci = [round(math.exp(diff - 1.96*se_diff), 4), round(math.exp(diff + 1.96*se_diff), 4)]
    out_summary["formal_dom_vs_eess_tests"][m_lbl] = {
        "dom_rr": cd["rr"], "dom_ci": cd["ci95"], "dom_p": cd["p"],
        "eess_rr": ce["rr"], "eess_ci": ce["ci95"], "eess_p": ce["p"],
        "ratio_of_rr": round(ror, 4), "ror_ci95": ror_ci, "z_diff": round(z_diff, 3), "p_interaction": round(p_diff, 4),
    }
    print(f"  {m_lbl:12s} | Dom RR={cd['rr']} {cd['ci95']} (p={cd['p']}) vs EESS RR={ce['rr']} {ce['ci95']} (p={ce['p']}) => ROR={ror:.4f} {ror_ci}, z={z_diff:.2f}, p_diff={p_diff:.4f}")

(S / "apunte3_v2_review_tests.json").write_text(json.dumps(out_summary, ensure_ascii=False, indent=2), encoding="utf-8")
print("\n[OK] Saved apunte3_v2_review_tests.json")
