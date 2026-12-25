"""Parse official PCM RVM N.° 001-2025-PCM/DVGT Anexos 1 y 2 PDF into a clean
district dimension table with RENIEC <-> INEI Ubigeo crosswalk.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

import pandas as pd
import pypdf

ROOT = Path(__file__).resolve().parents[1]
REF = ROOT / "data" / "ref"
PDF_2025 = REF / "rvm_001_2025_6870565-rvm-n-001-2025-tipologia-de-distritos-anexos-1-y-2-con-vb.pdf"
CROSSWALK = REF / "ubigeo_distrito_crosswalk.csv"
OUT_CSV = REF / "dim_distrito_pcm_2025.csv"
OUT_PARQUET = REF / "dim_distrito_pcm_2025.parquet"

TIPOLOGIA_META = {
    "A0": ("A", "Metrópoli Lima y Callao", 1),
    "A1": ("A", "Ciudades principales (>250 mil hab.)", 2),
    "A2": ("A", "Ciudades intermedias (20–250 mil hab.)", 3),
    "A3.1": ("A", "Centros poblados 10–20 mil hab. (>50% urbano)", 4),
    "A3.2": ("A", "Centros poblados 2–10 mil hab. (>50% urbano)", 5),
    "AB": ("AB", "Transición urbano-rural (centro 2–20 mil, ≤50%)", 6),
    "B1": ("B", "Rural concentrado (>70% a <15 min de capital)", 7),
    "B2": ("B", "Rural intermedio (30–70% a <15 min de capital)", 8),
    "B3": ("B", "Rural disperso (≤30% a <15 min de capital)", 9),
}

ROW_RE = re.compile(
    r"^\s*(\d{1,4})\s+(\d{6})\s+(.+?)\s+(A0|A1|A2|A3\.1|A3\.2|AB|B1|B2|B3)\s*$"
)


def parse_pdf() -> pd.DataFrame:
    reader = pypdf.PdfReader(str(PDF_2025))
    records = []
    skipped_lines = []
    for pno, page in enumerate(reader.pages, start=1):
        txt = page.extract_text() or ""
        for raw_line in txt.splitlines():
            line = " ".join(raw_line.split())
            m = ROW_RE.match(line)
            if m:
                num, ubigeo, middle, tipo = m.groups()
                records.append(
                    {
                        "nro_anexo": int(num),
                        "ubigeo_inei": ubigeo.zfill(6),
                        "raw_geo": middle.strip(),
                        "tipologia_pcm": tipo,
                        "categoria_pcm": TIPOLOGIA_META[tipo][0],
                        "tipologia_desc": TIPOLOGIA_META[tipo][1],
                        "tipologia_orden": TIPOLOGIA_META[tipo][2],
                        "fuente_norma": "RVM 001-2025-PCM/DVGT",
                        "pdf_page": pno,
                    }
                )
            elif re.match(r"^\d{1,4}\s+\d{6}\s+", line):
                skipped_lines.append((pno, line))

    df = pd.DataFrame(records)
    if skipped_lines:
        print(f"WARNING: {len(skipped_lines)} lines matched start pattern but not full regex:")
        for item in skipped_lines[:10]:
            print(" ", item)
    return df


def main() -> None:
    df = parse_pdf()
    print(f"Parsed {len(df)} rows from RVM 001-2025 PDF (nro range {df['nro_anexo'].min()}..{df['nro_anexo'].max()})")
    missing_nums = sorted(set(range(1, 1892)) - set(df["nro_anexo"].tolist()))
    print(f"Missing sequence numbers out of 1..1891: {len(missing_nums)} {missing_nums[:20]}")

    cw = pd.read_csv(CROSSWALK, dtype={"inei": str, "reniec": str})
    cw["ubigeo_inei"] = cw["inei"].str.strip().str.zfill(6)
    cw["ubigeo_reniec"] = cw["reniec"].fillna("").str.strip().str.zfill(6)
    cw.loc[cw["reniec"].isna() | (cw["reniec"].str.strip() == ""), "ubigeo_reniec"] = None

    merged = df.merge(
        cw[
            [
                "ubigeo_inei",
                "ubigeo_reniec",
                "departamento",
                "provincia",
                "distrito",
                "macroregion_inei",
                "macroregion_minsa",
                "superficie",
                "pob_densidad_2020",
                "altitude",
                "latitude",
                "longitude",
                "idh_2019",
                "pct_pobreza_total",
            ]
        ],
        on="ubigeo_inei",
        how="left",
    )

    # Patch newly created districts absent in 2020 crosswalk
    NEW_DISTRICTS = {
        "130112": ("120112", "LA LIBERTAD", "TRUJILLO", "ALTO TRUJILLO", "NORTE", "MACROREGION NORTE"),
        "180107": ("170107", "MOQUEGUA", "MARISCAL NIETO", "SAN ANTONIO", "SUR", "MACROREGION SUR"),
    }
    for u_inei, (u_ren, dep, prov, dist, m_inei, m_minsa) in NEW_DISTRICTS.items():
        mask = merged["ubigeo_inei"] == u_inei
        if mask.any():
            merged.loc[mask, ["ubigeo_reniec", "departamento", "provincia", "distrito", "macroregion_inei", "macroregion_minsa"]] = [
                u_ren, dep, prov, dist, m_inei, m_minsa
            ]

    unmatched = merged[merged["departamento"].isna()]
    print(f"Crosswalk unmatched districts: {len(unmatched)}")
    if len(unmatched):
        print(unmatched[["nro_anexo", "ubigeo_inei", "raw_geo", "tipologia_pcm"]].head(15).to_string())

    print("\nTipología PCM 2025 distribution:")
    print(merged.groupby(["tipologia_orden", "tipologia_pcm", "tipologia_desc"]).size().to_string())

    merged.to_csv(OUT_CSV, index=False, encoding="utf-8")
    merged.to_parquet(OUT_PARQUET, index=False)
    print(f"\nWrote {OUT_CSV} ({len(merged)} rows) & {OUT_PARQUET}")


if __name__ == "__main__":
    main()
