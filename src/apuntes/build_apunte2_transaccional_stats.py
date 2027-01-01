import json
import math
import duckdb
import numpy as np
import pandas as pd

SCRATCH = r"C:\Users\lucho\.gemini\antigravity\brain\85a12777-a382-46d7-a8c0-bd4316d60ebd\scratch"
DB_PATH = r"C:\Users\lucho\.gemini\antigravity\scratch\sinadef-vigilancia\data\processed\sinadef.duckdb"
SINADEF_DATA = r"C:\Users\lucho\.gemini\antigravity\scratch\sinadef-vigilancia\web\data"
DGE_DATA = r"C:\Users\lucho\.gemini\antigravity\scratch\dge-dengue-heatmap\web\data"
OUT_PATH = rf"{SCRATCH}\apunte2_transaccional_stats.json"

def r2(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 2)

def r3(x):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), 3)

con = duckdb.connect(DB_PATH, read_only=True)

# ---------------------------------------------------------------------------
# 1. Reporting Delay Distribution (Operational Incremental Inflows 2026-12-25..2026-12-31)
# ---------------------------------------------------------------------------
print("1. Computing reporting_delay_days distributions...")
def delay_summary_query(yr_cond):
    q = f"""
    WITH base AS (
        SELECT reporting_delay_days AS d,
               tipologia_pcm,
               ubigeo_inei,
               CASE
                 WHEN tipologia_pcm = 'A0' THEN 'A0_Lima_Callao'
                 WHEN tipologia_pcm IN ('A1','A2','A3.1','A3.2') THEN 'A1_A3_Ciudades_Intermedias'
                 WHEN tipologia_pcm = 'AB' THEN 'AB_Transicion'
                 WHEN tipologia_pcm IN ('B1','B2','B3') THEN 'B1_B3_Rural'
                 ELSE 'SIN_CLASIFICAR'
               END AS grp
        FROM sinadef_consolidado
        WHERE first_seen_date >= '2026-12-25'
          AND ubigeo_match_method <> 'FOREIGN'
          AND record_status <> 'DISAPPEARED'
          AND reporting_delay_days IS NOT NULL
          AND {yr_cond}
    )
    SELECT stratum, COUNT(*) AS n,
           ROUND(AVG(d), 2) AS mean_days,
           QUANTILE_CONT(d, 0.25) AS p25_days,
           MEDIAN(d) AS median_days,
           QUANTILE_CONT(d, 0.75) AS p75_days,
           QUANTILE_CONT(d, 0.90) AS p90_days,
           QUANTILE_CONT(d, 0.95) AS p95_days,
           MAX(d) AS max_days,
           ROUND(100.0 * AVG(CASE WHEN d <= 1 THEN 1.0 ELSE 0.0 END), 2) AS pct_le_1d,
           ROUND(100.0 * AVG(CASE WHEN d <= 2 THEN 1.0 ELSE 0.0 END), 2) AS pct_le_2d,
           ROUND(100.0 * AVG(CASE WHEN d <= 3 THEN 1.0 ELSE 0.0 END), 2) AS pct_le_3d,
           ROUND(100.0 * AVG(CASE WHEN d <= 7 THEN 1.0 ELSE 0.0 END), 2) AS pct_le_7d,
           ROUND(100.0 * AVG(CASE WHEN d <= 14 THEN 1.0 ELSE 0.0 END), 2) AS pct_le_14d,
           ROUND(100.0 * AVG(CASE WHEN d <= 30 THEN 1.0 ELSE 0.0 END), 2) AS pct_le_30d,
           ROUND(100.0 * AVG(CASE WHEN d > 30 THEN 1.0 ELSE 0.0 END), 2) AS pct_gt_30d
    FROM (
        SELECT 'PERU_NACIONAL' AS stratum, d FROM base
        UNION ALL
        SELECT 'LIMA_METRO_1501' AS stratum, d FROM base WHERE ubigeo_inei LIKE '1501%'
        UNION ALL
        SELECT grp AS stratum, d FROM base
        UNION ALL
        SELECT 'PCM_' || tipologia_pcm AS stratum, d FROM base WHERE tipologia_pcm IN ('A1','A2','A3.1','A3.2','B1','B2','B3')
    ) t
    GROUP BY 1
    ORDER BY 1
    """
    df = con.execute(q).df()
    res = {}
    for _, row in df.iterrows():
        res[row["stratum"]] = {k: (int(row[k]) if k in ("n", "max_days") else r2(row[k])) for k in df.columns if k != "stratum"}
    return res

delay_2025_2026 = delay_summary_query("fecha_defuncion >= '2025-01-01'")
delay_2026_only = delay_summary_query("fecha_defuncion >= '2026-01-01'")
delay_all_years = delay_summary_query("1=1")

# Empirical CDF curve (day 0 to 30) for plotting across main strata (2025-2026 deaths)
df_raw_delay = con.execute("""
    SELECT reporting_delay_days AS d,
           CASE
             WHEN tipologia_pcm = 'A0' THEN 'A0_Lima_Callao'
             WHEN tipologia_pcm IN ('A1','A2','A3.1','A3.2') THEN 'A1_A3_Ciudades_Intermedias'
             WHEN tipologia_pcm = 'AB' THEN 'AB_Transicion'
             WHEN tipologia_pcm IN ('B1','B2','B3') THEN 'B1_B3_Rural'
             ELSE 'OTHER'
           END AS grp
    FROM sinadef_consolidado
    WHERE first_seen_date >= '2026-12-25'
      AND ubigeo_match_method <> 'FOREIGN'
      AND record_status <> 'DISAPPEARED'
      AND reporting_delay_days IS NOT NULL
      AND fecha_defuncion >= '2025-01-01'
""").df()

