"""Excess Mortality, Short-Horizon Forecasting & Anomaly Detection Engine (SINADEF + PCM Typology).

Includes:
  - 26 Regiones (splitting LIMA METROPOLITANA [1501xx] vs. LIMA PROVINCIAS [1502-1510])
  - 9 Urbanidad / Tipologías PCM (RVM 001-2025-PCM/DVGT: A0..B3)
  - 4 DIRIS de Lima Metropolitana + 43 Distritos de Lima Metropolitana
  - 5 Grupos de edad (00-14, 15-44, 45-59, 60-79, 80+)
  - Lugar de fallecimiento breakdown: ALL | EESS | DOMICILIO
  - Full interactive cross-tab: Región (26) × Grupo de edad (5) & DIRIS (4) × Grupo de edad (5)

Methodology:
  - Quasi-Poisson Serfling/Farrington GLM with k=3 Fourier seasonal harmonics
  - Pearson chi2/df overdispersion guard (>=1.0, <=25.0)
  - Primary baseline: SE 18-2024 to SE 52-2025 (87 consecutive post-DNIe weeks;
    excludes 2020-2022 COVID shock, 2023 DNIe drop, and SE 01-17 2024 pre-DNIe recovery
    per RM 099-2024/MINSA & Vargas-Herrera et al., Rev Panam Salud Publica 2025)
"""
from __future__ import annotations

import datetime as dt
import json
import math
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import statsmodels.api as sm

ROOT = Path(__file__).resolve().parents[1]
PROC = ROOT / "data" / "processed"
WEB_DATA = ROOT / "web" / "data"

# Official MINSA DIRIS mapping for all 43 districts of Lima Metropolitana (150101..150143)
DIRIS_LIMA_MAP = {
    # DIRIS Lima Norte (9)
    "150102": "DIRIS Lima Norte", "150106": "DIRIS Lima Norte", "150110": "DIRIS Lima Norte",
    "150112": "DIRIS Lima Norte", "150117": "DIRIS Lima Norte", "150125": "DIRIS Lima Norte",
    "150128": "DIRIS Lima Norte", "150135": "DIRIS Lima Norte", "150139": "DIRIS Lima Norte",
    # DIRIS Lima Centro (14)
    "150101": "DIRIS Lima Centro", "150105": "DIRIS Lima Centro", "150113": "DIRIS Lima Centro",
    "150115": "DIRIS Lima Centro", "150116": "DIRIS Lima Centro", "150120": "DIRIS Lima Centro",
    "150121": "DIRIS Lima Centro", "150122": "DIRIS Lima Centro", "150130": "DIRIS Lima Centro",
    "150131": "DIRIS Lima Centro", "150132": "DIRIS Lima Centro", "150134": "DIRIS Lima Centro",
    "150136": "DIRIS Lima Centro", "150141": "DIRIS Lima Centro",
    # DIRIS Lima Este (7)
    "150103": "DIRIS Lima Este", "150107": "DIRIS Lima Este", "150109": "DIRIS Lima Este",
    "150111": "DIRIS Lima Este", "150114": "DIRIS Lima Este", "150118": "DIRIS Lima Este",
    "150137": "DIRIS Lima Este",
    # DIRIS Lima Sur (13)
    "150104": "DIRIS Lima Sur", "150108": "DIRIS Lima Sur", "150119": "DIRIS Lima Sur",
    "150123": "DIRIS Lima Sur", "150124": "DIRIS Lima Sur", "150126": "DIRIS Lima Sur",
    "150127": "DIRIS Lima Sur", "150129": "DIRIS Lima Sur", "150133": "DIRIS Lima Sur",
    "150138": "DIRIS Lima Sur", "150140": "DIRIS Lima Sur", "150142": "DIRIS Lima Sur",
    "150143": "DIRIS Lima Sur",
}

AGE_ORDER = ["0-5", "6-20", "21-59", "60-79", "80+"]
LUGAR_KEYS = ["ALL", "EESS", "DOM"]

FLAG_TO_CODE = {
    "NORMAL": 0,
    "ALERTA_95": 1,
    "ANOMALIA_99": 2,
    "FORECAST": 3,
    "REZAGO": 4,
    "CAIDA_ANOMALA": 5,
}


def build_design_matrix(iso_week: np.ndarray) -> np.ndarray:
    """Intercept + 3 Fourier seasonal harmonics (period = 52.1775)."""
    period = 52.1775
    cols = [np.ones_like(iso_week, dtype=float)]
    for k in (1, 2, 3):
        ang = 2.0 * math.pi * k * iso_week.astype(float) / period
        cols.append(np.sin(ang))
        cols.append(np.cos(ang))
    return np.column_stack(cols)


