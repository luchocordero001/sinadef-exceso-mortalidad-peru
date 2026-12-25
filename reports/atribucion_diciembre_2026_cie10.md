# Auditoría Curada CIE-10 UCOD (2024–2026) y Atribución Causal de 5 Vías — Anomalía Diciembre 2026

**Fuentes oficiales cruzadas:**
- **SINADEF REUNIS (MINSA):** `sinadef_reunis_2026-12-24.csv` (37 columnas, `1,628,318` registros, corte al `2026-12-23`; **501,780 defunciones 2024–2026** curadas con UCOD OMS Vol. 2).
- **Clima diario (Open-Meteo Archive):** 26 capitales regionales (`2024-01-01` al `2026-12-23`), anomalías `Tmax`, `Tmin` nocturna y `AppT` + umbrales fisiológicos P95 regionales (OMS/Lancet).
- **Vigilancia Dengue (CDC/DGE):** 625 distritos agregados a 26 regiones × SE 01–49 (`2026`).
- **Vigilancia Viral Respiratoria (WHO/OPS FluNet Perú — Laboratorio INS/CDC):** `VIW_FNT` (`2024–2026 SE 48`, 304 registros semanales centinela + no centinela: Influenza A/B y VRS).

---

## 1. Tabla Curada UCOD OMS Volumen 2 (`2024–2026`, `n = 501,780` defunciones)

### 1.1 Validación fuera de tiempo (`2017–2025` → `2026`, `394,103` pares reales A–F)
- **Diccionarios aplicados:** `34,049` expresiones clínicas normalizadas de consenso (`2017–2026`) + **`313` expresiones auditadas** por el **Agente Especialista CIE-10** (`data/ref/cie10_agent_dictionary.json`, 100% conformes a regex OMS `^[A-Z][0-9]{2}[0-9A-Z]?$`, 0 códigos CIE-10-CM espurios).
- **Métricas out-of-time (`2026`):** **89.3% cobertura** · **89.4% exactitud 3 dígitos** · **97.9% exactitud por capítulo CIE-10**.
- **Recuperación en menciones sin código (A–F):**
  - **Histórico 2024–2026:** **`81.52%`** (`174,131` de `213,601` menciones: `94,732` consenso + `44,128` reglas OMS + **`35,271` Agente CIE-10**).
  - **Diciembre 1–22, 2026:** **`85.24%`** (`5,303` de `6,221` menciones).

### 1.2 Colapso de códigos basura y recuperación de Dengue por año (`sinadef_ucod_2024_2026.parquet`)
| Año | Defunciones | Garbage/Vacío Causa A cruda | **Garbage/Vacío tras UCOD Vol. 2** | Dengue Causa A cruda | **Dengue tras UCOD Vol. 2** | Menciones A–F recuperadas |
|---|---:|---:|---:|---:|---:|---:|
| **2024** | 158,561 | 65.1% | **6.5%** | 37 | **401 (10.8×)** | 51,540 |
| **2025** | 169,713 | 66.6% | **6.7%** | 12 | **94 (7.8×)** | 64,988 |
| **2026** | 173,506 | 67.0% | **6.5%** | 169 | **771 (4.6×)** | 57,603 |
| **Dic. 1–22, 2026** | 14,398 | 67.4% | **6.1%** | 110 | **433 (3.9×)** | 5,303 |

- **Artefactos BigQuery listos:** `sql/bigquery/04_ucod_curated_table.sql` (tabla particionada por `fecha_defuncion` y clusterizada por `region_26, ucod_bucket, ucod_3char, tipologia_pcm`) + `data/curated/sinadef_ucod_2024_2026.parquet` (`11.9 MB`, 501,780 filas) + `src/build_ucod_2024_2026.py --target bigquery`.

---

## 2. Descomposición de 5 Vías: Triple Sindemia de Diciembre 2026

