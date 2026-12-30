#!/usr/bin/env python3
r"""
Orquestador diario automatico SINADEF -> DuckDB + BigQuery (<GCP_PROJECT>.sinadef_vigilancia) + Tablero + Drive.

Flujo diario (via Task Scheduler / cron / GitHub Actions):
  1. Sondea REUNIS (Last-Modified / Content-Length) para evitar descargas redundantes.
  2. Si hay nuevo corte (o --force):
       a) Descarga ZIP REUNIS, extrae CSV y construye raw_snapshot_<fecha>.parquet.
       b) Consolida SCD-2 (entity_key) en DuckDB local.
       c) Sube particion diaria a <project>.<dataset>.raw_sinadef_snapshots$<YYYYMMDD>
          con esquema REQUIRED exacto y ejecuta 02_consolidate_scd2_merge.sql (detecta NEW,
          DISAPPEARED, REAPPEARED y MUTATED).
       d) Recalcula tabla curada UCOD OMS Vol. 2 (2024-2026) y la actualiza en BigQuery.
       e) Actualiza JSONs de auditoria, exceso/forecast, CIE-10 y atribucion para el tablero.
       f) Sincroniza artefactos actualizados a un directorio opcional (SINADEF_SYNC_DIR).
       g) Publica automaticamente los JSONs publicos (`web/data/*.json`) al sitio de Cloudflare
          Pages (`dge-dengue-heatmap/web/sinadef/data/`) y al repo open-source (sin tocar scripts internos).
  3. Registra bitacora diaria completa en logs/daily_sinadef_<YYYY-MM-DD>.log.
"""

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DRIVE_DIR = Path(os.environ.get("SINADEF_SYNC_DIR", r"G:\Mi unidad\00BD\01MINSA\03SINADEF\01BDP"))
PUBLIC_WEB_REPO = Path(os.environ.get("SINADEF_PUBLIC_WEB_REPO", str(BASE_DIR.parent / "dge-dengue-heatmap")))
DEFAULT_KEY = Path(os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")) if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") else None
VENV_PY = Path(sys.executable)
LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(BASE_DIR / "src"))
import ingest_sinadef as ing


def log(msg: str, log_fp) -> None:
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    log_fp.write(line + "\n")
    log_fp.flush()


def run_step(cmd: list[str], env: dict, log_fp, label: str) -> None:
    log(f"RUN [{label}]: {' '.join(cmd)}", log_fp)
    t0 = time.time()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.stdout:
        for ln in proc.stdout.strip().splitlines()[-12:]:
            log(f"  | {ln}", log_fp)
    if proc.returncode != 0:
        if proc.stderr:
            for ln in proc.stderr.strip().splitlines()[-15:]:
                log(f"  ! {ln}", log_fp)
        raise RuntimeError(f"Step '{label}' failed with exit code {proc.returncode}")
    log(f"OK  [{label}] ({time.time() - t0:.1f}s)", log_fp)