cdf_days = list(range(0, 31)) + [45, 60, 90]
delay_cdf = {"days": cdf_days, "series": {}}
for label, sub_d in [
    ("PERU_NACIONAL", df_raw_delay["d"].values),
    ("A0_Lima_Callao", df_raw_delay.loc[df_raw_delay["grp"] == "A0_Lima_Callao", "d"].values),
    ("A1_A3_Ciudades_Intermedias", df_raw_delay.loc[df_raw_delay["grp"] == "A1_A3_Ciudades_Intermedias", "d"].values),
    ("AB_Transicion", df_raw_delay.loc[df_raw_delay["grp"] == "AB_Transicion", "d"].values),
    ("B1_B3_Rural", df_raw_delay.loc[df_raw_delay["grp"] == "B1_B3_Rural", "d"].values),
]:
    delay_cdf["series"][label] = [r2(100.0 * np.mean(sub_d <= day)) for day in cdf_days]

# Daily audit log
df_audit_log = con.execute("""
    SELECT CAST(snapshot_date AS VARCHAR) AS snapshot_date,
           source_filename, raw_row_count, distinct_n_count,
           new_records, disappeared_records, reappeared_records, mutated_records,
           CAST(max_fecha_defuncion AS VARCHAR) AS max_fecha_defuncion,
           publication_lag_days, median_new_delay_days,
           pct_ubigeo_matched_peru, pct_cie10_a_valid
    FROM sinadef_daily_audit_log
    ORDER BY snapshot_date
""").df()
daily_audit_records = []
for _, r in df_audit_log.iterrows():
    rec = {}
    for col in df_audit_log.columns:
        v = r[col]
        if pd.isna(v):
            rec[col] = None
        elif isinstance(v, (np.integer, int)):
            rec[col] = int(v)
        elif isinstance(v, (np.floating, float)):
            rec[col] = round(float(v), 2)
        else:
            rec[col] = str(v)
    daily_audit_records.append(rec)

# ---------------------------------------------------------------------------
# 2. SINADEF Coverage 2017–2026 (Annual, Monthly, ISO-Weekly)
# ---------------------------------------------------------------------------
print("2. Computing SINADEF coverage series 2017-2026...")
df_annual = con.execute("""
    SELECT anio AS year,
           COUNT(*) AS total_rows_incl_foreign,
           SUM(CASE WHEN ubigeo_match_method <> 'FOREIGN' AND record_status <> 'DISAPPEARED' THEN 1 ELSE 0 END) AS peru_active,
           SUM(CASE WHEN ubigeo_inei LIKE '1501%' AND record_status <> 'DISAPPEARED' THEN 1 ELSE 0 END) AS lima_metro,
           SUM(CASE WHEN tipologia_pcm IN ('B1','B2','B3') AND ubigeo_match_method <> 'FOREIGN' AND record_status <> 'DISAPPEARED' THEN 1 ELSE 0 END) AS rural_b1_b3,
           SUM(CASE WHEN tipo_cdef = 'CDEF GRAL EN LINEA' AND ubigeo_match_method <> 'FOREIGN' AND record_status <> 'DISAPPEARED' THEN 1 ELSE 0 END) AS online_n,
           SUM(CASE WHEN tipo_cdef = 'CDEF GRAL MANUAL' AND ubigeo_match_method <> 'FOREIGN' AND record_status <> 'DISAPPEARED' THEN 1 ELSE 0 END) AS manual_n,
           SUM(CASE WHEN ubigeo_match_method IN ('EXACT_RENIEC','NAME_FALLBACK') AND record_status <> 'DISAPPEARED' THEN 1 ELSE 0 END) AS ubigeo_mapped_n,
           SUM(CASE WHEN REGEXP_MATCHES(UPPER(TRIM(COALESCE(causa_a_cie10,''))), '^[A-Z][0-9]{2}') AND ubigeo_match_method <> 'FOREIGN' AND record_status <> 'DISAPPEARED' THEN 1 ELSE 0 END) AS cie10_a_valid_n
    FROM sinadef_consolidado
    GROUP BY 1 ORDER BY 1
""").df()

annual_list = []
prev_pa = None
n_2025_pa = int(df_annual.loc[df_annual["year"] == 2025, "peru_active"].iloc[0])
n_2022_pa = int(df_annual.loc[df_annual["year"] == 2022, "peru_active"].iloc[0])
n_2023_pa = int(df_annual.loc[df_annual["year"] == 2023, "peru_active"].iloc[0])
n_2025_tot = int(df_annual.loc[df_annual["year"] == 2025, "total_rows_incl_foreign"].iloc[0])
n_2023_tot = int(df_annual.loc[df_annual["year"] == 2023, "total_rows_incl_foreign"].iloc[0])

