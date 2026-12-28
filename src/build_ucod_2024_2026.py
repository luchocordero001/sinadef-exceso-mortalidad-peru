#!/usr/bin/env python3
"""
Pipeline Curado de Causa Basica de Defuncion (UCOD OMS Volumen 2) para TODO SINADEF 2024-2026.
  - Procesa ~490,000+ defunciones (2024-01-01 al corte REUNIS 2026-12-23).
  - Completa codigos CIE-10 faltantes en Causas A..F usando:
      1) Normalizador clinico peruano
      2) Diccionario empirico de consenso (SINADEF 2017-2026)
      3) Diccionario auditado del Agente Especialista CIE-10 (cie10_agent_dictionary.json)
      4) Reglas lexicas OMS CIE-10 en espanol
  - Aplica el motor deterministico OMS CIE-10 Volumen 2 (select_ucod_who_vol2) a cada defuncion.
  - Exporta:
      * data/curated/sinadef_ucod_2024_2026.parquet (listo para BigQuery LOAD)
      * Tabla DuckDB `sinadef_ucod_2024_2026` en data/sinadef.duckdb (o local curated.duckdb)
      * web/data/sinadef_ucod_history.json (series semanales UCOD 2024-2026 para el tablero)
      * Carga directa opcional a BigQuery con `--target bigquery --project ... --dataset ...`
"""

import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cie10_normalizer_coder import (
    CURATED_WHO_RULES,
    STRICT_TERMINAL_3CHAR,
    c3,
    classify_bucket_cie,
    clean_cie,
    normalize_cause_text,
    select_ucod_who_vol2,
)

BASE_DIR = Path(r"C:\Users\lucho\.gemini\antigravity\scratch\sinadef-vigilancia")
DATA_RAW = BASE_DIR / "data" / "raw"
DATA_REF = BASE_DIR / "data" / "ref"
DATA_CURATED = BASE_DIR / "data" / "curated"
WEB_DATA = BASE_DIR / "web" / "data"
DATA_CURATED.mkdir(parents=True, exist_ok=True)

COAST_REGIONS = {
    "TUMBES", "PIURA", "LAMBAYEQUE", "LA LIBERTAD", "ANCASH",
    "LIMA METROPOLITANA", "LIMA PROVINCIAS", "CALLAO", "ICA",
}


def load_pcm_crosswalk() -> tuple[dict[str, tuple[str, str]], dict[tuple[str, str, str], tuple[str, str]]]:
    """Map RENIEC 6-digit code (and normalized dep/prov/dist fallback) -> (ubigeo_inei, tipologia_pcm)."""
    import unicodedata
    pcm_pq = DATA_REF / "dim_distrito_pcm_2025.parquet"
    if not pcm_pq.exists():
        return {}, {}
    df = pd.read_parquet(pcm_pq)
    by_code = {}
    by_name = {}
    def _ns(x):
        s = unicodedata.normalize("NFKD", str(x or "").upper().strip())
        return "".join(c for c in s if not unicodedata.combining(c))
    for _, r in df.iterrows():
        inei = str(r.get("ubigeo_inei", "")).zfill(6)
        ren = str(r.get("ubigeo_reniec", "")).zfill(6)
        tip = str(r.get("tipologia_pcm", r.get("tipologia", "")))
        if ren and ren != "000000" and tip:
            by_code[ren] = (inei, tip)
        if inei and inei not in by_code and tip:
            by_code[inei] = (inei, tip)
        k = (_ns(r.get("departamento")), _ns(r.get("provincia")), _ns(r.get("distrito")))
        if k[0] and tip:
            by_name[k] = (inei, tip)
    return by_code, by_name


def extract_reniec6(raw: str) -> str:
    if not raw:
        return ""
    parts = str(raw).strip().split("-")
    if len(parts) >= 5 and all(p.isdigit() for p in parts[2:5]):
        return f"{parts[2].zfill(2)}{parts[3].zfill(2)}{parts[4].zfill(2)}"
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    return digits[:6] if len(digits) == 6 else ""