def fit_serfling_fast(
    cal_df: pd.DataFrame,
    obs_values: np.ndarray,
    train_years: list[int],
    X_full: np.ndarray,
    full_cal: pd.DataFrame,
    start_year: int = 2024,
    include_trend: bool = False,
    scale_factor: float = 1.0,
    exclude_pre_dnie: bool = True,
) -> tuple[dict, list]:
    """Fast vectorized Harmonic Quasi-Poisson (Serfling-type) GLM scoring for a single series."""
    n_obs = len(cal_df)
    n_full = len(full_cal)

    if include_trend:
        t_vec = (np.arange(n_full, dtype=float) - (n_obs - 1)) / 52.1775
        X_use = np.column_stack([X_full, t_vec])
    else:
        X_use = X_full

    train_mask = cal_df["iso_year"].isin(train_years).values
    if exclude_pre_dnie and 2024 in train_years:
        # Exclude SE 01-17 of 2024 (pre-DNIe coverage recovery; consolidated from SE 18-2024)
        y_arr = cal_df["iso_year"].values
        w_arr = cal_df["iso_week"].values
        train_mask = train_mask & ~((y_arr == 2024) & (w_arr < 18))
    y_train = obs_values[train_mask].astype(float)
    X_train = X_use[:n_obs][train_mask]

    ok = False
    cov_b = None
    if y_train.sum() >= 30 and (y_train > 0).sum() >= 30:
        try:
            res = sm.GLM(y_train, X_train, family=sm.families.Poisson()).fit(maxiter=40)
            df_resid = max(1, len(y_train) - X_train.shape[1])
            phi = min(25.0, max(1.0, float(res.pearson_chi2 / df_resid)))
            params = res.params
            cov_b = res.cov_params() * phi
            if np.all(np.isfinite(params)):
                eta = np.clip(X_use @ params, -8.0, 14.0)
                mu = np.exp(eta) * scale_factor
                var_eta = np.maximum(0.0, np.einsum("ij,jk,ik->i", X_use, cov_b, X_use))
                sd_y = np.sqrt(np.maximum(1.0, phi * mu + (mu ** 2) * var_eta))
                ok = True
        except Exception:
            ok = False

    if not ok:
        g_mean = max(0.5, float(y_train.mean()) if len(y_train) else 0.5) * scale_factor
        mu = np.full(n_full, g_mean, dtype=float)
        phi = 1.5
        sd_y = np.sqrt(np.maximum(1.0, phi * mu))
        cov_b = None

    obs_full = np.full(n_full, np.nan, dtype=float)
    obs_full[:n_obs] = obs_values
    pi95_lo = np.maximum(0.0, mu - 1.96 * sd_y)
    pi95_hi = mu + 1.96 * sd_y
    excess = obs_full - mu
    z_score = excess / np.maximum(1.0, sd_y)

    # Exact delta-method multi-week excess & 95% predictive interval
    def agg_slice(idx_mask: np.ndarray) -> dict:
        o = float(np.nansum(obs_full[idx_mask]))
        e = float(np.sum(mu[idx_mask]))
        exc = o - e
        ps = 100.0 * exc / max(1.0, e)
        if idx_mask.any():
            var_pois = float(np.sum(phi * mu[idx_mask]))
            if cov_b is not None:
                g = np.sum(mu[idx_mask, None] * X_use[idx_mask], axis=0)
                var_param = max(0.0, float(g @ cov_b @ g))
            else:
                var_param = 0.0
            sd_sum = math.sqrt(max(1.0, var_pois + var_param))
        else:
            sd_sum = 1.0
        z_win = exc / max(1.0, sd_sum)
        exc_lo = exc - 1.96 * sd_sum
        exc_hi = exc + 1.96 * sd_sum
        zs = z_score[idx_mask]
        return {
            "weeks": int(idx_mask.sum()),
            "observed": int(round(o)),
            "expected": int(round(e)),
            "excess": int(round(exc)),
            "excess_lo95": int(round(exc_lo)),
            "excess_hi95": int(round(exc_hi)),
            "p_score_pct": round(ps, 1),
            "p_lo95": round(100.0 * exc_lo / max(1.0, e), 1),
            "p_hi95": round(100.0 * exc_hi / max(1.0, e), 1),
            "z_window": round(z_win, 2),
            "n_alert95": int(np.sum((zs >= 1.96) & (zs < 2.58))),
            "n_anom99": int(np.sum(zs >= 2.58)),
            "max_z": round(float(np.nanmax(zs)), 2) if idx_mask.any() else 0.0,
        }

    is_obs = np.arange(n_full) < n_obs
    last_w_mask = np.zeros(n_full, dtype=bool)
    if n_obs > 0:
        last_w_mask[n_obs - 1] = True
    recent4_mask = np.zeros(n_full, dtype=bool)
    recent4_mask[max(0, n_obs - 4) : n_obs] = True
    recent8_mask = np.zeros(n_full, dtype=bool)
    recent8_mask[max(0, n_obs - 8) : n_obs] = True
    recent_mask = np.zeros(n_full, dtype=bool)
    recent_mask[max(0, n_obs - 12) : n_obs] = True
    ytd_mask = is_obs & (full_cal["iso_year"].values == 2026)
    fc_mask = ~is_obs

    # Detect exact onset of current consecutive anomalous run (Z >= 1.96)
    surge_start = None
    if n_obs > 0 and z_score[n_obs - 1] >= 1.96:
        k = n_obs - 1
        while k > 0 and z_score[k - 1] >= 1.96:
            k -= 1
        surge_start = {
            "week_start": str(cal_df["week_str"].iloc[k]),
            "iso_year": int(cal_df["iso_year"].iloc[k]),
            "iso_week": int(cal_df["iso_week"].iloc[k]),
            "consecutive_weeks": int(n_obs - k),
        }

    lw = agg_slice(last_w_mask)
    if n_obs > 0:
        lw_start = cal_df["week_start"].iloc[n_obs - 1]
        lw["week_start"] = str(cal_df["week_str"].iloc[n_obs - 1])
        lw["week_end"] = (lw_start + pd.Timedelta(days=6)).strftime("%Y-%m-%d")
        lw["iso_year"] = int(cal_df["iso_year"].iloc[n_obs - 1])
        lw["iso_week"] = int(cal_df["iso_week"].iloc[n_obs - 1])
        lw["provisional"] = True

    summary = {
        "last_week": lw,
        "surge_start": surge_start,
        "recent_4w": agg_slice(recent4_mask),
        "recent_8w": agg_slice(recent8_mask),
        "recent_12w": agg_slice(recent_mask),
        "ytd_2026": agg_slice(ytd_mask),
        "forecast_12w": {
            "expected_total": int(round(float(np.sum(mu[fc_mask])))),
            "pi95_lo_total": int(round(float(np.sum(pi95_lo[fc_mask])))),
            "pi95_hi_total": int(round(float(np.sum(pi95_hi[fc_mask])))),
            "from": full_cal.loc[fc_mask, "week_str"].iloc[0],
            "to": full_cal.loc[fc_mask, "week_str"].iloc[-1],
        },
        "phi": round(float(phi), 2),
    }

    # Compact array representation for JSON speed:
    # [obs_or_null, exp, lo95, hi95, z_or_null, flag_code] starting from start_year
    keep = full_cal["iso_year"].values >= start_year
    lag_start = n_obs - 2
    rows = []
    for i in np.where(keep)[0]:
        fc = i >= n_obs
        lag = (not fc) and (i >= lag_start)
        if fc:
            fl = 3
        elif lag and z_score[i] < -1.5:
            fl = 4
        elif z_score[i] >= 2.58:
            fl = 2
        elif z_score[i] >= 1.96:
            fl = 1
        elif z_score[i] <= -2.58:
            fl = 5
        else:
            fl = 0
        rows.append(
            [
                None if fc else int(round(obs_full[i])),
                round(float(mu[i]), 1),
                round(float(pi95_lo[i]), 1),
                round(float(pi95_hi[i]), 1),
                None if fc else round(float(z_score[i]), 2),
                fl,
            ]
        )
    return summary, rows