for _, r in df_annual.iterrows():
    pa = int(r["peru_active"])
    yoy = r2(100.0 * (pa - prev_pa) / prev_pa) if prev_pa else None
    annual_list.append({
        "year": int(r["year"]),
        "peru_active": pa,
        "total_rows_incl_foreign": int(r["total_rows_incl_foreign"]),
        "lima_metro": int(r["lima_metro"]),
        "rural_b1_b3": int(r["rural_b1_b3"]),
        "pct_rural_b1_b3": r2(100.0 * r["rural_b1_b3"] / pa),
        "online_n": int(r["online_n"]),
        "manual_n": int(r["manual_n"]),
        "pct_online": r2(100.0 * r["online_n"] / pa),
        "pct_manual": r2(100.0 * r["manual_n"] / pa),
        "pct_ubigeo_mapped": r2(100.0 * r["ubigeo_mapped_n"] / pa),
        "pct_cie10_a_valid": r2(100.0 * r["cie10_a_valid_n"] / pa),
        "yoy_pct": yoy,
        "index_vs_2025_eq_100": r2(100.0 * pa / n_2025_pa),
    })
    prev_pa = pa

# Monthly series 2017-01..2026-12
df_monthly = con.execute("""
    SELECT CAST(DATE_TRUNC('month', fecha_defuncion) AS VARCHAR) AS month_start,
           anio AS year, mes AS month,
           COUNT(DISTINCT fecha_defuncion) AS days_observed,
           COUNT(*) AS peru_active,
           SUM(CASE WHEN ubigeo_inei LIKE '1501%' THEN 1 ELSE 0 END) AS lima_metro,
           SUM(CASE WHEN tipologia_pcm IN ('B1','B2','B3') THEN 1 ELSE 0 END) AS rural_b1_b3,
           SUM(CASE WHEN tipo_cdef = 'CDEF GRAL EN LINEA' THEN 1 ELSE 0 END) AS online_n,
           SUM(CASE WHEN tipo_cdef = 'CDEF GRAL MANUAL' THEN 1 ELSE 0 END) AS manual_n
    FROM sinadef_consolidado
    WHERE ubigeo_match_method <> 'FOREIGN'
      AND record_status <> 'DISAPPEARED'
    GROUP BY 1, 2, 3 ORDER BY 1
""").df()

monthly_list = []
for _, r in df_monthly.iterrows():
    ym = str(r["month_start"])[:7]
    if ym <= "2019-12":
        phase = "ramp_up_2017_2019"
    elif ym <= "2021-12":
        phase = "covid_shock_2020_2021"
    elif ym <= "2022-09":
        phase = "post_covid_2022"
    elif ym <= "2024-04":
        phase = "dnie_break_2022q4_2024q1"
    elif ym <= "2026-10":
        phase = "post_dnie_consolidated_2024m05_2026m10"
    else:
        phase = "crisis_nov_dec_2026"
    pa = int(r["peru_active"])
    days = int(r["days_observed"])
    monthly_list.append({
        "ym": ym, "year": int(r["year"]), "month": int(r["month"]),
        "phase": phase, "days_observed": days,
        "peru_active": pa, "daily_mean_peru": r2(pa / days),
        "lima_metro": int(r["lima_metro"]), "daily_mean_lima": r2(int(r["lima_metro"]) / days),
        "rural_b1_b3": int(r["rural_b1_b3"]),
        "online_n": int(r["online_n"]), "manual_n": int(r["manual_n"]),
        "pct_online": r2(100.0 * r["online_n"] / pa),
    })

# ISO-Weekly series 2017..2026
df_weekly = con.execute("""
    SELECT iso_year, iso_week,
           CAST(MIN(fecha_defuncion) AS VARCHAR) AS week_start,
           CAST(MAX(fecha_defuncion) AS VARCHAR) AS week_end,
           COUNT(DISTINCT fecha_defuncion) AS days_observed,
           COUNT(*) AS peru_active,
           SUM(CASE WHEN ubigeo_inei LIKE '1501%' THEN 1 ELSE 0 END) AS lima_metro,
           SUM(CASE WHEN tipo_cdef = 'CDEF GRAL EN LINEA' THEN 1 ELSE 0 END) AS online_n
    FROM sinadef_consolidado
    WHERE ubigeo_match_method <> 'FOREIGN'
      AND record_status <> 'DISAPPEARED'
      AND iso_year BETWEEN 2017 AND 2026
    GROUP BY 1, 2
    ORDER BY 1, 2
""").df()
weekly_list = [
    {
        "iso_year": int(r["iso_year"]), "iso_week": int(r["iso_week"]),
        "week_start": str(r["week_start"]), "week_end": str(r["week_end"]),
        "days_observed": int(r["days_observed"]),
        "peru_active": int(r["peru_active"]), "lima_metro": int(r["lima_metro"]),
        "pct_online": r2(100.0 * r["online_n"] / r["peru_active"]),
    }
    for _, r in df_weekly.iterrows()
    if int(r["days_observed"]) == 7  # complete 7-day ISO weeks
]

