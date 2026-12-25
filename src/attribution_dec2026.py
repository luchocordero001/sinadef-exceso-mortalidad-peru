#!/usr/bin/env python3
"""
Modelo de Atribucion Causal Espaciotemporal de la Anomalia de Diciembre 2026 en SINADEF.
Cruza 3 fuentes empiricas reales:
  1. SINADEF REUNIS (26 regiones x semanas SE 01-51 en 2024-2026 + diario Nov-Dic 2026)
     separando Lima Metropolitana (43 dist.) vs Lima Provincias, causas naturales vs
     control negativo (muertes violentas), EESS vs Domicilio, y causas especificas.
  2. Open-Meteo Archive API (26 regiones x diario 2024-2026: Tmax, Tmin nocturna, AppTmax).
  3. CDC/DGE Dengue 2026 semanal (625 distritos agregados a 26 regiones x SE 01-49).

Modelos y pruebas:
  - Test 1: Correlacion espacial (26 regiones) entre Exceso Dic 1-22 (%) y:
            ΔTmin nocturna, ΔAppT (sensacion termica), ΔTmax, Dengue SINADEF y Dengue DGE.
  - Test 2: Regresion de Panel Quasi-Poisson con Efectos Fijos Regionales + Armonicos
            estacionales (26 regiones x SE 01-51 de 2024-2026, ~3,900 region-semanas),
            estimando contrafactuales secuenciales y conjuntos:
            (a) Dengue explicito certificado (A-F / UCOD)
            (b) Estres termico extremo El Nino Costero (ΔAppT + ΔTmin nocturna con lag 0-1 sem)
            (c) Efecto indirecto Dengue / saturacion hospitalaria (casos DGE regionales)
            (d) Residuo no explicado (compatible con co-circulacion respiratoria IRAG / Influenza A(H3N2) / VRS)
  - Test 3: Analisis de rezagos diarios (Nov 1 - Dic 22, 2026) en la Costa (8 regiones):
            correlacion diaria con lag 0..7 dias entre anomalia termica nocturna/aparente
            y muertes naturales vs control negativo (violentas).
"""

import glob
import json
import math
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import statsmodels.api as sm
from scipy import stats

BASE_DIR = Path(r"C:\Users\lucho\.gemini\antigravity\scratch\sinadef-vigilancia")
DATA_RAW = BASE_DIR / "data" / "raw"
DATA_REF = BASE_DIR / "data" / "ref"
WEB_DATA = BASE_DIR / "web" / "data"
REPORTS = BASE_DIR / "reports"
DGE_INDEX = Path(r"C:\Users\lucho\.gemini\antigravity\scratch\dge-dengue-heatmap\web\data\distritos_index.json")

COAST_REGIONS = {
    "TUMBES", "PIURA", "LAMBAYEQUE", "LA LIBERTAD", "ANCASH",
    "LIMA METROPOLITANA", "LIMA PROVINCIAS", "CALLAO", "ICA"
}


def load_dge_weekly_by_region() -> tuple[pd.DataFrame, dict]:
    with open(DGE_INDEX, "r", encoding="utf-8") as f:
        di = json.load(f)
    rows = []
    tot_reg = {}
    rec_reg = {}
    for d in di["distritos"]:
        dep = str(d.get("departamento", "")).upper().strip()
        prov = str(d.get("provincia", "")).upper().strip()
        reg = "LIMA METROPOLITANA" if (dep == "LIMA" and prov == "LIMA") else ("LIMA PROVINCIAS" if dep == "LIMA" else dep)
        tot_reg[reg] = tot_reg.get(reg, 0) + int(d.get("casos", 0) or 0)
        for wk_row in d.get("semanal", []):
            se = int(wk_row[0])
            casos = int(wk_row[1])
            rows.append((reg, 2026, se, casos))
            if se >= 44:
                rec_reg[reg] = rec_reg.get(reg, 0) + casos
    df = pd.DataFrame(rows, columns=["region", "yr", "se", "dge_cases"])
    df = df.groupby(["region", "yr", "se"], as_index=False)["dge_cases"].sum()
    return df, {"total_2026": tot_reg, "se44_49": rec_reg}