def upload_snapshot_and_merge_bq(snap_pq: Path, snap_date: str, project: str, dataset: str, location: str, log_fp) -> dict:
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    from google.cloud import bigquery

    t0 = time.time()
    part_dec = snap_date.replace("-", "")
    stage = BASE_DIR / "data" / "curated" / "_bq_stage" / f"raw_snap_{part_dec}.parquet"
    stage.parent.mkdir(parents=True, exist_ok=True)

    df = pd.read_parquet(snap_pq)
    for c in ["snapshot_date", "fecha_defuncion"]:
        if c in df.columns:
            df[c] = pd.to_datetime(df[c]).dt.date
    for c in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            df[c] = df[c].dt.as_unit("us")

    req_cols = {"snapshot_date", "ingested_at", "sinadef_n", "record_fingerprint"}
    tbl_pa = pa.Table.from_pandas(df, preserve_index=False)
    new_fields = []
    for f in tbl_pa.schema:
        ftype = pa.timestamp("us", tz=f.type.tz) if pa.types.is_timestamp(f.type) else f.type
        new_fields.append(pa.field(f.name, ftype, nullable=(f.name not in req_cols)))
    tbl_pa = tbl_pa.cast(pa.schema(new_fields))
    pq.write_table(tbl_pa, stage)

    client = bigquery.Client(project=project, location=location)
    target = f"{project}.{dataset}.raw_sinadef_snapshots${part_dec}"
    log(f"BQ uploading {len(df):,} rows -> {target}...", log_fp)
    with open(stage, "rb") as fp:
        job = client.load_table_from_file(
            fp,
            target,
            job_config=bigquery.LoadJobConfig(
                source_format=bigquery.SourceFormat.PARQUET,
                write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            ),
            location=location,
        )
    job.result()
    stage.unlink(missing_ok=True)

    # Run SCD-2 MERGE
    merge_sql = (BASE_DIR / "sql" / "bigquery" / "02_consolidate_scd2_merge.sql").read_text(encoding="utf-8")
    merge_sql = merge_sql.replace("`sinadef_vigilancia.", f"`{project}.{dataset}.")
    merge_sql = merge_sql.replace("CURRENT_DATE('America/Lima')", f"DATE('{snap_date}')")
    client.query(merge_sql, location=location).result()
    log(f"BQ SCD-2 MERGE complete ({time.time() - t0:.1f}s)", log_fp)

    rows = list(
        client.query(
            f"SELECT * FROM `{project}.{dataset}.sinadef_daily_audit_log` WHERE snapshot_date = DATE('{snap_date}')",
            location=location,
        ).result()
    )
    return dict(rows[0]) if rows else {}


def sync_to_drive(log_fp) -> None:
    if not DRIVE_DIR.exists():
        log(f"WARN: Google Drive path not mounted ({DRIVE_DIR}); skipping Drive sync.", log_fp)
        return
    pairs = [
        (BASE_DIR / "data" / "curated" / "sinadef_ucod_2024_2026.parquet", DRIVE_DIR / "data" / "curated" / "sinadef_ucod_2024_2026.parquet"),
        (BASE_DIR / "data" / "manifest.json", DRIVE_DIR / "data" / "manifest.json"),
    ]
    for p in (BASE_DIR / "web" / "data").glob("*.json"):
        pairs.append((p, DRIVE_DIR / "web" / "data" / p.name))
    for p in (BASE_DIR / "reports").glob("*.md"):
        pairs.append((p, DRIVE_DIR / "reports" / p.name))
    copied = 0
    for src, dst in pairs:
        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1
    log(f"Synced {copied} updated files to Google Drive ({DRIVE_DIR})", log_fp)