# Identify exact DNIe inflection month (compare Oct 2022 vs Sep 2022, etc.)
m_map = {m["ym"]: m for m in monthly_list}
dnie_shock_metrics = {
    "year_2022_peru_active": n_2022_pa,
    "year_2023_peru_active": n_2023_pa,
    "year_2025_peru_active": n_2025_pa,
    "drop_2023_vs_2025_peru_active_pct": r2(100.0 * (n_2023_pa - n_2025_pa) / n_2025_pa),
    "drop_2023_vs_2025_total_rows_pct": r2(100.0 * (n_2023_tot - n_2025_tot) / n_2025_tot),
    "drop_2023_vs_2022_peru_active_pct": r2(100.0 * (n_2023_pa - n_2022_pa) / n_2022_pa),
    "online_share_2022_pct": r2(100.0 * df_annual.loc[df_annual["year"]==2022, "online_n"].iloc[0] / n_2022_pa),
    "online_share_2023_pct": r2(100.0 * df_annual.loc[df_annual["year"]==2023, "online_n"].iloc[0] / n_2023_pa),
    "online_share_2025_pct": r2(100.0 * df_annual.loc[df_annual["year"]==2025, "online_n"].iloc[0] / n_2025_pa),
    "online_share_2026_pct": r2(100.0 * df_annual.loc[df_annual["year"]==2026, "online_n"].iloc[0] / df_annual.loc[df_annual["year"]==2026, "peru_active"].iloc[0]),
    "key_transition_months": [m_map[k] for k in ["2022-09", "2022-10", "2022-11", "2023-01", "2023-06", "2024-03", "2024-04", "2024-05", "2024-06"] if k in m_map],
}

# ---------------------------------------------------------------------------
# 3. Garbage / Ill-Defined Codes in causa_a_cie10 (CRVS Diagnostic Limit)
# ---------------------------------------------------------------------------
print("3. Computing ill-defined / garbage codes breakdown...")
def garbage_query(where_cond):
    q = f"""
    WITH base AS (
        SELECT UPPER(TRIM(COALESCE(causa_a_cie10, ''))) AS c_a,
               UPPER(TRIM(COALESCE(causa_b_cie10, ''))) AS c_b,
               UPPER(TRIM(COALESCE(causa_c_cie10, ''))) AS c_c,
               UPPER(COALESCE(causa_a, '')) AS txt_a
        FROM sinadef_consolidado
        WHERE ubigeo_match_method <> 'FOREIGN'
          AND record_status <> 'DISAPPEARED'
          AND {where_cond}
    )
    SELECT COUNT(*) AS total,
           SUM(CASE WHEN REGEXP_MATCHES(c_a, '^[A-Z][0-9]{{2}}') THEN 1 ELSE 0 END) AS valid_cie_a,
           SUM(CASE WHEN NOT REGEXP_MATCHES(c_a, '^[A-Z][0-9]{{2}}') THEN 1 ELSE 0 END) AS uncoded_or_invalid_a,
           SUM(CASE WHEN c_a LIKE 'J96%' THEN 1 ELSE 0 END) AS j96_resp_failure,
           SUM(CASE WHEN REGEXP_MATCHES(c_a, '^R[0-9]{{2}}') THEN 1 ELSE 0 END) AS r00_r99_ill_defined,
           SUM(CASE WHEN c_a LIKE 'R57%' THEN 1 ELSE 0 END) AS r57_shock,
           SUM(CASE WHEN c_a LIKE 'R65%' THEN 1 ELSE 0 END) AS r65_sirs,
           SUM(CASE WHEN c_a LIKE 'R09%' THEN 1 ELSE 0 END) AS r09_other_circ_resp,
           SUM(CASE WHEN c_a LIKE 'R99%' THEN 1 ELSE 0 END) AS r99_unknown,
           SUM(CASE WHEN c_a LIKE 'I46%' THEN 1 ELSE 0 END) AS i46_cardiac_arrest,
           SUM(CASE WHEN c_a LIKE 'J96%' OR REGEXP_MATCHES(c_a, '^R[0-9]{{2}}') OR c_a LIKE 'I46%' THEN 1 ELSE 0 END) AS core_garbage_j96_r_i46,
           SUM(CASE WHEN c_a LIKE 'J96%' OR REGEXP_MATCHES(c_a, '^R[0-9]{{2}}') OR c_a LIKE 'I46%' OR NOT REGEXP_MATCHES(c_a, '^[A-Z][0-9]{{2}}') THEN 1 ELSE 0 END) AS core_garbage_plus_uncoded,
           SUM(CASE WHEN c_a LIKE 'A41%' THEN 1 ELSE 0 END) AS a41_sepsis,
           SUM(CASE WHEN c_a LIKE 'I50%' THEN 1 ELSE 0 END) AS i50_heart_failure,
           SUM(CASE WHEN c_a LIKE 'J96%' OR REGEXP_MATCHES(c_a, '^R[0-9]{{2}}') OR c_a LIKE 'I46%' OR c_a LIKE 'A41%' OR c_a LIKE 'I50%' OR NOT REGEXP_MATCHES(c_a, '^[A-Z][0-9]{{2}}') THEN 1 ELSE 0 END) AS expanded_garbage_plus_uncoded,
           SUM(CASE WHEN c_a LIKE 'A97%' OR txt_a LIKE '%DENGUE%' THEN 1 ELSE 0 END) AS dengue_causa_a,
           SUM(CASE WHEN c_a LIKE 'A97%' OR c_b LIKE 'A97%' OR c_c LIKE 'A97%' OR txt_a LIKE '%DENGUE%' THEN 1 ELSE 0 END) AS dengue_any_abc
    FROM base
    """
    r = con.execute(q).df().iloc[0]
    t = int(r["total"])
    v = int(r["valid_cie_a"])
    def pack(k):
        n = int(r[k])
        return {"n": n, "pct_of_all": r2(100.0 * n / t) if t else None, "pct_of_valid_cie10": r2(100.0 * n / v) if v else None}
    return {
        "total_deaths": t,
        "valid_cie10_a_n": v, "valid_cie10_a_pct": r2(100.0 * v / t) if t else None,
        "uncoded_or_invalid_a": {"n": int(r["uncoded_or_invalid_a"]), "pct_of_all": r2(100.0 * r["uncoded_or_invalid_a"] / t)},
        "j96_resp_failure": pack("j96_resp_failure"),
        "r00_r99_ill_defined": pack("r00_r99_ill_defined"),
        "r57_shock": pack("r57_shock"),
        "r65_sirs": pack("r65_sirs"),
        "r09_other_circ_resp": pack("r09_other_circ_resp"),
        "r99_unknown": pack("r99_unknown"),
        "i46_cardiac_arrest": pack("i46_cardiac_arrest"),
        "core_garbage_j96_r_i46": pack("core_garbage_j96_r_i46"),
        "core_garbage_plus_uncoded": {"n": int(r["core_garbage_plus_uncoded"]), "pct_of_all": r2(100.0 * r["core_garbage_plus_uncoded"] / t)},
        "a41_sepsis": pack("a41_sepsis"),
        "i50_heart_failure": pack("i50_heart_failure"),
        "expanded_garbage_plus_uncoded": {"n": int(r["expanded_garbage_plus_uncoded"]), "pct_of_all": r2(100.0 * r["expanded_garbage_plus_uncoded"] / t)},
        "dengue_causa_a": {"n": int(r["dengue_causa_a"]), "pct_of_all": r3(100.0 * r["dengue_causa_a"] / t)},
        "dengue_any_abc": {"n": int(r["dengue_any_abc"]), "pct_of_all": r3(100.0 * r["dengue_any_abc"] / t)},
    }