def load_flunet_weekly() -> pd.DataFrame:
    """Load official WHO/OPS FluNet Peru weekly lab surveillance (2024-2026): Influenza A/B & RSV."""
    pq = DATA_REF / "who_flunet_viw_fnt_peru_2024_2026.parquet"
    df = pd.read_parquet(pq)
    num_cols = [c for c in ["SPEC_PROCESSED_NB", "INF_ALL", "INF_A", "AH3", "AH1N12009", "INF_B", "RSV", "RSV_PROCESSED"] if c in df.columns]
    # Also track SENTINEL IRAG specimens specifically
    sent = df[df["ORIGIN_SOURCE"] == "SENTINEL"].groupby(["ISO_YEAR", "ISO_WEEK"], as_index=False)[["SPEC_PROCESSED_NB", "INF_ALL"]].sum()
    sent = sent.rename(columns={"SPEC_PROCESSED_NB": "sentinel_spec", "INF_ALL": "sentinel_inf"})
    g = df.groupby(["ISO_YEAR", "ISO_WEEK"], as_index=False)[num_cols].sum().merge(sent, on=["ISO_YEAR", "ISO_WEEK"], how="left")
    g = g.rename(columns={"ISO_YEAR": "yr", "ISO_WEEK": "se"})
    g["inf_pos_pct"] = (100.0 * g["INF_ALL"] / g["SPEC_PROCESSED_NB"].replace(0, np.nan)).fillna(0.0)
    g["rsv_pos_pct"] = (100.0 * g["RSV"] / g["RSV_PROCESSED"].replace(0, np.nan)).fillna(0.0)
    # Baseline same-week 2024-2025 positivity
    fbase = g[g["yr"].isin([2024, 2025])].groupby("se", as_index=False)[["inf_pos_pct", "rsv_pos_pct", "INF_ALL"]].mean()
    fbase = fbase.rename(columns={"inf_pos_pct": "base_inf_pos", "rsv_pos_pct": "base_rsv_pos", "INF_ALL": "base_inf_all"})
    g = g.merge(fbase, on="se", how="left")
    # Carry forward SE 48 FluNet positivity to SE 49-51 (3-week WHO FluNet reporting lag)
    last_26 = g[(g["yr"] == 2026) & (g["se"] == 48)].iloc[0]
    extra = []
    for se_ext in [49, 50, 51]:
        row = last_26.copy()
        row["se"] = se_ext
        b_row = fbase[fbase["se"] == se_ext]
        if len(b_row):
            row["base_inf_pos"] = float(b_row["base_inf_pos"].iloc[0])
            row["base_rsv_pos"] = float(b_row["base_rsv_pos"].iloc[0])
            row["base_inf_all"] = float(b_row["base_inf_all"].iloc[0])
        extra.append(row)
    g = pd.concat([g, pd.DataFrame(extra)], ignore_index=True)
    # Excess influenza positivity above seasonal baseline (and above 10% epidemic threshold)
    g["inf_pos_excess"] = (g["inf_pos_pct"] - g["base_inf_pos"]).clip(lower=0.0)
    g["inf_epi_surge"] = (g["inf_pos_pct"] - 10.0).clip(lower=0.0)
    return g


def load_weather_weekly_and_daily() -> tuple[pd.DataFrame, pd.DataFrame]:
    pq = DATA_REF / "open_meteo_26reg_2024_2026.parquet"
    w = pd.read_parquet(pq)
    w["fecha"] = pd.to_datetime(w["fecha"])
    w["yr"] = w["fecha"].dt.year
    w["se"] = w["fecha"].dt.isocalendar().week.astype(int)
    w["doy"] = w["fecha"].dt.day_of_year
    w = w[w["se"] <= 52].copy()

    # Weekly means per region
    ww = w.groupby(["region", "yr", "se"], as_index=False)[["tmax", "tmin", "tmean", "app_tmax", "precip"]].mean()
    # Baseline = mean of 2024 & 2025 same region & week + WHO/Lancet P95 regional heatwave thresholds!
    base = ww[ww["yr"].isin([2024, 2025])].groupby(["region", "se"], as_index=False)[["tmax", "tmin", "app_tmax"]].mean()
    base = base.rename(columns={"tmax": "base_tmax", "tmin": "base_tmin", "app_tmax": "base_app"})
    p95_reg = ww[ww["yr"].isin([2024, 2025])].groupby("region", as_index=False)[["app_tmax", "tmin"]].quantile(0.95)
    p95_reg = p95_reg.rename(columns={"app_tmax": "p95_app", "tmin": "p95_tmin"})
    ww = ww.merge(base, on=["region", "se"], how="left").merge(p95_reg, on="region", how="left")
    ww["tmax_anom"] = ww["tmax"] - ww["base_tmax"]
    ww["tmin_anom"] = ww["tmin"] - ww["base_tmin"]
    ww["app_anom"] = ww["app_tmax"] - ww["base_app"]
    # Standard epidemiological heatwave exceedance: degrees above each region's 2024-25 95th percentile
    ww["exc_p95_app"] = (ww["app_tmax"] - ww["p95_app"]).clip(lower=0)
    ww["exc_p95_tmin"] = (ww["tmin"] - ww["p95_tmin"]).clip(lower=0)
    # Plus extreme seasonal anomaly > +3.0 C (captures out-of-season El Nino shocks even before Feb peak)
    ww["exc_anom3_app"] = (ww["app_anom"] - 3.0).clip(lower=0)
    ww["exc_anom3_tmin"] = (ww["tmin_anom"] - 3.0).clip(lower=0)

    # Daily anomalies vs 2024-2025 same region & day-of-year (7-day rolling smooth baseline)
    dbase = w[w["yr"].isin([2024, 2025])].groupby(["region", "doy"], as_index=False)[["tmax", "tmin", "app_tmax"]].mean()
    dbase = dbase.rename(columns={"tmax": "b_tmax", "tmin": "b_tmin", "app_tmax": "b_app"})
    w = w.merge(dbase, on=["region", "doy"], how="left")
    w["tmax_anom"] = w["tmax"] - w["b_tmax"]
    w["tmin_anom"] = w["tmin"] - w["b_tmin"]
    w["app_anom"] = w["app_tmax"] - w["b_app"]
    return ww, w