def main() -> None:
    t0 = time.time()
    db_path = PROC / "sinadef.duckdb"
    con = duckdb.connect(str(db_path), read_only=True)

    max_f = con.execute("SELECT MAX(fecha_defuncion) FROM sinadef_consolidado").fetchone()[0]
    snap_d = con.execute("SELECT MAX(last_seen_date) FROM sinadef_consolidado").fetchone()[0]
    days_since_sun = (max_f.weekday() + 1) % 7
    last_complete_sun = max_f - dt.timedelta(days=days_since_sun)
    print(f"[analytics] max_fecha={max_f}, last_complete_sunday={last_complete_sun}")

    # Load DIRIS mapping table via pure SQL VALUES (avoids DuckDB 2.0 read-only register lock)
    vals_sql = ", ".join(f"('{u}', '{d}')" for u, d in DIRIS_LIMA_MAP.items())
    con.execute(
        f"""
        CREATE TEMP VIEW v_base AS
        WITH tmp_diris_map(ubigeo_inei, diris_lima) AS (VALUES {vals_sql})
        SELECT
          date_trunc('week', c.fecha_defuncion)::DATE AS week_start,
          CAST(isoyear(c.fecha_defuncion) AS INTEGER) AS iso_year,
          CAST(weekofyear(c.fecha_defuncion) AS INTEGER) AS iso_week,
          CASE
            WHEN c.ubigeo_inei LIKE '1501%' THEN 'LIMA METROPOLITANA'
            WHEN c.ubigeo_inei LIKE '15%'   THEN 'LIMA PROVINCIAS'
            ELSE c.departamento_inei
          END AS region_26,
          c.ubigeo_inei,
          c.distrito_inei,
          d.diris_lima,
          c.tipologia_pcm,
          c.categoria_pcm,
          c.tipologia_desc,
          c.tipologia_orden,
          CASE
            WHEN c.edad_anios IS NULL OR c.edad_anios < 0 OR c.edad_anios > 120 THEN 'SIN_REGISTRO'
            WHEN c.edad_anios < 6 THEN '0-5'
            WHEN c.edad_anios < 21 THEN '6-20'
            WHEN c.edad_anios < 60 THEN '21-59'
            WHEN c.edad_anios < 80 THEN '60-79'
            ELSE '80+'
          END AS grupo_edad,
          CASE
            WHEN UPPER(COALESCE(c.tipo_lugar, '')) = 'EESS' THEN 'EESS'
            WHEN UPPER(COALESCE(c.tipo_lugar, '')) = 'DOMICILIO' THEN 'DOM'
            ELSE 'OTRO'
          END AS lugar_grp,
          CASE
            WHEN UPPER(COALESCE(c.sexo, '')) LIKE 'MASC%' THEN 'MASCULINO'
            WHEN UPPER(COALESCE(c.sexo, '')) LIKE 'FEM%' THEN 'FEMENINO'
            ELSE 'SIN_REGISTRO'
          END AS sexo_grp,
          c.ubigeo_match_method,
          c.muerte_violenta,
          c.causa_a_cie10,
          c.fecha_defuncion,
          c.anio,
          CASE
            WHEN UPPER(COALESCE(c.tipo_seguro, '')) = 'SIS' THEN 'SIS'
            WHEN UPPER(COALESCE(c.tipo_seguro, '')) = 'ESSALUD' THEN 'ESSALUD'
            WHEN UPPER(COALESCE(c.tipo_seguro, '')) = 'PRIVADOS' THEN 'PRIVADOS'
            WHEN UPPER(COALESCE(c.tipo_seguro, '')) = 'SANIDAD PNP' THEN 'SANIDAD PNP'
            WHEN UPPER(COALESCE(c.tipo_seguro, '')) IN ('SANIDAD EP', 'SANIDAD FAP', 'SANIDAD NAVAL') THEN 'SANIDAD FF.AA.'
            WHEN UPPER(COALESCE(c.tipo_seguro, '')) = 'IGNORADO' THEN 'IGNORADO'
            ELSE 'OTROS / USUARIO'
          END AS seguro_grp
        FROM sinadef_consolidado c
        LEFT JOIN tmp_diris_map d ON c.ubigeo_inei = d.ubigeo_inei
        WHERE c.fecha_defuncion BETWEEN DATE '2017-01-02' AND DATE '{last_complete_sun}'
          AND c.ubigeo_match_method <> 'FOREIGN'
        """
    )

    # Master weekly calendar + 12 forecast weeks
    cal_df = con.execute(
        "SELECT DISTINCT week_start, iso_year, iso_week FROM v_base ORDER BY 1"
    ).fetchdf()
    cal_df["week_start"] = pd.to_datetime(cal_df["week_start"])
    cal_df["week_str"] = cal_df["week_start"].dt.strftime("%Y-%m-%d")

    last_ws = cal_df["week_start"].max()
    fut_rows = []
    for h in range(1, 13):
        ws = last_ws + pd.Timedelta(days=7 * h)
        ic = ws.isocalendar()
        fut_rows.append(
            {
                "week_start": ws,
                "iso_year": int(ic.year),
                "iso_week": int(ic.week),
                "week_str": ws.strftime("%Y-%m-%d"),
            }
        )
    full_cal = pd.concat([cal_df, pd.DataFrame(fut_rows)], ignore_index=True)
    X_full = build_design_matrix(full_cal["iso_week"].values)
    w_index = {w: i for i, w in enumerate(cal_df["week_str"])}
    n_obs = len(cal_df)

    def cal_axis(start_year: int) -> list[list]:
        sub = full_cal[full_cal["iso_year"] >= start_year]
        return [
            [r["week_str"], int(r["iso_year"]), int(r["iso_week"]), bool(idx >= n_obs), bool(n_obs - 2 <= idx < n_obs)]
            for idx, r in sub.iterrows()
        ]

    def vec_from_df(sub_df: pd.DataFrame) -> np.ndarray:
        arr = np.zeros(n_obs, dtype=float)
        if len(sub_df):
            for ws, cnt in zip(sub_df["week_str"], sub_df["n"]):
                idx = w_index.get(ws)
                if idx is not None:
                    arr[idx] = float(cnt)
        return arr

    # Helper to fit ALL / EESS / DOM for any grouping query
    def fit_grouped_with_lugar(sql: str, key_col: str, start_year: int = 2024) -> dict[str, dict]:
        df = con.execute(sql).fetchdf()
        df["week_str"] = pd.to_datetime(df["week_start"]).dt.strftime("%Y-%m-%d")
        out = {}
        for key, grp in df.groupby(key_col, sort=False):
            by_l = {}
            # ALL
            all_g = grp.groupby("week_str", as_index=False)["n"].sum()
            by_l["ALL"] = fit_serfling_fast(cal_df, vec_from_df(all_g), [2024, 2025], X_full, full_cal, start_year)
            # EESS & DOM
            for lk in ("EESS", "DOM"):
                sub = grp[grp["lugar_grp"] == lk]
                by_l[lk] = fit_serfling_fast(cal_df, vec_from_df(sub), [2024, 2025], X_full, full_cal, start_year)
            out[str(key)] = {
                "summary": {lk: by_l[lk][0] for lk in LUGAR_KEYS},
                "series": {lk: by_l[lk][1] for lk in LUGAR_KEYS},
            }
        return out

    # 1. National (2019-2027, both postcovid & precovid, plus EESS/DOM)
    nat_df = con.execute(
        "SELECT week_start, lugar_grp, COUNT(*) AS n FROM v_base GROUP BY 1, 2"
    ).fetchdf()
    nat_df["week_str"] = pd.to_datetime(nat_df["week_start"]).dt.strftime("%Y-%m-%d")
    nat_all_vec = vec_from_df(nat_df.groupby("week_str", as_index=False)["n"].sum())
    nat_eess_vec = vec_from_df(nat_df[nat_df["lugar_grp"] == "EESS"])
    nat_dom_vec = vec_from_df(nat_df[nat_df["lugar_grp"] == "DOM"])

    nat_post_all = fit_serfling_fast(cal_df, nat_all_vec, [2024, 2025], X_full, full_cal, start_year=2019, exclude_pre_dnie=True)
    nat_post_full_24_25 = fit_serfling_fast(cal_df, nat_all_vec, [2024, 2025], X_full, full_cal, start_year=2019, exclude_pre_dnie=False)
    nat_post_trend = fit_serfling_fast(cal_df, nat_all_vec, [2024, 2025], X_full, full_cal, start_year=2019, include_trend=True, exclude_pre_dnie=True)
    nat_pre_all = fit_serfling_fast(cal_df, nat_all_vec, [2018, 2019], X_full, full_cal, start_year=2019, exclude_pre_dnie=False)
    # 2018-2019 adjusted by INEI population growth (~+6.8% 2018.5->2026) and seasonally balanced post-DNIe SINADEF coverage ratio
    mean_18_19 = float(np.mean(nat_all_vec[cal_df["iso_year"].isin([2018, 2019]).values]))
    ytd_w = max(1, int(nat_post_all[0]["ytd_2026"]["weeks"]))
    mean_post_dnie = float(nat_post_all[0]["ytd_2026"]["expected"]) / ytd_w
    cov_pop_ratio = mean_post_dnie / max(1.0, mean_18_19)
    nat_pre_pop_only = fit_serfling_fast(cal_df, nat_all_vec, [2018, 2019], X_full, full_cal, start_year=2019, scale_factor=1.068, exclude_pre_dnie=False)
    nat_pre_cov_adj = fit_serfling_fast(cal_df, nat_all_vec, [2018, 2019], X_full, full_cal, start_year=2019, scale_factor=cov_pop_ratio, exclude_pre_dnie=False)
    nat_post_eess = fit_serfling_fast(cal_df, nat_eess_vec, [2024, 2025], X_full, full_cal, start_year=2019, exclude_pre_dnie=True)
    nat_post_dom = fit_serfling_fast(cal_df, nat_dom_vec, [2024, 2025], X_full, full_cal, start_year=2019, exclude_pre_dnie=True)

    baseline_sensitivity = [
        {
            "id": "post_dnie_24_25",
            "label": "Post-DNIe: SE 18-2024 a SE 52-2025 (principal)",
            "note": f"87 semanas consecutivas tras consolidarse la firma digital DNIe (RM 099-2024/MINSA; Vargas-Herrera et al. 2025). Excluye el bache pre-DNIe de ene–abr 2024 (φ = {nat_post_all[0]['phi']}).",
            "last_week": nat_post_all[0]["last_week"],
            "recent_12w": nat_post_all[0]["recent_12w"],
            "ytd_2026": nat_post_all[0]["ytd_2026"],
        },
        {
            "id": "post_24_25_full",
            "label": "2024–2025 completo (incluye SE 01–17 de 2024)",
            "note": f"Referencia sin excluir el bache pre-DNIe de ene–abr 2024 (eleva sobredispersión a φ = {nat_post_full_24_25[0]['phi']} y sesga hacia abajo la banda esperada del verano).",
            "last_week": nat_post_full_24_25[0]["last_week"],
            "recent_12w": nat_post_full_24_25[0]["recent_12w"],
            "ytd_2026": nat_post_full_24_25[0]["ytd_2026"],
        },
        {
            "id": "post_24_25_trend",
            "label": "Post-DNIe (SE 18-2024 a SE 52-2025) + tendencia lineal",
            "note": "Incluye deriva lineal dentro del período post-DNIe consolidado.",
            "last_week": nat_post_trend[0]["last_week"],
            "recent_12w": nat_post_trend[0]["recent_12w"],
            "ytd_2026": nat_post_trend[0]["ytd_2026"],
        },
        {
            "id": "pre_18_19_cov",
            "label": f"2018–2019 ajustado por población y cobertura (×{cov_pop_ratio:.2f})",
            "note": "Forma estacional prepandemia escalada al nivel de población y cobertura SINADEF post-DNIe.",
            "last_week": nat_pre_cov_adj[0]["last_week"],
            "recent_12w": nat_pre_cov_adj[0]["recent_12w"],
            "ytd_2026": nat_pre_cov_adj[0]["ytd_2026"],
        },
        {
            "id": "pre_18_19_pop",
            "label": "2018–2019 solo ajuste poblacional INEI (+6.8%)",
            "note": "No corrige expansión de cobertura SINADEF desde 2018–19 (tiende a sobreestimar exceso).",
            "last_week": nat_pre_pop_only[0]["last_week"],
            "recent_12w": nat_pre_pop_only[0]["recent_12w"],
            "ytd_2026": nat_pre_pop_only[0]["ytd_2026"],
        },
    ]

    # 2. 26 Regiones (LIMA METROPOLITANA + LIMA PROVINCIAS + 24 regiones) with ALL/EESS/DOM
    reg_map = fit_grouped_with_lugar(
        """
        SELECT region_26, week_start, lugar_grp, COUNT(*) AS n
        FROM v_base
        WHERE ubigeo_match_method IN ('EXACT_RENIEC', 'NAME_FALLBACK') AND region_26 IS NOT NULL
        GROUP BY 1, 2, 3
        """,
        "region_26",
        start_year=2024,
    )
    by_region = [{"region": k, **v} for k, v in reg_map.items()]
    by_region.sort(key=lambda x: x["summary"]["ALL"]["recent_12w"]["z_window"], reverse=True)

    # 3. 9 Tipologías PCM (Urbanidad) with ALL/EESS/DOM
    pcm_meta = con.execute(
        """
        SELECT tipologia_pcm, ANY_VALUE(categoria_pcm), ANY_VALUE(tipologia_desc), ANY_VALUE(tipologia_orden)
        FROM v_base WHERE tipologia_pcm <> 'SIN_CLASIFICAR' GROUP BY 1
        """
    ).fetchall()
    pcm_meta_map = {r[0]: {"categoria": r[1], "desc": r[2], "orden": int(r[3])} for r in pcm_meta}
    pcm_map = fit_grouped_with_lugar(
        """
        SELECT tipologia_pcm, week_start, lugar_grp, COUNT(*) AS n
        FROM v_base WHERE tipologia_pcm <> 'SIN_CLASIFICAR'
        GROUP BY 1, 2, 3
        """,
        "tipologia_pcm",
        start_year=2024,
    )
    by_pcm = [{"tipologia": k, **pcm_meta_map[k], **v} for k, v in pcm_map.items() if k in pcm_meta_map]
    by_pcm.sort(key=lambda x: x["orden"])

    # 4. 4 DIRIS de Lima Metropolitana with ALL/EESS/DOM
    diris_map = fit_grouped_with_lugar(
        """
        SELECT diris_lima, week_start, lugar_grp, COUNT(*) AS n
        FROM v_base WHERE diris_lima IS NOT NULL
        GROUP BY 1, 2, 3
        """,
        "diris_lima",
        start_year=2024,
    )
    by_diris = [{"diris": k, **v} for k, v in diris_map.items()]
    by_diris.sort(key=lambda x: x["summary"]["ALL"]["recent_12w"]["z_window"], reverse=True)

    # 5. 43 Distritos de Lima Metropolitana with ALL/EESS/DOM
    lima_dist_meta = con.execute(
        """
        SELECT ubigeo_inei, ANY_VALUE(distrito_inei), ANY_VALUE(diris_lima)
        FROM v_base WHERE ubigeo_inei LIKE '1501%' GROUP BY 1
        """
    ).fetchall()
    ld_meta_map = {r[0]: {"distrito": r[1], "diris": r[2]} for r in lima_dist_meta}
    ld_map = fit_grouped_with_lugar(
        """
        SELECT ubigeo_inei, week_start, lugar_grp, COUNT(*) AS n
        FROM v_base WHERE ubigeo_inei LIKE '1501%'
        GROUP BY 1, 2, 3
        """,
        "ubigeo_inei",
        start_year=2024,
    )
    by_lima_district = [{"ubigeo": k, **ld_meta_map[k], **v} for k, v in ld_map.items() if k in ld_meta_map]
    by_lima_district.sort(key=lambda x: x["summary"]["ALL"]["recent_12w"]["z_window"], reverse=True)

    # 6. 5 Grupos de edad (Nacional) with ALL/EESS/DOM
    age_map = fit_grouped_with_lugar(
        """
        SELECT grupo_edad, week_start, lugar_grp, COUNT(*) AS n
        FROM v_base WHERE grupo_edad <> 'SIN_REGISTRO'
        GROUP BY 1, 2, 3
        """,
        "grupo_edad",
        start_year=2024,
    )
    by_age = [{"grupo_edad": g, **age_map[g]} for g in AGE_ORDER if g in age_map]

    # 6b. Sexo (Nacional: MASCULINO / FEMENINO) with ALL/EESS/DOM
    sex_map = fit_grouped_with_lugar(
        """
        SELECT sexo_grp, week_start, lugar_grp, COUNT(*) AS n
        FROM v_base WHERE sexo_grp IN ('MASCULINO', 'FEMENINO')
        GROUP BY 1, 2, 3
        """,
        "sexo_grp",
        start_year=2024,
    )
    by_sex = [{"sexo": s, **sex_map[s]} for s in ("MASCULINO", "FEMENINO") if s in sex_map]

    # 6b2. Tipo de seguro (Nacional, Regiones y DIRIS) — 4 subsistemas clave para filtro en Detectar
    SEG_FILTER_ORDER = ["SIS", "ESSALUD", "PRIVADOS", "SANIDADES"]
    seg4_expr = """
        CASE
          WHEN seguro_grp = 'SIS' THEN 'SIS'
          WHEN seguro_grp = 'ESSALUD' THEN 'ESSALUD'
          WHEN seguro_grp = 'PRIVADOS' THEN 'PRIVADOS'
          WHEN seguro_grp IN ('SANIDAD PNP', 'SANIDAD FF.AA.') THEN 'SANIDADES'
          ELSE NULL
        END
    """
    seg_nat_map = fit_grouped_with_lugar(
        f"""
        SELECT {seg4_expr} AS seg4, week_start, lugar_grp, COUNT(*) AS n
        FROM v_base
        WHERE {seg4_expr} IS NOT NULL
        GROUP BY 1, 2, 3
        """,
        "seg4",
        start_year=2024,
    )
    by_seguro = [{"seguro": s, **seg_nat_map[s]} for s in SEG_FILTER_ORDER if s in seg_nat_map]

    rseg_df = con.execute(
        f"""
        SELECT region_26, {seg4_expr} AS seg4, week_start, COUNT(*) AS n
        FROM v_base
        WHERE ubigeo_match_method IN ('EXACT_RENIEC', 'NAME_FALLBACK')
          AND region_26 IS NOT NULL AND {seg4_expr} IS NOT NULL
        GROUP BY 1, 2, 3
        """
    ).fetchdf()
    rseg_df["week_str"] = pd.to_datetime(rseg_df["week_start"]).dt.strftime("%Y-%m-%d")
    region_seguro_series = {}
    for reg_obj in by_region:
        reg = reg_obj["region"]
        r_sub = rseg_df[rseg_df["region_26"] == reg]
        for sg in SEG_FILTER_ORDER:
            g_sub = r_sub[r_sub["seg4"] == sg]
            summ, ser = fit_serfling_fast(cal_df, vec_from_df(g_sub), [2024, 2025], X_full, full_cal, start_year=2024)
            region_seguro_series[f"{reg}||{sg}"] = {"summary": summ, "series": ser}

    dseg_df = con.execute(
        f"""
        SELECT diris_lima, {seg4_expr} AS seg4, week_start, COUNT(*) AS n
        FROM v_base
        WHERE diris_lima IS NOT NULL AND {seg4_expr} IS NOT NULL
        GROUP BY 1, 2, 3
        """
    ).fetchdf()
    dseg_df["week_str"] = pd.to_datetime(dseg_df["week_start"]).dt.strftime("%Y-%m-%d")
    diris_seguro_series = {}
    for d_obj in by_diris:
        dk = d_obj["diris"]
        d_sub = dseg_df[dseg_df["diris_lima"] == dk]
        for sg in SEG_FILTER_ORDER:
            g_sub = d_sub[d_sub["seg4"] == sg]
            summ, ser = fit_serfling_fast(cal_df, vec_from_df(g_sub), [2024, 2025], X_full, full_cal, start_year=2024)
            diris_seguro_series[f"{dk}||{sg}"] = {"summary": summ, "series": ser}

    # 6c. CROSS-TAB: Región (26) × Sexo (2)
    rs_df = con.execute(
        """
        SELECT region_26, sexo_grp, week_start, COUNT(*) AS n
        FROM v_base
        WHERE ubigeo_match_method IN ('EXACT_RENIEC', 'NAME_FALLBACK')
          AND region_26 IS NOT NULL AND sexo_grp IN ('MASCULINO', 'FEMENINO')
        GROUP BY 1, 2, 3
        """
    ).fetchdf()
    rs_df["week_str"] = pd.to_datetime(rs_df["week_start"]).dt.strftime("%Y-%m-%d")
    region_sex_series = {}
    for reg_obj in by_region:
        reg = reg_obj["region"]
        r_sub = rs_df[rs_df["region_26"] == reg]
        for s in ("MASCULINO", "FEMENINO"):
            s_sub = r_sub[r_sub["sexo_grp"] == s]
            summ, ser = fit_serfling_fast(cal_df, vec_from_df(s_sub), [2024, 2025], X_full, full_cal, start_year=2024)
            region_sex_series[f"{reg}||{s}"] = {"summary": summ, "series": ser}

    # 7. CROSS-TAB: Región (26) × Grupo de edad (5) — full weekly series + 12w matrix!
    ra_df = con.execute(
        """
        SELECT region_26, grupo_edad, week_start, COUNT(*) AS n
        FROM v_base
        WHERE ubigeo_match_method IN ('EXACT_RENIEC', 'NAME_FALLBACK')
          AND region_26 IS NOT NULL AND grupo_edad <> 'SIN_REGISTRO'
        GROUP BY 1, 2, 3
        """
    ).fetchdf()
    ra_df["week_str"] = pd.to_datetime(ra_df["week_start"]).dt.strftime("%Y-%m-%d")

    region_age_matrix = []
    region_age_series = {}
    for reg_obj in by_region:
        reg = reg_obj["region"]
        row_cells = {}
        r_sub = ra_df[ra_df["region_26"] == reg]
        for g in AGE_ORDER:
            g_sub = r_sub[r_sub["grupo_edad"] == g]
            summ, ser = fit_serfling_fast(cal_df, vec_from_df(g_sub), [2024, 2025], X_full, full_cal, start_year=2024)
            row_cells[g] = summ["recent_12w"]
            region_age_series[f"{reg}||{g}"] = {"summary": summ, "series": ser}
        region_age_matrix.append(
            {
                "region": reg,
                "all_12w": reg_obj["summary"]["ALL"]["recent_12w"],
                "eess_12w": reg_obj["summary"]["EESS"]["recent_12w"],
                "dom_12w": reg_obj["summary"]["DOM"]["recent_12w"],
                "by_age": row_cells,
            }
        )

    # 8. CROSS-TAB: DIRIS Lima (4) × Grupo de edad (5)
    da_df = con.execute(
        """
        SELECT diris_lima, grupo_edad, week_start, COUNT(*) AS n
        FROM v_base
        WHERE diris_lima IS NOT NULL AND grupo_edad <> 'SIN_REGISTRO'
        GROUP BY 1, 2, 3
        """
    ).fetchdf()
    da_df["week_str"] = pd.to_datetime(da_df["week_start"]).dt.strftime("%Y-%m-%d")
    diris_age_series = {}
    for d_obj in by_diris:
        dk = d_obj["diris"]
        d_sub = da_df[da_df["diris_lima"] == dk]
        for g in AGE_ORDER:
            g_sub = d_sub[d_sub["grupo_edad"] == g]
            summ, ser = fit_serfling_fast(cal_df, vec_from_df(g_sub), [2024, 2025], X_full, full_cal, start_year=2024)
            diris_age_series[f"{dk}||{g}"] = {"summary": summ, "series": ser}

    # 8B. MULTI-TERRITORY MATRIX (7 axes × 4 windows: 12w, 8w, 4w, 1w × 8 cols: ALL/EESS/DOM + 5 ages)
    WIN_KEYS = (("12w", "recent_12w"), ("8w", "recent_8w"), ("4w", "recent_4w"), ("1w", "last_week"))

    def pack_cell(d: dict) -> list:
        return [d["p_score_pct"], d["excess"], d["z_window"], d["observed"], d["expected"]]

    def pack_4w_from_summary(summ: dict) -> dict:
        return {wk: pack_cell(summ[sk]) for wk, sk in WIN_KEYS}

    def fit_4w_vec(vec: np.ndarray) -> dict:
        summ, _ = fit_serfling_fast(cal_df, vec, [2024, 2025], X_full, full_cal, start_year=2024)
        return pack_4w_from_summary(summ)

    def build_matrix_from_df(df_sub: pd.DataFrame, key_col: str, meta_rows: list[dict]) -> list[dict]:
        """Builds compact 4-window x 8-column rows for any grouping key."""
        out_rows = []
        if len(df_sub):
            df_sub = df_sub.copy()
            df_sub["week_str"] = pd.to_datetime(df_sub["week_start"]).dt.strftime("%Y-%m-%d")
        grp_map = {str(k): g for k, g in df_sub.groupby(key_col, sort=False)} if len(df_sub) else {}
        for mr in meta_rows:
            k = str(mr["key"])
            g = grp_map.get(k)
            if g is None or len(g) == 0:
                continue
            cols_w = {wk: {} for wk, _ in WIN_KEYS}
            # ALL, EESS, DOM
            all_4 = fit_4w_vec(vec_from_df(g.groupby("week_str", as_index=False)["n"].sum()))
            eess_4 = fit_4w_vec(vec_from_df(g[g["lugar_grp"] == "EESS"].groupby("week_str", as_index=False)["n"].sum()))
            dom_4 = fit_4w_vec(vec_from_df(g[g["lugar_grp"] == "DOM"].groupby("week_str", as_index=False)["n"].sum()))
            for wk, _ in WIN_KEYS:
                cols_w[wk]["ALL"] = all_4[wk]
                cols_w[wk]["EESS"] = eess_4[wk]
                cols_w[wk]["DOM"] = dom_4[wk]
            for ag in AGE_ORDER:
                ag_4 = fit_4w_vec(vec_from_df(g[g["grupo_edad"] == ag].groupby("week_str", as_index=False)["n"].sum()))
                for wk, _ in WIN_KEYS:
                    cols_w[wk][ag] = ag_4[wk]
            row_d = {
                "key": k,
                "label": mr["label"],
                "sub": mr.get("sub", ""),
                "pinned": bool(mr.get("pinned", False)),
                "jump_tab": mr.get("jump_tab", ""),
                "jump_key": mr.get("jump_key", ""),
                "w": cols_w,
            }
            out_rows.append(row_d)
        return out_rows

    # (1) Regiones (26) — reuse already-fitted by_region & region_age_series!
    mx_regiones = []
    for reg_obj in by_region:
        reg = reg_obj["region"]
        cols_w = {wk: {} for wk, _ in WIN_KEYS}
        for wk, sk in WIN_KEYS:
            cols_w[wk]["ALL"] = pack_cell(reg_obj["summary"]["ALL"][sk])
            cols_w[wk]["EESS"] = pack_cell(reg_obj["summary"]["EESS"][sk])
            cols_w[wk]["DOM"] = pack_cell(reg_obj["summary"]["DOM"][sk])
            for ag in AGE_ORDER:
                cols_w[wk][ag] = pack_cell(region_age_series[f"{reg}||{ag}"]["summary"][sk])
        mx_regiones.append({
            "key": reg, "label": reg, "sub": "", "pinned": False,
            "jump_tab": "reg", "jump_key": reg, "w": cols_w,
        })

    # (2) Urbanidad PCM (9)
    pcm_full_df = con.execute(
        """
        SELECT tipologia_pcm, week_start, lugar_grp, grupo_edad, COUNT(*) AS n
        FROM v_base
        WHERE tipologia_pcm IS NOT NULL
        GROUP BY 1, 2, 3, 4
        """
    ).fetchdf()
    mx_urbanidad = build_matrix_from_df(
        pcm_full_df,
        "tipologia_pcm",
        [
            {"key": p["tipologia"], "label": f"{p['tipologia']} · {p['desc']}", "sub": p.get("categoria", ""), "jump_tab": "pcm", "jump_key": p["tipologia"]}
            for p in by_pcm
        ],
    )

    # (3) 43 Distritos de Lima Metropolitana
    ld_full_df = con.execute(
        """
        SELECT ubigeo_inei, week_start, lugar_grp, grupo_edad, COUNT(*) AS n
        FROM v_base
        WHERE diris_lima IS NOT NULL
        GROUP BY 1, 2, 3, 4
        """
    ).fetchdf()
    mx_lima_dist = build_matrix_from_df(
        ld_full_df,
        "ubigeo_inei",
        [
            {"key": d["ubigeo"], "label": d["distrito"], "sub": d["diris"], "jump_tab": "lima43", "jump_key": d["ubigeo"]}
            for d in by_lima_district
        ],
    )

    # (4) 4 DIRIS de Lima — reuse already-fitted by_diris & diris_age_series!
    mx_diris = []
    for d_obj in by_diris:
        dk = d_obj["diris"]
        cols_w = {wk: {} for wk, _ in WIN_KEYS}
        for wk, sk in WIN_KEYS:
            cols_w[wk]["ALL"] = pack_cell(d_obj["summary"]["ALL"][sk])
            cols_w[wk]["EESS"] = pack_cell(d_obj["summary"]["EESS"][sk])
            cols_w[wk]["DOM"] = pack_cell(d_obj["summary"]["DOM"][sk])
            for ag in AGE_ORDER:
                cols_w[wk][ag] = pack_cell(diris_age_series[f"{dk}||{ag}"]["summary"][sk])
        mx_diris.append({
            "key": dk, "label": dk, "sub": "Lima Metropolitana", "pinned": False,
            "jump_tab": "diris", "jump_key": dk, "w": cols_w,
        })

    # (5) Lima Metropolitana (Resumen total + 4 DIRIS)
    lima_row_base = next((r for r in mx_regiones if r["key"] == "LIMA METROPOLITANA"), None)
    mx_lima_metro = []
    if lima_row_base:
        mx_lima_metro.append({
            **lima_row_base,
            "label": "Lima Metropolitana (Total · 43 dist.)",
            "sub": "Resumen",
            "pinned": True,
        })
    mx_lima_metro.extend(mx_diris)

    # (6) Lima Metro + Callao (Total 50 dist. + Lima Metro + Callao + 7 distritos del Callao)
    lc_full_df = con.execute(
        """
        SELECT 'LIMA_CALLAO' AS grp_k, week_start, lugar_grp, grupo_edad, COUNT(*) AS n
        FROM v_base
        WHERE region_26 IN ('LIMA METROPOLITANA', 'CALLAO')
        GROUP BY 1, 2, 3, 4
        UNION ALL
        SELECT ubigeo_inei AS grp_k, week_start, lugar_grp, grupo_edad, COUNT(*) AS n
        FROM v_base
        WHERE region_26 = 'CALLAO' AND ubigeo_inei IS NOT NULL
        GROUP BY 1, 2, 3, 4
        """
    ).fetchdf()
    callao_dists = con.execute(
        """
        SELECT ubigeo_inei, ANY_VALUE(distrito_inei) AS dist, COUNT(*) AS n
        FROM v_base
        WHERE region_26 = 'CALLAO' AND ubigeo_inei IS NOT NULL AND anio = 2026
        GROUP BY 1 ORDER BY 3 DESC
        """
    ).fetchall()
    lc_tot_rows = build_matrix_from_df(
        lc_full_df[lc_full_df["grp_k"] == "LIMA_CALLAO"],
        "grp_k",
        [{"key": "LIMA_CALLAO", "label": "Lima Metro + Callao (Total · 50 dist.)", "sub": "Resumen", "pinned": True}],
    )
    callao_reg_row = next((r for r in mx_regiones if r["key"] == "CALLAO"), None)
    callao_dist_rows = build_matrix_from_df(
        lc_full_df[lc_full_df["grp_k"] != "LIMA_CALLAO"],
        "grp_k",
        [{"key": u, "label": dist, "sub": "Callao (distrito)"} for u, dist, _ in callao_dists],
    )
    mx_lima_callao = []
    mx_lima_callao.extend(lc_tot_rows)
    if lima_row_base:
        mx_lima_callao.append({**lima_row_base, "label": "Lima Metropolitana (43 dist.)", "sub": "Región", "pinned": True})
    if callao_reg_row:
        mx_lima_callao.append({**callao_reg_row, "label": "Callao (7 dist.)", "sub": "Región", "pinned": True})
    mx_lima_callao.extend(mx_diris)
    mx_lima_callao.extend(callao_dist_rows)

    # (7) 17 Ciudades principales (por código provincia INEI de 4 dígitos)
    MAJOR_CITIES = [
        ("1501", "Lima Metropolitana", "Lima · 43 dist.", "reg", "LIMA METROPOLITANA"),
        ("0701", "Callao", "Callao · 7 dist.", "reg", "CALLAO"),
        ("1301", "Trujillo", "La Libertad", "reg", "LA LIBERTAD"),
        ("0401", "Arequipa", "Arequipa", "reg", "AREQUIPA"),
        ("1401", "Chiclayo", "Lambayeque", "reg", "LAMBAYEQUE"),
        ("2001", "Piura", "Piura", "reg", "PIURA"),
        ("1201", "Huancayo", "Junín", "reg", "JUNIN"),
        ("1601", "Iquitos (Maynas)", "Loreto", "reg", "LORETO"),
        ("0218", "Chimbote (Santa)", "Áncash", "reg", "ANCASH"),
        ("2501", "Pucallpa (Crl. Portillo)", "Ucayali", "reg", "UCAYALI"),
        ("1101", "Ica", "Ica", "reg", "ICA"),
        ("0801", "Cusco", "Cusco", "reg", "CUSCO"),
        ("2006", "Sullana", "Piura", "reg", "PIURA"),
        ("2301", "Tacna", "Tacna", "reg", "TACNA"),
        ("2111", "Juliaca (San Román)", "Puno", "reg", "PUNO"),
        ("0601", "Cajamarca", "Cajamarca", "reg", "CAJAMARCA"),
        ("2209", "Tarapoto (San Martín)", "San Martín", "reg", "SAN MARTIN"),
    ]
    city_codes_sql = ",".join(f"'{c[0]}'" for c in MAJOR_CITIES)
    city_full_df = con.execute(
        f"""
        SELECT SUBSTR(ubigeo_inei, 1, 4) AS prov4, week_start, lugar_grp, grupo_edad, COUNT(*) AS n
        FROM v_base
        WHERE ubigeo_inei IS NOT NULL AND SUBSTR(ubigeo_inei, 1, 4) IN ({city_codes_sql})
        GROUP BY 1, 2, 3, 4
        """
    ).fetchdf()
    mx_ciudades = build_matrix_from_df(
        city_full_df,
        "prov4",
        [{"key": c[0], "label": c[1], "sub": c[2], "jump_tab": c[3], "jump_key": c[4]} for c in MAJOR_CITIES],
    )

    # (8) Tipo de seguro — en 3 ámbitos (Perú nacional, Costa 9, Lima Metropolitana)
    SEG_META = [
        {"key": "SIS", "label": "SIS", "sub": "Seguro Integral de Salud"},
        {"key": "ESSALUD", "label": "EsSalud", "sub": "Seguro Social de Salud"},
        {"key": "PRIVADOS", "label": "Seguros Privados", "sub": "EPS / Clínicas privadas"},
        {"key": "SANIDAD PNP", "label": "Sanidad PNP", "sub": "Policía Nacional del Perú"},
        {"key": "SANIDAD FF.AA.", "label": "Sanidad FF.AA.", "sub": "Ejército, FAP y Marina"},
        {"key": "IGNORADO", "label": "Ignorado", "sub": "Sin seguro declarado en acta"},
        {"key": "OTROS / USUARIO", "label": "Otros / Usuario", "sub": "Pago directo u otros"},
    ]
    seg_peru_df = con.execute(
        "SELECT seguro_grp, week_start, lugar_grp, grupo_edad, COUNT(*) AS n FROM v_base GROUP BY 1, 2, 3, 4"
    ).fetchdf()
    seg_costa_df = con.execute(
        """
        SELECT seguro_grp, week_start, lugar_grp, grupo_edad, COUNT(*) AS n
        FROM v_base
        WHERE region_26 IN ('TUMBES','PIURA','LAMBAYEQUE','LA LIBERTAD','ANCASH','LIMA METROPOLITANA','LIMA PROVINCIAS','CALLAO','ICA')
        GROUP BY 1, 2, 3, 4
        """
    ).fetchdf()
    seg_lima_df = con.execute(
        "SELECT seguro_grp, week_start, lugar_grp, grupo_edad, COUNT(*) AS n FROM v_base WHERE region_26 = 'LIMA METROPOLITANA' GROUP BY 1, 2, 3, 4"
    ).fetchdf()
    mx_seguro_peru = build_matrix_from_df(seg_peru_df, "seguro_grp", SEG_META)
    mx_seguro_costa = build_matrix_from_df(seg_costa_df, "seguro_grp", SEG_META)
    mx_seguro_lima = build_matrix_from_df(seg_lima_df, "seguro_grp", SEG_META)

    excess_matrix = {
        "windows": [
            {"id": "12w", "label": "Últ. 12 sem."},
            {"id": "8w", "label": "Últ. 8 sem."},
            {"id": "4w", "label": "Últ. 4 sem."},
            {"id": "1w", "label": f"Últ. sem. (SE {int(cal_df['iso_week'].iloc[-1])} prov.)"},
        ],
        "scopes": [
            {"id": "regiones", "label": "Regiones (26)", "col_title": "Región (26)"},
            {"id": "urbanidad", "label": "Urbanidad (PCM)", "col_title": "Tipología PCM (9)"},
            {"id": "lima_dist", "label": "Distritos Lima (43)", "col_title": "Distrito Lima (43)"},
            {"id": "diris", "label": "DIRIS Lima (4)", "col_title": "DIRIS Lima (4)"},
            {"id": "lima_metro", "label": "Lima Metro", "col_title": "Lima Metropolitana"},
            {"id": "lima_callao", "label": "Lima Metro + Callao", "col_title": "Lima Metro + Callao"},
            {"id": "ciudades", "label": "Ciudades (17)", "col_title": "Ciudad principal (17)"},
            {"id": "seguro", "label": "Tipo de seguro", "col_title": "Tipo de seguro (7)"},
        ],
        "rows": {
            "regiones": mx_regiones,
            "urbanidad": mx_urbanidad,
            "lima_dist": mx_lima_dist,
            "diris": mx_diris,
            "lima_metro": mx_lima_metro,
            "lima_callao": mx_lima_callao,
            "ciudades": mx_ciudades,
            "seguro_peru": mx_seguro_peru,
            "seguro_costa": mx_seguro_costa,
            "seguro_lima": mx_seguro_lima,
        },
    }

    # 9. Top 30 anomalous districts nationwide (last 12 complete weeks vs same post-DNIe ISO weeks)
    closed_end = last_complete_sun
    closed_start = closed_end - dt.timedelta(days=83)
    ic_weeks = sorted(
        set(int((closed_start + dt.timedelta(days=7 * k)).isocalendar().week) for k in range(12))
    )
    weeks_sql = ",".join(str(w) for w in ic_weeks)
    # Exact post-DNIe baseline denominator per week (2 years for SE>=18, 1 year [2025] for SE<18)
    post_dnie_year_avg = sum(2.0 if w >= 18 else 1.0 for w in ic_weeks) / max(1, len(ic_weeks))

    dist_anom_rows = con.execute(
        f"""
        WITH base AS (
          SELECT
            ubigeo_inei,
            ANY_VALUE(region_26) AS reg,
            ANY_VALUE(distrito_inei) AS dist,
            ANY_VALUE(tipologia_pcm) AS tip,
            SUM(CASE WHEN (iso_year = 2025 OR (iso_year = 2024 AND iso_week >= 18)) THEN 1 ELSE 0 END) / {post_dnie_year_avg:.6f} AS exp_12w,
            SUM(CASE WHEN fecha_defuncion BETWEEN DATE '{closed_start}' AND DATE '{closed_end}' THEN 1 ELSE 0 END) AS obs_12w,
            SUM(CASE WHEN fecha_defuncion BETWEEN DATE '{closed_start}' AND DATE '{closed_end}' AND lugar_grp = 'DOM' THEN 1 ELSE 0 END) AS dom_12w
          FROM v_base
          WHERE ubigeo_inei IS NOT NULL
            AND iso_week IN ({weeks_sql})
            AND (iso_year IN (2024, 2025) OR fecha_defuncion BETWEEN DATE '{closed_start}' AND DATE '{closed_end}')
          GROUP BY 1
        )
        SELECT
          ubigeo_inei, reg, dist, tip,
          obs_12w, ROUND(exp_12w, 1), ROUND(obs_12w - exp_12w, 1),
          ROUND(100.0 * (obs_12w - exp_12w) / NULLIF(exp_12w, 0), 1) AS p_score,
          ROUND((obs_12w - exp_12w) / SQRT(GREATEST(1.0, 1.5 * exp_12w)), 2) AS z_score,
          ROUND(100.0 * dom_12w / NULLIF(obs_12w, 0), 1) AS pct_dom
        FROM base
        WHERE exp_12w >= 25 AND obs_12w >= 30
        ORDER BY z_score DESC
        LIMIT 30
        """
    ).fetchall()
    top_districts = [
        {
            "ubigeo": r[0], "dep": r[1], "dist": r[2], "tipologia": r[3],
            "obs": int(r[4]), "exp": float(r[5]), "excess": float(r[6]),
            "p_score": float(r[7]), "z_score": float(r[8]), "pct_dom": float(r[9] or 0),
        }
        for r in dist_anom_rows
    ]

    # 10. Top CIE-10 chapters 2026 vs 2025 YTD
    cie_rows = con.execute(
        f"""
        SELECT
          substr(causa_a_cie10, 1, 1) AS letter,
          SUM(CASE WHEN anio = 2025 AND fecha_defuncion <= DATE '{last_complete_sun - dt.timedelta(days=365)}' THEN 1 ELSE 0 END) AS n_2025_ytd,
          SUM(CASE WHEN anio = 2026 AND fecha_defuncion <= DATE '{last_complete_sun}' THEN 1 ELSE 0 END) AS n_2026_ytd
        FROM v_base
        WHERE regexp_matches(COALESCE(causa_a_cie10, ''), '^[A-Z][0-9]{{2}}')
          AND anio IN (2025, 2026)
        GROUP BY 1 ORDER BY 3 DESC LIMIT 10
        """
    ).fetchall()
    CIE_LABELS = {
        "J": "Respiratorias (J00–J99)",
        "I": "Circulatorias / cardiovasculares (I00–I99)",
        "A": "Infecciosas y parasitarias (A00–A99)",
        "C": "Neoplasias malignas (C00–C97)",
        "K": "Sistema digestivo (K00–K93)",
        "R": "Síntomas y signos mal definidos (R00–R99)",
        "N": "Genitourinarias / renales (N00–N99)",
        "E": "Endocrinas y metabólicas (E00–E90)",
        "G": "Sistema nervioso (G00–G99)",
        "S": "Traumatismos / externas (S00–S99)",
        "B": "Infecciosas virales / otras (B00–B99)",
    }
    cie_compare = [
        {
            "letter": r[0], "label": CIE_LABELS.get(r[0], f"Capítulo {r[0]}"),
            "n_2025": int(r[1]), "n_2026": int(r[2]),
            "delta_pct": round(100.0 * (int(r[2]) - int(r[1])) / max(1, int(r[1])), 1),
        }
        for r in cie_rows
    ]

    # 11. Live Daily Pulse (last 45 calendar days through max_f, including open current ISO week)
    daily_days = 45
    daily_start = max_f - dt.timedelta(days=daily_days - 1)
    daily_dates = [(daily_start + dt.timedelta(days=i)).isoformat() for i in range(daily_days)]
    d_idx = {ds: i for i, ds in enumerate(daily_dates)}
    open_week_days = max(0, (max_f - last_complete_sun).days)
    open_week_start = last_complete_sun + dt.timedelta(days=1)
    open_iso_week = int(open_week_start.isocalendar().week)
    open_start_idx = d_idx.get(open_week_start.isoformat(), daily_days)

    con.execute(
        f"""
        CREATE TEMP VIEW v_daily AS
        WITH tmp_diris_map(ubigeo_inei, diris_lima) AS (VALUES {vals_sql})
        SELECT
          c.fecha_defuncion,
          CASE
            WHEN c.ubigeo_inei LIKE '1501%' THEN 'LIMA METROPOLITANA'
            WHEN c.ubigeo_inei LIKE '15%'   THEN 'LIMA PROVINCIAS'
            ELSE c.departamento_inei
          END AS region_26,
          c.ubigeo_inei,
          d.diris_lima,
          c.tipologia_pcm,
          CASE
            WHEN c.edad_anios IS NULL OR c.edad_anios < 0 OR c.edad_anios > 120 THEN 'SIN_REGISTRO'
            WHEN c.edad_anios < 6 THEN '0-5'
            WHEN c.edad_anios < 21 THEN '6-20'
            WHEN c.edad_anios < 60 THEN '21-59'
            WHEN c.edad_anios < 80 THEN '60-79'
            ELSE '80+'
          END AS grupo_edad,
          CASE
            WHEN UPPER(COALESCE(c.tipo_lugar, '')) = 'EESS' THEN 'EESS'
            WHEN UPPER(COALESCE(c.tipo_lugar, '')) = 'DOMICILIO' THEN 'DOM'
            ELSE 'OTRO'
          END AS lugar_grp,
          CASE
            WHEN UPPER(COALESCE(c.sexo, '')) LIKE 'MASC%' THEN 'MASCULINO'
            WHEN UPPER(COALESCE(c.sexo, '')) LIKE 'FEM%' THEN 'FEMENINO'
            ELSE 'SIN_REGISTRO'
          END AS sexo_grp
        FROM sinadef_consolidado c
        LEFT JOIN tmp_diris_map d ON c.ubigeo_inei = d.ubigeo_inei
        WHERE c.fecha_defuncion BETWEEN DATE '{daily_start}' AND DATE '{max_f}'
          AND c.ubigeo_match_method <> 'FOREIGN'
        """
    )

    def make_daily_entry(rows_list: list[tuple], exp_week: float) -> dict:
        arr = [0] * daily_days
        for fdt, cnt in rows_list:
            ix = d_idx.get(str(fdt)[:10])
            if ix is not None:
                arr[ix] = int(cnt)
        open_obs = int(sum(arr[open_start_idx:])) if open_week_days > 0 else 0
        # 7-day moving average ending 1 day before max_f (or at max_f if 1-day lag already minimal)
        # Keep full exact daily obs; UI displays both exact daily bars and 7d MA
        ma7_end_idx = max(6, daily_days - 2)  # excludes final day's heaviest 24h lag
        ma7_recent = round(sum(arr[ma7_end_idx - 6 : ma7_end_idx + 1]) / 7.0, 1)
        exp_daily = round(float(exp_week) / 7.0, 1)
        return {
            "obs": arr,
            "exp_daily": exp_daily,
            "open_obs": open_obs,
            "open_exp7": int(round(exp_week)),
            "ma7": ma7_recent,
            "ma7_pct": round(100.0 * (ma7_recent - exp_daily) / max(0.1, exp_daily), 1) if exp_daily > 0 else 0.0,
        }

    daily_series = {}
    # National ALL / EESS / DOM
    d_nat = con.execute("SELECT fecha_defuncion, lugar_grp, COUNT(*) FROM v_daily GROUP BY 1, 2").fetchall()
    d_nat_all = {}
    for fdt, lg, cnt in d_nat:
        d_nat_all[fdt] = d_nat_all.get(fdt, 0) + int(cnt)
    daily_series["NAT:ALL"] = make_daily_entry(list(d_nat_all.items()), nat_post_all[0]["last_week"]["expected"])
    daily_series["NAT:EESS"] = make_daily_entry([(f, c) for f, lg, c in d_nat if lg == "EESS"], nat_post_eess[0]["last_week"]["expected"])
    daily_series["NAT:DOM"] = make_daily_entry([(f, c) for f, lg, c in d_nat if lg == "DOM"], nat_post_dom[0]["last_week"]["expected"])

    # National by age & sex
    d_age = con.execute("SELECT grupo_edad, fecha_defuncion, COUNT(*) FROM v_daily WHERE grupo_edad <> 'SIN_REGISTRO' GROUP BY 1, 2").fetchall()
    for a_obj in by_age:
        g = a_obj["grupo_edad"]
        daily_series[f"NAT_AGE:{g}"] = make_daily_entry([(f, c) for gg, f, c in d_age if gg == g], a_obj["summary"]["ALL"]["last_week"]["expected"])
    d_sex = con.execute("SELECT sexo_grp, fecha_defuncion, COUNT(*) FROM v_daily WHERE sexo_grp <> 'SIN_REGISTRO' GROUP BY 1, 2").fetchall()
    for s_obj in by_sex:
        sx = s_obj["sexo"]
        daily_series[f"NAT_SEX:{sx}"] = make_daily_entry([(f, c) for ss, f, c in d_sex if ss == sx], s_obj["summary"]["ALL"]["last_week"]["expected"])

    # 26 Regions
    d_reg = con.execute("SELECT region_26, fecha_defuncion, COUNT(*) FROM v_daily WHERE region_26 IS NOT NULL GROUP BY 1, 2").fetchall()
    reg_grp_map: dict[str, list] = {}
    for rk, f, c in d_reg:
        reg_grp_map.setdefault(rk, []).append((f, c))
    for r_obj in by_region:
        rk = r_obj["region"]
        daily_series[f"REG:{rk}"] = make_daily_entry(reg_grp_map.get(rk, []), r_obj["summary"]["ALL"]["last_week"]["expected"])

    # 9 PCM typologies
    d_pcm = con.execute("SELECT tipologia_pcm, fecha_defuncion, COUNT(*) FROM v_daily WHERE tipologia_pcm IS NOT NULL GROUP BY 1, 2").fetchall()
    pcm_grp_map: dict[str, list] = {}
    for pk, f, c in d_pcm:
        pcm_grp_map.setdefault(pk, []).append((f, c))
    for p_obj in by_pcm:
        pk = p_obj["tipologia"]
        daily_series[f"PCM:{pk}"] = make_daily_entry(pcm_grp_map.get(pk, []), p_obj["summary"]["ALL"]["last_week"]["expected"])

    # 4 DIRIS Lima
    d_dir = con.execute("SELECT diris_lima, fecha_defuncion, COUNT(*) FROM v_daily WHERE diris_lima IS NOT NULL GROUP BY 1, 2").fetchall()
    dir_grp_map: dict[str, list] = {}
    for dk, f, c in d_dir:
        dir_grp_map.setdefault(dk, []).append((f, c))
    for d_obj in by_diris:
        dk = d_obj["diris"]
        daily_series[f"DIRIS:{dk}"] = make_daily_entry(dir_grp_map.get(dk, []), d_obj["summary"]["ALL"]["last_week"]["expected"])

    # 43 Lima Metro districts
    d_dist = con.execute("SELECT ubigeo_inei, fecha_defuncion, COUNT(*) FROM v_daily WHERE ubigeo_inei LIKE '1501%' GROUP BY 1, 2").fetchall()
    dist_grp_map: dict[str, list] = {}
    for uk, f, c in d_dist:
        dist_grp_map.setdefault(uk, []).append((f, c))
    for u_obj in by_lima_district:
        uk = u_obj["ubigeo"]
        daily_series[f"DIST:{uk}"] = make_daily_entry(dist_grp_map.get(uk, []), u_obj["summary"]["ALL"]["last_week"]["expected"])

    daily_pulse = {
        "dates": daily_dates,
        "max_date": str(max_f),
        "last_complete_sunday": str(last_complete_sun),
        "open_week_start": str(open_week_start),
        "open_week_days": open_week_days,
        "open_iso_week": open_iso_week,
        "lag_days": 2,
        "series": daily_series,
    }

    payload = {
        "meta": {
            "snapshot_date": str(snap_d),
            "max_fecha_raw": str(max_f),
            "last_complete_sunday": str(last_complete_sun),
            "anomaly_window": f"{closed_start} a {closed_end}",
            "pcm_norma": "RVM N.° 001-2025-PCM/DVGT (1,891 distritos)",
            "baseline_window": "SE 18-2024 a SE 52-2025 (87 semanas post-DNIe)",
            "model": "Regresión Quasi-Poisson armónica (tipo Serfling, 3 pares de Fourier; base post-DNIe SE 18-2024 a SE 52-2025) con bandas predictivas de sobredispersión de Pearson χ²/gl",
        },
        "daily_pulse": daily_pulse,
        "baseline_sensitivity": baseline_sensitivity,
        "axes": {
            "from_2019": cal_axis(2019),
            "from_2024": cal_axis(2024),
        },
        "national": {
            "postcovid_24_25": {
                "summary": {"ALL": nat_post_all[0], "EESS": nat_post_eess[0], "DOM": nat_post_dom[0]},
                "series": {"ALL": nat_post_all[1], "EESS": nat_post_eess[1], "DOM": nat_post_dom[1]},
            },
            "precovid_18_19": {
                "summary": {"ALL": nat_pre_all[0]},
                "series": {"ALL": nat_pre_all[1]},
            },
        },
        "by_region": by_region,
        "by_pcm": by_pcm,
        "by_diris": by_diris,
        "by_lima_district": by_lima_district,
        "by_age": by_age,
        "by_sex": by_sex,
        "by_seguro": by_seguro,
        "region_age_matrix": region_age_matrix,
        "excess_matrix": excess_matrix,
        "region_age_series": region_age_series,
        "region_sex_series": region_sex_series,
        "region_seguro_series": region_seguro_series,
        "diris_age_series": diris_age_series,
        "diris_seguro_series": diris_seguro_series,
        "top_districts": top_districts,
        "cie_compare": cie_compare,
    }

    WEB_DATA.mkdir(parents=True, exist_ok=True)
    out_path = WEB_DATA / "sinadef_analytics.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"[analytics] Wrote {out_path} ({out_path.stat().st_size:,} bytes) in {time.time()-t0:.1f}s")
    print("[analytics] Top 6 regions (26):", [(r["region"], r["summary"]["ALL"]["recent_12w"]["p_score_pct"], r["summary"]["EESS"]["recent_12w"]["p_score_pct"], r["summary"]["DOM"]["recent_12w"]["p_score_pct"]) for r in by_region[:6]])
    print("[analytics] Lima Provincias:", next((r["summary"]["ALL"]["recent_12w"] for r in by_region if r["region"] == "LIMA PROVINCIAS"), None))
    print("[analytics] 4 DIRIS Lima:", [(d["diris"], d["summary"]["ALL"]["recent_12w"]["p_score_pct"], d["summary"]["ALL"]["recent_12w"]["z_window"]) for d in by_diris])
    print("[analytics] Top 5 Lima Metro districts:", [(d["distrito"], d["diris"], d["summary"]["ALL"]["recent_12w"]["p_score_pct"], d["summary"]["ALL"]["recent_12w"]["z_window"]) for d in by_lima_district[:5]])
    con.close()


if __name__ == "__main__":
    main()