def _git_commit_and_push(repo_dir: Path, rel_paths: list[str], commit_msg: str, log_fp, label: str) -> None:
    if not (repo_dir / ".git").exists():
        log(f"WARN [{label}]: not a git repo ({repo_dir}); skipping.", log_fp)
        return
    add_cmd = ["git", "-C", str(repo_dir), "add", "--"] + rel_paths
    p_add = subprocess.run(add_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p_add.returncode != 0:
        log(f"WARN [{label}]: git add failed: {p_add.stderr.strip()}", log_fp)
        return
    p_diff = subprocess.run(["git", "-C", str(repo_dir), "diff", "--cached", "--quiet"])
    if p_diff.returncode == 0:
        log(f"OK [{label}]: no staged changes to publish.", log_fp)
        return
    p_cm = subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", commit_msg],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if p_cm.returncode != 0:
        log(f"WARN [{label}]: git commit failed: {p_cm.stderr.strip()}", log_fp)
        return
    p_push = subprocess.run(
        ["git", "-C", str(repo_dir), "-c", "http.postBuffer=524288000", "push", "origin", "main"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if p_push.returncode != 0:
        log(f"WARN [{label}]: git push failed: {p_push.stderr.strip()}", log_fp)
        return
    log(f"OK [{label}]: committed & pushed ({commit_msg})", log_fp)


def publish_public_web(snap_date: str, log_fp, public_repo_dir: Path = PUBLIC_WEB_REPO) -> None:
    """Publish ONLY public SINADEF web/data/*.json to Cloudflare Pages repo and open-source repo."""
    analytics_path = BASE_DIR / "web" / "data" / "sinadef_analytics.json"
    max_fecha = snap_date
    if analytics_path.exists():
        try:
            meta = json.loads(analytics_path.read_text(encoding="utf-8")).get("meta", {})
            max_fecha = meta.get("max_fecha_raw") or snap_date
        except Exception:
            pass

    json_files = sorted((BASE_DIR / "web" / "data").glob("*.json"))
    if not json_files:
        log("WARN [PUBLISH]: no web/data/*.json files found.", log_fp)
        return

    # 1. Copy public JSONs to Cloudflare Pages unified site repo (dge-dengue-heatmap) and push
    if public_repo_dir.exists():
        dst_dir = public_repo_dir / "web" / "sinadef" / "data"
        dst_dir.mkdir(parents=True, exist_ok=True)
        rel_copied = []
        for src in json_files:
            shutil.copy2(src, dst_dir / src.name)
            rel_copied.append(f"web/sinadef/data/{src.name}")
        _git_commit_and_push(
            public_repo_dir,
            rel_copied,
            f"chore(sinadef): actualizacion diaria SINADEF (corte {max_fecha})",
            log_fp,
            "CLOUDFLARE_PAGES_WEB",
        )
    else:
        log(f"WARN [CLOUDFLARE_PAGES_WEB]: repo path not found ({public_repo_dir}); skipping.", log_fp)

    # 2. Push ONLY public data JSONs + audit report in open-source repo (never untracked/internal scripts)
    oss_rel = [f"web/data/{p.name}" for p in json_files]
    if (BASE_DIR / "reports" / "auditoria_sinadef.md").exists():
        oss_rel.append("reports/auditoria_sinadef.md")
    _git_commit_and_push(
        BASE_DIR,
        oss_rel,
        f"chore(data): actualizacion diaria SINADEF (corte {max_fecha})",
        log_fp,
        "GITHUB_OPENSOURCE",
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Daily SINADEF automated BigQuery + UCOD pipeline.")
    ap.add_argument("--project", default=os.environ.get("GCP_PROJECT_ID", ""))
    ap.add_argument("--dataset", default="sinadef_vigilancia")
    ap.add_argument("--location", default="US")
    ap.add_argument("--key-file", default=str(DEFAULT_KEY) if DEFAULT_KEY else "")
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--publish-only", action="store_true", help="Sync & push existing web/data/*.json without re-ingesting.")
    ap.add_argument("--skip-web-publish", action="store_true", help="Skip git push to Cloudflare Pages / GitHub.")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    today = dt.date.today().isoformat()
    log_path = LOGS_DIR / f"daily_sinadef_{today}.log"

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if not env.get("GOOGLE_APPLICATION_CREDENTIALS") and args.key_file and Path(args.key_file).exists():
        env["GOOGLE_APPLICATION_CREDENTIALS"] = args.key_file
    if env.get("GOOGLE_APPLICATION_CREDENTIALS"):
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = env["GOOGLE_APPLICATION_CREDENTIALS"]
    if not args.project and not args.publish_only:
        raise ValueError("Specify --project or set GCP_PROJECT_ID environment variable.")

    with open(log_path, "a", encoding="utf-8") as log_fp:
        log("=" * 72, log_fp)
        log(f"START Daily SINADEF Job | project={args.project}.{args.dataset} | check_only={args.check_only} | publish_only={args.publish_only} | force={args.force}", log_fp)

        if args.publish_only:
            publish_public_web(today, log_fp)
            log("PUBLISH-ONLY complete. Exiting 0.", log_fp)
            return

        # 1. Probe REUNIS freshness
        meta = ing.discover_freshest_sinadef(prefer="reunis")
        unchanged = ing.is_unchanged_since_last(meta)
        log(
            f"REUNIS probe: source={meta.get('source')} | filename={meta.get('filename')} | "
            f"last_modified={meta.get('last_modified')} | content_length={meta.get('content_length')} | unchanged={unchanged}",
            log_fp,
        )

        # Verify BigQuery auth even in check-only mode
        from google.cloud import bigquery
        bq_client = bigquery.Client(project=args.project, location=args.location)
        latest_bq = list(
            bq_client.query(
                f"SELECT snapshot_date, raw_row_count, new_records, disappeared_records, reappeared_records, mutated_records, max_fecha_defuncion "
                f"FROM `{args.project}.{args.dataset}.sinadef_daily_audit_log` ORDER BY snapshot_date DESC LIMIT 1",
                location=args.location,
            ).result()
        )
        if latest_bq:
            log(f"BQ latest audit log: {dict(latest_bq[0])}", log_fp)

        if args.check_only:
            log("CHECK-ONLY complete. Exiting 0.", log_fp)
            return

        if unchanged and not args.force:
            log("NO_CHANGE: REUNIS Last-Modified sin cambios desde el ultimo corte. Nada que cargar hoy.", log_fp)
            return

        # 2. Download fresh REUNIS snapshot & consolidate locally
        csv_path = ing.download_sinadef(meta, today)
        src_name = f"{meta['source']}:{meta['filename']}"
        snap_pq = ing.build_clean_snapshot_parquet(csv_path, today, src_name)
        ing.consolidate_local_duckdb(snap_pq, today, reset_db=False)
        log(f"Local DuckDB SCD-2 updated from {csv_path.name}", log_fp)

        # 3. Upload daily partition + run SCD-2 MERGE in BigQuery
        audit_row = upload_snapshot_and_merge_bq(snap_pq, today, args.project, args.dataset, args.location, log_fp)
        log(f"BQ Daily SCD-2 Audit Summary: {audit_row}", log_fp)

        # 4. Save manifest only after successful BQ SCD-2 MERGE
        ing.save_manifest(meta, today)

        # 5. Refresh curated UCOD 2024-2026 (local + BigQuery) & dashboard analytics
        py = str(VENV_PY)
        run_step([py, str(BASE_DIR / "src" / "build_ucod_2024_2026.py"), "--target", "both", "--project", args.project, "--dataset", args.dataset], env, log_fp, "UCOD_2024_2026_BQ")
        run_step([py, str(BASE_DIR / "src" / "audit_sinadef.py")], env, log_fp, "AUDIT_SINADEF")
        run_step([py, str(BASE_DIR / "src" / "analytics_excess.py")], env, log_fp, "ANALYTICS_EXCESS")
        run_step([py, str(BASE_DIR / "src" / "build_ecnt_2018_2026.py")], env, log_fp, "ECNT_2018_2026")
        run_step([py, str(BASE_DIR / "src" / "build_lima_dge_experiment.py")], env, log_fp, "LIMA_DGE_EXPERIMENT")
        run_step([py, str(BASE_DIR / "src" / "cie10_normalizer_coder.py")], env, log_fp, "CIE10_DEC_BENCHMARK")
        run_step([py, str(BASE_DIR / "src" / "attribution_dec2026.py")], env, log_fp, "ATTRIBUTION_5WAY")

        # 6. Sync artifacts + log to Drive
        sync_to_drive(log_fp)
        if DRIVE_DIR.exists():
            drv_logs = DRIVE_DIR / "logs"
            drv_logs.mkdir(parents=True, exist_ok=True)
            shutil.copy2(log_path, drv_logs / log_path.name)

        # 7. Publish updated public JSONs to Cloudflare Pages & open-source GitHub repo
        if not args.skip_web_publish:
            publish_public_web(today, log_fp)

        log("SUCCESS: Daily SINADEF BigQuery + UCOD + Dashboard pipeline finished cleanly.", log_fp)


if __name__ == "__main__":
    main()
