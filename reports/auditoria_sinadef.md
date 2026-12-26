# Auditoría Forense de Datos — SINADEF (MINSA)

- **Fecha de corte descargado:** `2026-12-26`
- **Rango real de defunciones:** `2017-01-01` a `2026-12-25` (rezago de publicación: **1 días**)
- **Registros consolidados:** **1,630,681** (`distinct N = 1,629,979`)
- **Huecos en secuencia N:** **0** (0.0% del rango `1..1,629,979`)
- **Huellas clínicas idénticas (`record_fingerprint` duplicados):** **2,094** (0.13%)

## Hallazgos críticos
- **[MEDIO] Rezago de publicación de 1 día(s) (corte REUNIS al 2026-12-25):** Fuente REUNIS (37 cols) actualizada al 2026-12-25 (solo 1 día de rezago frente a 24 días en datosabiertos.gob.pe). Aun así, los últimos días muestran cierre parcial y certificados manuales tardíos.
- **[CRITICO] Quiebre de cobertura digital en 2023 (128,226 vs. 169,724 en 2025):** Tras el incidente de credenciales y migración obligatoria a DNIe, 2023 cayó −24.5% respecto a 2025. Usar 2023 como línea base produce falsos excesos de mortalidad en 2025–2026.
- **[ALTO] Inestabilidad en certificados manuales (CDEF MANUAL) y rezago 13.4× mayor en rural B3:** El cruce real 2025 vs. 2026 demostró que CDEF GRAL MANUAL es 14.5× más inestable que el certificado en línea (1.88% vs. 0.13%) y que diciembre crece +7.3% por registro tardío.
- **[ALTO] 18.71% sin código CIE-10 válido en Causa A:** 305,081 registros tienen texto libre o 'SIN REGISTRO' en CAUSA A (CIE-X), limitando análisis causa-específicos sin normalización textual.
- **[MEDIO] UBIGEO SINADEF usa codificación RENIEC (requiere puente a INEI/PCM):** COD_UBIGEO_DOMICILIO viene en formato 92-33-XX-XX-XX-000 (RENIEC). El cruce directo contra INEI/PCM fallaría en la mayoría de departamentos; nuestro puente RENIEC→INEI + fallback por nombre rescata el 99%+.

## Evolución anual y calidad (2017–2026)
| Año | Fallecidos | % CIE-10 válido | % Ubigeo PCM | % Seguro faltante | % Violentas | % Rural (B1–B3) |
|---:|---:|---:|---:|---:|---:|---:|
| 2017 | 100,080 | 75.76% | 97.89% | 34.29% | 4.17% | 11.52% |
| 2018 | 116,484 | 72.21% | 97.36% | 22.73% | 4.39% | 12.26% |
| 2019 | 130,053 | 72.8% | 98.87% | 17.76% | 4.5% | 12.03% |
| 2020 | 230,600 | 81.4% | 99.55% | 12.43% | 2.03% | 8.51% |
| 2021 | 260,712 | 84.03% | 99.76% | 10.43% | 2.37% | 10.27% |
| 2022 | 161,043 | 81.43% | 99.6% | 9.12% | 3.69% | 12.49% |
| 2023 | 128,226 | 85.42% | 99.14% | 9.13% | 3.7% | 11.01% |
| 2024 | 158,584 | 85.06% | 99.76% | 6.6% | 4.3% | 11.76% |
| 2025 | 169,724 | 82.49% | 99.87% | 5.57% | 4.49% | 12.54% |
| 2026 | 175,175 | 84.84% | 99.91% | 5.33% | 4.53% | 12.14% |

## Distribución y calidad por Tipología PCM (RVM 001-2025-PCM/DVGT)
| Tipología | Descripción | Distritos | Total 2017–2026 | 2025 | 2026 | % CIE-10 | % Domicilio |
|---|---|---:|---:|---:|---:|---:|---:|
| **A0** | Metrópoli Lima y Callao | 52/52 | 564,260 | 56,211 | 57,310 | 76.44% | 37.42% |
| **A1** | Ciudades principales (>250 mil hab.) | 74/74 | 324,139 | 32,984 | 35,196 | 83.35% | 40.23% |
| **A2** | Ciudades intermedias (20–250 mil hab.) | 123/123 | 307,683 | 31,983 | 33,137 | 82.23% | 41.66% |
| **A3.1** | Centros poblados 10–20 mil hab. (>50% urbano) | 64/64 | 60,677 | 6,502 | 6,949 | 81.24% | 44.2% |
| **A3.2** | Centros poblados 2–10 mil hab. (>50% urbano) | 185/185 | 73,559 | 8,209 | 8,823 | 84.93% | 45.89% |
| **AB** | Transición urbano-rural (centro 2–20 mil, ≤50%) | 178/178 | 103,115 | 11,967 | 11,963 | 86.84% | 56.4% |
| **B1** | Rural concentrado (>70% a <15 min de capital) | 341/341 | 32,636 | 3,625 | 3,655 | 86.65% | 50.94% |
| **B2** | Rural intermedio (30–70% a <15 min de capital) | 542/542 | 80,549 | 9,207 | 9,247 | 87.17% | 56.9% |
| **B3** | Rural disperso (≤30% a <15 min de capital) | 332/332 | 70,106 | 8,456 | 8,365 | 86.9% | 55.3% |