garbage_stats = {
    "all_2017_2026": garbage_query("1=1"),
    "period_2025_2026": garbage_query("anio IN (2025, 2026)"),
    "year_2026": garbage_query("anio = 2026"),
    "nov_dec_2026_peru": garbage_query("fecha_defuncion BETWEEN '2026-11-01' AND '2026-12-28'"),
    "nov_dec_2026_lima_1501": garbage_query("fecha_defuncion BETWEEN '2026-11-01' AND '2026-12-28' AND ubigeo_inei LIKE '1501%'"),
    "by_place_2025_2026": {
        "DOMICILIO": garbage_query("anio IN (2025, 2026) AND tipo_lugar = 'DOMICILIO'"),
        "EESS": garbage_query("anio IN (2025, 2026) AND tipo_lugar = 'EESS'"),
    },
    "by_pcm_2025_2026": {
        "A0_Lima_Callao": garbage_query("anio IN (2025, 2026) AND tipologia_pcm = 'A0'"),
        "A1_A3_Ciudades_Intermedias": garbage_query("anio IN (2025, 2026) AND tipologia_pcm IN ('A1','A2','A3.1','A3.2')"),
        "B1_B3_Rural": garbage_query("anio IN (2025, 2026) AND tipologia_pcm IN ('B1','B2','B3')"),
    },
    "annual_trend": [],
}

for yr in range(2017, 2027):
    g = garbage_query(f"anio = {yr}")
    garbage_stats["annual_trend"].append({
        "year": yr,
        "total": g["total_deaths"],
        "pct_j96": g["j96_resp_failure"]["pct_of_all"],
        "pct_r00_r99": g["r00_r99_ill_defined"]["pct_of_all"],
        "pct_i46": g["i46_cardiac_arrest"]["pct_of_all"],
        "pct_core_garbage": g["core_garbage_j96_r_i46"]["pct_of_all"],
        "pct_uncoded": g["uncoded_or_invalid_a"]["pct_of_all"],
        "pct_core_garbage_plus_uncoded": g["core_garbage_plus_uncoded"]["pct_of_all"],
    })

# Top 15 CIE-10 3-char codes in 2025-2026
df_top15 = con.execute("""
    SELECT CASE WHEN REGEXP_MATCHES(UPPER(TRIM(COALESCE(causa_a_cie10,''))), '^[A-Z][0-9]{2}')
                THEN LEFT(UPPER(TRIM(causa_a_cie10)), 3)
                ELSE 'SIN_CODIGO_CIE10' END AS code3,
           COUNT(*) AS n
    FROM sinadef_consolidado
    WHERE anio IN (2025, 2026) AND ubigeo_match_method <> 'FOREIGN' AND record_status <> 'DISAPPEARED'
    GROUP BY 1 ORDER BY 2 DESC LIMIT 15
""").df()
tot_2526 = garbage_stats["period_2025_2026"]["total_deaths"]
garbage_stats["top15_causa_a_2025_2026"] = [
    {"code3": str(r["code3"]), "n": int(r["n"]), "pct_of_all": r2(100.0 * r["n"] / tot_2526)}
    for _, r in df_top15.iterrows()
]

