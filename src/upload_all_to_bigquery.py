#!/usr/bin/env python3
"""
Cargador unificado a BigQuery para todo el ecosistema SINADEF Vigilancia:
  Dataset destino:  <GCP_PROJECT>.sinadef_vigilancia (location US o southamerica-west1)

Tablas y vistas que crea/actualiza:
  1. dim_distrito_pcm              (1,891 distritos PCM RVM 001-2025-PCM/DVGT)
  2. sinadef_ucod_2024_2026        (501,780 defunciones curadas UCOD OMS Vol. 2, particionada por fecha)
  3. open_meteo_26reg_2024_2026    (28,288 filas clima diario 26 regiones, particionada por fecha)
  4. who_flunet_peru_2024_2026     (304 filas vigilancia viral semanal INS-CDC / WHO FluNet)
  5. cie10_agent_dictionary        (313 expresiones clinicas auditadas por Agente CIE-10)
  6. raw_sinadef_snapshots         (1,628,318 filas corte REUNIS 2026-12-24, particionada por snapshot_date)
  7. sinadef_consolidado           (Tabla maestra SCD-2 tras MERGE) + sinadef_record_events + sinadef_daily_audit_log
  8. Vistas analiticas:
     - v_audit_reporting_triangle
     - v_audit_lifecycle_by_territory
     - v_weekly_deaths_by_pcm
     - v_excess_mortality_pcm_weekly
     - vw_ucod_semanal_region
     - vw_ucod_calidad_codificacion
"""

import argparse
import glob
import json
import os
import time
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from google.cloud import bigquery

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_REF = BASE_DIR / "data" / "ref"
DATA_CURATED = BASE_DIR / "data" / "curated"
DATA_PROC = BASE_DIR / "data" / "processed"
SQL_BQ_DIR = BASE_DIR / "sql" / "bigquery"