def age_group_dengue(edad_raw, tiempo_raw) -> tuple[int | None, str]:
    t = str(tiempo_raw or "").upper().strip()
    try:
        e = int(float(edad_raw))
    except Exception:
        return (None, "NR")
    if t in ("MESES", "DIAS", "HORAS", "MINUTOS"):
        return (0, "00-05")
    if e < 0 or e > 125:
        return (None, "NR")
    if e <= 5:
        return (e, "00-05")
    if e <= 20:
        return (e, "06-20")
    if e <= 59:
        return (e, "21-59")
    if e <= 79:
        return (e, "60-79")
    return (e, "80+")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["local", "bigquery", "both"], default="local")
    parser.add_argument("--project", default="")
    parser.add_argument("--dataset", default="sinadef_vigilancia")
    args = parser.parse_args()

    t0 = time.time()
    csv_path = str(sorted(DATA_RAW.glob("sinadef_reunis_*.csv"))[-1])
    print(f"[UCOD 2024-2026] Source: {csv_path}")

    con = duckdb.connect()
    con.execute(
        f"CREATE VIEW s AS SELECT * FROM read_csv('{csv_path}', delim=',', header=true, all_varchar=true, ignore_errors=true, strict_mode=false)"
    )

    # 1. Build full empirical consensus dict on 2017-2026 coded pairs
    print("[1/5] Building empirical consensus dictionary (2017-2026)...")
    pair_rows = con.execute("""
    WITH unpiv AS (
      SELECT DEBIDO_CAUSA_A AS txt, CAUSA_A_CIEX AS cie FROM s
      UNION ALL SELECT DEBIDO_CAUSA_B, CAUSA_B_CIEX FROM s
      UNION ALL SELECT DEBIDO_CAUSA_C, CAUSA_C_CIEX FROM s
      UNION ALL SELECT DEBIDO_CAUSA_D, CAUSA_D_CIEX FROM s
      UNION ALL SELECT DEBIDO_CAUSA_E, CAUSA_E_CIEX FROM s
      UNION ALL SELECT DEBIDO_CAUSA_F, CAUSA_F_CIEX FROM s
    )
    SELECT UPPER(TRIM(txt)), UPPER(TRIM(cie)), COUNT(*)
    FROM unpiv
    WHERE txt IS NOT NULL AND UPPER(TRIM(txt)) NOT IN ('','SIN REGISTRO')
      AND cie IS NOT NULL AND regexp_matches(UPPER(TRIM(cie)), '^[A-Z][0-9]{2}[0-9A-Z]?$')
    GROUP BY 1, 2
    """).fetchall()

    counts = defaultdict(Counter)
    for rtxt, rcie, cnt in pair_rows:
        nt = normalize_cause_text(rtxt)
        cc = clean_cie(rcie)
        if nt and cc:
            counts[nt][cc] += cnt

    emp_dict = {}
    for nt, ctr in counts.items():
        tot = sum(ctr.values())
        code, top_n = ctr.most_common(1)[0]
        if tot >= 2 and (top_n / tot) >= 0.65:
            emp_dict[nt] = code

    agent_path = DATA_REF / "cie10_agent_dictionary.json"
    agent_dict = json.load(open(agent_path, encoding="utf-8")) if agent_path.exists() else {}
    print(f"    Dictionaries ready: {len(emp_dict):,} empirical + {len(agent_dict):,} Specialist Agent CIE-10 ({time.time()-t0:.1f}s)")

    # Memoize text -> (code, source) for massive speedup across ~3M mentions!
    text_cache: dict[str, tuple[str, str]] = {}

    def resolve_text(raw_txt: str) -> tuple[str, str]:
        if not raw_txt:
            return ("", "EMPTY")
        if raw_txt in text_cache:
            return text_cache[raw_txt]
        nt = normalize_cause_text(raw_txt)
        if not nt:
            res = ("", "EMPTY")
        elif nt in emp_dict:
            res = (emp_dict[nt], "EMPIRICAL")
        elif nt in agent_dict:
            res = (agent_dict[nt]["code"], "AGENT_CIE10")
        else:
            res = ("", "UNRESOLVED")
            for pat, code, _ in CURATED_WHO_RULES:
                if pat.search(nt):
                    res = (code, "WHO_RULE")
                    break
        text_cache[raw_txt] = res
        return res

    # 2. Stream all 2024-2026 deaths
    print("[2/5] Reading all 2024-2026 SINADEF deaths...")
    rows = con.execute("""
    SELECT
      N,
      TRY_CAST(FECHA AS DATE) AS fecha_dt,
      CAST(ANIO AS INT) AS anio,
      WEEKOFYEAR(TRY_CAST(FECHA AS DATE)) AS se,
      CASE
        WHEN UPPER(TRIM(DEPARTAMENTO_FALLECIMIENTO)) = 'LIMA' AND UPPER(TRIM(PROVINCIA_FALLECIMIENTO)) = 'LIMA' THEN 'LIMA METROPOLITANA'
        WHEN UPPER(TRIM(DEPARTAMENTO_FALLECIMIENTO)) = 'LIMA' THEN 'LIMA PROVINCIAS'
        ELSE UPPER(TRIM(COALESCE(DEPARTAMENTO_FALLECIMIENTO, 'SIN REGISTRO')))
      END AS region_26,
      UPPER(TRIM(COALESCE(PROVINCIA_FALLECIMIENTO, ''))) AS prov_f,
      UPPER(TRIM(COALESCE(DISTRITO_FALLECIMIENTO, ''))) AS dist_f,
      COD_UBIGEO_DOMICILIO,
      SEXO, EDAD, TIEMPO_EDAD,
      UPPER(TRIM(COALESCE(TIPO_LUGAR, ''))) AS tipo_lugar,
      UPPER(TRIM(COALESCE(INSTITUCION, ''))) AS institucion,
      UPPER(TRIM(COALESCE(TIPO_SEGURO, ''))) AS tipo_seguro,
      UPPER(TRIM(COALESCE(TIPO_CDEF, ''))) AS tipo_cdef,
      UPPER(TRIM(COALESCE(MUERTE_VIOLENTA, ''))) AS mv,
      DEBIDO_CAUSA_A, CAUSA_A_CIEX,
      DEBIDO_CAUSA_B, CAUSA_B_CIEX,
      DEBIDO_CAUSA_C, CAUSA_C_CIEX,
      DEBIDO_CAUSA_D, CAUSA_D_CIEX,
      DEBIDO_CAUSA_E, CAUSA_E_CIEX,
      DEBIDO_CAUSA_F, CAUSA_F_CIEX
    FROM s
    WHERE ANIO IN ('2024','2025','2026')
      AND TRY_CAST(FECHA AS DATE) IS NOT NULL
    """).fetchall()
    print(f"    Loaded {len(rows):,} deaths ({time.time()-t0:.1f}s)")

    pcm_map, pcm_name_map = load_pcm_crosswalk()
    import unicodedata
    def _ns(x):
        s = unicodedata.normalize("NFKD", str(x or "").upper().strip())
        return "".join(c for c in s if not unicodedata.combining(c))
    now_ts = datetime.now(timezone.utc).replace(tzinfo=None)

    print("[3/5] Running CIE-10 completion + WHO Vol. 2 UCOD on every death...")
    cols = {
        "record_id_n": [], "fecha_defuncion": [], "anio": [], "semana_iso": [],
        "region_26": [], "provincia_fall": [], "distrito_fall": [],
        "ubigeo_inei_dom": [], "tipologia_pcm": [], "sexo": [],
        "edad_anios": [], "grupo_edad_dengue": [], "tipo_lugar": [],
        "institucion": [], "seguro_grp": [], "tipo_cdef": [], "muerte_violenta": [],
        "causa_a_cie_raw": [], "causa_a_cie_filled": [], "causa_a_source": [],
        "causa_b_cie_filled": [], "causa_c_cie_filled": [], "causa_d_cie_filled": [],
        "causa_e_cie_filled": [], "causa_f_cie_filled": [],
        "n_mentions_recovered": [],
        "ucod_cie10": [], "ucod_3char": [], "ucod_chapter": [],
        "ucod_bucket": [], "ucod_rule_who_vol2": [],
        "is_raw_a_garbage": [], "is_ucod_garbage": [],
        "has_dengue_raw_a": [], "has_dengue_raw_af": [],
    }

    src_counter = Counter()
    rule_counter = Counter()
    yr_stats = defaultdict(Counter)

    for r in rows:
        (n_id, fdt, anio, se, reg26, prov_f, dist_f, cod_dom, sexo, edad_r, tedad_r,
         tlug, inst, tseg, tcdef, mv,
         tA, cA, tB, cB, tC, cC, tD, cD, tE, cE, tF, cF) = r
        s_grp = (
            "SIS" if tseg == "SIS" else
            "ESSALUD" if tseg == "ESSALUD" else
            "PRIVADOS" if tseg == "PRIVADOS" else
            "SANIDADES" if tseg.startswith("SANIDAD") else
            "OTROS"
        )

        ren6 = extract_reniec6(cod_dom)
        inei_dom, tip_pcm = pcm_map.get(ren6, ("", ""))
        if not tip_pcm:
            dep_k = "LIMA" if reg26 in ("LIMA METROPOLITANA", "LIMA PROVINCIAS") else _ns(reg26)
            inei_dom, tip_pcm = pcm_name_map.get((dep_k, _ns(prov_f), _ns(dist_f)), (inei_dom, ""))
        edad_n, gedad = age_group_dengue(edad_r, tedad_r)

        pairs = ((tA, cA), (tB, cB), (tC, cC), (tD, cD), (tE, cE), (tF, cF))
        filled = []
        src_a = "EMPTY"
        raw_a = clean_cie(cA)
        n_rec = 0
        raw_deng_a = c3(raw_a) in ("A97", "A90", "A91")
        raw_deng_af = any(c3(clean_cie(c)) in ("A97", "A90", "A91") for _, c in pairs)

        for idx, (txt, cie) in enumerate(pairs):
            cc = clean_cie(cie)
            if cc:
                filled.append(cc)
                src = "RAW"
            else:
                pred, src = resolve_text(txt or "")
                filled.append(pred)
                if pred:
                    n_rec += 1
            if idx == 0:
                src_a = src
            if src != "EMPTY":
                src_counter[src] += 1

        ucod, rule = select_ucod_who_vol2(filled[:4], filled[4:], mv)
        u3 = c3(ucod)
        uch = ucod[0] if ucod else ""
        ubuck = classify_bucket_cie(ucod, mv)
        is_raw_g = (not raw_a) or (c3(raw_a) in STRICT_TERMINAL_3CHAR) or c3(raw_a).startswith("R")
        is_ucod_g = (not ucod) or (u3 in STRICT_TERMINAL_3CHAR) or u3.startswith("R")

        rule_counter[rule] += 1
        yr_stats[anio]["total"] += 1
        yr_stats[anio]["raw_g"] += int(is_raw_g)
        yr_stats[anio]["ucod_g"] += int(is_ucod_g)
        yr_stats[anio]["recovered_mentions"] += n_rec
        if c3(raw_a) in ("A97", "A90", "A91"):
            yr_stats[anio]["dengue_raw_a"] += 1
        if u3 in ("A97", "A90", "A91"):
            yr_stats[anio]["dengue_ucod"] += 1

        cols["record_id_n"].append(str(n_id))
        cols["fecha_defuncion"].append(fdt)
        cols["anio"].append(int(anio))
        cols["semana_iso"].append(int(se))
        cols["region_26"].append(reg26)
        cols["provincia_fall"].append(prov_f)
        cols["distrito_fall"].append(dist_f)
        cols["ubigeo_inei_dom"].append(inei_dom)
        cols["tipologia_pcm"].append(tip_pcm)
        cols["sexo"].append(sexo or "")
        cols["edad_anios"].append(edad_n)
        cols["grupo_edad_dengue"].append(gedad)
        cols["tipo_lugar"].append(tlug)
        cols["institucion"].append(inst)
        cols["seguro_grp"].append(s_grp)
        cols["tipo_cdef"].append(tcdef)
        cols["muerte_violenta"].append(mv)
        cols["causa_a_cie_raw"].append(raw_a)
        cols["causa_a_cie_filled"].append(filled[0])
        cols["causa_a_source"].append(src_a)
        cols["causa_b_cie_filled"].append(filled[1])
        cols["causa_c_cie_filled"].append(filled[2])
        cols["causa_d_cie_filled"].append(filled[3])
        cols["causa_e_cie_filled"].append(filled[4])
        cols["causa_f_cie_filled"].append(filled[5])
        cols["n_mentions_recovered"].append(n_rec)
        cols["ucod_cie10"].append(ucod)
        cols["ucod_3char"].append(u3)
        cols["ucod_chapter"].append(uch)
        cols["ucod_bucket"].append(ubuck)
        cols["ucod_rule_who_vol2"].append(rule)
        cols["is_raw_a_garbage"].append(is_raw_g)
        cols["is_ucod_garbage"].append(is_ucod_g)
        cols["has_dengue_raw_a"].append(raw_deng_a)
        cols["has_dengue_raw_af"].append(raw_deng_af)

    df = pd.DataFrame(cols)
    df["fecha_defuncion"] = pd.to_datetime(df["fecha_defuncion"]).dt.date
    df["pipeline_version"] = "ucod_who_vol2_v1.1"
    df["processed_at"] = pd.Series([now_ts] * len(df), dtype="datetime64[us]")

    out_pq = DATA_CURATED / "sinadef_ucod_2024_2026.parquet"
    df.to_parquet(out_pq, index=False)
    print(f"[4/5] Saved curated Parquet: {out_pq} ({out_pq.stat().st_size / (1024*1024):.1f} MB, {len(df):,} rows, {time.time()-t0:.1f}s)")

    # Print annual quality summary
    tot_unc = src_counter["EMPIRICAL"] + src_counter["AGENT_CIE10"] + src_counter["WHO_RULE"] + src_counter["UNRESOLVED"]
    tot_rec = src_counter["EMPIRICAL"] + src_counter["AGENT_CIE10"] + src_counter["WHO_RULE"]
    print(f"    2024-2026 uncoded A-F mentions: {tot_unc:,} | Recovered: {tot_rec:,} ({100*tot_rec/tot_unc:.2f}%)")
    print(f"    Sources: {dict(src_counter)}")
    by_year_summary = []
    for y in [2024, 2025, 2026]:
        st = yr_stats[y]
        row_s = {
            "anio": y,
            "total_deaths": st["total"],
            "raw_a_garbage_pct": round(100.0 * st["raw_g"] / st["total"], 1),
            "ucod_garbage_pct": round(100.0 * st["ucod_g"] / st["total"], 1),
            "mentions_recovered": st["recovered_mentions"],
            "dengue_raw_a": st["dengue_raw_a"],
            "dengue_ucod": st["dengue_ucod"],
        }
        by_year_summary.append(row_s)
        print(f"    {y}: n={st['total']:,} | Garbage RawA={row_s['raw_a_garbage_pct']}% -> UCOD={row_s['ucod_garbage_pct']}% | Dengue RawA={st['dengue_raw_a']} -> UCOD={st['dengue_ucod']} | Rec={st['recovered_mentions']:,}")

    # 5. Build weekly 2024-2026 UCOD history JSON for dashboard (5 Macro + 26 Regions + 17 Major Cities!)
    print("[5/5] Building weekly 2024-2026 UCOD history JSON (48 territories)...")
    f26_max = pd.to_datetime(df[df["anio"] == 2026]["fecha_defuncion"]).max().date()
    days_since_sun = (f26_max.weekday() + 1) % 7
    last_complete_sun = f26_max - pd.Timedelta(days=days_since_sun)
    max_w = max(1, min(52, int(last_complete_sun.isocalendar().week)))
    print(f"    2026 max_fecha={f26_max} -> last_complete_sunday={last_complete_sun} -> max_complete_week=SE {max_w:02d}")
    df_wk_base = df[df["semana_iso"].between(1, max_w)].copy()
    axes = [(y, w) for y in [2024, 2025, 2026] for w in range(1, max_w + 1)]
    axis_labels = [f"{y}-S{w:02d}" for y, w in axes]
    ax_idx = {k: i for i, k in enumerate(axes)}
    n_ax = len(axes)

    buckets = [
        "Neumonia / IRA / Virus resp.",
        "Cardiovascular / Cerebrovascular",
        "Dengue (A97/A90/A91)",
        "Respiratorio cronico (EPOC/Fibrosis)",
        "Diabetes / Renal / Metabolico",
        "Sepsis / Shock septico (sin foco)",
        "Neoplasias / Cancer",
        "Digestivo / Hepatico",
        "Otras causas especificas",
        "Codigo basura / Terminal inespecifico",
        "Sin causa / vacio",
        "Causas externas / violentas",
    ]
    df_b = df_wk_base[df_wk_base["ucod_bucket"].isin(buckets)].copy()
    df_b["ax"] = [ax_idx[(int(y), int(w))] for y, w in zip(df_b["anio"], df_b["semana_iso"])]

    last_w4 = set(range(n_ax - 4, n_ax))
    last_w1 = {n_ax - 1}

    def agg_s(sub):
        out = {b: [0] * n_ax for b in buckets}
        for (b, ax), cnt in sub.groupby(["ucod_bucket", "ax"]).size().items():
            out[b][int(ax)] = int(cnt)
        return out

    def agg_deng_audit(sub):
        def _win(ax_set):
            s = sub[sub["ax"].isin(ax_set)]
            return {
                "raw_a": int(s["has_dengue_raw_a"].sum()),
                "raw_af": int(s["has_dengue_raw_af"].sum()),
                "ucod": int((s["ucod_bucket"] == "Dengue (A97/A90/A91)").sum()),
            }
        return {"w4": _win(last_w4), "w1": _win(last_w1)}

    all_regs = sorted([r for r in df_b["region_26"].dropna().unique() if r and r != "SIN REGISTRO"])
    noncoast_17 = [r for r in all_regs if r not in COAST_REGIONS]

    def _terr_obj(lbl, grp, desc, sub):
        return {"label": lbl, "group": grp, "desc": desc, "series": agg_s(sub), "dengue_audit": agg_deng_audit(sub)}

    territories = {
        "NACIONAL": _terr_obj("Nacional (26 reg.)", "macro", "Todo el Perú (26 regiones: Lima dividida en Lima Metropolitana y Lima Provincias + Callao).", df_b),
        "LIMA_CALLAO": _terr_obj("Lima Metro + Callao", "macro", "Incluye (2): Lima Metropolitana (43 distritos) + Provincia Constitucional del Callao.", df_b[df_b["region_26"].isin(["LIMA METROPOLITANA", "CALLAO"])]),
        "COSTA_9": _terr_obj("Costa (9 reg.)", "macro", "Incluye (9): Tumbes, Piura, Lambayeque, La Libertad, Áncash, Lima Metropolitana, Lima Provincias, Callao e Ica.", df_b[df_b["region_26"].isin(COAST_REGIONS)]),
        "SIERRA_SELVA_17": _terr_obj("Sierra / Selva (17 reg.)", "macro", "Incluye (17): " + ", ".join(r.title() for r in noncoast_17) + ".", df_b[df_b["region_26"].isin(set(noncoast_17))]),
        "CIUDADES_PCM": _terr_obj("Ciudades principales (A0–A2)", "macro", "Distritos urbanos PCM A0 (Metrópoli), A1 (Ciudades mayores) y A2 (Ciudades intermedias).", df_b[df_b["tipologia_pcm"].isin(["A0", "A1", "A2"])]),
    }
    reg_keys = []
    for reg in df_b.groupby("region_26").size().sort_values(ascending=False).index.tolist():
        if not reg or reg == "SIN REGISTRO":
            continue
        k = f"REG:{reg}"
        reg_keys.append(k)
        territories[k] = _terr_obj(reg.title() if reg != "ICA" else "Ica", "region", f"Región individual: {reg}.", df_b[df_b["region_26"] == reg])

    major_cities = [
        ("CITY:LIMA_METRO", "Lima Metropolitana", "43 distritos de la provincia de Lima", lambda d: d["region_26"] == "LIMA METROPOLITANA"),
        ("CITY:CALLAO", "Callao", "Provincia Constitucional del Callao", lambda d: d["region_26"] == "CALLAO"),
        ("CITY:AREQUIPA", "Arequipa (ciudad/prov.)", "Provincia de Arequipa (Arequipa)", lambda d: (d["region_26"] == "AREQUIPA") & (d["provincia_fall"] == "AREQUIPA")),
        ("CITY:TRUJILLO", "Trujillo", "Provincia de Trujillo (La Libertad)", lambda d: (d["region_26"] == "LA LIBERTAD") & (d["provincia_fall"] == "TRUJILLO")),
        ("CITY:CHICLAYO", "Chiclayo", "Provincia de Chiclayo (Lambayeque)", lambda d: (d["region_26"] == "LAMBAYEQUE") & (d["provincia_fall"] == "CHICLAYO")),
        ("CITY:PIURA", "Piura", "Provincia de Piura (Piura)", lambda d: (d["region_26"] == "PIURA") & (d["provincia_fall"] == "PIURA")),
        ("CITY:CHIMBOTE", "Chimbote (Santa)", "Provincia del Santa / Chimbote (Áncash)", lambda d: (d["region_26"] == "ANCASH") & (d["provincia_fall"] == "SANTA")),
        ("CITY:HUANCAYO", "Huancayo", "Provincia de Huancayo (Junín)", lambda d: (d["region_26"] == "JUNIN") & (d["provincia_fall"] == "HUANCAYO")),
        ("CITY:CUSCO", "Cusco", "Provincia del Cusco (Cusco)", lambda d: (d["region_26"] == "CUSCO") & (d["provincia_fall"] == "CUSCO")),
        ("CITY:IQUITOS", "Iquitos (Maynas)", "Provincia de Maynas / Iquitos (Loreto)", lambda d: (d["region_26"] == "LORETO") & (d["provincia_fall"] == "MAYNAS")),
        ("CITY:ICA", "Ica", "Provincia de Ica (Ica)", lambda d: (d["region_26"] == "ICA") & (d["provincia_fall"] == "ICA")),
        ("CITY:PUCALLPA", "Pucallpa (Crl. Portillo)", "Provincia de Coronel Portillo / Pucallpa (Ucayali)", lambda d: (d["region_26"] == "UCAYALI") & (d["provincia_fall"] == "CORONEL PORTILLO")),
        ("CITY:TACNA", "Tacna", "Provincia de Tacna (Tacna)", lambda d: (d["region_26"] == "TACNA") & (d["provincia_fall"] == "TACNA")),
        ("CITY:SULLANA", "Sullana", "Provincia de Sullana (Piura)", lambda d: (d["region_26"] == "PIURA") & (d["provincia_fall"] == "SULLANA")),
        ("CITY:CAJAMARCA", "Cajamarca", "Provincia de Cajamarca (Cajamarca)", lambda d: (d["region_26"] == "CAJAMARCA") & (d["provincia_fall"] == "CAJAMARCA")),
        ("CITY:JULIACA", "Juliaca (San Román)", "Provincia de San Román / Juliaca (Puno)", lambda d: (d["region_26"] == "PUNO") & (d["provincia_fall"] == "SAN ROMAN")),
        ("CITY:TARAPOTO", "Tarapoto (San Martín)", "Provincia de San Martín / Tarapoto (San Martín)", lambda d: (d["region_26"] == "SAN MARTIN") & (d["provincia_fall"] == "SAN MARTIN")),
    ]
    city_keys = []
    for key, lbl, desc, fn in major_cities:
        city_keys.append(key)
        territories[key] = _terr_obj(lbl, "city", f"Ciudad principal: {desc}.", df_b[fn(df_b)])

    hist_payload = {
        "generated_at": now_ts.isoformat(timespec="seconds") + "Z",
        "total_deaths_2024_2026": int(len(df)),
        "parquet_path": str(out_pq),
        "bigquery_table": f"{args.dataset}.sinadef_ucod_2024_2026",
        "dictionary_sizes": {"empirical": len(emp_dict), "agent_cie10": len(agent_dict)},
        "uncoded_recovery_2024_2026": {
            "total_uncoded": int(tot_unc),
            "recovered": int(tot_rec),
            "recovery_pct": round(100.0 * tot_rec / tot_unc, 2) if tot_unc else 0,
            "by_source": dict(src_counter),
        },
        "by_year": by_year_summary,
        "rules_applied_2024_2026": dict(rule_counter.most_common(12)),
        "axes": axis_labels,
        "buckets": buckets,
        "macro_keys": ["NACIONAL", "LIMA_CALLAO", "COSTA_9", "SIERRA_SELVA_17", "CIUDADES_PCM"],
        "region_keys": reg_keys,
        "city_keys": city_keys,
        "territories": territories,
    }
    out_json = WEB_DATA / "sinadef_ucod_history.json"
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(hist_payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"    Saved {out_json} ({out_json.stat().st_size / 1024:.1f} KB)")

    # 5b. Companion JSON by Tipo de seguro (SIS / ESSALUD / PRIVADOS / SANIDADES) for 5 Macro + 26 Regions
    seg_keys = ["SIS", "ESSALUD", "PRIVADOS", "SANIDADES"]
    seg_territories = {}
    macro_masks = {
        "NACIONAL": df_b["region_26"].notna(),
        "LIMA_CALLAO": df_b["region_26"].isin(["LIMA METROPOLITANA", "CALLAO"]),
        "COSTA_9": df_b["region_26"].isin(COAST_REGIONS),
        "SIERRA_SELVA_17": df_b["region_26"].isin(set(noncoast_17)),
        "CIUDADES_PCM": df_b["tipologia_pcm"].isin(["A0", "A1", "A2"]),
    }
    for tk, mask in macro_masks.items():
        sub_t = df_b[mask]
        seg_territories[tk] = {
            sg: {"series": agg_s(sub_t[sub_t["seguro_grp"] == sg]), "dengue_audit": agg_deng_audit(sub_t[sub_t["seguro_grp"] == sg])}
            for sg in seg_keys
        }
    for k in reg_keys:
        reg_name = k[4:]
        sub_t = df_b[df_b["region_26"] == reg_name]
        seg_territories[k] = {
            sg: {"series": agg_s(sub_t[sub_t["seguro_grp"] == sg]), "dengue_audit": agg_deng_audit(sub_t[sub_t["seguro_grp"] == sg])}
            for sg in seg_keys
        }
    seg_payload = {
        "generated_at": now_ts.isoformat(timespec="seconds") + "Z",
        "seguro_keys": seg_keys,
        "territories": seg_territories,
    }
    out_seg_json = WEB_DATA / "sinadef_ucod_seguro.json"
    with open(out_seg_json, "w", encoding="utf-8") as f:
        json.dump(seg_payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"    Saved {out_seg_json} ({out_seg_json.stat().st_size / 1024:.1f} KB)")

    # Store curated table into local DuckDB for instant SQL queries
    cur_db = DATA_CURATED / "sinadef_ucod.duckdb"
    dcon = duckdb.connect(str(cur_db))
    dcon.execute(f"CREATE OR REPLACE TABLE sinadef_ucod_2024_2026 AS SELECT * FROM read_parquet('{out_pq}')")
    dcon.close()
    print(f"    Saved local DuckDB curated table: {cur_db}")

    # Optional direct BigQuery load
    if args.target in ("bigquery", "both"):
        if not args.project:
            raise ValueError("--project is required when --target is bigquery/both")
        from google.cloud import bigquery

        bq = bigquery.Client(project=args.project, location="US")
        table_id = f"{args.project}.{args.dataset}.sinadef_ucod_2024_2026"
        job_cfg = bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.PARQUET,
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
            time_partitioning=bigquery.TimePartitioning(field="fecha_defuncion"),
            clustering_fields=["region_26", "ucod_bucket", "ucod_3char", "tipologia_pcm"],
        )
        with open(out_pq, "rb") as fp:
            job = bq.load_table_from_file(fp, table_id, job_config=job_cfg, location="US")
        job.result()
        print(f"    Loaded {len(df):,} rows into BigQuery: {table_id}")


if __name__ == "__main__":
    main()
