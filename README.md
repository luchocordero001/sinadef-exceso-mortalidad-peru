# Monitor Abierto de Exceso de Fallecidos · SINADEF Perú 2026

Sistema **Open Source** de vigilancia de exceso de mortalidad, auditoría forense de datos administrativos (SCD-2), codificación automática de causas de muerte según **CIE-10 OMS Volumen 2 (UCOD)** y atribución causal espaciotemporal para el Perú.

---

## ¿Por qué este proyecto?

1. **Vigilancia agnóstica al diagnóstico:** Las notificaciones por enfermedad (dengue, IRAG, calor extremo) llegan tarde o dependen de pruebas de laboratorio. Un detector de exceso de mortalidad sobre **SINADEF** (que publica con solo **1 día de rezago** en REUNIS) enciende la alarma en 48–72 horas.
2. **Auditoría forense antes de interpretar:** El archivo abierto de SINADEF se sobrescribe cada día sin historial y **renumera su columna `N`** cuando se insertan registros históricos (`309,154` filas desplazadas en 24h entre el 24 y 25 dic. 2026). Nuestra arquitectura SCD-2 usa una llave inmutable (`entity_key`) para rastrear con exactitud altas tardías, desapariciones, reapariciones y mutaciones clínicas.
3. **Resolución de causas de muerte (CIE-10 Vol. 2 · UCOD):** En SINADEF hay **870,205 menciones sin código CIE-10** (A–F) y **67.4%** de la Causa A cruda corresponde a mecanismos terminales o códigos basura (*paro cardiorrespiratorio*, *insuficiencia respiratoria*, *falla multiorgánica*). Nuestro motor de 4 capas reduce códigos basura/vacíos de **67.4% → 6.1%** y recupera **3.9×** más muertes por dengue.
4. **Cruce territorial oficial PCM (`RVM N.° 001-2025-PCM/DVGT`):** Puente automatizado `RENIEC → INEI → Tipología PCM (A0–B3)` sobre los **1,891 distritos** del Perú (`99.34%` de emparejamiento), separando `Lima Metropolitana` (43 distritos / 4 DIRIS) de `Lima Provincias`.

---

## Hallazgos clave (Diciembre 2026)

- **No es un artefacto de registro:** entre el 1 y 22 de diciembre (`2026 vs. 2025`), las muertes violentas (control negativo) variaron **`+2.6%`**, mientras las muertes naturales saltaron **`+43.6%` (`+4,212`)** simultáneamente en MINSA, EsSalud, privados y domicilios.
- **Triple sindemia en la franja costera (`SE 48–51`, modelo de panel Quasi-Poisson de 26 regiones × 2024–2026, `R² = 90.3%`):**
  1. **45.8% (`+2,152`):** Estrés térmico extremo por **El Niño Costero** (anomalías de `+8 a +10.4 °C` en sensación térmica y noches de `24–26 °C` sin enfriamiento nocturno, `RR = 1.094/+1 °C` sobre P95, `z = +12.2`).
  2. **26.9% (`+1,263`):** Efecto indirecto del brote de **Dengue DGE** (subregistro + saturación hospitalaria EESS, `z = +12.1`).
  3. **13.1% (`+613`):** Ola atípica de **Influenza B + A** confirmada por laboratorio nacional en **WHO/OPS FluNet** (positividad triplicada hasta `17.9%` en SE 48; cota conservadora).
  4. **9.6% (`+450`):** **Dengue explícito** certificado en SINADEF (`A–F / UCOD`) — causa **#1** en **Lambayeque (`27.6%`)** y en **`6–20 años` (`42.3%`) / `21–59 años` (`32.6%`) de la Costa Norte**, pero `<2%` en Lima y Callao y `0.5%` en `80+`.
  5. **4.6% (`+216`):** Residuo no explicado.

Ver detalle completo en [docs/METODOLOGIA.md](docs/METODOLOGIA.md) y [reports/atribucion_diciembre_2026_cie10.md](reports/atribucion_diciembre_2026_cie10.md).

---

## Estructura del repositorio