def sanitize_parquet_for_bq(src_pq: Path, tmp_pq: Path, date_cols: list[str] | None = None, required_cols: set[str] | None = None) -> Path:
    """Convert any nanosecond timestamps to microseconds and align REQUIRED nullability with BigQuery DDL."""
    df = pd.read_parquet(src_pq)
    for col in df.columns:
        if date_cols and col in date_cols:
            df[col] = pd.to_datetime(df[col]).dt.date
        elif pd.api.types.is_datetime64_any_dtype(df[col]):
            df[col] = df[col].dt.as_unit("us")
    table = pa.Table.from_pandas(df, preserve_index=False)
    req = required_cols or set()
    new_fields = []
    for f in table.schema:
        ftype = pa.timestamp("us", tz=f.type.tz) if pa.types.is_timestamp(f.type) else f.type
        new_fields.append(pa.field(f.name, ftype, nullable=(f.name not in req)))
    table = table.cast(pa.schema(new_fields))
    pq.write_table(table, tmp_pq)
    return tmp_pq


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default=os.environ.get("GCP_PROJECT_ID", ""), required=not bool(os.environ.get("GCP_PROJECT_ID")))
    ap.add_argument("--dataset", default="sinadef_vigilancia")
    ap.add_argument("--location", default="US")
    ap.add_argument("--snapshot-date", default="2026-12-24")
    ap.add_argument("--skip-raw-snapshot", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    client = bigquery.Client(project=args.project, location=args.location)
    ds_ref = bigquery.Dataset(f"{args.project}.{args.dataset}")
    ds_ref.location = args.location
    ds_ref.description = (
        "Vigilancia diaria SINADEF-MINSA (REUNIS), Consolidacion SCD-2, Tipologia PCM (RVM 001-2025), "
        "Causa Basica UCOD (OMS Vol. 2, 2024-2026), Open-Meteo 26 regiones y WHO/OPS FluNet Peru."
    )
    client.create_dataset(ds_ref, exists_ok=True)
    print(f"[1/7] Dataset ready: {args.project}.{args.dataset} (location={args.location})")

    tmp_dir = DATA_CURATED / "_bq_stage"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    # 2. Execute core schema DDL (01_schema_raw_snapshots.sql)
    ddl1 = (SQL_BQ_DIR / "01_schema_raw_snapshots.sql").read_text(encoding="utf-8")
    ddl1 = ddl1.replace("`sinadef_vigilancia.", f"`{args.project}.{args.dataset}.")
    ddl1 = ddl1.replace("`sinadef_vigilancia`", f"`{args.project}.{args.dataset}`")
    client.query(ddl1, location=args.location).result()
    print(f"[2/7] Core SCD-2 schema verified ({time.time()-t0:.1f}s)")

    # Helper to load Parquet file
    def load_pq(local_pq: Path, table_name: str, part_field: str | None = None, cluster_fields: list[str] | None = None, date_cols: list[str] | None = None, partition_decorator: str | None = None, required_cols: set[str] | None = None):
        stage_pq = sanitize_parquet_for_bq(local_pq, tmp_dir / f"{table_name}.parquet", date_cols=date_cols, required_cols=required_cols)
        target = f"{args.project}.{args.dataset}.{table_name}"
        if partition_decorator:
            target = f"{target}${partition_decorator}"
        cfg_kwargs = {
            "source_format": bigquery.SourceFormat.PARQUET,
            "write_disposition": bigquery.WriteDisposition.WRITE_TRUNCATE,
        }
        if part_field and not partition_decorator:
            cfg_kwargs["time_partitioning"] = bigquery.TimePartitioning(field=part_field)
        if cluster_fields and not partition_decorator:
            cfg_kwargs["clustering_fields"] = cluster_fields
        with open(stage_pq, "rb") as fp:
            job = client.load_table_from_file(fp, target, job_config=bigquery.LoadJobConfig(**cfg_kwargs), location=args.location)
        job.result()
        tbl = client.get_table(f"{args.project}.{args.dataset}.{table_name}")
        print(f"      -> Loaded {table_name:32s}: {tbl.num_rows:>10,} rows ({tbl.num_bytes / (1024*1024):.1f} MB) [{time.time()-t0:.1f}s]")

    # 3. Upload Reference & Curated Tables
    print("[3/7] Uploading reference & curated analytical tables...")
    load_pq(DATA_REF / "dim_distrito_pcm_2025.parquet", "dim_distrito_pcm", cluster_fields=["tipologia_pcm", "ubigeo_reniec", "ubigeo_inei"])
    load_pq(
        DATA_CURATED / "sinadef_ucod_2024_2026.parquet",
        "sinadef_ucod_2024_2026",
        part_field="fecha_defuncion",
        cluster_fields=["region_26", "ucod_bucket", "ucod_3char", "tipologia_pcm"],
        date_cols=["fecha_defuncion"],
    )
    load_pq(
        DATA_REF / "open_meteo_26reg_2024_2026.parquet",
        "open_meteo_26reg_2024_2026",
        part_field="fecha",
        cluster_fields=["region"],
        date_cols=["fecha"],
    )
    load_pq(
        DATA_REF / "who_flunet_viw_fnt_peru_2024_2026.parquet",
        "who_flunet_peru_2024_2026",
        cluster_fields=["ISO_YEAR", "ISO_WEEK", "ORIGIN_SOURCE"],
    )

    # 3b. Upload Specialist CIE-10 Agent Dictionary (313 audited expressions)
    agent_json = json.load(open(DATA_REF / "cie10_agent_dictionary.json", encoding="utf-8"))
    agent_rows = [
        {
            "norm_text": k,
            "cie10_code": v["code"],
            "label_es": v.get("label_es", ""),
            "confidence": float(v.get("conf", 0.9)),
            "is_garbage": bool(v.get("is_garbage", False)),
            "who_note": v.get("who_note", ""),
        }
        for k, v in agent_json.items()
    ]
    agent_df = pd.DataFrame(agent_rows)
    agent_pq = tmp_dir / "cie10_agent_dictionary.parquet"
    agent_df.to_parquet(agent_pq, index=False)
    load_pq(agent_pq, "cie10_agent_dictionary", cluster_fields=["cie10_code", "is_garbage"])

    # 4. Upload full REUNIS snapshot (1,628,318 rows) into raw_sinadef_snapshots + run SCD-2 MERGE
    if not args.skip_raw_snapshot:
        snap_candidates = sorted(DATA_PROC.glob("*snap*.parquet"))
        if not snap_candidates:
            snap_candidates = sorted(Path(r"G:\Mi unidad\00BD\01MINSA\03SINADEF\01BDP\data\processed").glob("*snap*.parquet"))
        if snap_candidates:
            import re
            snap_pq = snap_candidates[-1]
            m = re.search(r"(\d{4}-\d{2}-\d{2})", snap_pq.name)
            snap_date = m.group(1) if m else args.snapshot_date
            part_dec = snap_date.replace("-", "")
            print(f"[4/7] Uploading full REUNIS snapshot ({snap_pq.name}, partition ${part_dec})...")
            load_pq(snap_pq, "raw_sinadef_snapshots", date_cols=["snapshot_date", "fecha_defuncion"], partition_decorator=part_dec, required_cols={"snapshot_date", "ingested_at", "sinadef_n", "record_fingerprint"})

            print(f"[5/7] Executing SCD-2 MERGE (02_consolidate_scd2_merge.sql for {snap_date})...")
            merge_sql = (SQL_BQ_DIR / "02_consolidate_scd2_merge.sql").read_text(encoding="utf-8")
            merge_sql = merge_sql.replace("`sinadef_vigilancia.", f"`{args.project}.{args.dataset}.")
            merge_sql = merge_sql.replace("CURRENT_DATE('America/Lima')", f"DATE('{snap_date}')")
            client.query(merge_sql, location=args.location).result()
            print(f"      -> SCD-2 MERGE completed [{time.time()-t0:.1f}s]")
        else:
            print("[4/7] WARNING: No processed snapshot_*.parquet found; skipping raw_sinadef_snapshots.")
    else:
        print("[4-5/7] Skipped raw snapshot per --skip-raw-snapshot")

    # 6. Create all analytical views (03_audit_views.sql + views from 04_ucod_curated_table.sql)
    print("[6/7] Creating BigQuery analytical views...")
    v1_sql = (SQL_BQ_DIR / "03_audit_views.sql").read_text(encoding="utf-8")
    v1_sql = v1_sql.replace("`sinadef_vigilancia.", f"`{args.project}.{args.dataset}.")
    client.query(v1_sql, location=args.location).result()

    # Extract only CREATE OR REPLACE VIEW statements from 04_ucod_curated_table.sql
    ddl4 = (SQL_BQ_DIR / "04_ucod_curated_table.sql").read_text(encoding="utf-8")
    v4_start = ddl4.find("CREATE OR REPLACE VIEW")
    if v4_start >= 0:
        v4_sql = ddl4[v4_start:].replace("`sinadef_vigilancia.", f"`{args.project}.{args.dataset}.")
        client.query(v4_sql, location=args.location).result()
    print(f"      -> All 6 analytical views created [{time.time()-t0:.1f}s]")

    # 7. Final Live Verification directly from BigQuery
    print(f"\n[7/7] LIVE BIGQUERY VERIFICATION ({args.project}.{args.dataset}):")
    tables = list(client.list_tables(f"{args.project}.{args.dataset}"))
    for t in sorted(tables, key=lambda x: (x.table_type, x.table_id)):
        full = client.get_table(t.reference)
        if full.table_type == "TABLE":
            print(f"  [TABLE] {t.table_id:34s} | rows={full.num_rows:>10,} | size={full.num_bytes/(1024*1024):6.1f} MB")
        else:
            print(f"  [VIEW ] {t.table_id:34s}")

    # Smoke-test query on vw_ucod_calidad_codificacion
    smoke = client.query(
        f"""
        SELECT anio, SUM(total_defunciones) AS n,
               ROUND(100.0 * SUM(total_defunciones * pct_garbage_raw_a / 100.0) / SUM(total_defunciones), 1) AS raw_g,
               ROUND(100.0 * SUM(total_defunciones * pct_garbage_ucod / 100.0) / SUM(total_defunciones), 1) AS ucod_g,
               SUM(dengue_raw_a) AS d_raw, SUM(dengue_ucod) AS d_ucod
        FROM `{args.project}.{args.dataset}.vw_ucod_calidad_codificacion`
        GROUP BY 1 ORDER BY 1
        """,
        location=args.location,
    ).result()
    print("\n  Smoke-test query (vw_ucod_calidad_codificacion in BigQuery):")
    for r in smoke:
        print(f"    {r.anio}: n={r.n:,} | Garbage RawA={r.raw_g}% -> UCOD={r.ucod_g}% | Dengue RawA={r.d_raw} -> UCOD={r.d_ucod}")

    # Clean up temporary staging parquets
    for f in tmp_dir.glob("*.parquet"):
        f.unlink(missing_ok=True)
    print(f"\nALL DONE in {time.time()-t0:.1f}s!")


if __name__ == "__main__":
    main()