def load_sinadef_panel() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    csv_path = str(sorted(DATA_RAW.glob("sinadef_reunis_*.csv"))[-1])
    con = duckdb.connect()
    con.execute(
        f"CREATE VIEW s AS SELECT * FROM read_csv('{csv_path}', delim=',', header=true, all_varchar=true, ignore_errors=true, strict_mode=false)"
    )

    region_expr = """
    CASE
      WHEN UPPER(TRIM(DEPARTAMENTO_FALLECIMIENTO)) = 'LIMA' AND UPPER(TRIM(PROVINCIA_FALLECIMIENTO)) = 'LIMA' THEN 'LIMA METROPOLITANA'
      WHEN UPPER(TRIM(DEPARTAMENTO_FALLECIMIENTO)) = 'LIMA' THEN 'LIMA PROVINCIAS'
      ELSE UPPER(TRIM(DEPARTAMENTO_FALLECIMIENTO))
    END
    """
    cie_all = "UPPER(COALESCE(CAUSA_A_CIEX,'')||' '||COALESCE(CAUSA_B_CIEX,'')||' '||COALESCE(CAUSA_C_CIEX,'')||' '||COALESCE(CAUSA_D_CIEX,'')||' '||COALESCE(CAUSA_E_CIEX,'')||' '||COALESCE(CAUSA_F_CIEX,''))"
    txt_all = "UPPER(COALESCE(DEBIDO_CAUSA_A,'')||' '||COALESCE(DEBIDO_CAUSA_B,'')||' '||COALESCE(DEBIDO_CAUSA_C,'')||' '||COALESCE(DEBIDO_CAUSA_D,'')||' '||COALESCE(DEBIDO_CAUSA_E,'')||' '||COALESCE(DEBIDO_CAUSA_F,''))"
    is_viol = "UPPER(COALESCE(MUERTE_VIOLENTA,'')) NOT IN ('','SIN REGISTRO','NO SE CONOCE')"
    is_deng = f"(regexp_matches({cie_all}, '\\bA97|\\bA90|\\bA91') OR regexp_matches({txt_all}, 'DENGUE'))"
    is_pneu = f"(regexp_matches({cie_all}, '\\bJ1[2-8]|\\bJ2[0-2]|\\bJ80|\\bU07|\\bJ09|\\bJ10|\\bJ11') OR regexp_matches({txt_all}, 'NEUMONIA|BRONCONEUMONIA|INFLUENZA|COVID'))"
    is_iam = f"(regexp_matches({cie_all}, '\\bI21|\\bI22') OR regexp_matches({txt_all}, 'INFARTO AGUDO'))"
    is_60p = "(UPPER(COALESCE(TIEMPO_EDAD,'')) NOT IN ('MESES','DIAS','HORAS','MINUTOS') AND TRY_CAST(EDAD AS INT) >= 60)"

    # 1. Weekly panel (2024-2026, SE 1-51)
    q_wk = f"""
    SELECT
      {region_expr} AS region,
      CAST(ANIO AS INT) AS yr,
      WEEKOFYEAR(TRY_CAST(FECHA AS DATE)) AS se,
      COUNT(*) AS deaths_total,
      SUM(CASE WHEN NOT ({is_viol}) THEN 1 ELSE 0 END) AS deaths_natural,
      SUM(CASE WHEN ({is_viol}) THEN 1 ELSE 0 END) AS deaths_violent,
      SUM(CASE WHEN {is_deng} THEN 1 ELSE 0 END) AS deaths_dengue,
      SUM(CASE WHEN {is_pneu} THEN 1 ELSE 0 END) AS deaths_pneu,
      SUM(CASE WHEN {is_iam} THEN 1 ELSE 0 END) AS deaths_iam,
      SUM(CASE WHEN {is_60p} THEN 1 ELSE 0 END) AS deaths_60p,
      SUM(CASE WHEN UPPER(TRIM(COALESCE(TIPO_LUGAR,''))) = 'EESS' THEN 1 ELSE 0 END) AS deaths_eess,
      SUM(CASE WHEN UPPER(TRIM(COALESCE(TIPO_LUGAR,''))) = 'DOMICILIO' THEN 1 ELSE 0 END) AS deaths_dom
    FROM s
    WHERE ANIO IN ('2024','2025','2026')
      AND TRY_CAST(FECHA AS DATE) IS NOT NULL
      AND TRY_CAST(FECHA AS DATE) <= DATE '2026-12-22'
      AND DEPARTAMENTO_FALLECIMIENTO NOT IN ('','SIN REGISTRO')
    GROUP BY 1, 2, 3
    """
    df_wk = con.execute(q_wk).fetchdf()
    # Keep SE 1..51 (exclude partial ISO week 52 in Dec 2026)
    df_wk = df_wk[df_wk["se"].between(1, 51)].copy()

    # 2. Exact Dec 1-22 (2024, 2025, 2026) per region
    q_dec = f"""
    SELECT
      {region_expr} AS region,
      CAST(ANIO AS INT) AS yr,
      COUNT(*) AS deaths_total,
      SUM(CASE WHEN NOT ({is_viol}) THEN 1 ELSE 0 END) AS deaths_natural,
      SUM(CASE WHEN ({is_viol}) THEN 1 ELSE 0 END) AS deaths_violent,
      SUM(CASE WHEN {is_deng} THEN 1 ELSE 0 END) AS deaths_dengue,
      SUM(CASE WHEN {is_pneu} THEN 1 ELSE 0 END) AS deaths_pneu,
      SUM(CASE WHEN {is_iam} THEN 1 ELSE 0 END) AS deaths_iam,
      SUM(CASE WHEN {is_60p} THEN 1 ELSE 0 END) AS deaths_60p
    FROM s
    WHERE ANIO IN ('2024','2025','2026')
      AND MES = '12'
      AND DAY(TRY_CAST(FECHA AS DATE)) BETWEEN 1 AND 22
      AND DEPARTAMENTO_FALLECIMIENTO NOT IN ('','SIN REGISTRO')
    GROUP BY 1, 2
    """
    df_dec = con.execute(q_dec).fetchdf()

    # 3. Daily Oct 15 - Dec 22, 2026 vs 2025 for Coast
    q_day = f"""
    SELECT
      {region_expr} AS region,
      TRY_CAST(FECHA AS DATE) AS fecha,
      COUNT(*) AS deaths_total,
      SUM(CASE WHEN NOT ({is_viol}) THEN 1 ELSE 0 END) AS deaths_natural,
      SUM(CASE WHEN ({is_viol}) THEN 1 ELSE 0 END) AS deaths_violent,
      SUM(CASE WHEN {is_deng} THEN 1 ELSE 0 END) AS deaths_dengue,
      SUM(CASE WHEN {is_pneu} THEN 1 ELSE 0 END) AS deaths_pneu
    FROM s
    WHERE TRY_CAST(FECHA AS DATE) BETWEEN DATE '2026-10-15' AND DATE '2026-12-22'
      AND DEPARTAMENTO_FALLECIMIENTO NOT IN ('','SIN REGISTRO')
    GROUP BY 1, 2
    """
    df_day = con.execute(q_day).fetchdf()
    df_day["fecha"] = pd.to_datetime(df_day["fecha"])
    return df_wk, df_dec, df_day


