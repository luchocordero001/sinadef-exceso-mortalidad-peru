"""Daily SINADEF (MINSA) ingestion & SCD-2 lifecycle consolidation pipeline.

Primary source:
  - REUNIS Nextcloud ZIP: https://files.minsa.gob.pe/s/RjeWiJt2wX3pMdG/download
    (37 columns incl. TIPO_CDEF, lugar de fallecimiento, ETNIA, OCUPACIÓN; ~1-day lag)
Automatic fallback:
  - Datos Abiertos Perú CSV: datosabiertos.gob.pe (31 columns, pipe-delimited)

Features:
  - HTTP Last-Modified / ETag / Size probe & idempotency manifest (skips redundant downloads)
  - Automatic ZIP extraction + schema-drift auto-detector ('|', ',', ';' & column aliases)
  - RENIEC -> INEI -> Official PCM District Typology (RVM 001-2025-PCM/DVGT, 1,891 districts)
  - SCD-2 lifecycle tracking: ACTIVE, DISAPPEARED, REAPPEARED, MUTATED + reporting_delay_days
  - Dual target: --target local (DuckDB/Parquet) and --target bigquery
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import email.utils
import json
import re
import time
import urllib.request
import zipfile
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
PROC_DIR = ROOT / "data" / "processed"
REF_DIR = ROOT / "data" / "ref"
SQL_BQ_DIR = ROOT / "sql" / "bigquery"
MANIFEST_PATH = PROC_DIR / "last_ingested_manifest.json"

REUNIS_ZIP_URL = "https://files.minsa.gob.pe/s/RjeWiJt2wX3pMdG/download"
DATASET_PAGE = (
    "https://www.datosabiertos.gob.pe/dataset/"
    "informaci%C3%B3n-de-fallecidos-del-sistema-inform%C3%A1tico-nacional-de-defunciones-sinadef-ministerio"
)
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def probe_url_meta(url: str, source_tag: str = "unknown") -> dict | None:
    """Probe Last-Modified, ETag, Content-Length using a 1 KB Range request."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Range": "bytes=0-1023"})
        with urllib.request.urlopen(req, timeout=20) as r:
            lm_raw = r.headers.get("Last-Modified")
            lm_ts = 0.0
            if lm_raw:
                try:
                    lm_ts = email.utils.parsedate_to_datetime(lm_raw).timestamp()
                except Exception:
                    lm_ts = 0.0
            cr = r.headers.get("Content-Range") or ""
            m_tot = re.search(r"/(\d+)$", cr)
            size = int(m_tot.group(1)) if m_tot else int(r.headers.get("Content-Length") or 0)
            cd = r.headers.get("Content-Disposition") or ""
            m_fn = re.search(r'filename="([^"]+)"', cd)
            fname = m_fn.group(1) if m_fn else url.split("?")[0].split("/")[-1]
            return {
                "source": source_tag,
                "url": url,
                "final_url": r.geturl(),
                "filename": fname,
                "is_zip": fname.lower().endswith(".zip") or "accept=zip" in r.geturl().lower(),
                "last_modified": lm_raw,
                "last_modified_ts": lm_ts,
                "etag": r.headers.get("ETag"),
                "size_bytes": size,
            }
    except Exception as e:
        print(f"[probe] Skip {source_tag} ({url}): {e}")
        return None


def discover_freshest_sinadef(prefer: str = "reunis") -> dict:
    """Prefer live REUNIS ZIP (37 cols, ~1-day lag); fall back to Datos Abiertos CSV if down."""
    if prefer == "reunis":
        reunis_meta = probe_url_meta(REUNIS_ZIP_URL, source_tag="REUNIS_MINSA")
        if reunis_meta and reunis_meta["last_modified"]:
            print(
                f"[discover] Primary REUNIS live: {reunis_meta['filename']} "
                f"(Last-Modified={reunis_meta['last_modified']})"
            )
            return reunis_meta

    # Fallback: Datos Abiertos Perú
    req = urllib.request.Request(DATASET_PAGE, headers={"User-Agent": BROWSER_UA})
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", errors="ignore")
    candidates = sorted(
        set(
            re.findall(
                r"https://www\.datosabiertos\.gob\.pe/sites/default/files/SINADEF_DATOS_ABIERTOS[^\s\"'<>]+\.csv",
                html,
                re.I,
            )
        )
    )
    metas = [m for m in (probe_url_meta(u, "DATOS_ABIERTOS") for u in candidates) if m and m["size_bytes"] > 10_000_000]
    if not metas:
        raise RuntimeError("No reachable SINADEF source found (REUNIS & Datos Abiertos unavailable).")
    metas.sort(key=lambda m: (m["last_modified_ts"], m["size_bytes"], len(m["filename"])), reverse=True)
    best = metas[0]
    print(f"[discover] Fallback Datos Abiertos: {best['filename']} (Last-Modified={best['last_modified']})")
    return best


def is_unchanged_since_last(meta: dict) -> bool:
    if not MANIFEST_PATH.exists():
        return False
    try:
        prev = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        if prev.get("source") != meta.get("source"):
            return False
        if prev.get("last_modified") != meta.get("last_modified"):
            return False
        if meta.get("etag") and prev.get("etag") != meta.get("etag"):
            return False
        if meta.get("size_bytes") and prev.get("size_bytes") != meta.get("size_bytes"):
            return False
        return True
    except Exception:
        return False


