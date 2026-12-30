#!/usr/bin/env python3
"""
build_ecnt_2018_2026.py — Serie histórica semanal 2018–2026 de defunciones con mención de
enfermedades crónicas y respiratorias agudas (A–F) en SINADEF.

Genera `web/data/sinadef_ecnt_2018_2026.json` (carga lazy bajo demanda en Explorar -> Crónicas 2018-2026):
  - 5 condiciones (menciones A–F): Diabetes (E10–E14), Cardiovascular/HTA (I10–I69),
    Enfermedad Renal (N17–N19), Neumonía/IRA (J09–J18) y Neoplasias/Cáncer (C00–C97, control).
  - 4 Macroterritorios (PERU, COSTA_9, LIMA_CALLAO, SIERRA_SELVA) + 26 Regiones + 4 DIRIS de Lima.
  - Sub-filtros cruzados (para PERU, COSTA_9, LIMA_CALLAO y REG:LIMA METROPOLITANA):
      * Edad: <60, 60-79, 80+
      * Lugar: EESS, DOM
      * Tipo de seguro: SIS, ESSALUD, PRIVADOS, SANIDADES
  - Separa cada semana en: total (`t`), mención COVID (`c`, dispersa) y mención Dengue (`d`, dispersa)
    para mostrar el "exceso silencioso" durante COVID (2020–2022) vs. Diciembre 2026.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import unicodedata
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_RAW = BASE_DIR / "data" / "raw"
WEB_DATA = BASE_DIR / "web" / "data"

COAST_9 = (
    "TUMBES", "PIURA", "LAMBAYEQUE", "LA LIBERTAD", "ANCASH",
    "LIMA METROPOLITANA", "LIMA PROVINCIAS", "CALLAO", "ICA",
)

DIRIS_BY_DIST = {
    # DIRIS Lima Norte (9)
    "ANCON": "DIRIS Lima Norte", "CARABAYLLO": "DIRIS Lima Norte", "COMAS": "DIRIS Lima Norte",
    "INDEPENDENCIA": "DIRIS Lima Norte", "LOS OLIVOS": "DIRIS Lima Norte", "PUENTE PIEDRA": "DIRIS Lima Norte",
    "RIMAC": "DIRIS Lima Norte", "SAN MARTIN DE PORRES": "DIRIS Lima Norte", "SANTA ROSA": "DIRIS Lima Norte",
    # DIRIS Lima Centro (14)
    "LIMA": "DIRIS Lima Centro", "BRENA": "DIRIS Lima Centro", "JESUS MARIA": "DIRIS Lima Centro",
    "LA VICTORIA": "DIRIS Lima Centro", "LINCE": "DIRIS Lima Centro", "MAGDALENA DEL MAR": "DIRIS Lima Centro",
    "MIRAFLORES": "DIRIS Lima Centro", "PUEBLO LIBRE": "DIRIS Lima Centro", "SAN BORJA": "DIRIS Lima Centro",
    "SAN ISIDRO": "DIRIS Lima Centro", "SAN JUAN DE LURIGANCHO": "DIRIS Lima Centro",
    "SAN LUIS": "DIRIS Lima Centro", "SAN MIGUEL": "DIRIS Lima Centro", "SURQUILLO": "DIRIS Lima Centro",
    # DIRIS Lima Este (7)
    "ATE": "DIRIS Lima Este", "CHACLACAYO": "DIRIS Lima Este", "CIENEGUILLA": "DIRIS Lima Este",
    "EL AGUSTINO": "DIRIS Lima Este", "LA MOLINA": "DIRIS Lima Este", "LURIGANCHO": "DIRIS Lima Este",
    "SANTA ANITA": "DIRIS Lima Este",
    # DIRIS Lima Sur (13)
    "BARRANCO": "DIRIS Lima Sur", "CHORRILLOS": "DIRIS Lima Sur", "LURIN": "DIRIS Lima Sur",
    "PACHACAMAC": "DIRIS Lima Sur", "PUCUSANA": "DIRIS Lima Sur", "PUNTA HERMOSA": "DIRIS Lima Sur",
    "PUNTA NEGRA": "DIRIS Lima Sur", "SAN BARTOLO": "DIRIS Lima Sur", "SAN JUAN DE MIRAFLORES": "DIRIS Lima Sur",
    "SANTA MARIA DEL MAR": "DIRIS Lima Sur", "SANTIAGO DE SURCO": "DIRIS Lima Sur",
    "VILLA EL SALVADOR": "DIRIS Lima Sur", "VILLA MARIA DEL TRIUNFO": "DIRIS Lima Sur",
}

CONDS = ["diab", "card", "ren", "pneu", "canc"]
SLICE_TERRS = {"PERU", "COSTA_9", "LIMA_CALLAO", "REG:LIMA METROPOLITANA"}
SLICE_KEYS = [
    "ALL",
    "AGE:<60", "AGE:60-79", "AGE:80+",
    "LUG:EESS", "LUG:DOM",
    "SEG:SIS", "SEG:ESSALUD", "SEG:PRIVADOS", "SEG:SANIDADES",
]


def norm_str(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").upper().strip())
    return "".join(c for c in s if not unicodedata.combining(c))


def to_sparse(arr: list[int]) -> list[list[int]]:
    return [[i, v] for i, v in enumerate(arr) if v > 0]


def main() -> None:
    t0 = time.time()
    csv_files = sorted(DATA_RAW.glob("sinadef_reunis_*.csv"))
    if not csv_files:
        raise FileNotFoundError(f"No sinadef_reunis_*.csv in {DATA_RAW}")
    csv_path = csv_files[-1]
    print(f"[ECNT 2018-2026] Source: {csv_path.name}")

    con = duckdb.connect()
    max_fecha_row = con.execute(
        f"SELECT MAX(TRY_CAST(FECHA AS DATE)) FROM read_csv('{csv_path.as_posix()}', delim=',', header=true, all_varchar=true, ignore_errors=true) WHERE ANIO='2026'"
    ).fetchone()
    max_f = max_fecha_row[0]
    days_since_sun = (max_f.weekday() + 1) % 7
    last_sun = max_f - dt.timedelta(days=days_since_sun)
    max_w_26 = max(1, min(52, int(last_sun.isocalendar().week)))
    print(f"    max_fecha={max_f} -> last_complete_sunday={last_sun} -> 2026 max_w=SE {max_w_26:02d}")

    q = f"""
    WITH raw AS (
      SELECT
        CAST(ANIO AS INT) AS anio,
        WEEKOFYEAR(TRY_CAST(FECHA AS DATE)) AS se,
        CASE
          WHEN UPPER(TRIM(DEPARTAMENTO_FALLECIMIENTO)) = 'LIMA' AND UPPER(TRIM(PROVINCIA_FALLECIMIENTO)) = 'LIMA' THEN 'LIMA METROPOLITANA'
          WHEN UPPER(TRIM(DEPARTAMENTO_FALLECIMIENTO)) = 'LIMA' THEN 'LIMA PROVINCIAS'
          ELSE UPPER(TRIM(COALESCE(DEPARTAMENTO_FALLECIMIENTO, 'SIN REGISTRO')))
        END AS region_26,
        UPPER(TRIM(COALESCE(DISTRITO_FALLECIMIENTO, ''))) AS dist_f,
        CASE
          WHEN UPPER(TRIM(COALESCE(TIEMPO_EDAD,''))) IN ('MESES','DIAS','HORAS','MINUTOS') THEN 'AGE:<60'
          WHEN TRY_CAST(EDAD AS DOUBLE) >= 80 THEN 'AGE:80+'
          WHEN TRY_CAST(EDAD AS DOUBLE) >= 60 THEN 'AGE:60-79'
          WHEN TRY_CAST(EDAD AS DOUBLE) >= 0 THEN 'AGE:<60'
          ELSE 'AGE:NR'
        END AS age_g,
        CASE
          WHEN UPPER(TRIM(COALESCE(TIPO_LUGAR,''))) = 'EESS' THEN 'LUG:EESS'
          WHEN UPPER(TRIM(COALESCE(TIPO_LUGAR,''))) = 'DOMICILIO' THEN 'LUG:DOM'
          ELSE 'LUG:OTRO'
        END AS lug_g,
        CASE
          WHEN UPPER(COALESCE(TIPO_SEGURO,'')) LIKE '%SIS%' THEN 'SEG:SIS'
          WHEN UPPER(COALESCE(TIPO_SEGURO,'')) LIKE '%ESSALUD%' THEN 'SEG:ESSALUD'
          WHEN UPPER(COALESCE(TIPO_SEGURO,'')) LIKE '%PRIVAD%' THEN 'SEG:PRIVADOS'
          WHEN UPPER(COALESCE(TIPO_SEGURO,'')) LIKE '%SANIDAD%' THEN 'SEG:SANIDADES'
          ELSE 'SEG:OTRO'
        END AS seg_g,
        UPPER(COALESCE(CAUSA_A_CIEX,'') || ' ' || COALESCE(CAUSA_B_CIEX,'') || ' ' || COALESCE(CAUSA_C_CIEX,'') || ' ' ||
              COALESCE(CAUSA_D_CIEX,'') || ' ' || COALESCE(CAUSA_E_CIEX,'') || ' ' || COALESCE(CAUSA_F_CIEX,'')) AS ciex,
        UPPER(COALESCE(DEBIDO_CAUSA_A,'') || ' ' || COALESCE(DEBIDO_CAUSA_B,'') || ' ' || COALESCE(DEBIDO_CAUSA_C,'') || ' ' ||
              COALESCE(DEBIDO_CAUSA_D,'') || ' ' || COALESCE(DEBIDO_CAUSA_E,'') || ' ' || COALESCE(DEBIDO_CAUSA_F,'')) AS txt
      FROM read_csv('{csv_path.as_posix()}', delim=',', header=true, all_varchar=true, ignore_errors=true)
      WHERE ANIO IN ('2018','2019','2020','2021','2022','2023','2024','2025','2026')
        AND TRY_CAST(FECHA AS DATE) <= DATE '{last_sun.isoformat()}'
    ),
    f AS (
      SELECT
        anio, se, region_26, dist_f, age_g, lug_g, seg_g,
        (regexp_matches(ciex, '(^| )U07') OR txt LIKE '%COVID%' OR txt LIKE '%SARS-COV%' OR txt LIKE '%CORONAVIRUS%') AS is_cov,
        (regexp_matches(ciex, '(^| )A9[017]') OR txt LIKE '%DENGUE%') AS is_deng,
        (regexp_matches(ciex, '(^| )E1[0-4]') OR txt LIKE '%DIABET%') AS is_diab,
        (regexp_matches(ciex, '(^| )I(1[0-5]|2[0-5]|50|6[0-9])') OR txt LIKE '%HIPERTEN%' OR txt LIKE '%INFARTO%' OR txt LIKE '%ACCIDENTE CEREBRO%' OR txt LIKE '%INSUFICIENCIA CARDIAC%') AS is_card,
        (regexp_matches(ciex, '(^| )N1[7-9]') OR txt LIKE '%INSUFICIENCIA RENAL%' OR txt LIKE '%ENFERMEDAD RENAL%' OR txt LIKE '%FALLA RENAL%') AS is_ren,
        (regexp_matches(ciex, '(^| )J(09|1[0-8])') OR txt LIKE '%NEUMON%' OR txt LIKE '%BRONCONEUM%' OR txt LIKE '%INFLUENZA%') AS is_pneu,
        (regexp_matches(ciex, '(^| )C[0-9]') OR txt LIKE '%CARCINOMA%' OR txt LIKE '%NEOPLASIA MALIG%' OR txt LIKE '%CANCER %' OR txt LIKE '%LEUCEMIA%' OR txt LIKE '%LINFOMA%') AS is_canc
      FROM raw
      WHERE se BETWEEN 1 AND 52
    )
    SELECT
      anio, se, region_26, dist_f, age_g, lug_g, seg_g,
      SUM(CASE WHEN is_diab THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_diab AND is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_diab AND is_deng AND NOT is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_card THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_card AND is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_card AND is_deng AND NOT is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_ren THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_ren AND is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_ren AND is_deng AND NOT is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_pneu THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_pneu AND is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_pneu AND is_deng AND NOT is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_canc THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_canc AND is_cov THEN 1 ELSE 0 END),
      SUM(CASE WHEN is_canc AND is_deng AND NOT is_cov THEN 1 ELSE 0 END)
    FROM f
    WHERE is_diab OR is_card OR is_ren OR is_pneu OR is_canc
    GROUP BY 1, 2, 3, 4, 5, 6, 7
    """
    rows = con.execute(q).fetchall()
    print(f"    Aggregated {len(rows):,} granular cells in {time.time()-t0:.1f}s")

    axes = [(y, w) for y in range(2018, 2026) for w in range(1, 53)] + [(2026, w) for w in range(1, max_w_26 + 1)]
    ax_idx = {k: i for i, k in enumerate(axes)}
    n = len(axes)
    coast_set = set(COAST_9)

    # Allocate dense working arrays: store[terr][slice_key][cond] = [tot, cov, deng]
    store: dict[str, dict[str, dict[str, list[list[int]]]]] = {}

    def ensure(tkey: str, skey: str):
        tb = store.setdefault(tkey, {})
        sb = tb.get(skey)
        if sb is None:
            sb = {c: [[0] * n, [0] * n, [0] * n] for c in CONDS}
            tb[skey] = sb
        return sb

    def add_to(tkey: str, skey: str, ix: int, vals: tuple):
        sb = ensure(tkey, skey)
        for ci, c in enumerate(CONDS):
            vt, vc, vd = vals[ci * 3], vals[ci * 3 + 1], vals[ci * 3 + 2]
            if vt:
                sb[c][0][ix] += vt
                if vc:
                    sb[c][1][ix] += vc
                if vd:
                    sb[c][2][ix] += vd

    reg_totals: dict[str, int] = {}
    for r in rows:
        anio, se, reg, dist_f, age_g, lug_g, seg_g = int(r[0]), int(r[1]), r[2], r[3], r[4], r[5], r[6]
        ix = ax_idx.get((anio, se))
        if ix is None:
            continue
        vals = tuple(int(x) for x in r[7:])
        t_list = ["PERU"]
        if reg in coast_set:
            t_list.append("COSTA_9")
        elif reg and reg != "SIN REGISTRO":
            t_list.append("SIERRA_SELVA")
        if reg in ("LIMA METROPOLITANA", "CALLAO"):
            t_list.append("LIMA_CALLAO")
        if reg and reg != "SIN REGISTRO":
            t_list.append(f"REG:{reg}")
            reg_totals[reg] = reg_totals.get(reg, 0) + vals[0] + vals[3]
        if reg == "LIMA METROPOLITANA":
            diris = DIRIS_BY_DIST.get(norm_str(dist_f))
            if diris:
                t_list.append(f"DIRIS:{diris}")

        sub_keys = []
        if age_g in ("AGE:<60", "AGE:60-79", "AGE:80+"):
            sub_keys.append(age_g)
        if lug_g in ("LUG:EESS", "LUG:DOM"):
            sub_keys.append(lug_g)
        if seg_g in ("SEG:SIS", "SEG:ESSALUD", "SEG:PRIVADOS", "SEG:SANIDADES"):
            sub_keys.append(seg_g)

        for tk in t_list:
            add_to(tk, "ALL", ix, vals)
            if tk in SLICE_TERRS:
                for sk in sub_keys:
                    add_to(tk, sk, ix, vals)

    # Compact serialization: t = dense array, c = sparse [[idx, val], ...], d = sparse [[idx, val], ...]
    reg_keys = [f"REG:{k}" for k, _ in sorted(reg_totals.items(), key=lambda kv: -kv[1])]
    diris_keys = [
        "DIRIS:DIRIS Lima Norte",
        "DIRIS:DIRIS Lima Centro",
        "DIRIS:DIRIS Lima Sur",
        "DIRIS:DIRIS Lima Este",
    ]
    macro_keys = ["PERU", "COSTA_9", "LIMA_CALLAO", "SIERRA_SELVA"]
    labels = {
        "PERU": "Perú nacional",
        "COSTA_9": "Costa (9 reg.)",
        "LIMA_CALLAO": "Lima Metro + Callao",
        "SIERRA_SELVA": "Sierra / Selva (17 reg.)",
    }
    for rk in reg_keys:
        rn = rk[4:]
        labels[rk] = "Ica" if rn == "ICA" else rn.title()
    for dk in diris_keys:
        labels[dk] = dk[6:]

    out_terrs = {}
    for tk in macro_keys + reg_keys + diris_keys:
        if tk not in store:
            continue
        t_obj = {
            "label": labels.get(tk, tk),
            "has_slices": tk in SLICE_TERRS,
            "slices": {},
        }
        for sk, c_map in store[tk].items():
            t_obj["slices"][sk] = {
                c: {
                    "t": c_map[c][0],
                    "c": to_sparse(c_map[c][1]),
                    "d": to_sparse(c_map[c][2]),
                }
                for c in CONDS
            }
        out_terrs[tk] = t_obj

    payload = {
        "meta": {
            "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "max_fecha_raw": max_f.isoformat(),
            "last_complete_sunday": last_sun.isoformat(),
            "max_week_2026": max_w_26,
            "source": csv_path.name,
            "n_weeks": n,
            "conditions": [
                {"id": "diab", "label": "Diabetes (E10–E14)", "desc": "Mención en cualquier línea A–F del acta (CIE-10 E10–E14 o texto 'DIABET')."},
                {"id": "card", "label": "Cardiovascular / HTA", "desc": "Mención en A–F de HTA, cardiopatía isquémica, insuficiencia cardíaca o ACV (I10–I69)."},
                {"id": "ren", "label": "Enfermedad Renal", "desc": "Mención en A–F de insuficiencia o falla renal aguda/crónica (N17–N19)."},
                {"id": "pneu", "label": "Neumonía / IRA", "desc": "Mención en A–F de neumonía, bronconeumonía o influenza (J09–J18)."},
                {"id": "canc", "label": "Neoplasias (control)", "desc": "Mención en A–F de neoplasias malignas (C00–C97). Control de enfermedad crónica menos aguda."},
            ],
            "macro_keys": macro_keys,
            "region_keys": reg_keys,
            "diris_keys": [d for d in diris_keys if d in out_terrs],
            "slice_keys": SLICE_KEYS,
        },
        "axes": [f"{y}-S{w:02d}" for y, w in axes],
        "territories": out_terrs,
    }

    out_path = WEB_DATA / "sinadef_ecnt_2018_2026.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    sz_kb = out_path.stat().st_size / 1024.0
    print(f"[OK] Saved {out_path} ({sz_kb:.1f} KB, {len(out_terrs)} territories, {n} weeks) in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