# Dengue mentions vs observed excess in Nov-Dec 2026 (Nov 1 - Dec 28) vs Nov-Dec 2025
df_nd_cmp = con.execute("""
    SELECT CASE WHEN anio = 2026 THEN 'nd26' ELSE 'nd25' END AS win,
           COUNT(*) AS peru_total,
           SUM(CASE WHEN ubigeo_inei LIKE '1501%' THEN 1 ELSE 0 END) AS lima_total,
           SUM(CASE WHEN UPPER(COALESCE(causa_a_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_a,'')) LIKE '%DENGUE%' THEN 1 ELSE 0 END) AS peru_deng_a,
           SUM(CASE WHEN UPPER(COALESCE(causa_a_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_b_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_c_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_a,'')) LIKE '%DENGUE%' THEN 1 ELSE 0 END) AS peru_deng_abc,
           SUM(CASE WHEN ubigeo_inei LIKE '1501%' AND (UPPER(COALESCE(causa_a_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_a,'')) LIKE '%DENGUE%') THEN 1 ELSE 0 END) AS lima_deng_a,
           SUM(CASE WHEN ubigeo_inei LIKE '1501%' AND (UPPER(COALESCE(causa_a_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_b_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_c_cie10,'')) LIKE 'A97%' OR UPPER(COALESCE(causa_a,'')) LIKE '%DENGUE%') THEN 1 ELSE 0 END) AS lima_deng_abc
    FROM sinadef_consolidado
    WHERE ((fecha_defuncion BETWEEN '2026-11-01' AND '2026-12-28') OR (fecha_defuncion BETWEEN '2025-11-01' AND '2025-12-28'))
      AND ubigeo_match_method <> 'FOREIGN' AND record_status <> 'DISAPPEARED'
    GROUP BY 1
""").df().set_index("win")

peru_exc = int(df_nd_cmp.loc["nd26", "peru_total"] - df_nd_cmp.loc["nd25", "peru_total"])
lima_exc = int(df_nd_cmp.loc["nd26", "lima_total"] - df_nd_cmp.loc["nd25", "lima_total"])
dengue_in_sinadef_nd26 = {
    "window": "2026-11-01..2026-12-28 vs 2025-11-01..2025-12-28 (58 days)",
    "peru": {
        "deaths_nd26": int(df_nd_cmp.loc["nd26", "peru_total"]),
        "deaths_nd25": int(df_nd_cmp.loc["nd25", "peru_total"]),
        "excess_vs_nd25": peru_exc,
        "excess_pct": r2(100.0 * peru_exc / df_nd_cmp.loc["nd25", "peru_total"]),
        "dengue_causa_a_n": int(df_nd_cmp.loc["nd26", "peru_deng_a"]),
        "dengue_causa_a_pct_of_deaths": r3(100.0 * df_nd_cmp.loc["nd26", "peru_deng_a"] / df_nd_cmp.loc["nd26", "peru_total"]),
        "dengue_causa_a_pct_of_excess": r2(100.0 * df_nd_cmp.loc["nd26", "peru_deng_a"] / peru_exc),
        "dengue_any_abc_n": int(df_nd_cmp.loc["nd26", "peru_deng_abc"]),
        "dengue_any_abc_pct_of_deaths": r3(100.0 * df_nd_cmp.loc["nd26", "peru_deng_abc"] / df_nd_cmp.loc["nd26", "peru_total"]),
        "dengue_any_abc_pct_of_excess": r2(100.0 * df_nd_cmp.loc["nd26", "peru_deng_abc"] / peru_exc),
    },
    "lima_metro_1501": {
        "deaths_nd26": int(df_nd_cmp.loc["nd26", "lima_total"]),
        "deaths_nd25": int(df_nd_cmp.loc["nd25", "lima_total"]),
        "excess_vs_nd25": lima_exc,
        "excess_pct": r2(100.0 * lima_exc / df_nd_cmp.loc["nd25", "lima_total"]),
        "dengue_causa_a_n": int(df_nd_cmp.loc["nd26", "lima_deng_a"]),
        "dengue_causa_a_pct_of_deaths": r3(100.0 * df_nd_cmp.loc["nd26", "lima_deng_a"] / df_nd_cmp.loc["nd26", "lima_total"]),
        "dengue_causa_a_pct_of_excess": r2(100.0 * df_nd_cmp.loc["nd26", "lima_deng_a"] / lima_exc),
        "dengue_any_abc_n": int(df_nd_cmp.loc["nd26", "lima_deng_abc"]),
        "dengue_any_abc_pct_of_deaths": r3(100.0 * df_nd_cmp.loc["nd26", "lima_deng_abc"] / df_nd_cmp.loc["nd26", "lima_total"]),
        "dengue_any_abc_pct_of_excess": r2(100.0 * df_nd_cmp.loc["nd26", "lima_deng_abc"] / lima_exc),
    },
}

# ---------------------------------------------------------------------------
# 4. External Audit Artifacts (sinadef_diff_2025_2026, sinadef_cie10_ucod, DGE dengue)
# ---------------------------------------------------------------------------
print("4. Extracting cross-cut audit, WHO UCOD recovery, and DGE dengue latency/completeness...")
with open(rf"{SINADEF_DATA}\sinadef_diff_2025_2026.json", "r", encoding="utf-8") as f:
    diff_2526 = json.load(f)
with open(rf"{SINADEF_DATA}\sinadef_cie10_ucod.json", "r", encoding="utf-8") as f:
    ucod = json.load(f)
with open(rf"{SINADEF_DATA}\sinadef_audit.json", "r", encoding="utf-8") as f:
    audit_json = json.load(f)

with open(rf"{DGE_DATA}\dengue_2026_weekly.json", "r", encoding="utf-8") as f:
    dge_wk = json.load(f)
with open(rf"{DGE_DATA}\epi_forecast_2026.json", "r", encoding="utf-8") as f:
    dge_fc = json.load(f)
with open(rf"{DGE_DATA}\solver_metrics.json", "r", encoding="utf-8") as f:
    dge_sm = json.load(f)

dge_meta = dge_wk["metadata"]
ef_meta = dge_fc["metadata"]
ef_scopes = dge_fc["scopes"]

