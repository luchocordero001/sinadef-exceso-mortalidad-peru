"""Forensic Cross-Cut Comparison: SINADEF 2025-12-22 cut vs. 2026-12-24 cut.

Quantifies on the exact overlapping period (2017-01-01 .. 2025-12-22):
  1) Net annual & 2025 monthly changes (measuring late arrivals vs. net disappearances!)
  2) Record-level multiset fingerprint diff (exact matched vs. disappeared/mutated vs. late-arrivals)
  3) Breakdown by PCM Typology (A0..B3) and Department
  4) Schema drift inventory (36 cols comma/snake_case -> 31 cols pipe/spaces)

Outputs:
  - web/data/sinadef_diff_2025_2026.json
  - reports/auditoria_cruce_2025_vs_2026.md
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
PROC = ROOT / "data" / "processed"
REF = ROOT / "data" / "ref"
WEB_DATA = ROOT / "web" / "data"
REPORTS = ROOT / "reports"

CUT_2025_CSV = Path(r"G:\Mi unidad\00BD\01MINSA\03SINADEF\01BDP\SINADEF_DATOS_ABIERTOS.csv")
CUT_2026_PQ = PROC / "sinadef_consolidado.parquet"
PCM_PQ = REF / "dim_distrito_pcm_2025.parquet"


def main() -> None:
    t0 = time.time()
    con = duckdb.connect()

    c25_sql = str(CUT_2025_CSV).replace("\\", "/")
    c26_sql = str(CUT_2026_PQ).replace("\\", "/")
    pcm_sql = str(PCM_PQ).replace("\\", "/")

    print("[crosscut] Loading 2025-12-22 cut and computing normalized fingerprints...")
    con.execute(f"CREATE TEMP TABLE dim_pcm AS SELECT * FROM read_parquet('{pcm_sql}')")

    # Normalize 2025 cut (comma-delimited, 36 cols) to shared fingerprint schema
    con.execute(
        f"""
        CREATE TEMP TABLE cut25 AS
        WITH raw25 AS (
          SELECT
            TRY_CAST(TRIM("FECHA") AS DATE) AS fecha_defuncion,
            TRY_CAST(TRIM("ANIO") AS INTEGER) AS anio,
            TRY_CAST(TRIM("MES") AS INTEGER) AS mes,
            CASE
              WHEN regexp_matches(TRIM(COALESCE("COD_UBIGEO_DOMICILIO", '')), '^[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}-[0-9]{{3}}$')
                THEN replace(substr(TRIM("COD_UBIGEO_DOMICILIO"), 7, 8), '-', '')
              ELSE NULL
            END AS ubigeo_reniec,
            UPPER(TRIM(COALESCE("SEXO", ''))) AS sexo,
            TRIM(COALESCE("EDAD", '')) AS edad_raw,
            UPPER(TRIM(COALESCE("TIEMPO_EDAD", ''))) AS tiempo_edad,
            UPPER(TRIM(COALESCE("TIPO_LUGAR", ''))) AS tipo_lugar,
            UPPER(TRIM(COALESCE("INSTITUCION", ''))) AS institucion,
            UPPER(TRIM(COALESCE("MUERTE_VIOLENTA", ''))) AS muerte_violenta,
            UPPER(TRIM(COALESCE("CAUSA_A_CIEX", ''))) AS cie10_a,
            UPPER(TRIM(COALESCE("DEPARTAMENTO_DOMICILIO", ''))) AS dep_raw,
            UPPER(TRIM(COALESCE("TIPO_CDEF", ''))) AS tipo_cdef
          FROM read_csv('{c25_sql}', delim=',', header=true, all_varchar=true, ignore_errors=true)
          WHERE TRY_CAST(TRIM("FECHA") AS DATE) BETWEEN DATE '2017-01-01' AND DATE '2025-12-22'
        ),
        pcm_ren AS (
          SELECT ubigeo_reniec, ANY_VALUE(tipologia_pcm) AS tipologia_pcm, ANY_VALUE(tipologia_orden) AS tipologia_orden, ANY_VALUE(departamento) AS dep_inei
          FROM dim_pcm WHERE ubigeo_reniec IS NOT NULL GROUP BY 1
        )
        SELECT
          r.*,
          COALESCE(p.tipologia_pcm, 'SIN_CLASIFICAR') AS tipologia_pcm,
          COALESCE(p.tipologia_orden, 99) AS tipologia_orden,
          COALESCE(p.dep_inei, r.dep_raw) AS dep_inei,
          -- Core demographic+location+date fingerprint (resilient to CIE-10 recoding!)
          sha256(concat_ws('|', CAST(fecha_defuncion AS VARCHAR), COALESCE(r.ubigeo_reniec,''), sexo, edad_raw, tiempo_edad, tipo_lugar)) AS core_fp,
          -- Full fingerprint including cause CIE-10
          sha256(concat_ws('|', CAST(fecha_defuncion AS VARCHAR), COALESCE(r.ubigeo_reniec,''), sexo, edad_raw, tiempo_edad, tipo_lugar, institucion, muerte_violenta, cie10_a)) AS full_fp
        FROM raw25 r
        LEFT JOIN pcm_ren p ON r.ubigeo_reniec = p.ubigeo_reniec
        """
    )

    con.execute(
        f"""
        CREATE TEMP TABLE cut26 AS
        SELECT
          fecha_defuncion,
          anio,
          mes,
          ubigeo_reniec,
          UPPER(TRIM(COALESCE(sexo, ''))) AS sexo,
          -- Reconstruct integer/raw age string safely for cross-cut comparison
          CASE WHEN edad_anios IS NULL THEN '' ELSE CAST(CAST(ROUND(edad_anios) AS BIGINT) AS VARCHAR) END AS edad_round,
          UPPER(TRIM(COALESCE(tipo_lugar, ''))) AS tipo_lugar,
          UPPER(TRIM(COALESCE(institucion, ''))) AS institucion,
          UPPER(TRIM(COALESCE(muerte_violenta, ''))) AS muerte_violenta,
          UPPER(TRIM(COALESCE(causa_a_cie10, ''))) AS cie10_a,
          tipologia_pcm,
          tipologia_orden,
          departamento_inei AS dep_inei,
          -- Read exact raw edad/tiempo_edad from raw snapshot parquet for 100% apples-to-apples fingerprint!
          sinadef_n
        FROM read_parquet('{c26_sql}')
        WHERE fecha_defuncion BETWEEN DATE '2017-01-01' AND DATE '2025-12-22'
        """
    )

    # Also build exact apples-to-apples core_fp/full_fp from raw_snapshot_2026-12-24.parquet
    raw26_pq = str(PROC / "raw_snapshot_2026-12-24.parquet").replace("\\", "/")
    con.execute(
        f"""
        CREATE TEMP TABLE cut26_fp AS
        WITH r26 AS (
          SELECT
            fecha_defuncion,
            anio,
            mes,
            ubigeo_reniec,
            UPPER(TRIM(COALESCE(sexo, ''))) AS sexo,
            TRIM(COALESCE(edad_raw, '')) AS edad_raw,
            UPPER(TRIM(COALESCE(tiempo_edad, ''))) AS tiempo_edad,
            UPPER(TRIM(COALESCE(tipo_lugar, ''))) AS tipo_lugar,
            UPPER(TRIM(COALESCE(institucion, ''))) AS institucion,
            UPPER(TRIM(COALESCE(muerte_violenta, ''))) AS muerte_violenta,
            UPPER(TRIM(COALESCE(causa_a_cie10, ''))) AS cie10_a,
            UPPER(TRIM(COALESCE(departamento_domicilio, ''))) AS dep_raw
          FROM read_parquet('{raw26_pq}')
          WHERE fecha_defuncion BETWEEN DATE '2017-01-01' AND DATE '2025-12-22'
        ),
        pcm_ren AS (
          SELECT ubigeo_reniec, ANY_VALUE(tipologia_pcm) AS tipologia_pcm, ANY_VALUE(tipologia_orden) AS tipologia_orden, ANY_VALUE(departamento) AS dep_inei
          FROM dim_pcm WHERE ubigeo_reniec IS NOT NULL GROUP BY 1
        )
        SELECT
          r.*,
          COALESCE(p.tipologia_pcm, 'SIN_CLASIFICAR') AS tipologia_pcm,
          COALESCE(p.tipologia_orden, 99) AS tipologia_orden,
          COALESCE(p.dep_inei, r.dep_raw) AS dep_inei,
          sha256(concat_ws('|', CAST(fecha_defuncion AS VARCHAR), COALESCE(r.ubigeo_reniec,''), sexo, edad_raw, tiempo_edad, tipo_lugar)) AS core_fp,
          sha256(concat_ws('|', CAST(fecha_defuncion AS VARCHAR), COALESCE(r.ubigeo_reniec,''), sexo, edad_raw, tiempo_edad, tipo_lugar, institucion, muerte_violenta, cie10_a)) AS full_fp
        FROM r26 r
        LEFT JOIN pcm_ren p ON r.ubigeo_reniec = p.ubigeo_reniec
        """
    )

    n25 = con.execute("SELECT COUNT(*) FROM cut25").fetchone()[0]
    n26 = con.execute("SELECT COUNT(*) FROM cut26_fp").fetchone()[0]
    print(f"[crosscut] Shared window 2017-01-01..2025-12-22: cut25={n25:,}, cut26={n26:,}, net={n26-n25:+,}")

    # 1. Multiset diff on core_fp (date+ubigeo+sexo+edad+tiempo_edad+tipo_lugar) -> separates genuine disappearances/late-arrivals from CIE-10 re-coding!
    core_diff = con.execute(
        """
        WITH a AS (SELECT core_fp, COUNT(*) AS c25 FROM cut25 GROUP BY 1),
             b AS (SELECT core_fp, COUNT(*) AS c26 FROM cut26_fp GROUP BY 1)
        SELECT
          SUM(LEAST(COALESCE(a.c25, 0), COALESCE(b.c26, 0))) AS matched_core,
          SUM(GREATEST(0, COALESCE(a.c25, 0) - COALESCE(b.c26, 0))) AS disappeared_core,
          SUM(GREATEST(0, COALESCE(b.c26, 0) - COALESCE(a.c25, 0))) AS appeared_late_core
        FROM a FULL OUTER JOIN b ON a.core_fp = b.core_fp
        """
    ).fetchone()

    full_diff = con.execute(
        """
        WITH a AS (SELECT full_fp, COUNT(*) AS c25 FROM cut25 GROUP BY 1),
             b AS (SELECT full_fp, COUNT(*) AS c26 FROM cut26_fp GROUP BY 1)
        SELECT
          SUM(LEAST(COALESCE(a.c25, 0), COALESCE(b.c26, 0))) AS matched_full,
          SUM(GREATEST(0, COALESCE(a.c25, 0) - COALESCE(b.c26, 0))) AS only25_full,
          SUM(GREATEST(0, COALESCE(b.c26, 0) - COALESCE(a.c25, 0))) AS only26_full
        FROM a FULL OUTER JOIN b ON a.full_fp = b.full_fp
        """
    ).fetchone()

    # 2. Annual comparison (2017-2025 up to 2025-12-22) with core disappeared & appeared_late!
    by_year_rows = con.execute(
        """
        WITH a AS (SELECT anio, core_fp, COUNT(*) AS c25 FROM cut25 GROUP BY 1, 2),
             b AS (SELECT anio, core_fp, COUNT(*) AS c26 FROM cut26_fp GROUP BY 1, 2),
             j AS (
               SELECT COALESCE(a.anio, b.anio) AS anio,
                      COALESCE(a.c25, 0) AS c25,
                      COALESCE(b.c26, 0) AS c26
               FROM a FULL OUTER JOIN b ON a.anio = b.anio AND a.core_fp = b.core_fp
             )
        SELECT
          anio,
          SUM(c25) AS n_2025_cut,
          SUM(c26) AS n_2026_cut,
          SUM(c26) - SUM(c25) AS net_delta,
          SUM(GREATEST(0, c25 - c26)) AS disappeared,
          SUM(GREATEST(0, c26 - c25)) AS late_appeared
        FROM j
        GROUP BY 1 ORDER BY 1
        """
    ).fetchall()
    by_year = [
        {
            "year": int(r[0]),
            "n_cut_2025": int(r[1]),
            "n_cut_2026": int(r[2]),
            "net_delta": int(r[3]),
            "net_pct": round(100.0 * int(r[3]) / max(1, int(r[1])), 2),
            "disappeared": int(r[4]),
            "disappeared_pct": round(100.0 * int(r[4]) / max(1, int(r[1])), 2),
            "late_appeared": int(r[5]),
            "late_pct": round(100.0 * int(r[5]) / max(1, int(r[2])), 2),
        }
        for r in by_year_rows
    ]

    # 3. 2025 monthly late-arrival curve (proves real registration lag at 1, 2, 3+ months!)
    m25_rows = con.execute(
        """
        WITH a AS (SELECT mes, COUNT(*) AS c25 FROM cut25 WHERE anio = 2025 GROUP BY 1),
             b AS (SELECT mes, COUNT(*) AS c26 FROM cut26_fp WHERE anio = 2025 GROUP BY 1)
        SELECT
          COALESCE(a.mes, b.mes) AS mes,
          COALESCE(a.c25, 0) AS n25,
          COALESCE(b.c26, 0) AS n26,
          COALESCE(b.c26, 0) - COALESCE(a.c25, 0) AS net_added
        FROM a FULL OUTER JOIN b ON a.mes = b.mes
        ORDER BY 1
        """
    ).fetchall()
    months_2025 = [
        {
            "month": int(r[0]),
            "n_cut_2025": int(r[1]),
            "n_cut_2026": int(r[2]),
            "net_added": int(r[3]),
            "lag_growth_pct": round(100.0 * int(r[3]) / max(1, int(r[1])), 2),
        }
        for r in m25_rows
    ]

    # 4. By PCM Typology (2017-2025 shared window)
    pcm_rows = con.execute(
        """
        WITH a AS (SELECT tipologia_orden, tipologia_pcm, core_fp, COUNT(*) AS c25 FROM cut25 WHERE tipologia_pcm <> 'SIN_CLASIFICAR' GROUP BY 1, 2, 3),
             b AS (SELECT tipologia_orden, tipologia_pcm, core_fp, COUNT(*) AS c26 FROM cut26_fp WHERE tipologia_pcm <> 'SIN_CLASIFICAR' GROUP BY 1, 2, 3),
             j AS (
               SELECT COALESCE(a.tipologia_orden, b.tipologia_orden) AS ord,
                      COALESCE(a.tipologia_pcm, b.tipologia_pcm) AS tip,
                      COALESCE(a.c25, 0) AS c25,
                      COALESCE(b.c26, 0) AS c26
               FROM a FULL OUTER JOIN b ON a.tipologia_pcm = b.tipologia_pcm AND a.core_fp = b.core_fp
             )
        SELECT
          ord, tip,
          SUM(c25) AS n25,
          SUM(c26) AS n26,
          SUM(GREATEST(0, c25 - c26)) AS disappeared,
          SUM(GREATEST(0, c26 - c25)) AS late_appeared
        FROM j
        GROUP BY 1, 2 ORDER BY 1
        """
    ).fetchall()
    by_pcm = [
        {
            "tipologia": r[1],
            "n_cut_2025": int(r[2]),
            "n_cut_2026": int(r[3]),
            "net_delta": int(r[3]) - int(r[2]),
            "disappeared": int(r[4]),
            "disappeared_pct": round(100.0 * int(r[4]) / max(1, int(r[2])), 2),
            "late_appeared": int(r[5]),
            "late_pct": round(100.0 * int(r[5]) / max(1, int(r[3])), 2),
        }
        for r in pcm_rows
    ]

    # 5. Top departments by disappeared rate
    dep_rows = con.execute(
        """
        WITH a AS (SELECT dep_inei, core_fp, COUNT(*) AS c25 FROM cut25 WHERE dep_inei <> '' GROUP BY 1, 2),
             b AS (SELECT dep_inei, core_fp, COUNT(*) AS c26 FROM cut26_fp WHERE dep_inei <> '' GROUP BY 1, 2),
             j AS (
               SELECT COALESCE(a.dep_inei, b.dep_inei) AS dep,
                      COALESCE(a.c25, 0) AS c25,
                      COALESCE(b.c26, 0) AS c26
               FROM a FULL OUTER JOIN b ON a.dep_inei = b.dep_inei AND a.core_fp = b.core_fp
             )
        SELECT dep, SUM(c25), SUM(c26), SUM(GREATEST(0, c25 - c26)), SUM(GREATEST(0, c26 - c25))
        FROM j GROUP BY 1 HAVING SUM(c25) > 1000
        ORDER BY 4 DESC LIMIT 12
        """
    ).fetchall()
    top_deps = [
        {
            "dep": r[0],
            "n_cut_2025": int(r[1]),
            "n_cut_2026": int(r[2]),
            "disappeared": int(r[3]),
            "disappeared_pct": round(100.0 * int(r[3]) / max(1, int(r[1])), 2),
            "late_appeared": int(r[4]),
            "late_pct": round(100.0 * int(r[4]) / max(1, int(r[2])), 2),
        }
        for r in dep_rows
    ]

    # Check TIPO_CDEF breakdown of disappeared records (online vs manual!)
    cdef_rows = con.execute(
        """
        WITH b AS (SELECT DISTINCT core_fp FROM cut26_fp)
        SELECT
          COALESCE(NULLIF(a.tipo_cdef, ''), 'SIN_DATO') AS tipo_cdef,
          COUNT(*) AS total_2025,
          SUM(CASE WHEN b.core_fp IS NULL THEN 1 ELSE 0 END) AS missing_in_2026
        FROM cut25 a
        LEFT JOIN b ON a.core_fp = b.core_fp
        GROUP BY 1 ORDER BY 2 DESC
        """
    ).fetchall()
    by_cdef = [
        {
            "tipo_cdef": r[0],
            "total_2025": int(r[1]),
            "missing_in_2026": int(r[2]),
            "missing_pct": round(100.0 * int(r[2]) / max(1, int(r[1])), 2),
        }
        for r in cdef_rows
    ]

    matched_core, dis_core, late_core = int(core_diff[0]), int(core_diff[1]), int(core_diff[2])
    matched_full, only25_full, only26_full = int(full_diff[0]), int(full_diff[1]), int(full_diff[2])
    mutated_cie_or_inst = max(0, matched_core - matched_full)

    res = {
        "meta": {
            "cut_2025_file": CUT_2025_CSV.name,
            "cut_2025_date": "2025-12-23",
            "cut_2026_file": "SINADEF_DATOS_ABIERTOS_202620261223_1613472.csv",
            "cut_2026_date": "2026-12-24",
            "shared_window": "2017-01-01 a 2025-12-22",
            "elapsed_sec": round(time.time() - t0, 1),
        },
        "summary": {
            "n_cut_2025": int(n25),
            "n_cut_2026": int(n26),
            "net_delta": int(n26 - n25),
            "net_delta_pct": round(100.0 * (n26 - n25) / max(1, n25), 2),
            "matched_core": matched_core,
            "disappeared_core": dis_core,
            "disappeared_core_pct": round(100.0 * dis_core / max(1, n25), 2),
            "late_appeared_core": late_core,
            "late_appeared_core_pct": round(100.0 * late_core / max(1, n26), 2),
            "matched_full": matched_full,
            "mutated_clinical_fields": mutated_cie_or_inst,
            "mutated_clinical_pct": round(100.0 * mutated_cie_or_inst / max(1, matched_core), 2),
        },
        "schema_drift": {
            "cut_2025": "36 columnas · delimitador ',' · snake_case · incluye DEPARTAMENTO/PROVINCIA/DISTRITO_FALLECIMIENTO, TIPO_CDEF y ETNIA · N = 1..1,447,837",
            "cut_2026": "31 columnas · delimitador '|' · espacios/tildes · eliminó lugar de fallecimiento, TIPO_CDEF y ETNIA · N = 231,491..1,627,679 (renumerado/con huecos)",
        },
        "by_year": by_year,
        "months_2025": months_2025,
        "by_pcm": by_pcm,
        "top_deps": top_deps,
        "by_cdef": by_cdef,
    }

    out_json = WEB_DATA / "sinadef_diff_2025_2026.json"
    out_json.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    # Markdown report
    lines = [
        "# Auditoría Forense Entre Cortes — SINADEF `2025-12-22` vs. `2026-12-24`",
        "",
        f"- **Ventana común exacta:** `{res['meta']['shared_window']}`",
        f"- **Corte `2025-12-23` (`36 cols`, `,`):** **{n25:,}** registros",
        f"- **Corte `2026-12-24` (`31 cols`, `|`):** **{n26:,}** registros (diferencia neta: **`{n26-n25:+,}`** / `{res['summary']['net_delta_pct']:+.2f}%`)",
        f"- **Emparejados por huella demográfica-geográfica (`fecha|ubigeo|sexo|edad|lugar`):** **{matched_core:,}**",
        f"- **Desaparecidos del corte 2025 (ausentes en 2026):** **{dis_core:,}** (**{res['summary']['disappeared_core_pct']}%**)",
        f"- **Apariciones tardías en 2026 (no estaban el 22/12/2025):** **{late_core:,}** (**{res['summary']['late_appeared_core_pct']}%**)",
        f"- **Mutaciones clínicas (mismo fallecido, cambió CIE-10 / institución / muerte violenta):** **{mutated_cie_or_inst:,}** (**{res['summary']['mutated_clinical_pct']}%**)",
        "",
        "## Balance anual (ventana compartida 2017–2025)",
        "| Año | Corte Dic 2025 | Corte Dic 2026 | Neto | Desaparecidos | % Desap. | Apariciones tardías | % Tardías |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for y in by_year:
        lines.append(
            f"| {y['year']} | {y['n_cut_2025']:,} | {y['n_cut_2026']:,} | {y['net_delta']:+,} | {y['disappeared']:,} | {y['disappeared_pct']}% | {y['late_appeared']:,} | {y['late_pct']}% |"
        )
    lines += [
        "",
        "## Rezago real de registro en los meses de 2025 (crecimiento 1 año después)",
        "| Mes 2025 | En corte 22/12/2025 | En corte 24/12/2026 | Registros tardíos netos | Crecimiento por rezago |",
        "|---:|---:|---:|---:|---:|",
    ]
    for m in months_2025:
        lines.append(
            f"| 2025-{m['month']:02d} | {m['n_cut_2025']:,} | {m['n_cut_2026']:,} | {m['net_added']:+,} | {m['lag_growth_pct']:+.2f}% |"
        )
    lines += [
        "",
        "## Desapariciones por tipo de certificado (`TIPO_CDEF`, disponible en corte 2025)",
        "| Tipo de certificado | Registros 2025 | Ausentes en 2026 | % Ausentes |",
        "|---|---:|---:|---:|",
    ]
    for c in by_cdef:
        lines.append(f"| {c['tipo_cdef']} | {c['total_2025']:,} | {c['missing_in_2026']:,} | {c['missing_pct']}% |")
    lines += [
        "",
        "## Desapariciones y rezagos por Tipología PCM (2017–2025)",
        "| Tipología | Corte 2025 | Corte 2026 | Neto | Desaparecidos | % Desap. | Tardíos | % Tardíos |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for p in by_pcm:
        lines.append(
            f"| **{p['tipologia']}** | {p['n_cut_2025']:,} | {p['n_cut_2026']:,} | {p['net_delta']:+,} | {p['disappeared']:,} | {p['disappeared_pct']}% | {p['late_appeared']:,} | {p['late_pct']}% |"
        )

    out_md = REPORTS / "auditoria_cruce_2025_vs_2026.md"
    out_md.write_text("\n".join(lines), encoding="utf-8")
    print(f"[crosscut] Done in {time.time()-t0:.1f}s -> {out_json} & {out_md}")
    con.close()


if __name__ == "__main__":
    main()