### 2.1 Señal de laboratorio WHO/OPS FluNet Perú (INS-CDC)
Justo en **SE 45–48 de 2026**, el laboratorio nacional reportado a **WHO/OPS FluNet** muestra un brote atípico de **Influenza B + Influenza A**:
- **Positividad Influenza:** saltó de `4.4%–7.3%` (línea base 2024–2025) → **`14.7%` (SE 45) → `17.1%` (SE 46) → `17.4%` (SE 47) → `17.9%` (SE 48)** (`290` positivos en SE 48: **`185` Influenza B + `105` Influenza A**).
- **Muestras centinela IRAG procesadas:** se **quintuplicaron (`5.4×`)** entre SE 40 (`240`) y SE 48 (`1,290`).
- **VRS:** cayó de `5.1%` (SE 40) a **`1.1%`** (SE 48), descartando al VRS como motor de diciembre.
- Esto explica el salto de **`+90.5%` en Neumonía/IRA (`+1,234` muertes UCOD en 22 días)** pese a que solo 13 certificados registraron explícitamente `J09–J11`.

### 2.2 Modelo de Panel Quasi-Poisson con Efectos Fijos Regionales (`n = 3,978` región-semanas, 2024–2026)
- **Control negativo (1–22 dic.):** Muertes violentas **`+2.6%`** (`r = -0.17, p = 0.16` vs. calor diario) vs. naturales **`+43.6%`** (`r = +0.810, p = 6.2×10⁻¹⁷` lag 1 día). Descarta artefacto de registro.
- **Correlación espacial (26 regiones):** `ΔAppT` **`ρ = +0.839 / r = +0.848 (p = 4.4×10⁻⁸)`** · `ΔTmin` nocturna **`r = +0.784`**.
- **Ajuste del panel:** Deviance `9,584` (base) → `8,956` (+FluNet) → `8,637` (+Dengue) → `8,491` (+Calor >P95) → **`8,127` (modelo conjunto; `R²` del pico SE 48–51 = `90.3%`)**.
- **Coeficientes independientes significativos en el modelo conjunto:**
  - **Calor fisiológico `> P95` regional (`AppT` + `Tmin` nocturna):** **`RR = 1.094` por +1 °C** (`z_QP = +12.20`, `p < 10⁻¹⁶`).
  - **Intensidad brote Dengue DGE (lag 1–2 sem.):** **`RR = 1.0154`** (`z_QP = +12.07`, `p < 10⁻¹⁶`).
  - **Ola Influenza B + A en la Costa (WHO FluNet × Costa):** **`z_QP = +2.40`, `p = 0.016`**.

### 2.3 Atribución Contrafactual Exacta de Shapley (`SE 48–51 · 23 nov – 22 dic 2026`, exceso natural `+4,694`)
| Componente causal | Muertes atribuidas | % del exceso | Interpretación técnica |
|---|---:|---:|---|
| **1. Estrés térmico extremo El Niño Costero (`>P95`)** | **+2,152** | **45.8%** | Motor #1: `ΔAppT +8 a +10.4 °C` y noches de `24–26 °C` sin enfriamiento en 9 regiones costeras |
| **2. Dengue indirecto / saturación hospitalaria (DGE)** | **+1,263** | **26.9%** | Subregistro de dengue en adultos mayores + congestión de emergencias/UCI EESS |
| **3. Ola viral Influenza B + A (WHO/OPS FluNet)** | **+613** | **13.1%** | Cota conservadora (serie FluNet es nacional); explica descompensación de neumonías (`+90.5%`) |
| **4. Dengue explícito certificado (A–F / UCOD)** | **+450** | **9.6%** | Hasta `28.5%` en Lambayeque, `17.9%` en La Libertad y `31.1%` en `6–20 años` |
| **5. Residuo no explicado** | **+216** | **4.6%** | Otros factores locales / varianza estocástica |

> **Nota metodológica:** Como FluNet reporta positividad viral a nivel nacional (no desagregada por región), el **13.1%** representa una cota inferior conservadora; al incorporar positividad IRAG regional del INS, una fracción del componente indirecto/calor podría reasignarse hacia Influenza B+A.