# Compute DGE SE50 vs SE49 right-truncation drop across key regions
dge_truncation = {}
for sc in ["PERU", "METRO:LIMA", "METRO:LIMA_CALLAO", "DEP:PIURA", "DEP:LAMBAYEQUE", "DEP:LA LIBERTAD", "DEP:ANCASH"]:
    if sc in ef_scopes:
        s = ef_scopes[sc]
        wk_map = {row[0]: row[1] for row in s.get("weekly", [])}
        c48 = wk_map.get(48)
        c49 = wk_map.get(49)
        c50 = wk_map.get(50)
        dge_truncation[sc] = {
            "label": s.get("label"),
            "total_cases_2026": s.get("total_cases_2026"),
            "pct_geo": s.get("pct_geo"),
            "se48_cases": c48,
            "se49_cases_consolidated": c49,
            "se50_cases_provisional": c50,
            "se50_vs_se49_drop_pct": r2(100.0 * (c50 - c49) / c49) if (c49 and c50 is not None) else None,
            "rt_se49": s.get("rt_current"),
            "rt_se49_ci95": s.get("rt_ci95"),
        }

# Aligned SE 35..52 (2026) series: SINADEF excess vs 2025 same ISO week alongside DGE dengue weekly!
df_wk_2526 = con.execute("""
    SELECT iso_year, iso_week,
           CAST(MIN(fecha_defuncion) AS VARCHAR) AS week_start,
           CAST(MAX(fecha_defuncion) AS VARCHAR) AS week_end,
           COUNT(DISTINCT fecha_defuncion) AS days_obs,
           COUNT(*) AS peru_deaths,
           SUM(CASE WHEN ubigeo_inei LIKE '1501%' THEN 1 ELSE 0 END) AS lima_deaths
    FROM sinadef_consolidado
    WHERE iso_year IN (2025, 2026)
      AND ubigeo_match_method <> 'FOREIGN'
      AND record_status <> 'DISAPPEARED'
    GROUP BY 1, 2 ORDER BY 1, 2
""").df()
w25 = df_wk_2526[(df_wk_2526["iso_year"] == 2025) & (df_wk_2526["days_obs"] == 7)].set_index("iso_week")
w26 = df_wk_2526[(df_wk_2526["iso_year"] == 2026) & (df_wk_2526["days_obs"] == 7)].set_index("iso_week")
dge_nat_map = {x["se"]: x for x in dge_meta["nacional_semanal"]}
dge_lima_map = {row[0]: row[1] for row in ef_scopes["METRO:LIMA"]["weekly"]}

aligned_se35_52 = []
for se in range(35, 53):
    p26 = int(w26.loc[se, "peru_deaths"]) if se in w26.index else None
    p25 = int(w25.loc[se, "peru_deaths"]) if se in w25.index else None
    l26 = int(w26.loc[se, "lima_deaths"]) if se in w26.index else None
    l25 = int(w25.loc[se, "lima_deaths"]) if se in w25.index else None
    dge_row = dge_nat_map.get(se)
    aligned_se35_52.append({
        "se": se,
        "week_start_2026": str(w26.loc[se, "week_start"]) if se in w26.index else None,
        "week_end_2026": str(w26.loc[se, "week_end"]) if se in w26.index else None,
        "sinadef_peru_2026": p26,
        "sinadef_peru_2025": p25,
        "sinadef_peru_excess_pct": r2(100.0 * (p26 - p25) / p25) if (p26 and p25) else None,
        "sinadef_lima_2026": l26,
        "sinadef_lima_2025": l25,
        "sinadef_lima_excess_pct": r2(100.0 * (l26 - l25) / l25) if (l26 and l25) else None,
        "dge_peru_notificados": dge_row["notificados"] if dge_row else None,
        "dge_peru_georreferenciados": dge_row["georreferenciados"] if dge_row else None,
        "dge_peru_pct_geo": dge_row["pct_geo"] if dge_row else None,
        "dge_lima_notificados": dge_lima_map.get(se),
        "dge_status": "consolidada" if se <= 49 else ("provisional_truncada" if se == 50 else "sin_publicacion_dge_al_28dic"),
    })

con.close()

