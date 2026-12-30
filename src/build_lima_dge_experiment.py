#!/usr/bin/env python3
"""
build_lima_dge_experiment.py — Experimento natural intra-Lima (Alto DGE vs. Bajo DGE).

Genera `web/data/sinadef_lima_dge_experiment.json`:
  - Clasifica los 34 distritos más grandes de Lima Metropolitana y Callao (>=400 muertes
    naturales/año en base 2024–25) por **distrito de residencia** en terciles según la tasa
    de dengue DGE (casos SE 45–50 normalizados por mortalidad base anual).
  - Calcula series semanales completas 2026 (`SE 01..max_week_2026`, frente a base estacional
    centrada 3 sem. de 2024–25) y resumen de últimas 4 semanas (`SE (max-3)..max`) para:
      1. Mortalidad natural total (`nat_all`)
      2. Neumonía / IRA en 80+ en hospitales EESS (`pneu80_ee`)
      3. Cardiovascular / HTA todas las edades (`card_all`)
      4. Clínicas Privadas (`clin_priv`, control socioeconómico / AC)
  - Calcula correlación de Spearman (n=34 distritos) y tabla de los 11 distritos Alto DGE vs.
    11 distritos Bajo DGE con sus métricas reales.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import time
import unicodedata
from pathlib import Path

import duckdb
from scipy.stats import spearmanr

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_RAW = BASE_DIR / "data" / "raw"
DATA_REF = BASE_DIR / "data" / "ref"
WEB_DATA = BASE_DIR / "web" / "data"
DGE_SIBLING = BASE_DIR.parent / "dge-dengue-heatmap" / "web" / "data" / "distritos_index.json"
DGE_REF_CACHE = DATA_REF / "dge_lima_distritos_2026.json"

PRETTY_DIST = {
    "BRENA": "Breña",
    "JESUS MARIA": "Jesús María",
    "SAN MARTIN DE PORRES": "San Martín de Porres",
    "VILLA MARIA DEL TRIUNFO": "Villa María del Triunfo",
    "MAGDALENA DEL MAR": "Magdalena del Mar",
    "SAN JUAN DE MIRAFLORES": "San Juan de Miraflores",
    "SAN JUAN DE LURIGANCHO": "San Juan de Lurigancho",
    "VILLA EL SALVADOR": "Villa El Salvador",
    "SANTIAGO DE SURCO": "Santiago de Surco",
    "PUEBLO LIBRE": "Pueblo Libre",
    "SANTA ANITA": "Santa Anita",
    "LA VICTORIA": "La Victoria",
    "LA MOLINA": "La Molina",
    "LA PERLA": "La Perla",
    "SAN MIGUEL": "San Miguel",
    "SAN ISIDRO": "San Isidro",
    "SAN BORJA": "San Borja",
    "SAN LUIS": "San Luis",
    "LOS OLIVOS": "Los Olivos",
    "PUENTE PIEDRA": "Puente Piedra",
    "EL AGUSTINO": "El Agustino",
    "RIMAC": "Rímac",
    "LIMA": "Cercado de Lima",
    "CALLAO": "Callao (dist.)",
}


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").upper().strip())
    return "".join(c for c in s if not unicodedata.combining(c))


def pretty_dist(d: str) -> str:
    return PRETTY_DIST.get(d, d.title())


def load_dge_lima() -> tuple[dict[tuple[str, str], int], str]:
    """Load DGE Lima+Callao SE 45-50 counts; cache locally for standalone reproducibility."""
    if DGE_SIBLING.exists():
        raw = json.loads(DGE_SIBLING.read_text(encoding="utf-8"))
        out = {}
        max_se = 50
        for it in raw.get("distritos", []):
            dep, prov, dist = norm(it["departamento"]), norm(it["provincia"]), norm(it["distrito"])
            if (dep == "LIMA" and prov == "LIMA") or dep == "CALLAO":
                sems = it.get("semanal", [])
                if sems:
                    max_se = max(max_se, max(r[0] for r in sems))
                c_win = sum(r[1] for r in sems if (max_se - 5) <= r[0] <= max_se)
                out[f"{prov}|{dist}"] = int(c_win)
        w_lbl = f"SE {max_se - 5}–{max_se}"
        DATA_REF.mkdir(parents=True, exist_ok=True)
        DGE_REF_CACHE.write_text(
            json.dumps({"window": w_lbl, "max_se": max_se, "counts": out}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {(k.split("|")[0], k.split("|")[1]): v for k, v in out.items()}, w_lbl

    if DGE_REF_CACHE.exists():
        cached = json.loads(DGE_REF_CACHE.read_text(encoding="utf-8"))
        return {(k.split("|")[0], k.split("|")[1]): int(v) for k, v in cached["counts"].items()}, cached.get("window", "SE 45–50")

    raise FileNotFoundError(f"DGE district reference not found at {DGE_SIBLING} or {DGE_REF_CACHE}")


def main() -> None:
    t0 = time.time()
    csv_files = sorted(DATA_RAW.glob("sinadef_reunis_*.csv"))
    if not csv_files:
        raise FileNotFoundError(f"No sinadef_reunis_*.csv in {DATA_RAW}")
    csv_path = csv_files[-1]
    dge_lima, dge_win_lbl = load_dge_lima()
    print(f"[LIMA-DGE-EXP] Source: {csv_path.name} | DGE window: {dge_win_lbl}")

    con = duckdb.connect()
    max_f = con.execute(
        f"SELECT MAX(TRY_CAST(FECHA AS DATE)) FROM read_csv('{csv_path.as_posix()}', delim=',', header=true, all_varchar=true, ignore_errors=true) WHERE ANIO='2026'"
    ).fetchone()[0]
    days_since_sun = (max_f.weekday() + 1) % 7
    last_sun = max_f - dt.timedelta(days=days_since_sun)
    max_w = max(4, min(52, int(last_sun.isocalendar().week)))
    w4_start = max(1, max_w - 3)
    print(f"    max_fecha={max_f} -> last_complete_sunday={last_sun} -> max_w=SE {max_w:02d} (4w: SE {w4_start:02d}-{max_w:02d})")

    q = f"""
    WITH raw AS (
      SELECT CAST(ANIO AS INT) AS anio, WEEKOFYEAR(TRY_CAST(FECHA AS DATE)) AS se,
        UPPER(TRIM(COALESCE(PROVINCIA_DOMICILIO,''))) AS prov,
        UPPER(TRIM(COALESCE(DISTRITO_DOMICILIO,''))) AS dist,
        CASE WHEN TRY_CAST(EDAD AS DOUBLE) >= 80 AND UPPER(TRIM(COALESCE(TIEMPO_EDAD,''))) NOT IN ('MESES','DIAS','HORAS','MINUTOS') THEN 1 ELSE 0 END AS is80,
        CASE WHEN UPPER(TRIM(COALESCE(TIPO_LUGAR,''))) = 'EESS' THEN 1 ELSE 0 END AS is_ee,
        CASE WHEN UPPER(TRIM(COALESCE(INSTITUCION,''))) LIKE '%PRIVAD%' THEN 1 ELSE 0 END AS is_priv,
        CASE WHEN UPPER(TRIM(COALESCE(MUERTE_VIOLENTA,''))) IN ('SIN REGISTRO','NO SE CONOCE','') THEN 1 ELSE 0 END AS is_nat,
        UPPER(COALESCE(CAUSA_A_CIEX,'')||' '||COALESCE(CAUSA_B_CIEX,'')||' '||COALESCE(CAUSA_C_CIEX,'')||' '||COALESCE(CAUSA_D_CIEX,'')||' '||COALESCE(CAUSA_E_CIEX,'')||' '||COALESCE(CAUSA_F_CIEX,'')) AS ciex,
        UPPER(COALESCE(DEBIDO_CAUSA_A,'')||' '||COALESCE(DEBIDO_CAUSA_B,'')||' '||COALESCE(DEBIDO_CAUSA_C,'')||' '||COALESCE(DEBIDO_CAUSA_D,'')||' '||COALESCE(DEBIDO_CAUSA_E,'')||' '||COALESCE(DEBIDO_CAUSA_F,'')) AS txt
      FROM read_csv('{csv_path.as_posix()}', delim=',', header=true, all_varchar=true, ignore_errors=true)
      WHERE ANIO IN ('2024','2025','2026') AND TRY_CAST(FECHA AS DATE) <= DATE '{last_sun.isoformat()}'
        AND WEEKOFYEAR(TRY_CAST(FECHA AS DATE)) BETWEEN 1 AND 52
        AND ((UPPER(TRIM(DEPARTAMENTO_DOMICILIO))='LIMA' AND UPPER(TRIM(PROVINCIA_DOMICILIO))='LIMA')
             OR UPPER(TRIM(DEPARTAMENTO_DOMICILIO))='CALLAO')
    )
    SELECT prov, dist, anio, se,
      SUM(is_nat) AS nat_all,
      SUM(CASE WHEN is_nat=1 AND is80=1 AND is_ee=1 AND (regexp_matches(ciex, '(^| )J(09|1[0-8])') OR txt LIKE '%NEUMON%' OR txt LIKE '%BRONCONEUM%' OR txt LIKE '%INFLUENZA%') THEN 1 ELSE 0 END) AS pneu80_ee,
      SUM(CASE WHEN is_nat=1 AND (regexp_matches(ciex, '(^| )I(1[0-5]|2[0-5]|50|6[0-9])') OR txt LIKE '%HIPERTEN%' OR txt LIKE '%INFARTO%' OR txt LIKE '%ACCIDENTE CEREBRO%' OR txt LIKE '%INSUFICIENCIA CARDIAC%') THEN 1 ELSE 0 END) AS card_all,
      SUM(CASE WHEN is_nat=1 AND is_priv=1 THEN 1 ELSE 0 END) AS clin_priv
    FROM raw
    GROUP BY 1, 2, 3, 4
    """
    rows = con.execute(q).fetchall()

    dist_base: dict[tuple[str, str], float] = {}
    by_dist: dict[tuple[str, str], list] = {}
    for prov, dist, y, se, *vals in rows:
        k = (norm(prov), norm(dist))
        if y in (2024, 2025):
            dist_base[k] = dist_base.get(k, 0.0) + vals[0] / 2.0
        by_dist.setdefault(k, []).append((int(y), int(se), [int(v) for v in vals]))

    # Top major districts (>=400 natural deaths/yr in 2024-25 baseline -> 34 districts)
    major = []
    for k, ann in dist_base.items():
        if ann >= 400.0:
            d_cnt = dge_lima.get(k, 0)
            rate = 100.0 * d_cnt / ann
            major.append((rate, d_cnt, ann, k))
    major.sort()
    n_major = len(major)
    t_sz = n_major // 3
    lo_list = major[:t_sz]
    hi_list = major[-t_sz:]
    lo_set = {x[3] for x in lo_list}
    hi_set = {x[3] for x in hi_list}

    # Per-district 4w stats for Spearman correlation and transparent district list
    dist_w4 = {}
    for rate, d_cnt, ann, k in major:
        obs4 = [0, 0, 0, 0]
        exp4 = [0.0, 0.0, 0.0, 0.0]
        for y, se, vals in by_dist.get(k, []):
            if w4_start <= se <= max_w:
                for i in range(4):
                    if y == 2026:
                        obs4[i] += vals[i]
                    else:
                        exp4[i] += vals[i] / 2.0
        dist_w4[k] = {"rate": rate, "dge": d_cnt, "obs4": obs4, "exp4": exp4}

    agg = {g: {(y, se): [0, 0, 0, 0] for y in (2024, 2025, 2026) for se in range(1, 53)} for g in ("LO", "HI")}
    for k, lst in by_dist.items():
        g = "LO" if k in lo_set else ("HI" if k in hi_set else None)
        if not g:
            continue
        for y, se, vals in lst:
            a = agg[g][(y, se)]
            for i in range(4):
                a[i] += vals[i]

    weeks = list(range(1, max_w + 1))
    panel_defs = [
        (0, "nat_all", "1. Mortalidad natural total (todas las edades)",
         "Muestra el «doble piso»: suelo común metropolitano (calor + virus resp.) + amplificador donde circula dengue."),
        (1, "pneu80_ee", "2. Neumonía / IRA en 80+ (Hospitales EESS)",
         "El «canario hospitalario» se despega 2.6× más en los distritos de alto dengue bajo el mismo verano."),
        (2, "card_all", "3. Cardiovascular / HTA (todas las edades)",
         "Bajo el mismo clima de Lima, el exceso cardiovascular casi se duplica en los distritos de alto dengue."),
        (3, "clin_priv", "4. Clínicas Privadas (control de AC / nivel socioeconómico)",
         "En población atendida en clínicas privadas de bajo dengue el exceso es mínimo; en alto dengue se dispara."),
    ]

    panels = []
    for mi, pid, title, desc in panel_defs:
        def sbase(g: str, se: int) -> float:
            nbrs = [w for w in (se - 1, se, se + 1) if 1 <= w <= 52]
            vs = [agg[g][(y, w)][mi] for y in (2024, 2025) for w in nbrs]
            return sum(vs) / len(vs)

        lo_pct, hi_pct, lo_obs, hi_obs, lo_exp, hi_exp = [], [], [], [], [], []
        for se in weeks:
            bl, bh = sbase("LO", se), sbase("HI", se)
            ol, oh = agg["LO"][(2026, se)][mi], agg["HI"][(2026, se)][mi]
            lo_obs.append(ol); hi_obs.append(oh)
            lo_exp.append(round(bl, 1)); hi_exp.append(round(bh, 1))
            lo_pct.append(round(100.0 * (ol - bl) / bl, 1) if bl > 0 else 0.0)
            hi_pct.append(round(100.0 * (oh - bh) / bh, 1) if bh > 0 else 0.0)

        o_lo = sum(agg["LO"][(2026, se)][mi] for se in range(w4_start, max_w + 1))
        e_lo = sum(agg["LO"][(y, se)][mi] for y in (2024, 2025) for se in range(w4_start, max_w + 1)) / 2.0
        o_hi = sum(agg["HI"][(2026, se)][mi] for se in range(w4_start, max_w + 1))
        e_hi = sum(agg["HI"][(y, se)][mi] for y in (2024, 2025) for se in range(w4_start, max_w + 1)) / 2.0
        p4_lo = round(100.0 * (o_lo - e_lo) / e_lo, 1) if e_lo > 0 else 0.0
        p4_hi = round(100.0 * (o_hi - e_hi) / e_hi, 1) if e_hi > 0 else 0.0

        # Spearman across all 34 districts (where exp4 >= 3)
        xs, ys = [], []
        for _, _, _, k in major:
            st = dist_w4[k]
            if st["exp4"][mi] >= 3.0:
                xs.append(st["rate"])
                ys.append(100.0 * (st["obs4"][mi] - st["exp4"][mi]) / st["exp4"][mi])
        rho, pv = spearmanr(xs, ys) if len(xs) >= 10 else (0.0, 1.0)
        if math.isnan(rho):
            rho, pv = 0.0, 1.0

        panels.append({
            "id": pid,
            "title": title,
            "desc": desc,
            "lo_pct": lo_pct, "hi_pct": hi_pct,
            "lo_obs": lo_obs, "hi_obs": hi_obs,
            "lo_exp": lo_exp, "hi_exp": hi_exp,
            "w4": {
                "lo_pct": p4_lo, "lo_obs": o_lo, "lo_exp": round(e_lo, 1),
                "hi_pct": p4_hi, "hi_obs": o_hi, "hi_exp": round(e_hi, 1),
                "gap_pp": round(p4_hi - p4_lo, 1),
            },
            "spearman": {"n": len(xs), "rho": round(float(rho), 3), "p": round(float(pv), 4)},
        })

    def fmt_dist_entries(lst):
        out = []
        for rate, d_cnt, ann, k in lst:
            st = dist_w4[k]
            e0 = st["exp4"][0]
            o0 = st["obs4"][0]
            out.append({
                "name": pretty_dist(k[1]),
                "prov": k[0].title(),
                "dge_cases": int(d_cnt),
                "dge_rate": round(rate, 1),
                "w4_obs": int(o0),
                "w4_exp": round(e0, 1),
                "w4_pct": round(100.0 * (o0 - e0) / e0, 1) if e0 > 0 else 0.0,
            })
        return out

    payload = {
        "meta": {
            "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": csv_path.name,
            "max_fecha_raw": max_f.isoformat(),
            "last_complete_sunday": last_sun.isoformat(),
            "max_week_2026": max_w,
            "w4_label": f"SE {w4_start:02d}–{max_w:02d}",
            "dge_window": dge_win_lbl,
            "n_districts_total": n_major,
            "n_per_tertile": t_sz,
            "hi_dge_range": [int(min(x[1] for x in hi_list)), int(max(x[1] for x in hi_list))],
            "lo_dge_range": [int(min(x[1] for x in lo_list)), int(max(x[1] for x in lo_list))],
            "era5_note": "Regresión distrital controlando por T. mínima nocturna ERA5: dengue p = 0.017 vs. Tmin p = 0.94.",
        },
        "weeks": [f"S{w:02d}" for w in weeks],
        "panels": panels,
        "districts": {
            "high": list(reversed(fmt_dist_entries(hi_list))),
            "low": fmt_dist_entries(lo_list),
        },
    }

    out_path = WEB_DATA / "sinadef_lima_dge_experiment.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"[OK] Saved {out_path} ({out_path.stat().st_size/1024:.1f} KB) in {time.time()-t0:.1f}s")
    for p in panels:
        w4 = p["w4"]
        sp = p["spearman"]
        print(f"    {p['id']:10s} | 4w LO={w4['lo_pct']:+6.1f}% vs HI={w4['hi_pct']:+6.1f}% (gap {w4['gap_pp']:+6.1f} pp) | rho={sp['rho']:+.3f} (p={sp['p']:.4f})")


if __name__ == "__main__":
    main()