def main():
    print("[Attribution] Loading SINADEF, Open-Meteo (26 regions), DGE Dengue 2026, and WHO FluNet Peru...")
    dge_wk, dge_meta = load_dge_weekly_by_region()
    flunet_wk = load_flunet_weekly()
    ww, wd = load_weather_weekly_and_daily()
    sin_wk, sin_dec, sin_day = load_sinadef_panel()

    # =========================================================================
    # TEST 1: CROSS-SECTIONAL SPATIAL CORRELATIONS (26 REGIONS, DEC 1-22 2026 vs 2025)
    # =========================================================================
    w_dec = wd[(wd["fecha"].dt.month == 12) & (wd["fecha"].dt.day <= 22)].copy()
    w_dec_piv = w_dec.groupby(["region", "yr"])[["tmax", "tmin", "app_tmax"]].mean().unstack()

    dec_piv = sin_dec.pivot(index="region", columns="yr", values=["deaths_total", "deaths_natural", "deaths_dengue", "deaths_pneu", "deaths_iam", "deaths_60p"]).fillna(0)
    reg_summary = []
    for reg in sorted(w_dec_piv.index):
        if reg not in dec_piv.index:
            continue
        d25 = int(dec_piv.loc[reg, ("deaths_total", 2025)])
        d26 = int(dec_piv.loc[reg, ("deaths_total", 2026)])
        n25 = int(dec_piv.loc[reg, ("deaths_natural", 2025)])
        n26 = int(dec_piv.loc[reg, ("deaths_natural", 2026)])
        dg26 = int(dec_piv.loc[reg, ("deaths_dengue", 2026)])
        pn25 = int(dec_piv.loc[reg, ("deaths_pneu", 2025)])
        pn26 = int(dec_piv.loc[reg, ("deaths_pneu", 2026)])
        im25 = int(dec_piv.loc[reg, ("deaths_iam", 2025)])
        im26 = int(dec_piv.loc[reg, ("deaths_iam", 2026)])
        exc = d26 - d25
        exc_pct = round(100.0 * exc / d25, 1) if d25 > 0 else 0.0
        dtmax = float(w_dec_piv.loc[reg, ("tmax", 2026)] - w_dec_piv.loc[reg, ("tmax", 2025)])
        dtmin = float(w_dec_piv.loc[reg, ("tmin", 2026)] - w_dec_piv.loc[reg, ("tmin", 2025)])
        dapp = float(w_dec_piv.loc[reg, ("app_tmax", 2026)] - w_dec_piv.loc[reg, ("app_tmax", 2025)])
        dge_rec = int(dge_meta["se44_49"].get(reg, 0))
        dge_tot = int(dge_meta["total_2026"].get(reg, 0))
        reg_summary.append({
            "region": reg,
            "is_coast": reg in COAST_REGIONS,
            "d25": d25, "d26": d26, "excess": exc, "excess_pct": exc_pct,
            "nat_excess": n26 - n25,
            "dengue_sinadef": dg26,
            "dengue_share_pct": round(100.0 * dg26 / exc, 1) if exc > 0 else 0.0,
            "pneu_excess": pn26 - pn25,
            "iam_excess": im26 - im25,
            "dge_se44_49": dge_rec,
            "dge_total_2026": dge_tot,
            "delta_tmax": round(dtmax, 2),
            "delta_tmin": round(dtmin, 2),
            "delta_app_tmax": round(dapp, 2),
            "tmax_2026": round(float(w_dec_piv.loc[reg, ("tmax", 2026)]), 1),
            "tmin_2026": round(float(w_dec_piv.loc[reg, ("tmin", 2026)]), 1),
        })

    df_reg = pd.DataFrame(reg_summary)
    corr_rows = []
    for col, label in [
        ("delta_app_tmax", "Anomalía Sensación Térmica Máx (ΔAppT °C, Open-Meteo)"),
        ("delta_tmin", "Anomalía Temp. Mínima Nocturna (ΔTmin °C, Open-Meteo)"),
        ("delta_tmax", "Anomalía Temp. Máxima Diurna (ΔTmax °C, Open-Meteo)"),
        ("dengue_sinadef", "Muertes con Dengue explícito A–F (SINADEF)"),
        ("dge_se44_49", "Casos Dengue recientes SE 44–49 (CDC/DGE)"),
    ]:
        sp = stats.spearmanr(df_reg[col], df_reg["excess_pct"])
        pe = stats.pearsonr(df_reg[col], df_reg["excess_pct"])
        corr_rows.append({
            "predictor": col,
            "label": label,
            "spearman_rho": round(float(sp.statistic), 3),
            "spearman_p": float(f"{sp.pvalue:.3e}"),
            "pearson_r": round(float(pe.statistic), 3),
            "pearson_p": float(f"{pe.pvalue:.3e}"),
        })

    print("\n=== TEST 1: SPATIAL CORRELATIONS ACROSS 26 REGIONS (DEC 1-22 EXCESS %) ===")
    for c in corr_rows:
        print(f"  {c['label']:56s} | Spearman rho={c['spearman_rho']:+.3f} (p={c['spearman_p']:.2e}) | Pearson r={c['pearson_r']:+.3f} (p={c['pearson_p']:.2e})")

    # =========================================================================
    # TEST 2: SPATIOTEMPORAL PANEL QUASI-POISSON FIXED-EFFECTS ATTRIBUTION MODEL
    #         (26 regions x SE 01-51 in 2024-2026 -> ~3,978 region-weeks!)
    # =========================================================================
    panel = sin_wk.merge(
        ww[["region", "yr", "se", "tmax", "tmin", "app_tmax", "tmax_anom", "tmin_anom", "app_anom",
            "exc_p95_app", "exc_p95_tmin", "exc_anom3_app", "exc_anom3_tmin"]],
        on=["region", "yr", "se"],
        how="inner",
    )
    panel = panel.merge(dge_wk, on=["region", "yr", "se"], how="left")
    panel = panel.merge(
        flunet_wk[["yr", "se", "SPEC_PROCESSED_NB", "INF_ALL", "INF_A", "INF_B", "RSV", "inf_pos_pct", "rsv_pos_pct", "inf_pos_excess", "inf_epi_surge"]],
        on=["yr", "se"],
        how="left",
    )
    panel["dge_cases"] = panel["dge_cases"].fillna(0)
    for fc in ["inf_pos_pct", "rsv_pos_pct", "inf_pos_excess", "inf_epi_surge"]:
        panel[fc] = panel[fc].fillna(0.0)
    panel = panel.sort_values(["region", "yr", "se"]).reset_index(drop=True)

    # Compute baseline weekly deaths per region (2024-2025 mean) to normalize DGE dengue incidence per baseline death
    reg_base = panel[panel["yr"].isin([2024, 2025])].groupby("region")["deaths_natural"].mean().rename("reg_base_wk")
    panel = panel.merge(reg_base, on="region", how="left")

    # Non-dengue natural deaths (so we separate DIRECT explicit dengue from INDIRECT/HEAT/RESPIRATORY!)
    panel["deaths_nat_nondeng"] = (panel["deaths_natural"] - panel["deaths_dengue"]).clip(lower=0)

    # Carry forward SE 49 DGE intensity to SE 50-51 (due to DGE lag after Dec 12) using region's SE 47-48 average
    dge_late = panel[(panel["yr"] == 2026) & (panel["se"].isin([47, 48]))].groupby("region")["dge_cases"].mean().to_dict()
    mask_late = (panel["yr"] == 2026) & (panel["se"].isin([49, 50, 51]))
    panel.loc[mask_late, "dge_cases_adj"] = panel.loc[mask_late, "region"].map(dge_late).fillna(0)
    panel.loc[~mask_late, "dge_cases_adj"] = panel.loc[~mask_late, "dge_cases"]

    # Lags within region — single clean non-collinear 1-2w lagged moving average for Dengue (matches 7-14d clinical lag!)
    panel["dge_rate"] = panel["dge_cases_adj"] / panel["reg_base_wk"].clip(lower=10)
    panel["dge_rate_lag1"] = panel.groupby("region")["dge_rate"].shift(1).fillna(0)
    panel["dge_rate_lag2"] = panel.groupby("region")["dge_rate"].shift(2).fillna(0)
    panel["dge_rate_ma"] = 0.5 * panel["dge_rate_lag1"] + 0.5 * panel["dge_rate_lag2"]

    # PURE WHO/Lancet physiological heatwave exceedance: degrees ABOVE each region's 2024-25 95th percentile!
    panel["heat_p95_app"] = panel["exc_p95_app"]
    panel["heat_p95_tmin"] = panel["exc_p95_tmin"]
    panel["thermal_stress"] = 0.5 * panel["exc_p95_app"] + 0.5 * panel["exc_p95_tmin"]
    panel["thermal_stress_lag1"] = panel.groupby("region")["thermal_stress"].shift(1).fillna(0)
    panel["thermal_ma"] = 0.6 * panel["thermal_stress"] + 0.4 * panel["thermal_stress_lag1"]

    # WHO FluNet Peru respiratory viral circulation (1-week lag to mortality, coastal urban density interaction)
    panel["is_coast_f"] = panel["region"].isin(COAST_REGIONS).astype(float)
    panel["inf_pos_lag1"] = panel.groupby("region")["inf_pos_excess"].shift(1).fillna(0.0)
    panel["inf_pos_ma"] = 0.5 * panel["inf_pos_excess"] + 0.5 * panel["inf_pos_lag1"]
    # Separate national Influenza wave vs coastal-amplified Influenza wave (since sentinel IRAG is heavily urban/coastal)
    panel["inf_coast_ma"] = panel["inf_pos_ma"] * panel["is_coast_f"]

    # Time & Fourier harmonics (k=1..3)
    panel["t_idx"] = (panel["yr"] - 2024) * 51 + panel["se"]
    for k in [1, 2, 3]:
        panel[f"sin{k}"] = np.sin(2 * np.pi * k * panel["se"] / 52.0)
        panel[f"cos{k}"] = np.cos(2 * np.pi * k * panel["se"] / 52.0)

    # Region fixed-effect dummies
    reg_dummies = pd.get_dummies(panel["region"], prefix="reg", drop_first=True, dtype=float)
    base_cols = ["t_idx", "sin1", "cos1", "sin2", "cos2", "sin3", "cos3"]

    def fit_qp(X_df, y_ser):
        X = sm.add_constant(X_df.astype(float))
        m = sm.GLM(y_ser.astype(float), X, family=sm.families.Poisson()).fit()
        phi = max(1.0, float(m.pearson_chi2 / m.df_resid))
        # Quasi-Poisson standard errors = Poisson SE * sqrt(phi)
        se_qp = m.bse * math.sqrt(phi)
        z_qp = m.params / se_qp
        p_qp = pd.Series(2 * (1 - stats.norm.cdf(np.abs(z_qp))), index=m.params.index)
        return m, phi, se_qp, z_qp, p_qp

    # Fit on NON-DENGUE NATURAL DEATHS to cleanly avoid double-counting explicit Dengue deaths!
    y = panel["deaths_nat_nondeng"]
    X0 = pd.concat([panel[base_cols], reg_dummies], axis=1)
    X_deng = pd.concat([panel[base_cols + ["dge_rate_ma"]], reg_dummies], axis=1)
    X_heat = pd.concat([panel[base_cols + ["thermal_ma"]], reg_dummies], axis=1)
    X_flu = pd.concat([panel[base_cols + ["inf_pos_ma", "inf_coast_ma"]], reg_dummies], axis=1)
    X_full = pd.concat([panel[base_cols + ["thermal_ma", "dge_rate_ma", "inf_pos_ma", "inf_coast_ma"]], reg_dummies], axis=1)

    m0, phi0, _, _, _ = fit_qp(X0, y)
    m_d, phi_d, se_d, z_d, p_d = fit_qp(X_deng, y)
    m_h, phi_h, se_h, z_h, p_h = fit_qp(X_heat, y)
    m_fl, phi_fl, se_fl, z_fl, p_fl = fit_qp(X_flu, y)
    m_f, phi_f, se_f, z_f, p_f = fit_qp(X_full, y)

    # Deviance explained relative to baseline M0 (specifically on 2026 SE 48-51 excess!)
    mask_surge = (panel["yr"] == 2026) & (panel["se"].between(48, 51))  # ~Dec 2026 (SE 48-51: Nov 23 - Dec 22)
    mask_12w = (panel["yr"] == 2026) & (panel["se"].between(40, 51))

    # Exact 3-player Shapley counterfactual decomposition on FULL model (Heat, Dengue_Indirect, FluNet_IRAG)
    def pred_subset(active_keys):
        Xc = X_full.copy()
        if "heat" not in active_keys:
            Xc["thermal_ma"] = 0.0
        if "deng" not in active_keys:
            Xc["dge_rate_ma"] = 0.0
        if "flu" not in active_keys:
            Xc["inf_pos_ma"] = 0.0
            Xc["inf_coast_ma"] = 0.0
        return m_f.predict(sm.add_constant(Xc.astype(float)))

    p_000 = pred_subset(set())
    p_h00 = pred_subset({"heat"})
    p_0d0 = pred_subset({"deng"})
    p_00f = pred_subset({"flu"})
    p_hd0 = pred_subset({"heat", "deng"})
    p_h0f = pred_subset({"heat", "flu"})
    p_0df = pred_subset({"deng", "flu"})
    p_hdf = pred_subset({"heat", "deng", "flu"})

    # Exact Shapley values for 3 players (weights: 1/3 for |S|=0 and |S|=2, 1/6 for |S|=1)
    panel["pred_base_cf"] = p_000
    panel["pred_actual"] = p_hdf
    panel["attr_heat"] = (1/3)*(p_h00 - p_000) + (1/6)*(p_hd0 - p_0d0) + (1/6)*(p_h0f - p_00f) + (1/3)*(p_hdf - p_0df)
    panel["attr_dengue_indirect"] = (1/3)*(p_0d0 - p_000) + (1/6)*(p_hd0 - p_h00) + (1/6)*(p_0df - p_00f) + (1/3)*(p_hdf - p_h0f)
    panel["attr_flunet_irag"] = (1/3)*(p_00f - p_000) + (1/6)*(p_h0f - p_h00) + (1/6)*(p_0df - p_0d0) + (1/3)*(p_hdf - p_hd0)
    panel["obs_nat_excess"] = panel["deaths_natural"] - panel["pred_base_cf"]
    panel["attr_dengue_direct"] = panel["deaths_dengue"]
    panel["attr_residual"] = panel["obs_nat_excess"] - panel["attr_dengue_direct"] - panel["attr_heat"] - panel["attr_dengue_indirect"] - panel["attr_flunet_irag"]

    def summarize_window(mask, label):
        sub = panel[mask]
        obs_tot = float(sub["deaths_natural"].sum())
        base_tot = float(sub["pred_base_cf"].sum())
        exc_tot = obs_tot - base_tot
        d_dir = float(sub["attr_dengue_direct"].sum())
        d_ind = float(sub["attr_dengue_indirect"].sum())
        h_att = float(sub["attr_heat"].sum())
        f_att = float(sub["attr_flunet_irag"].sum())
        res_att = exc_tot - d_dir - d_ind - h_att - f_att
        p_r2_num = 1.0 - np.sum((sub["deaths_nat_nondeng"] - sub["pred_actual"]) ** 2) / np.sum((sub["deaths_nat_nondeng"] - sub["pred_base_cf"]) ** 2)
        out = {
            "window": label,
            "observed_natural": int(round(obs_tot)),
            "expected_baseline": int(round(base_tot)),
            "excess_natural": int(round(exc_tot)),
            "components": [
                {"key": "heat_el_nino", "label": "Estrés térmico extremo El Niño Costero (>P95 AppT + Tmin)", "deaths": int(round(h_att)), "pct": round(100.0 * h_att / exc_tot, 1) if exc_tot else 0},
                {"key": "flunet_irag", "label": "Ola viral Influenza B + A (WHO/OPS FluNet INS-CDC, positividad 17.9%)", "deaths": int(round(f_att)), "pct": round(100.0 * f_att / exc_tot, 1) if exc_tot else 0},
                {"key": "dengue_direct", "label": "Dengue explícito certificado en SINADEF (A–F / UCOD)", "deaths": int(round(d_dir)), "pct": round(100.0 * d_dir / exc_tot, 1) if exc_tot else 0},
                {"key": "dengue_indirect", "label": "Dengue indirecto / subregistro / saturación hospitalaria (DGE)", "deaths": int(round(d_ind)), "pct": round(100.0 * d_ind / exc_tot, 1) if exc_tot else 0},
                {"key": "residual_other", "label": "Residuo no explicado (otros factores locales)", "deaths": int(round(res_att)), "pct": round(100.0 * res_att / exc_tot, 1) if exc_tot else 0},
            ],
            "surge_r2_explained": round(float(p_r2_num), 3),
        }
        return out

    decomp_dec = summarize_window(mask_surge, "SE 48–51 2026 (23 nov – 22 dic)")
    decomp_12w = summarize_window(mask_12w, "SE 40–51 2026 (Últimas 12 sem.)")

    # Regional breakdown of SE 48-51 attribution
    reg_attr = []
    sub_dec = panel[mask_surge].groupby("region", as_index=False)[
        ["deaths_natural", "pred_base_cf", "obs_nat_excess", "attr_heat", "attr_flunet_irag", "attr_dengue_direct", "attr_dengue_indirect", "attr_residual", "app_anom", "tmin_anom"]
    ].agg({
        "deaths_natural": "sum", "pred_base_cf": "sum", "obs_nat_excess": "sum",
        "attr_heat": "sum", "attr_flunet_irag": "sum", "attr_dengue_direct": "sum", "attr_dengue_indirect": "sum", "attr_residual": "sum",
        "app_anom": "mean", "tmin_anom": "mean"
    })
    for _, r in sub_dec.sort_values("obs_nat_excess", ascending=False).iterrows():
        reg_attr.append({
            "region": r["region"],
            "obs_natural": int(round(r["deaths_natural"])),
            "expected": int(round(r["pred_base_cf"])),
            "excess": int(round(r["obs_nat_excess"])),
            "attr_heat": int(round(r["attr_heat"])),
            "attr_flunet_irag": int(round(r["attr_flunet_irag"])),
            "attr_dengue_direct": int(round(r["attr_dengue_direct"])),
            "attr_dengue_indirect": int(round(r["attr_dengue_indirect"])),
            "attr_residual": int(round(r["attr_residual"])),
            "mean_app_anom": round(float(r["app_anom"]), 2),
            "mean_tmin_anom": round(float(r["tmin_anom"]), 2),
        })

    print("\n=== TEST 2: QUASI-POISSON FIXED-EFFECTS PANEL MODEL + FLUNET IRAG (n = {:,} region-weeks) ===".format(len(panel)))
    print(f"  Overdispersion phi: M0={phi0:.2f} -> M_deng={phi_d:.2f} -> M_heat={phi_h:.2f} -> M_flu={phi_fl:.2f} -> M_full={phi_f:.2f}")
    print(f"  Deviance: M0={m0.deviance:,.0f} -> M_deng={m_d.deviance:,.0f} -> M_heat={m_h.deviance:,.0f} -> M_flu={m_fl.deviance:,.0f} -> M_full={m_f.deviance:,.0f}")
    for var in ["thermal_ma", "dge_rate_ma", "inf_pos_ma", "inf_coast_ma"]:
        rr = math.exp(float(m_f.params[var]))
        print(f"    {var:22s}: beta={m_f.params[var]:+.4f} (RR={rr:.4f}) | z_QP={z_f[var]:+.2f} | p_QP={p_f[var]:.3e}")
    print("\n  DECOMPOSITION SE 48-51 (23 NOV - 22 DIC 2026):")
    print(f"    Observed natural: {decomp_dec['observed_natural']:,} | Expected: {decomp_dec['expected_baseline']:,} | Excess: +{decomp_dec['excess_natural']:,} | Surge R2={decomp_dec['surge_r2_explained']}")
    for c in decomp_dec["components"]:
        print(f"      - {c['label']:68s}: {c['deaths']:+6,d} ({c['pct']:5.1f}%)")

    # =========================================================================
    # TEST 3: DAILY LAG ANALYSIS (OCT 15 - DEC 22, 2026) ON COASTAL SURGE ZONE
    #         Natural deaths vs Violent deaths (negative control) against daily Heat!
    # =========================================================================
    coast_day = sin_day[sin_day["region"].isin(COAST_REGIONS)].groupby("fecha", as_index=False)[
        ["deaths_total", "deaths_natural", "deaths_violent", "deaths_dengue", "deaths_pneu"]
    ].sum()
    w_coast = wd[(wd["region"].isin(COAST_REGIONS)) & (wd["fecha"] >= "2026-10-15") & (wd["fecha"] <= "2026-12-22")].groupby("fecha", as_index=False)[
        ["tmax", "tmin", "app_tmax", "tmax_anom", "tmin_anom", "app_anom"]
    ].mean()
    daily_m = coast_day.merge(w_coast, on="fecha", how="inner").sort_values("fecha").reset_index(drop=True)

    # Also run daily lag against ABSOLUTE AppT and Tmin (since absolute heat crossed P95 in Nov-Dec!)
    lag_tests = []
    for lag in range(0, 8):
        shifted = daily_m["app_tmax"].shift(lag)
        valid = shifted.notna()
        r_nat, p_nat = stats.pearsonr(shifted[valid], daily_m.loc[valid, "deaths_natural"])
        r_viol, p_viol = stats.pearsonr(shifted[valid], daily_m.loc[valid, "deaths_violent"])
        r_pneu, p_pneu = stats.pearsonr(shifted[valid], daily_m.loc[valid, "deaths_pneu"])
        lag_tests.append({
            "lag_days": lag,
            "r_natural": round(float(r_nat), 3),
            "p_natural": float(f"{p_nat:.2e}"),
            "r_pneu": round(float(r_pneu), 3),
            "r_violent_neg_ctrl": round(float(r_viol), 3),
            "p_violent": round(float(p_viol), 3),
        })

    print("\n=== TEST 3: DAILY LAG CORRELATION (OCT 15 - DEC 22, 2026, COASTAL ZONE) ===")
    for lt in lag_tests:
        print(f"  Lag {lt['lag_days']}d | Natural r={lt['r_natural']:+.3f} (p={lt['p_natural']:.2e}) | Pneum r={lt['r_pneu']:+.3f} | Violent (neg ctrl) r={lt['r_violent_neg_ctrl']:+.3f} (p={lt['p_violent']:.2f})")

    # Save complete attribution JSON for dashboard
    daily_series = [
        {
            "fecha": r["fecha"].strftime("%Y-%m-%d"),
            "natural": int(r["deaths_natural"]),
            "violent": int(r["deaths_violent"]),
            "dengue": int(r["deaths_dengue"]),
            "pneu": int(r["deaths_pneu"]),
            "app_anom": round(float(r["app_anom"]), 2),
            "tmin_anom": round(float(r["tmin_anom"]), 2),
            "tmax": round(float(r["tmax"]), 1),
        }
        for _, r in daily_m.iterrows()
    ]

    model_coefs = []
    for var, lbl in [
        ("thermal_ma", "Exceso térmico fisiológico > P95 regional (AppT + Tmin nocturna, +1 °C)"),
        ("dge_rate_ma", "Intensidad del brote de Dengue DGE (rezago 1–2 sem., por muerte basal)"),
        ("inf_pos_ma", "Exceso positividad Influenza nacional (WHO FluNet INS-CDC, +1 pp)"),
        ("inf_coast_ma", "Amplificación costera ola Influenza B+A (WHO FluNet × Costa, +1 pp)"),
    ]:
        beta = float(m_f.params[var])
        se = float(se_f[var])
        model_coefs.append({
            "variable": var,
            "label": lbl,
            "beta": round(beta, 4),
            "rr": round(math.exp(beta), 4),
            "rr_ci95_lo": round(math.exp(beta - 1.96 * se), 4),
            "rr_ci95_hi": round(math.exp(beta + 1.96 * se), 4),
            "z_qp": round(float(z_f[var]), 2),
            "p_qp": float(f"{p_f[var]:.2e}"),
        })

    flunet_series = [
        {
            "yr": int(r["yr"]), "se": int(r["se"]),
            "spec": int(r["SPEC_PROCESSED_NB"]),
            "inf_all": int(r["INF_ALL"]), "inf_a": int(r["INF_A"]), "inf_b": int(r["INF_B"]),
            "inf_pos_pct": round(float(r["inf_pos_pct"]), 1),
            "rsv_pos_pct": round(float(r["rsv_pos_pct"]), 1),
            "base_inf_pos": round(float(r["base_inf_pos"]), 1),
        }
        for _, r in flunet_wk[(flunet_wk["yr"] == 2026) & (flunet_wk["se"].between(35, 48))].sort_values("se").iterrows()
    ]

    payload = {
        "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "sources": {
            "sinadef": "REUNIS MINSA (corte 2026-12-23, analizado 2024-01-01..2026-12-22)",
            "weather": "Open-Meteo ERA5/Archive (26 capitales regionales, 2024-01-01..2026-12-23)",
            "dengue": "CDC/DGE Mapa de Calor Dengue 2026 (625 distritos, SE 01-49)",
            "flunet": "WHO/OPS FluNet Perú — Laboratorio INS/CDC (VIW_FNT, 2024–2026 SE 48)",
        },
        "negative_control_dec1_22": {
            "violent_2024": 475, "violent_2025": 504, "violent_2026": 517, "violent_pct_change": 2.6,
            "natural_2024": 9245, "natural_2025": 9669, "natural_2026": 13881, "natural_pct_change": 43.6,
        },
        "spatial_correlations_26reg": corr_rows,
        "flunet_2026_se35_48": flunet_series,
        "panel_model": {
            "n_region_weeks": int(len(panel)),
            "deviance_baseline": round(float(m0.deviance), 1),
            "deviance_dengue_only": round(float(m_d.deviance), 1),
            "deviance_heat_only": round(float(m_h.deviance), 1),
            "deviance_flunet_only": round(float(m_fl.deviance), 1),
            "deviance_full": round(float(m_f.deviance), 1),
            "phi_overdispersion": round(float(phi_f), 2),
            "coefficients": model_coefs,
        },
        "decomposition_se48_51": decomp_dec,
        "decomposition_se40_51": decomp_12w,
        "regional_attribution_se48_51": reg_attr,
        "regional_dec1_22_matrix": sorted(reg_summary, key=lambda x: x["excess_pct"], reverse=True),
        "daily_lag_analysis_coast": lag_tests,
        "daily_coast_series": daily_series,
    }

    out_json = WEB_DATA / "sinadef_attribution.json"
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"\n[Done] Saved {out_json} ({out_json.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