# Assemble JSON
out = {
    "metadata": {
        "title": "Apunte #2 — Valor Transaccional del SINADEF vs. Vigilancia Tradicional en el Perú (2017–2026)",
        "sources": {
            "sinadef_db": "sinadef.duckdb (sinadef_consolidado + sinadef_daily_audit_log; corte REUNIS 2026-12-31, max_fecha_defuncion 2026-12-30)",
            "sinadef_cross_cut_audit": "sinadef_diff_2025_2026.json (corte 2025-12-23 vs 2026-12-24, ventana común 2017-01-01..2025-12-22)",
            "sinadef_ucod_benchmark": "sinadef_cie10_ucod.json (recuperación de causa básica OMS, 1–22 dic 2026)",
            "dge_dengue_live": "CDC Perú / DGE Mapa de Calor Dengue 2026 (dengue_2026_weekly.json, epi_forecast_2026.json, solver_metrics.json; corte 2026-12-28)",
        },
        "methodological_note_delay": "reporting_delay_days operational metrics are computed strictly on genuine daily incremental REUNIS inflows (first_seen_date >= 2026-12-25, 7 daily snapshots through 2026-12-31), excluding the 2026-12-24 initial database seed load whose reporting_delay_days reflects historical distance to seed date rather than registration lag.",
    },
    "sinadef_operational_latency": {
        "publication_lag_days_reunis": 1,
        "publication_lag_days_datosabiertos_gob_pe": 24,
        "incremental_window": "2026-12-25..2026-12-31 (7 daily snapshots)",
        "by_stratum_2025_2026_deaths": delay_2025_2026,
        "by_stratum_2026_only_deaths": delay_2026_only,
        "by_stratum_all_years_2017_2026": delay_all_years,
        "empirical_cdf_2025_2026_deaths": delay_cdf,
        "daily_audit_log": daily_audit_records,
        "retrospective_1yr_cross_cut_audit": {
            "meta": diff_2526["meta"],
            "summary": diff_2526["summary"],
            "by_pcm_late_registration": diff_2526["by_pcm"],
            "rural_b3_vs_lima_a0_late_ratio": r2(1.07 / 0.08),
            "by_cdef_instability": diff_2526["by_cdef"],
            "manual_vs_online_instability_ratio": r2(1.88 / 0.13),
            "december_2025_late_growth_pct": 7.3,
            "months_2025_lag_growth": diff_2526["months_2025"],
        },
    },
    "sinadef_coverage_2017_2026": {
        "dnie_regulatory_shock": dnie_shock_metrics,
        "annual": annual_list,
        "monthly": monthly_list,
        "iso_weekly_complete": weekly_list,
    },
    "crvs_diagnostic_limit_garbage_codes": {
        "causa_a_cie10_breakdown": garbage_stats,
        "dengue_mentions_nov_dec_2026": dengue_in_sinadef_nd26,
        "who_ucod_recovery_dec1_22_2026": ucod["dec2026_coding_recovery"],
    },
    "dge_dengue_vs_sinadef_comparison": {
        "headline_comparison_as_of_2026_12_28_to_31": {
            "sinadef_reunis_publication_lag_days": 1,
            "sinadef_datosabiertos_publication_lag_days": 24,
            "sinadef_last_complete_se": 52,
            "sinadef_pct_registered_le3d_peru": delay_2025_2026["PERU_NACIONAL"]["pct_le_3d"],
            "sinadef_pct_registered_le3d_lima_a0": delay_2025_2026["A0_Lima_Callao"]["pct_le_3d"],
            "sinadef_pct_ubigeo_mapped_2026": annual_list[-1]["pct_ubigeo_mapped"],
            "dge_dengue_generated_at": dge_meta["generated_at"],
            "dge_dengue_fecha_corte": dge_meta["fecha_corte"],
            "dge_dengue_last_data_se": ef_meta["last_data_se"],
            "dge_dengue_last_consolidated_se": ef_meta["last_consolidated_se"],
            "dge_dengue_provisional_ses": ef_meta["provisional_ses"],
            "dge_dengue_raw_cutoff_lag_days": 9,
            "dge_dengue_consolidated_lag_days": 16,
            "dge_dengue_missing_full_weeks_at_dec28": [51, 52],
            "dge_dengue_notificados_2026_se01_50": dge_meta["casos_notificados_dge"],
            "dge_dengue_mapped_cases_2026": dge_meta["total_casos"],
            "dge_dengue_georreferenciados_2026": dge_meta["total_casos_georreferenciados"],
            "dge_dengue_referenciales_2026": dge_meta["total_casos_referenciales"],
            "dge_dengue_otros_2026": dge_meta["total_casos_otros"],
            "dge_dengue_pct_geo_of_mapped_nacional": dge_meta["pct_geo_nacional"],
            "dge_dengue_pct_geo_of_notified_nacional": r2(100.0 * dge_meta["total_casos_georreferenciados"] / dge_meta["casos_notificados_dge"]),
            "dge_dengue_annual_vs_weekly_discrepancy": dge_meta["annual_check"],
            "dge_chiclayo_district_verification": dge_sm["chiclayo_verification"],
        },
        "dge_right_truncation_and_geo_by_region": dge_truncation,
        "aligned_weekly_se35_se52_2026": aligned_se35_52,
    },
}

with open(OUT_PATH, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=2)

print(f"\nDONE! Saved {OUT_PATH} ({len(json.dumps(out)) / 1024:.1f} KB)")
print("\n=== QUICK SANITY CHECK ===")
print("Delay 2025-2026 Peru:", delay_2025_2026["PERU_NACIONAL"])
print("Delay 2025-2026 A0:", delay_2025_2026["A0_Lima_Callao"])
print("Delay 2025-2026 A1-A3:", delay_2025_2026["A1_A3_Ciudades_Intermedias"])
print("Delay 2025-2026 B1-B3:", delay_2025_2026["B1_B3_Rural"])
print("DNIe shock:", {k: v for k, v in dnie_shock_metrics.items() if k != "key_transition_months"})
print("Garbage 2025-2026:", {k: garbage_stats["period_2025_2026"][k] for k in ["total_deaths", "uncoded_or_invalid_a", "j96_resp_failure", "r00_r99_ill_defined", "i46_cardiac_arrest", "core_garbage_j96_r_i46", "core_garbage_plus_uncoded"]})
print("Dengue in SINADEF ND26:", dengue_in_sinadef_nd26)
print("DGE Truncation PERU/LIMA/LAMB/LL:", {k: dge_truncation[k] for k in ["PERU", "METRO:LIMA", "DEP:LAMBAYEQUE", "DEP:LA LIBERTAD"]})