def save_manifest(meta: dict, snapshot_date: str) -> None:
    PROC_DIR.mkdir(parents=True, exist_ok=True)
    rec = dict(meta)
    rec["snapshot_date"] = snapshot_date
    rec["recorded_at"] = dt.datetime.now().isoformat(timespec="seconds")
    MANIFEST_PATH.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")


def extract_csv_from_zip(zip_path: Path, snapshot_date: str) -> Path:
    out_csv = RAW_DIR / f"sinadef_reunis_{snapshot_date}.csv"
    with zipfile.ZipFile(zip_path) as z:
        csv_entries = [i for i in z.infolist() if i.filename.lower().endswith(".csv")]
        if not csv_entries:
            raise RuntimeError(f"No CSV found inside {zip_path}")
        entry = max(csv_entries, key=lambda i: i.file_size)
        with z.open(entry) as src, open(out_csv, "wb") as dst:
            while True:
                buf = src.read(4 * 1024 * 1024)
                if not buf:
                    break
                dst.write(buf)
    print(f"[unzip] Extracted {entry.filename} -> {out_csv.name} ({out_csv.stat().st_size:,} bytes)")
    return out_csv


def download_sinadef(meta: dict, snapshot_date: str) -> Path:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    ext = ".zip" if meta.get("is_zip") else ".csv"
    out = RAW_DIR / f"sinadef_{meta['source'].lower()}_{snapshot_date}{ext}"
    t0 = time.time()
    req = urllib.request.Request(meta["url"], headers={"User-Agent": BROWSER_UA})
    with urllib.request.urlopen(req, timeout=600) as r, open(out, "wb") as f:
        done = 0
        while True:
            buf = r.read(2 * 1024 * 1024)
            if not buf:
                break
            f.write(buf)
            done += len(buf)
    print(f"[download] Saved {out.name} ({done:,} bytes) in {time.time() - t0:.1f}s")
    if meta.get("is_zip"):
        return extract_csv_from_zip(out, snapshot_date)
    return out


def detect_csv_schema(csv_path: Path) -> tuple[str, dict[str, str | None]]:
    """Auto-detect delimiter ('|', ',', ';') and map schema-drift column aliases (31–37 cols)."""
    with open(csv_path, encoding="utf-8", errors="replace") as f:
        first_line = f.readline()
    delim = max(["|", ",", ";"], key=lambda s: first_line.count(s))
    cols = next(csv.reader([first_line], delimiter=delim))
    norm_map = {re.sub(r"[^A-Z0-9]+", "", c.upper()): c for c in cols}

    def pick(*aliases: str) -> str | None:
        for a in aliases:
            k = re.sub(r"[^A-Z0-9]+", "", a.upper())
            if k in norm_map:
                return norm_map[k]
        return None

    col_map = {
        "n": pick("N", "Nº", "N°", "ID_PERSONA"),
        "dep_fall": pick("DEPARTAMENTO_FALLECIMIENTO"),
        "prov_fall": pick("PROVINCIA_FALLECIMIENTO"),
        "dist_fall": pick("DISTRITO_FALLECIMIENTO"),
        "tipo_cdef": pick("TIPO_CDEF"),
        "tipo_seguro": pick("TIPOSEGURO", "TIPO SEGURO", "TIPO_SEGURO"),
        "sexo": pick("SEXO"),
        "edad": pick("EDAD"),
        "tiempo_edad": pick("TIEMPO EDAD", "TIEMPO_EDAD"),
        "estado_civil": pick("ESTADO CIVIL", "ESTADO_CIVIL"),
        "nivel_instruccion": pick("NIVEL DE INSTRUCCIÓN", "NIVEL_DE_INSTRUCCION", "NIVEL DE INSTRUCCION"),
        "etnia": pick("ETNIA"),
        "ocupacion": pick("OCUPACIÓN", "OCUPACION"),
        "cod_ubigeo": pick("COD# UBIGEO DOMICILIO", "COD_UBIGEO_DOMICILIO"),
        "pais": pick("PAIS DOMICILIO", "PAIS_DOMICILIO"),
        "dep": pick("DEPARTAMENTO DOMICILIO", "DEPARTAMENTO_DOMICILIO"),
        "prov": pick("PROVINCIA DOMICILIO", "PROVINCIA_DOMICILIO"),
        "dist": pick("DISTRITO DOMICILIO", "DISTRITO_DOMICILIO"),
        "fecha": pick("FECHA"),
        "anio": pick("AÑO", "ANIO", "ANO"),
        "mes": pick("MES"),
        "tipo_lugar": pick("TIPO LUGAR", "TIPO_LUGAR"),
        "institucion": pick("INSTITUCION"),
        "muerte_violenta": pick("MUERTE VIOLENTA", "MUERTE_VIOLENTA"),
        "necropsia": pick("NECROPSIA"),
        "causa_a": pick("DEBIDO A (CAUSA A)", "DEBIDO_CAUSA_A"),
        "causa_a_cie": pick("CAUSA A (CIE-X)", "CAUSA_A_CIEX"),
        "causa_b": pick("DEBIDO A (CAUSA B)", "DEBIDO_CAUSA_B"),
        "causa_b_cie": pick("CAUSA B (CIE-X)", "CAUSA_B_CIEX"),
        "causa_c": pick("DEBIDO A (CAUSA C)", "DEBIDO_CAUSA_C"),
        "causa_c_cie": pick("CAUSA C (CIE-X)", "CAUSA_C_CIEX"),
        "causa_d": pick("DEBIDO A (CAUSA D)", "DEBIDO_CAUSA_D"),
        "causa_d_cie": pick("CAUSA D (CIE-X)", "CAUSA_D_CIEX"),
        "causa_e": pick("DEBIDO A (CAUSA E)", "DEBIDO_CAUSA_E"),
        "causa_e_cie": pick("CAUSA E (CIE-X)", "CAUSA_E_CIEX"),
        "causa_f": pick("DEBIDO A (CAUSA F)", "DEBIDO_CAUSA_F"),
        "causa_f_cie": pick("CAUSA F (CIE-X)", "CAUSA_F_CIEX"),
    }
    print(f"[schema] Detected delim='{delim}', {len(cols)} cols, id_col='{col_map['n']}', tipo_cdef='{col_map['tipo_cdef']}'")
    return delim, col_map


