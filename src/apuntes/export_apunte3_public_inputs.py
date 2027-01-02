#!/usr/bin/env python3
"""
export_apunte3_public_inputs.py
Exporta los insumos diarios agregados y anonimizados necesarios para reproducir
integramente el Apunte e03 (v3) directamente desde el repositorio GitHub:
  - data/apuntes/lima_daily_2024_2026.csv
  - data/apuntes/costa_norte_daily_2024_2026.csv

Fuentes locales usadas en la generacion:
  1. SINADEF consolidado (data/processed/sinadef.duckdb)
  2. Open-Meteo Archive API ERA5-Seamless/IFS (2024-04-01..2026-12-30)
  3. WHO/OPS FluNet Peru semanal (data/ref/who_flunet_viw_fnt_peru_2024_2026.parquet)
  4. CDC/DGE Dengue 2026 semanal por distrito (distritos_index.json)
"""
from __future__ import annotations

import json
from pathlib import Path
import duckdb
import numpy as np
import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = REPO_ROOT / "data" / "processed" / "sinadef.duckdb"
FLUNET_PQ = REPO_ROOT / "data" / "ref" / "who_flunet_viw_fnt_peru_2024_2026.parquet"
DGE_INDEX = REPO_ROOT.parent / "dge-dengue-heatmap" / "web" / "data" / "distritos_index.json"
METEO_CANDIDATES = [
    REPO_ROOT / "data" / "ref" / "open_meteo_daily_2024_2026.json",
    Path(r"C:\Users\lucho\.gemini\antigravity\brain\85a12777-a382-46d7-a8c0-bd4316d60ebd\scratch\open_meteo_daily_2024_2026.json"),
]
OUT_DIR = REPO_ROOT / "data" / "apuntes"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def load_meteo() -> dict[str, pd.DataFrame]:
    mp = next((p for p in METEO_CANDIDATES if p.exists()), None)
    if mp is None:
        raise FileNotFoundError("open_meteo_daily_2024_2026.json not found")
    raw = json.loads(mp.read_text(encoding="utf-8"))
    out = {}
    for k, loc in raw["locations"].items():
        df = pd.DataFrame(loc["records"])
        df["date"] = pd.to_datetime(df["time"])
        out[k] = df.set_index("date").sort_index()
    return out


def load_flunet_weekly() -> pd.DataFrame:
    df = pd.read_parquet(FLUNET_PQ)
    g = df.groupby(["ISO_YEAR", "ISO_WEEK"], as_index=False)[
        ["SPEC_PROCESSED_NB", "INF_ALL", "INF_A", "INF_B", "RSV", "RSV_PROCESSED"]
    ].sum()
    g = g.rename(columns={"ISO_YEAR": "iso_year", "ISO_WEEK": "iso_week"})
    g["flunet_inf_pos_pct"] = (100.0 * g["INF_ALL"] / g["SPEC_PROCESSED_NB"].replace(0, np.nan)).fillna(0.0).round(3)
    g["flunet_rsv_pos_pct"] = (100.0 * g["RSV"] / g["RSV_PROCESSED"].replace(0, np.nan)).fillna(0.0).round(3)
    g["flunet_carried_fwd"] = 0
    # Mark SE 49-52 of 2026 explicitly as carried forward from SE 48 (WHO FluNet lag)
    last48 = g[(g["iso_year"] == 2026) & (g["iso_week"] == 48)].iloc[0]
    ext = []
    for se in [49, 50, 51, 52]:
        r = last48.copy()
        r["iso_week"] = se
        r["flunet_carried_fwd"] = 1
        ext.append(r)
    g = pd.concat([g, pd.DataFrame(ext)], ignore_index=True)
    return g[["iso_year", "iso_week", "SPEC_PROCESSED_NB", "INF_ALL", "INF_A", "INF_B", "flunet_inf_pos_pct", "flunet_rsv_pos_pct", "flunet_carried_fwd"]]


def load_dge_lima_2026() -> pd.DataFrame:
    di = json.loads(DGE_INDEX.read_text(encoding="utf-8"))
    by_se: dict[int, int] = {}
    for d in di["distritos"]:
        dep = str(d.get("departamento", "")).upper().strip()
        prov = str(d.get("provincia", "")).upper().strip()
        if (dep == "LIMA" and prov == "LIMA") or dep == "CALLAO":
            for wk in d.get("semanal", []):
                se, c = int(wk[0]), int(wk[1])
                by_se[se] = by_se.get(se, 0) + c
    rows = [{"iso_year": 2026, "iso_week": se, "dge_lima_cases_wk": cnt, "dge_carried_fwd": 0} for se, cnt in sorted(by_se.items())]
    # Carry forward SE 50 to SE 51-52 with explicit flag (DGE reporting lag)
    if 50 in by_se:
        for se in [51, 52]:
            rows.append({"iso_year": 2026, "iso_week": se, "dge_lima_cases_wk": by_se[50], "dge_carried_fwd": 1})
    return pd.DataFrame(rows)


