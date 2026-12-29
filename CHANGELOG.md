# Registro de cambios (Changelog) · SINADEF Monitor de Mortalidad Perú

Historial público de hitos metodológicos, auditoría de datos y lanzamientos del observatorio (**Luis Cordero Muñoz**).

## [v1.0.0] — 2026-12-28
- **Cierre SE 52 (corte REUNIS 27 dic. 2026):** ingesta automatizada (`1,631,653` actas SCD-2 en DuckDB/BigQuery; `505,113` actas UCOD 2024–2026). Detección dinámica automática de la última semana completa en `build_ucod_2024_2026.py`, `ucod_scanner.js` y `app.js`.
- **Nota de política actualizada al cierre SE 52:** validación prospectiva fuera de muestra (7 días completos) de las 3 oleadas provinciales y distritales (agrupamiento fijo SE 40–51) y recálculo íntegro de estratos por edad, red y causas CIE-10 en SE 49–52.
- **Gobernanza abierta y citación:** adición de `CITATION.cff`, `CHANGELOG.md` y licencia dual explícita (**MIT** para código fuente + **CC BY 4.0** para análisis, notas y visualizaciones).

## [0.9.0] — 2026-12-27
- **Filtro por Tipo de seguro (`SIS`, `EsSalud`, `Privados`, `Sanidades`):** integrado en `Detectar` (Nacional, 26 Regiones y 4 DIRIS), en el Escáner automático CIE-10 de `Explicar` (`sinadef_ucod_seguro.json`) y como octavo eje de la Matriz en `Explorar`.
- **Escáner automático de causas CIE-10 (3 vistas):** `1 · Curvas sincronizadas (1 → N)`, `2 · Flujo proporcional (Sankey)` con auditoría `Causa A → A–F → UCOD`, `3 · Escalera + Anatomía 100%` y exportación directa a **PNG 16:9 (1920×1080)**.
- **Comparativa superpuesta vs. Olas COVID-19 (2020–2022):** vista interactiva por misma ventana calendario y por semanas desde el inicio del brote en `Explorar` y enlace directo desde `Detectar`.
- **Matriz multidimensional mejorada:** 4 ventanas temporales (`12 sem.`, `8 sem.`, `4 sem.`, `Últ. sem.`) × 8 ejes territoriales/seguro.

## [0.8.0] — 2026-12-26
- **Nota de política en 5 Momentos (Inteligencia Epidemiológica → Acción Pública):** `01 Detectar · 02 Comprender · 03 Orientar · 04 Configurar · 05 Conducir`, con sensibilidad a líneas base, intervalos al 95%, cautelas metodológicas explícitas y modo lectura completa / PDF.
- **Pulso diario en vivo:** seguimiento día a día de la semana abierta para detectar aceleración sin esperar al cierre semanal.

## [0.7.0] — 2026-12-25
- **Lanzamiento público Open Source** del Monitor de Mortalidad en el Perú en Cloudflare Pages (`/sinadef/`) y GitHub.
- **Pipeline SCD-2 en BigQuery (`per-sis.sinadef_vigilancia`):** auditoría diaria de altas tardías, desapariciones, reapariciones y mutaciones clínicas sobre `entity_key` inmutable.
- **Motor CIE-10 + UCOD OMS Volumen 2:** reducción de códigos basura/terminales en Causa A de `66.9%` a `6.5%` en `500k+` actas 2024–2026 y recuperación de `>81%` de menciones sin código.
- **Tipología PCM (`RVM N.° 001-2025-PCM/DVGT`):** puente `RENIEC → INEI → PCM (A0–B3)` sobre `1,891` distritos (`99.34%` cobertura), separando Lima Metropolitana (43 distritos / 4 DIRIS) de Lima Provincias.
