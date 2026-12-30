# Auditoría Forense de Datos — SINADEF (MINSA)

- **Fecha de corte descargado:** `2026-12-30`
- **Rango real de defunciones:** `2017-01-01` a `2026-12-29` (rezago de publicación: **1 días**)
- **Registros consolidados:** **1,634,623** (`distinct N = 1,633,570`)
- **Huecos en secuencia N:** **0** (0.0% del rango `1..1,633,570`)
- **Huellas clínicas idénticas (`record_fingerprint` duplicados):** **2,122** (0.13%)

## Hallazgos críticos
- **[MEDIO] Rezago de publicación de 1 día(s) (corte REUNIS al 2026-12-29):** Fuente REUNIS (37 cols) actualizada al 2026-12-29 (solo 1 día de rezago frente a 24 días en datosabiertos.gob.pe). Aun así, los últimos días muestran cierre parcial y certificados manuales tardíos.
- **[CRITICO] Quiebre de cobertura digital en 2023 (128,291 vs. 169,759 en 2025):** Tras el incidente de credenciales y migración obligatoria a DNIe, 2023 cayó −24.5% respecto a 2025. Usar 2023 como línea base produce falsos excesos de mortalidad en 2025–2026.
- **[ALTO] Inestabilidad en certificados manuales (CDEF MANUAL) y rezago 13.4× mayor en rural B3:** El cruce real 2025 vs. 2026 demostró que CDEF GRAL MANUAL es 14.5× más inestable que el certificado en línea (1.88% vs. 0.13%) y que diciembre crece +7.3% por registro tardío.
- **[ALTO] 18.7% sin código CIE-10 válido en Causa A:** 305,732 registros tienen texto libre o 'SIN REGISTRO' en CAUSA A (CIE-X), limitando análisis causa-específicos sin normalización textual.
- **[MEDIO] UBIGEO SINADEF usa codificación RENIEC (requiere puente a INEI/PCM):** COD_UBIGEO_DOMICILIO viene en formato 92-33-XX-XX-XX-000 (RENIEC). El cruce directo contra INEI/PCM fallaría en la mayoría de departamentos; nuestro puente RENIEC→INEI + fallback por nombre rescata el 99%+.

## Evolución anual y calidad (2017–2026)
| Año | Fallecidos | % CIE-10 válido | % Ubigeo PCM | % Seguro faltante | % Violentas | % Rural (B1–B3) |
|---:|---:|---:|---:|---:|---:|---:|
| 2017 | 100,168 | 75.76% | 97.89% | 34.28% | 4.17% | 11.52% |
| 2018 | 116,517 | 72.21% | 97.36% | 22.74% | 4.39% | 12.26% |
| 2019 | 130,092 | 72.81% | 98.87% | 17.77% | 4.5% | 12.03% |
| 2020 | 230,641 | 81.4% | 99.55% | 12.44% | 2.03% | 8.51% |
| 2021 | 260,720 | 84.03% | 99.76% | 10.43% | 2.37% | 10.27% |
| 2022 | 161,066 | 81.43% | 99.6% | 9.13% | 3.69% | 12.49% |
| 2023 | 128,291 | 85.43% | 99.13% | 9.12% | 3.69% | 11.01% |
| 2024 | 158,612 | 85.06% | 99.75% | 6.6% | 4.3% | 11.76% |
| 2025 | 169,759 | 82.48% | 99.87% | 5.57% | 4.49% | 12.54% |
| 2026 | 178,757 | 84.81% | 99.91% | 5.35% | 4.54% | 12.12% |

## Distribución y calidad por Tipología PCM (RVM 001-2025-PCM/DVGT)
| Tipología | Descripción | Distritos | Total 2017–2026 | 2025 | 2026 | % CIE-10 | % Domicilio |
|---|---|---:|---:|---:|---:|---:|---:|
| **A0** | Metrópoli Lima y Callao | 52/52 | 565,503 | 56,212 | 58,479 | 76.44% | 37.43% |
| **A1** | Ciudades principales (>250 mil hab.) | 74/74 | 325,053 | 32,985 | 36,056 | 83.36% | 40.23% |
| **A2** | Ciudades intermedias (20–250 mil hab.) | 123/123 | 308,385 | 31,995 | 33,757 | 82.23% | 41.67% |
| **A3.1** | Centros poblados 10–20 mil hab. (>50% urbano) | 64/64 | 60,834 | 6,502 | 7,092 | 81.26% | 44.2% |
| **A3.2** | Centros poblados 2–10 mil hab. (>50% urbano) | 185/185 | 73,741 | 8,213 | 8,985 | 84.94% | 45.91% |
| **AB** | Transición urbano-rural (centro 2–20 mil, ≤50%) | 178/178 | 103,379 | 11,977 | 12,177 | 86.85% | 56.4% |
| **B1** | Rural concentrado (>70% a <15 min de capital) | 341/341 | 32,707 | 3,626 | 3,715 | 86.67% | 50.96% |
| **B2** | Rural intermedio (30–70% a <15 min de capital) | 542/542 | 80,744 | 9,208 | 9,424 | 87.19% | 56.92% |
| **B3** | Rural disperso (≤30% a <15 min de capital) | 332/332 | 70,288 | 8,459 | 8,529 | 86.92% | 55.3% |