def main() -> None:
    wdfs = load_meteo()
    flu = load_flunet_weekly()
    dge = load_dge_lima_2026()

    con = duckdb.connect(str(DB_PATH), read_only=True)
    q = """
    WITH base AS (
      SELECT fecha_defuncion AS date,
             CASE
               WHEN ubigeo_inei LIKE '1501%' THEN 'lima_metro'
               WHEN ubigeo_inei LIKE '2001%' THEN 'piura_prov'
               WHEN ubigeo_inei LIKE '1401%' THEN 'chiclayo_prov'
               WHEN ubigeo_inei LIKE '1301%' THEN 'trujillo_prov'
               ELSE 'other'
             END AS region,
             edad_anios,
             UPPER(TRIM(COALESCE(tipo_lugar, ''))) AS tipo_lugar,
             UPPER(TRIM(COALESCE(muerte_violenta, ''))) AS mv,
             UPPER(COALESCE(causa_a_cie10,'')||' '||COALESCE(causa_b_cie10,'')||' '||COALESCE(causa_c_cie10,'')) AS cie,
             UPPER(COALESCE(causa_a,'')) AS txt_a
      FROM sinadef_consolidado
      WHERE fecha_defuncion BETWEEN '2024-04-01' AND '2026-12-28'
        AND ubigeo_match_method <> 'FOREIGN'
        AND record_status <> 'DISAPPEARED'
    )
    SELECT region, date,
           COUNT(*) AS total,
           SUM(CASE WHEN mv IN ('', 'SIN REGISTRO', 'NO SE CONOCE') THEN 1 ELSE 0 END) AS natural_deaths,
           SUM(CASE WHEN mv NOT IN ('', 'SIN REGISTRO', 'NO SE CONOCE') THEN 1 ELSE 0 END) AS violent_deaths,
           SUM(CASE WHEN edad_anios >= 80 THEN 1 ELSE 0 END) AS age_80p,
           SUM(CASE WHEN edad_anios >= 60 AND edad_anios < 80 THEN 1 ELSE 0 END) AS age_60_79,
           SUM(CASE WHEN edad_anios >= 20 AND edad_anios < 60 THEN 1 ELSE 0 END) AS age_20_59,
           SUM(CASE WHEN edad_anios >= 80 AND tipo_lugar = 'DOMICILIO' THEN 1 ELSE 0 END) AS age_80p_dom,
           SUM(CASE WHEN edad_anios >= 80 AND tipo_lugar = 'EESS' THEN 1 ELSE 0 END) AS age_80p_eess,
           SUM(CASE WHEN regexp_matches(cie, '(^| )A9[017]') OR txt_a LIKE '%DENGUE%' THEN 1 ELSE 0 END) AS dengue_mention,
           SUM(CASE WHEN regexp_matches(cie, '(^| )J(09|1[0-8])') OR txt_a LIKE '%NEUMON%' OR txt_a LIKE '%INFLUENZA%' THEN 1 ELSE 0 END) AS pneu_mention
    FROM base
    WHERE region <> 'other'
    GROUP BY 1, 2
    ORDER BY 1, 2
    """
    mort = con.execute(q).df()
    con.close()
    mort["date"] = pd.to_datetime(mort["date"])

    idx = pd.date_range("2024-04-01", "2026-12-28", freq="D")

    # 1. Lima daily CSV
    lm = mort[mort["region"] == "lima_metro"].drop(columns=["region"]).set_index("date").reindex(idx, fill_value=0)
    lm.index.name = "date"
    lm = lm.reset_index()
    iso = lm["date"].dt.isocalendar()
    lm["iso_year"] = iso.year.astype(int)
    lm["iso_week"] = iso.week.astype(int)

    w_lm = wdfs["lima_la_molina"][["temperature_2m_max", "temperature_2m_min", "temperature_2m_mean", "apparent_temperature_max", "apparent_temperature_min"]].reindex(idx)
    w_lm.columns = ["tmax_lm", "tmin_lm", "tmean_lm", "appmax_lm", "appmin_lm"]
    w_lc = wdfs["lima_centro"][["temperature_2m_max", "temperature_2m_min", "apparent_temperature_max"]].reindex(idx)
    w_lc.columns = ["tmax_lc", "tmin_lc", "appmax_lc"]
    for col in w_lm.columns:
        lm[col] = w_lm[col].values.round(2)
    for col in w_lc.columns:
        lm[col] = w_lc[col].values.round(2)

    lm = lm.merge(flu, on=["iso_year", "iso_week"], how="left")
    lm = lm.merge(dge, on=["iso_year", "iso_week"], how="left")
    lm["date"] = lm["date"].dt.strftime("%Y-%m-%d")
    lima_csv = OUT_DIR / "lima_daily_2024_2026.csv"
    lm.to_csv(lima_csv, index=False)
    print(f"[OK] Wrote {lima_csv} ({len(lm)} rows, {lima_csv.stat().st_size:,} bytes)")

    # 2. Costa Norte daily CSV
    cn_parts = []
    for reg, wkey in [("piura_prov", "piura"), ("chiclayo_prov", "chiclayo"), ("trujillo_prov", "trujillo")]:
        sub = mort[mort["region"] == reg].drop(columns=["region"]).set_index("date").reindex(idx, fill_value=0)
        sub.index.name = "date"
        sub = sub.reset_index()
        sub.insert(0, "region", reg)
        w = wdfs[wkey][["temperature_2m_max", "temperature_2m_min", "temperature_2m_mean", "apparent_temperature_max"]].reindex(idx)
        sub["tmax"] = w["temperature_2m_max"].values.round(2)
        sub["tmin"] = w["temperature_2m_min"].values.round(2)
        sub["tmean"] = w["temperature_2m_mean"].values.round(2)
        sub["appmax"] = w["apparent_temperature_max"].values.round(2)
        sub["date"] = sub["date"].dt.strftime("%Y-%m-%d")
        cn_parts.append(sub)
    cn = pd.concat(cn_parts, ignore_index=True)
    cn_csv = OUT_DIR / "costa_norte_daily_2024_2026.csv"
    cn.to_csv(cn_csv, index=False)
    print(f"[OK] Wrote {cn_csv} ({len(cn)} rows, {cn_csv.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