```text
├── src/
│   ├── build_pcm_dim.py             # Construye dimensión oficial de 1,891 distritos PCM (RVM 001-2025)
│   ├── ingest_sinadef.py            # Ingesta diaria REUNIS + consolidación SCD-2 (entity_key) en DuckDB/BigQuery
│   ├── audit_sinadef.py             # Auditoría forense estructural (rezago, quiebre 2023, completitud, PCM)
│   ├── audit_crosscut_2025_2026.py  # Prueba multi-corte real (desapariciones, mutaciones y rezago urbano-rural)
│   ├── analytics_excess.py          # Modelo Serfling/Farrington Quasi-Poisson + forecast 12 sem. + matrices
│   ├── cie10_normalizer_coder.py    # Normalizador clínico peruano + consenso + motor UCOD OMS Vol. 2
│   ├── build_ucod_2024_2026.py      # Pipeline curado UCOD para 501,780 defunciones (2024–2026) + BigQuery
│   ├── attribution_dec2026.py       # Modelo espaciotemporal 5 vías (SINADEF + Open-Meteo + DGE + WHO FluNet)
│   ├── upload_all_to_bigquery.py    # Cargador unificado a BigQuery (tablas + vistas analíticas)
│   ├── daily_sinadef_job.py         # Orquestador diario automático con verificación Last-Modified
│   └── serve_web.py                 # Servidor local liviano para el tablero interactivo
├── sql/bigquery/
│   ├── 01_schema_raw_snapshots.sql  # DDL particionado y clusterizado (entity_key SCD-2)
│   ├── 02_consolidate_scd2_merge.sql# MERGE diario SCD-2 inmune a renumeraciones de N
│   ├── 03_audit_views.sql           # Vistas de triángulo de rezago, ciclo de vida y exceso semanal PCM
│   └── 04_ucod_curated_table.sql    # DDL y vistas de la tabla curada UCOD OMS Vol. 2
├── data/ref/
│   ├── cie10_agent_dictionary.json  # 313 expresiones clínicas peruanas auditadas (CIE-10 OMS estricta)
│   └── dim_distrito_pcm_2025.csv    # Catálogo oficial de 1,891 distritos PCM + puente RENIEC-INEI
├── docs/METODOLOGIA.md              # Documentación metodológica completa
├── reports/                         # Reportes forenses y de atribución en Markdown
├── web/                             # Tablero interactivo estático de 5 pestañas (sin frameworks pesados)
└── .github/workflows/
    └── daily_sinadef_bq.yml         # Automatización diaria en GitHub Actions
```

---

## Inicio rápido (local en 3 minutos)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/Mac: source .venv/bin/activate
pip install duckdb pyarrow pandas numpy scipy statsmodels requests openpyxl pypdf google-cloud-bigquery

# 1. Descargar último corte REUNIS SINADEF e ingestar en DuckDB local
python src/ingest_sinadef.py --target local

# 2. Correr auditoría, modelo de exceso/forecast y motor UCOD (OMS Vol. 2)
python src/audit_sinadef.py
python src/analytics_excess.py
python src/build_ucod_2024_2026.py

# 3. Levantar el tablero interactivo local
python src/serve_web.py --host 127.0.0.1 --port 8081
# Abrir http://127.0.0.1:8081/
```

Para activar la carga diaria en **BigQuery** (sin subir nunca credenciales al repositorio), configura `GOOGLE_APPLICATION_CREDENTIALS` localmente o los *secrets* `GCP_PROJECT_ID` y `GCP_SA_KEY` en GitHub Actions y ejecuta:

```bash
python src/upload_all_to_bigquery.py --project TU_PROYECTO_GCP --dataset sinadef_vigilancia --location US
```

## Licencia, citación y uso

- **Código fuente:** distribuido bajo licencia **MIT** ([LICENSE](LICENSE)) — libre uso, modificación y adopción institucional conservando el aviso de autoría (`Copyright (c) 2026 Luis Cordero Muñoz`).
- **Análisis, metodología, notas de política y visualizaciones:** distribuidos bajo **Creative Commons Atribución 4.0 Internacional (CC BY 4.0)** — puedes compartir y adaptar los hallazgos y gráficos **citando la fuente y autoría**.
- **Cómo citar:** usa el botón **"Cite this repository"** de GitHub (definido en [CITATION.cff](CITATION.cff)) o cita como:
  > Cordero Muñoz, L. (2026). *Monitor de Mortalidad en el Perú (SINADEF): Detección de Exceso, Auditoría SCD-2 y Codificación CIE-10 OMS Volumen 2* (v1.0.0). https://github.com/luchocordero001/sinadef-exceso-mortalidad-peru
- **Historial de hitos:** ver [CHANGELOG.md](CHANGELOG.md). Los datos abiertos originales pertenecen a sus respectivas fuentes públicas (MINSA REUNIS/SINADEF, PCM, CDC Perú, Open-Meteo y WHO/OPS FluNet).