def build_clean_snapshot_parquet(csv_path: Path, snapshot_date: str, source_filename: str) -> Path:
    """Parse SINADEF CSV with schema-drift auto-detection, RENIEC Ubigeo & SHA256 fingerprint."""
    PROC_DIR.mkdir(parents=True, exist_ok=True)
    snap_parquet = PROC_DIR / f"raw_snapshot_{snapshot_date}.parquet"
    delim, cm = detect_csv_schema(csv_path)

    def q(key: str) -> str:
        c = cm.get(key)
        return f'NULLIF(TRIM("{c}"), \'\')' if c else "CAST(NULL AS VARCHAR)"

    ub_expr = q("cod_ubigeo")
    con = duckdb.connect()
    csv_sql = str(csv_path).replace("\\", "/")
    out_sql = str(snap_parquet).replace("\\", "/")

    con.execute(
        f"""
        COPY (
          WITH src AS (
            SELECT
              CAST('{snapshot_date}' AS DATE) AS snapshot_date,
              CURRENT_TIMESTAMP AS ingested_at,
              '{source_filename}' AS source_filename,
              TRY_CAST({q('n')} AS BIGINT) AS sinadef_n,
              {q('dep_fall')} AS dep_fallecimiento,
              {q('prov_fall')} AS prov_fallecimiento,
              {q('dist_fall')} AS dist_fallecimiento,
              {q('tipo_cdef')} AS tipo_cdef,
              {q('tipo_seguro')} AS tipo_seguro,
              {q('sexo')} AS sexo,
              {q('edad')} AS edad_raw,
              {q('tiempo_edad')} AS tiempo_edad,
              {q('estado_civil')} AS estado_civil,
              {q('nivel_instruccion')} AS nivel_instruccion,
              {q('etnia')} AS etnia,
              {q('ocupacion')} AS ocupacion,
              {ub_expr} AS cod_ubigeo_domicilio_raw,
              CASE
                WHEN regexp_matches(COALESCE({ub_expr}, ''), '^[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}-[0-9]{{2}}-[0-9]{{3}}$')
                  THEN replace(substr({ub_expr}, 7, 8), '-', '')
                WHEN regexp_matches(COALESCE({ub_expr}, ''), '^[0-9]{{6}}$')
                  THEN {ub_expr}
                ELSE NULL
              END AS ubigeo_reniec,
              {q('pais')} AS pais_domicilio,
              {q('dep')} AS departamento_domicilio,
              {q('prov')} AS provincia_domicilio,
              {q('dist')} AS distrito_domicilio,
              TRY_CAST({q('fecha')} AS DATE) AS fecha_defuncion,
              TRY_CAST({q('anio')} AS INTEGER) AS anio,
              TRY_CAST({q('mes')} AS INTEGER) AS mes,
              {q('tipo_lugar')} AS tipo_lugar,
              {q('institucion')} AS institucion,
              {q('muerte_violenta')} AS muerte_violenta,
              {q('necropsia')} AS necropsia,
              {q('causa_a')} AS causa_a,
              {q('causa_a_cie')} AS causa_a_cie10,
              {q('causa_b')} AS causa_b,
              {q('causa_b_cie')} AS causa_b_cie10,
              {q('causa_c')} AS causa_c,
              {q('causa_c_cie')} AS causa_c_cie10,
              {q('causa_d')} AS causa_d,
              {q('causa_d_cie')} AS causa_d_cie10,
              {q('causa_e')} AS causa_e,
              {q('causa_e_cie')} AS causa_e_cie10,
              {q('causa_f')} AS causa_f,
              {q('causa_f_cie')} AS causa_f_cie10
            FROM read_csv('{csv_sql}', delim='{delim}', header=true, all_varchar=true, ignore_errors=true)
          )
          SELECT
            *,
            sha256(
              concat_ws('|',
                COALESCE(CAST(fecha_defuncion AS VARCHAR), ''),
                COALESCE(ubigeo_reniec, ''),
                COALESCE(sexo, ''),
                COALESCE(edad_raw, ''),
                COALESCE(tiempo_edad, ''),
                COALESCE(tipo_lugar, ''),
                COALESCE(institucion, ''),
                COALESCE(muerte_violenta, ''),
                COALESCE(causa_a_cie10, ''),
                COALESCE(causa_b_cie10, ''),
                COALESCE(causa_c_cie10, '')
              )
            ) AS record_fingerprint
          FROM src
          WHERE sinadef_n IS NOT NULL
        ) TO '{out_sql}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    cnt = con.execute(f"SELECT COUNT(*) FROM read_parquet('{out_sql}')").fetchone()[0]
    print(f"[parquet] Built {snap_parquet.name} ({cnt:,} rows)")
    return snap_parquet


def consolidate_local_duckdb(snap_parquet: Path, snapshot_date: str, reset_db: bool = False) -> None:
    """Mirror BigQuery SCD-2 lifecycle tables in local DuckDB + export consolidated Parquet."""
    db_path = PROC_DIR / "sinadef.duckdb"
    if reset_db and db_path.exists():
        db_path.unlink()
    pcm_parquet = REF_DIR / "dim_distrito_pcm_2025.parquet"
    if not pcm_parquet.exists():
        raise FileNotFoundError(f"Missing {pcm_parquet}. Run src/build_pcm_dim.py first.")

    con = duckdb.connect(str(db_path))
    pcm_sql = str(pcm_parquet).replace("\\", "/")
    snap_sql = str(snap_parquet).replace("\\", "/")

    con.execute(f"CREATE OR REPLACE TABLE dim_distrito_pcm AS SELECT * FROM read_parquet('{pcm_sql}')")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS sinadef_consolidado (
          entity_key              VARCHAR PRIMARY KEY,
          sinadef_n               BIGINT NOT NULL,
          record_fingerprint      VARCHAR NOT NULL,
          first_seen_date         DATE NOT NULL,
          last_seen_date          DATE NOT NULL,
          disappeared_date        DATE,
          record_status           VARCHAR NOT NULL,
          reappeared_count        INTEGER NOT NULL,
          mutation_count          INTEGER NOT NULL,
          last_mutated_date       DATE,
          reporting_delay_days    INTEGER,
          fecha_defuncion         DATE,
          anio                    INTEGER,
          mes                     INTEGER,
          iso_year                INTEGER,
          iso_week                INTEGER,
          sexo                    VARCHAR,
          edad_anios              DOUBLE,
          grupo_edad              VARCHAR,
          tipo_cdef               VARCHAR,
          etnia                   VARCHAR,
          ocupacion               VARCHAR,
          dep_fallecimiento       VARCHAR,
          prov_fallecimiento      VARCHAR,
          dist_fallecimiento      VARCHAR,
          tipo_seguro             VARCHAR,
          estado_civil            VARCHAR,
          nivel_instruccion       VARCHAR,
          tipo_lugar              VARCHAR,
          institucion             VARCHAR,
          muerte_violenta         VARCHAR,
          necropsia               VARCHAR,
          causa_a                 VARCHAR,
          causa_a_cie10           VARCHAR,
          causa_b_cie10           VARCHAR,
          causa_c_cie10           VARCHAR,
          pais_domicilio          VARCHAR,
          ubigeo_reniec           VARCHAR,
          ubigeo_inei             VARCHAR,
          ubigeo_match_method     VARCHAR,
          departamento_inei       VARCHAR,
          provincia_inei          VARCHAR,
          distrito_inei           VARCHAR,
          tipologia_pcm           VARCHAR,
          categoria_pcm           VARCHAR,
          tipologia_desc          VARCHAR,
          tipologia_orden         INTEGER,
          macroregion_minsa       VARCHAR
        );
        CREATE TABLE IF NOT EXISTS sinadef_record_events (
          event_date            DATE NOT NULL,
          entity_key            VARCHAR NOT NULL,
          sinadef_n             BIGINT NOT NULL,
          event_type            VARCHAR NOT NULL,
          fecha_defuncion       DATE,
          reporting_delay_days  INTEGER,
          departamento_inei     VARCHAR,
          tipologia_pcm         VARCHAR,
          old_fingerprint       VARCHAR,
          new_fingerprint       VARCHAR,
          details               VARCHAR
        );
        CREATE TABLE IF NOT EXISTS sinadef_daily_audit_log (
          snapshot_date               DATE PRIMARY KEY,
          executed_at                 TIMESTAMP NOT NULL,
          source_filename             VARCHAR,
          raw_row_count               BIGINT,
          distinct_n_count            BIGINT,
          new_records                 BIGINT,
          disappeared_records         BIGINT,
          reappeared_records          BIGINT,
          mutated_records             BIGINT,
          max_fecha_defuncion         DATE,
          publication_lag_days        INTEGER,
          median_new_delay_days       DOUBLE,
          pct_ubigeo_matched_peru     DOUBLE,
          pct_cie10_a_valid           DOUBLE
        );
        """
    )

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE tmp_today_enriched AS
        WITH dedup AS (
          SELECT *, ROW_NUMBER() OVER (PARTITION BY sinadef_n ORDER BY ingested_at DESC) AS rn
          FROM read_parquet('{snap_sql}')
        ),
        clean_base AS (
          SELECT * EXCLUDE (rn),
            sha256(
              COALESCE(CAST(fecha_defuncion AS VARCHAR), '') || '|' ||
              UPPER(TRIM(COALESCE(sexo, ''))) || '|' ||
              UPPER(TRIM(COALESCE(edad_raw, ''))) || '|' ||
              UPPER(TRIM(COALESCE(tiempo_edad, ''))) || '|' ||
              UPPER(TRIM(COALESCE(cod_ubigeo_domicilio_raw, ''))) || '|' ||
              UPPER(TRIM(COALESCE(dep_fallecimiento, ''))) || '|' ||
              UPPER(TRIM(COALESCE(prov_fallecimiento, ''))) || '|' ||
              UPPER(TRIM(COALESCE(dist_fallecimiento, ''))) || '|' ||
              UPPER(TRIM(COALESCE(tipo_lugar, '')))
            ) AS person_core_key
          FROM dedup WHERE rn = 1
        ),
        clean AS (
          SELECT *,
            person_core_key || '#' || CAST(ROW_NUMBER() OVER (PARTITION BY person_core_key ORDER BY record_fingerprint, sinadef_n) AS VARCHAR) AS entity_key
          FROM clean_base
        ),
        norm_pcm AS (
          SELECT
            *,
            UPPER(TRIM(strip_accents(COALESCE(departamento, '')))) AS dep_norm,
            UPPER(TRIM(strip_accents(COALESCE(provincia, '')))) AS prov_norm,
            UPPER(TRIM(strip_accents(COALESCE(distrito, '')))) AS dist_norm
          FROM dim_distrito_pcm
        ),
        pcm_by_reniec AS (
          SELECT * EXCLUDE (rn_r) FROM (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY ubigeo_reniec ORDER BY ubigeo_inei) AS rn_r
            FROM norm_pcm WHERE ubigeo_reniec IS NOT NULL
          ) WHERE rn_r = 1
        ),
        pcm_by_name AS (
          SELECT * EXCLUDE (rn_n) FROM (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY dep_norm, prov_norm, dist_norm ORDER BY ubigeo_inei) AS rn_n
            FROM norm_pcm WHERE dep_norm <> ''
          ) WHERE rn_n = 1
        ),
        matched AS (
          SELECT
            c.*,
            COALESCE(pr.ubigeo_inei, pn.ubigeo_inei) AS ubigeo_inei,
            CASE
              WHEN UPPER(TRIM(COALESCE(c.pais_domicilio, ''))) NOT IN ('PERU', 'PERÚ', '', 'SIN REGISTRO') THEN 'FOREIGN'
              WHEN pr.ubigeo_inei IS NOT NULL THEN 'EXACT_RENIEC'
              WHEN pn.ubigeo_inei IS NOT NULL THEN 'NAME_FALLBACK'
              ELSE 'UNMAPPED'
            END AS ubigeo_match_method,
            COALESCE(pr.departamento, pn.departamento, c.departamento_domicilio) AS departamento_inei,
            COALESCE(pr.provincia, pn.provincia, c.provincia_domicilio) AS provincia_inei,
            COALESCE(pr.distrito, pn.distrito, c.distrito_domicilio) AS distrito_inei,
            COALESCE(pr.tipologia_pcm, pn.tipologia_pcm, 'SIN_CLASIFICAR') AS tipologia_pcm,
            COALESCE(pr.categoria_pcm, pn.categoria_pcm, 'SIN_CLASIFICAR') AS categoria_pcm,
            COALESCE(pr.tipologia_desc, pn.tipologia_desc, 'Sin clasificar / Extranjero') AS tipologia_desc,
            COALESCE(pr.tipologia_orden, pn.tipologia_orden, 99) AS tipologia_orden,
            COALESCE(pr.macroregion_minsa, pn.macroregion_minsa, 'SIN_CLASIFICAR') AS macroregion_minsa,
            CASE
              WHEN TRY_CAST(c.edad_raw AS DOUBLE) IS NULL THEN NULL
              WHEN UPPER(TRIM(COALESCE(c.tiempo_edad, ''))) LIKE 'AÑO%' OR UPPER(TRIM(COALESCE(c.tiempo_edad, ''))) LIKE 'ANO%' THEN TRY_CAST(c.edad_raw AS DOUBLE)
              WHEN UPPER(TRIM(COALESCE(c.tiempo_edad, ''))) LIKE 'MES%' THEN TRY_CAST(c.edad_raw AS DOUBLE) / 12.0
              WHEN UPPER(TRIM(COALESCE(c.tiempo_edad, ''))) LIKE 'DIA%' OR UPPER(TRIM(COALESCE(c.tiempo_edad, ''))) LIKE 'DÍA%' THEN TRY_CAST(c.edad_raw AS DOUBLE) / 365.25
              WHEN UPPER(TRIM(COALESCE(c.tiempo_edad, ''))) LIKE 'HORA%' OR UPPER(TRIM(COALESCE(c.tiempo_edad, ''))) LIKE 'MIN%' THEN 0.0
              ELSE NULL
            END AS edad_anios
          FROM clean c
          LEFT JOIN pcm_by_reniec pr ON c.ubigeo_reniec = pr.ubigeo_reniec
          LEFT JOIN pcm_by_name pn
            ON pr.ubigeo_inei IS NULL
            AND UPPER(TRIM(strip_accents(COALESCE(c.departamento_domicilio, '')))) = pn.dep_norm
            AND UPPER(TRIM(strip_accents(COALESCE(c.provincia_domicilio, '')))) = pn.prov_norm
            AND UPPER(TRIM(strip_accents(COALESCE(c.distrito_domicilio, '')))) = pn.dist_norm
        )
        SELECT
          *,
          CAST(isoyear(fecha_defuncion) AS INTEGER) AS iso_year,
          CAST(weekofyear(fecha_defuncion) AS INTEGER) AS iso_week,
          CASE
            WHEN edad_anios IS NULL OR edad_anios < 0 OR edad_anios > 120 THEN 'SIN_REGISTRO'
            WHEN edad_anios < 6 THEN '0-5'
            WHEN edad_anios < 21 THEN '6-20'
            WHEN edad_anios < 60 THEN '21-59'
            WHEN edad_anios < 80 THEN '60-79'
            ELSE '80+'
          END AS grupo_edad
        FROM matched;
        """
    )

    is_initial = con.execute("SELECT COUNT(*) FROM sinadef_consolidado").fetchone()[0] == 0
    con.execute("DELETE FROM sinadef_record_events WHERE event_date = CAST(? AS DATE)", [snapshot_date])

    if not is_initial:
        con.execute(
            """
            INSERT INTO sinadef_record_events
            SELECT CAST(? AS DATE), s.entity_key, s.sinadef_n, 'NEW', s.fecha_defuncion,
                   date_diff('day', s.fecha_defuncion, CAST(? AS DATE)),
                   s.departamento_inei, s.tipologia_pcm, NULL, s.record_fingerprint, 'Nuevo en corte'
            FROM tmp_today_enriched s
            LEFT JOIN sinadef_consolidado t ON s.entity_key = t.entity_key
            WHERE t.entity_key IS NULL
            UNION ALL
            SELECT CAST(? AS DATE), t.entity_key, t.sinadef_n, 'DISAPPEARED', t.fecha_defuncion,
                   date_diff('day', t.fecha_defuncion, CAST(? AS DATE)),
                   t.departamento_inei, t.tipologia_pcm, t.record_fingerprint, NULL,
                   'Última vez visto el ' || CAST(t.last_seen_date AS VARCHAR)
            FROM sinadef_consolidado t
            LEFT JOIN tmp_today_enriched s ON t.entity_key = s.entity_key
            WHERE s.entity_key IS NULL AND t.record_status IN ('ACTIVE', 'REAPPEARED')
            UNION ALL
            SELECT CAST(? AS DATE), s.entity_key, s.sinadef_n, 'REAPPEARED', s.fecha_defuncion,
                   date_diff('day', s.fecha_defuncion, CAST(? AS DATE)),
                   s.departamento_inei, s.tipologia_pcm, t.record_fingerprint, s.record_fingerprint,
                   'Desaparecido desde ' || CAST(t.disappeared_date AS VARCHAR)
            FROM tmp_today_enriched s
            JOIN sinadef_consolidado t ON s.entity_key = t.entity_key
            WHERE t.record_status = 'DISAPPEARED'
            UNION ALL
            SELECT CAST(? AS DATE), s.entity_key, s.sinadef_n, 'MUTATED', s.fecha_defuncion,
                   date_diff('day', s.fecha_defuncion, CAST(? AS DATE)),
                   s.departamento_inei, s.tipologia_pcm, t.record_fingerprint, s.record_fingerprint,
                   'CIE10: ' || COALESCE(t.causa_a_cie10, '') || ' -> ' || COALESCE(s.causa_a_cie10, '')
            FROM tmp_today_enriched s
            JOIN sinadef_consolidado t ON s.entity_key = t.entity_key
            WHERE t.record_fingerprint <> s.record_fingerprint
            """,
            [snapshot_date] * 8,
        )

    con.execute(
        """
        UPDATE sinadef_consolidado
        SET record_status = 'DISAPPEARED',
            disappeared_date = CAST(? AS DATE)
        WHERE record_status IN ('ACTIVE', 'REAPPEARED')
          AND entity_key NOT IN (SELECT entity_key FROM tmp_today_enriched)
        """,
        [snapshot_date],
    )
    con.execute(
        """
        UPDATE sinadef_consolidado AS t
        SET sinadef_n = s.sinadef_n,
            last_seen_date = CAST(? AS DATE),
            record_status = CASE WHEN t.record_status = 'DISAPPEARED' THEN 'REAPPEARED' ELSE 'ACTIVE' END,
            disappeared_date = NULL,
            reappeared_count = t.reappeared_count + CASE WHEN t.record_status = 'DISAPPEARED' THEN 1 ELSE 0 END,
            mutation_count = t.mutation_count + CASE WHEN t.record_fingerprint <> s.record_fingerprint THEN 1 ELSE 0 END,
            last_mutated_date = CASE WHEN t.record_fingerprint <> s.record_fingerprint THEN CAST(? AS DATE) ELSE t.last_mutated_date END,
            record_fingerprint = s.record_fingerprint,
            fecha_defuncion = s.fecha_defuncion,
            anio = s.anio, mes = s.mes, iso_year = s.iso_year, iso_week = s.iso_week,
            sexo = s.sexo, edad_anios = s.edad_anios, grupo_edad = s.grupo_edad,
            tipo_cdef = s.tipo_cdef, etnia = s.etnia, ocupacion = s.ocupacion,
            dep_fallecimiento = s.dep_fallecimiento, prov_fallecimiento = s.prov_fallecimiento, dist_fallecimiento = s.dist_fallecimiento,
            tipo_seguro = s.tipo_seguro, estado_civil = s.estado_civil, nivel_instruccion = s.nivel_instruccion,
            tipo_lugar = s.tipo_lugar, institucion = s.institucion,
            muerte_violenta = s.muerte_violenta, necropsia = s.necropsia,
            causa_a = s.causa_a, causa_a_cie10 = s.causa_a_cie10,
            causa_b_cie10 = s.causa_b_cie10, causa_c_cie10 = s.causa_c_cie10,
            pais_domicilio = s.pais_domicilio, ubigeo_reniec = s.ubigeo_reniec, ubigeo_inei = s.ubigeo_inei,
            ubigeo_match_method = s.ubigeo_match_method,
            departamento_inei = s.departamento_inei, provincia_inei = s.provincia_inei, distrito_inei = s.distrito_inei,
            tipologia_pcm = s.tipologia_pcm, categoria_pcm = s.categoria_pcm,
            tipologia_desc = s.tipologia_desc, tipologia_orden = s.tipologia_orden,
            macroregion_minsa = s.macroregion_minsa
        FROM tmp_today_enriched AS s
        WHERE t.entity_key = s.entity_key
        """,
        [snapshot_date, snapshot_date],
    )
    con.execute(
        """
        INSERT INTO sinadef_consolidado
        SELECT
          s.entity_key, s.sinadef_n, s.record_fingerprint,
          CAST(? AS DATE), CAST(? AS DATE), NULL,
          'ACTIVE', 0, 0, NULL,
          CAST(date_diff('day', s.fecha_defuncion, CAST(? AS DATE)) AS INTEGER),
          s.fecha_defuncion, s.anio, s.mes, s.iso_year, s.iso_week,
          s.sexo, s.edad_anios, s.grupo_edad,
          s.tipo_cdef, s.etnia, s.ocupacion,
          s.dep_fallecimiento, s.prov_fallecimiento, s.dist_fallecimiento,
          s.tipo_seguro, s.estado_civil, s.nivel_instruccion,
          s.tipo_lugar, s.institucion, s.muerte_violenta, s.necropsia,
          s.causa_a, s.causa_a_cie10, s.causa_b_cie10, s.causa_c_cie10,
          s.pais_domicilio, s.ubigeo_reniec, s.ubigeo_inei, s.ubigeo_match_method,
          s.departamento_inei, s.provincia_inei, s.distrito_inei,
          s.tipologia_pcm, s.categoria_pcm, s.tipologia_desc, s.tipologia_orden, s.macroregion_minsa
        FROM tmp_today_enriched s
        LEFT JOIN sinadef_consolidado t ON s.entity_key = t.entity_key
        WHERE t.entity_key IS NULL
        """,
        [snapshot_date, snapshot_date, snapshot_date],
    )

    con.execute("DELETE FROM sinadef_daily_audit_log WHERE snapshot_date = CAST(? AS DATE)", [snapshot_date])
    con.execute(
        """
        INSERT INTO sinadef_daily_audit_log
        SELECT
          CAST(? AS DATE),
          CURRENT_TIMESTAMP,
          ANY_VALUE(source_filename),
          COUNT(*),
          COUNT(DISTINCT entity_key),
          (SELECT COUNT(*) FROM sinadef_record_events WHERE event_date = CAST(? AS DATE) AND event_type = 'NEW'),
          (SELECT COUNT(*) FROM sinadef_record_events WHERE event_date = CAST(? AS DATE) AND event_type = 'DISAPPEARED'),
          (SELECT COUNT(*) FROM sinadef_record_events WHERE event_date = CAST(? AS DATE) AND event_type = 'REAPPEARED'),
          (SELECT COUNT(*) FROM sinadef_record_events WHERE event_date = CAST(? AS DATE) AND event_type = 'MUTATED'),
          MAX(fecha_defuncion),
          CAST(date_diff('day', MAX(fecha_defuncion), CAST(? AS DATE)) AS INTEGER),
          (SELECT MEDIAN(reporting_delay_days) FROM sinadef_record_events WHERE event_date = CAST(? AS DATE) AND event_type = 'NEW'),
          ROUND(100.0 * SUM(CASE WHEN ubigeo_match_method IN ('EXACT_RENIEC','NAME_FALLBACK') THEN 1 ELSE 0 END)
                / NULLIF(SUM(CASE WHEN ubigeo_match_method <> 'FOREIGN' THEN 1 ELSE 0 END), 0), 2),
          ROUND(100.0 * SUM(CASE WHEN regexp_matches(COALESCE(causa_a_cie10, ''), '^[A-Z][0-9]{2}') THEN 1 ELSE 0 END)
                / NULLIF(COUNT(*), 0), 2)
        FROM tmp_today_enriched
        """,
        [snapshot_date] * 7,
    )

    cons_pq = str(PROC_DIR / "sinadef_consolidado.parquet").replace("\\", "/")
    con.execute(f"COPY sinadef_consolidado TO '{cons_pq}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    row = con.execute("SELECT * FROM sinadef_daily_audit_log WHERE snapshot_date = CAST(? AS DATE)", [snapshot_date]).fetchone()
    print("[local] Consolidated into DuckDB:", row)
    con.close()


def load_bigquery(snap_parquet: Path, snapshot_date: str, project: str, dataset: str) -> None:
    """Load daily snapshot Parquet into BigQuery and execute SCD-2 MERGE + audit views."""
    from google.cloud import bigquery

    client = bigquery.Client(project=project)
    ddl_sql = (SQL_BQ_DIR / "01_schema_raw_snapshots.sql").read_text(encoding="utf-8")
    ddl_sql = ddl_sql.replace("sinadef_vigilancia", f"{project}.{dataset}")
    client.query(ddl_sql).result()

    pcm_parquet = REF_DIR / "dim_distrito_pcm_2025.parquet"
    dim_table = f"{project}.{dataset}.dim_distrito_pcm"
    with open(pcm_parquet, "rb") as f:
        client.load_table_from_file(
            f,
            dim_table,
            job_config=bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.PARQUET,
                write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            ),
        ).result()

    part_decorator = snapshot_date.replace("-", "")
    raw_part_table = f"{project}.{dataset}.raw_sinadef_snapshots${part_decorator}"
    with open(snap_parquet, "rb") as f:
        client.load_table_from_file(
            f,
            raw_part_table,
            job_config=bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.PARQUET,
                write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            ),
        ).result()

    for fname in ["02_consolidate_scd2_merge.sql", "03_audit_views.sql"]:
        sql_txt = (SQL_BQ_DIR / fname).read_text(encoding="utf-8")
        sql_txt = sql_txt.replace("sinadef_vigilancia", f"{project}.{dataset}")
        sql_txt = sql_txt.replace("CURRENT_DATE('America/Lima')", f"DATE('{snapshot_date}')")
        client.query(sql_txt).result()
        print(f"[bq] Executed {fname}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Daily SINADEF ingestion & consolidation (REUNIS primary).")
    ap.add_argument("--target", choices=["local", "bigquery", "both"], default="local")
    ap.add_argument("--source", choices=["reunis", "datosabiertos"], default="reunis")
    ap.add_argument("--input-csv", type=Path, default=None, help="Ingest an existing CSV or ZIP instead of downloading.")
    ap.add_argument("--snapshot-date", default=dt.date.today().isoformat())
    ap.add_argument("--project", default=None, help="GCP Project ID (for BigQuery).")
    ap.add_argument("--dataset", default="sinadef_vigilancia", help="BigQuery dataset ID.")
    ap.add_argument("--check-only", action="store_true", help="Only probe remote URL & Last-Modified without downloading.")
    ap.add_argument("--force", action="store_true", help="Force download & re-ingest even if unchanged.")
    ap.add_argument("--reset-local-db", action="store_true", help="Rebuild local DuckDB schema from scratch.")
    args = ap.parse_args()

    meta = None
    if args.input_csv:
        if args.input_csv.suffix.lower() == ".zip":
            csv_path = extract_csv_from_zip(args.input_csv, args.snapshot_date)
            src_name = args.input_csv.name
        else:
            csv_path = args.input_csv
            src_name = csv_path.name
    else:
        meta = discover_freshest_sinadef(prefer=args.source)
        unchanged = is_unchanged_since_last(meta)
        if args.check_only:
            print(f"[check-only] unchanged={unchanged} | source={meta['source']} | Last-Modified={meta['last_modified']}")
            return
        if unchanged and not args.force:
            print("[skip] NO_CHANGE: Last-Modified idéntico al último corte ingerido. Usa --force para reingestar.")
            return
        csv_path = download_sinadef(meta, args.snapshot_date)
        src_name = f"{meta['source']}:{meta['filename']}"

    snap_pq = build_clean_snapshot_parquet(csv_path, args.snapshot_date, src_name)

    if args.target in ("local", "both"):
        consolidate_local_duckdb(snap_pq, args.snapshot_date, reset_db=args.reset_local_db)
    if args.target in ("bigquery", "both"):
        if not args.project:
            raise ValueError("--project is required when --target includes bigquery")
        load_bigquery(snap_pq, args.snapshot_date, args.project, args.dataset)

    if meta:
        save_manifest(meta, args.snapshot_date)


if __name__ == "__main__":
    main()
