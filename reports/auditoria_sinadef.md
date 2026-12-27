# Auditoría Forense de Datos — SINADEF (MINSA)

- **Fecha de corte descargado:** `2026-12-27`
- **Rango real de defunciones:** `2017-01-01` a `2026-12-26` (rezago de publicación: **1 días**)
- **Registros consolidados:** **1,631,676** (`distinct N = 1,630,836`)
- **Huecos en secuencia N:** **0** (0.0% del rango `1..1,630,836`)
- **Huellas clínicas idénticas (`record_fingerprint` duplicados):** **2,106** (0.13%)

## Hallazgos críticos
- **[MEDIO] Rezago de publicación de 1 día(s) (corte REUNIS al 2026-12-26):** Fuente REUNIS (37 cols) actualizada al 2026-12-26 (solo 1 día de rezago frente a 24 días en datosabiertos.gob.pe). Aun así, los últimos días muestran cierre parcial y certificados manuales tardíos.
- **[CRITICO] Quiebre de cobertura digital en 2023 (128,254 vs. 169,726 en 2025):** Tras el incidente de credenciales y migración obligatoria a DNIe, 2023 cayó −24.5% respecto a 2025. Usar 2023 como línea base produce falsos excesos de mortalidad en 2025–2026.
- **[ALTO] Inestabilidad en certificados manuales (CDEF MANUAL) y rezago 13.4× mayor en rural B3:** El cruce real 2025 vs. 2026 demostró que CDEF GRAL MANUAL es 14.5× más inestable que el certificado en línea (1.88% vs. 0.13%) y que diciembre crece +7.3% por registro tardío.
- **[ALTO] 18.71% sin código CIE-10 válido en Causa A:** 305,262 registros tienen texto libre o 'SIN REGISTRO' en CAUSA A (CIE-X), limitando análisis causa-específicos sin normalización textual.
- **[MEDIO] UBIGEO SINADEF usa codificación RENIEC (requiere puente a INEI/PCM):** COD_UBIGEO_DOMICILIO viene en formato 92-33-XX-XX-XX-000 (RENIEC). El cruce directo contra INEI/PCM fallaría en la mayoría de departamentos; nuestro puente RENIEC→INEI + fallback por nombre rescata el 99%+.

## Evolución anual y calidad (2017–2026)
| Año | Fallecidos | % CIE-10 válido | % Ubigeo PCM | % Seguro faltante | % Violentas | % Rural (B1–B3) |
|---:|---:|---:|---:|---:|---:|---:|
| 2017 | 100,119 | 75.75% | 97.89% | 34.3% | 4.17% | 11.51% |
| 2018 | 116,495 | 72.21% | 97.36% | 22.74% | 4.39% | 12.26% |
| 2019 | 130,075 | 72.8% | 98.87% | 17.77% | 4.5% | 12.03% |
| 2020 | 230,612 | 81.4% | 99.55% | 12.43% | 2.03% | 8.51% |
| 2021 | 260,717 | 84.03% | 99.76% | 10.43% | 2.37% | 10.27% |
| 2022 | 161,052 | 81.43% | 99.6% | 9.13% | 3.69% | 12.49% |
| 2023 | 128,254 | 85.42% | 99.14% | 9.13% | 3.7% | 11.01% |
| 2024 | 158,590 | 85.06% | 99.76% | 6.6% | 4.3% | 11.76% |
| 2025 | 169,726 | 82.49% | 99.87% | 5.57% | 4.49% | 12.54% |
| 2026 | 176,036 | 84.83% | 99.9% | 5.35% | 4.55% | 12.12% |

## Distribución y calidad por Tipología PCM (RVM 001-2025-PCM/DVGT)
| Tipología | Descripción | Distritos | Total 2017–2026 | 2025 | 2026 | % CIE-10 | % Domicilio |
|---|---|---:|---:|---:|---:|---:|---:|
| **A0** | Metrópoli Lima y Callao | 52/52 | 564,581 | 56,212 | 57,600 | 76.44% | 37.42% |
| **A1** | Ciudades principales (>250 mil hab.) | 74/74 | 324,389 | 32,984 | 35,421 | 83.35% | 40.23% |
| **A2** | Ciudades intermedias (20–250 mil hab.) | 123/123 | 307,880 | 31,984 | 33,302 | 82.23% | 41.66% |
| **A3.1** | Centros poblados 10–20 mil hab. (>50% urbano) | 64/64 | 60,713 | 6,502 | 6,978 | 81.25% | 44.21% |
| **A3.2** | Centros poblados 2–10 mil hab. (>50% urbano) | 185/185 | 73,602 | 8,209 | 8,858 | 84.93% | 45.89% |
| **AB** | Transición urbano-rural (centro 2–20 mil, ≤50%) | 178/178 | 103,172 | 11,967 | 12,006 | 86.84% | 56.39% |
| **B1** | Rural concentrado (>70% a <15 min de capital) | 341/341 | 32,645 | 3,625 | 3,663 | 86.65% | 50.94% |
| **B2** | Rural intermedio (30–70% a <15 min de capital) | 542/542 | 80,591 | 9,207 | 9,280 | 87.17% | 56.9% |
| **B3** | Rural disperso (≤30% a <15 min de capital) | 332/332 | 70,137 | 8,456 | 8,393 | 86.91% | 55.29% |