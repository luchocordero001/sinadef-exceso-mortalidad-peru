# Metodología Abierta · Monitor de Exceso de Fallecidos SINADEF Perú

Este documento detalla las fuentes, definiciones estadísticas, reglas de codificación CIE-10 y pruebas de validación utilizadas en el monitor abierto de exceso de mortalidad del Perú.

---

## 1. Fuentes de datos abiertas

1. **SINADEF — MINSA REUNIS (fuente primaria):**
   - URL abierta: `https://files.minsa.gob.pe/s/RjeWiJt2wX3pMdG/download` (`SINADEF_DATOS_ABIERTOS_2.zip`, 37 columnas, 1 día de rezago frente a los ~24 días del espejo mensual de `datosabiertos.gob.pe`).
   - Cobertura: `2017-01-01` hasta la fecha de corte (`>1.62M` defunciones).
2. **Tipología de Distritos PCM (`RVM N.° 001-2025-PCM/DVGT`):**
   - 1,891 distritos oficiales clasificados en 9 categorías (`A0`, `A1`, `A2`, `A3.1`, `A3.2`, `AB`, `B1`, `B2`, `B3`).
   - Puente geográfico `RENIEC (92-33-DD-PP-DI-000) → UBIGEO INEI → PCM` con **99.34%** de emparejamiento y separación explícita de `LIMA METROPOLITANA` (43 distritos / 4 DIRIS) y `LIMA PROVINCIAS`.
3. **Clima diario (Open-Meteo Archive / ERA5):**
   - Series diarias `2024-01-01` al corte para las 26 capitales regionales (`temperature_2m_max`, `temperature_2m_min`, `apparent_temperature_max`).
4. **Vigilancia de Dengue (CDC Perú / DGE):**
   - Series semanales `2026` (625 distritos agregados a 26 regiones × `SE 01–49`).
5. **Vigilancia viral respiratoria (WHO/OPS FluNet Perú — Laboratorio INS/CDC):**
   - API pública `https://xmart-api-public.who.int/FLUMART/VIW_FNT` (`COUNTRY_CODE eq 'PER'`, `2024–2026`, muestras centinela y no centinela de Influenza A/B y VRS).

---

## 2. Detección de exceso de mortalidad y forecasting (Serfling / Farrington Quasi-Poisson)

- **Línea base estable:** `2024–2025` (excluye la anomalía pandémica 2020–2022 y el quiebre administrativo de firma digital DNIe en 2023 que provocó una caída artificial de `-24.5%`). Se mantiene una serie de referencia pre-COVID `2018–2019` para contraste nacional.
- **Especificación por territorio/estrato:**
  $$\log\big(E[Y_t]\big) = \beta_0 + \beta_1 t + \sum_{k=1}^{3} \left(\gamma_k \sin\frac{2\pi k w_t}{52} + \delta_k \cos\frac{2\pi k w_t}{52}\right)$$
- **Sobredispersión:** estimada vía Pearson $\hat{\phi} = \max\big(1, \chi^2 / \text{gl}\big)$, produciendo bandas de predicción al 95% y puntajes estandarizados:
  - **P-score (%):** $100 \times (O - E) / E$
  - **Z-score sobredisperso:** $(O - E) / \sqrt{\hat{\phi}\, E}$
  - **Umbrales:** `Z ≥ 1.96` (**Alerta 95%**) y `Z ≥ 2.58` (**Anomalía 99%**).
- **Zona de rezago:** las últimas 2 semanas calendario incompletas se separan visualmente para evitar falsas caídas por retraso de registro.

---

## 3. Auditoría forense y Consolidación SCD-2 (`entity_key`)

En el archivo abierto de REUNIS la columna `N` es un número secuencial de exportación, no un identificador fijo de certificado: entre el 24 y 25 de diciembre de 2026, **309,154 personas idénticas cambiaron de `N`** tras inserciones retroactivas desde 2017.

Para medir altas tardías, desapariciones, reapariciones y mutaciones reales sin falsos positivos, el `MERGE` SCD-2 usa una llave compuesta inmutable:
- **`person_core_key`** = `SHA-256(fecha_defuncion | sexo | edad_raw | tiempo_edad | cod_ubigeo_domicilio_raw | dep_fall | prov_fall | dist_fall | tipo_lugar)`
- **`entity_key`** = `person_core_key + '#' + ROW_NUMBER() OVER (PARTITION BY person_core_key ORDER BY record_fingerprint, sinadef_n)`
- **`record_fingerprint`** = `SHA-256` sobre todos los campos clínicos y demográficos mutables (detecta cambios reales en causas `A–F`, `CIE-10`, necropsia, muerte violenta, instrucción u ocupación).

---

## 4. Normalización clínica, Agente CIE-10 y Causa Básica (UCOD OMS Volumen 2)

1. **Normalizador clínico peruano:** limpieza Unicode, unificación ortográfica y expansión de abreviaturas locales (`IMA/IAM`, `PCR`, `FMO`, `IRA`, `DM2`, `HTA`, `ACV`, `ERC`, `NAC`, `ITU`, `SDRA`, `EPOC`, `TBC`, `TEC`).
2. **Diccionario empírico de consenso:** `34,049` expresiones con consenso `≥65%` y soporte `≥2` aprendidas de los `3.63M` pares codificados en SINADEF (`2017–2026`). Validación estricta fuera de tiempo (`2017–2025 → 2026`, `n = 394,103`): **89.3% cobertura**, **89.4% exactitud 3 dígitos**, **97.9% capítulo CIE-10**.
3. **Agente Especialista CIE-10:** `313` expresiones residuales de alto volumen codificadas estrictamente bajo CIE-10 OMS en español (`^[A-Z][0-9]{2}[0-9A-Z]?$`, sin códigos CIE-10-CM espurios), con bandera `is_garbage` (`data/ref/cie10_agent_dictionary.json`).
4. **Motor determinístico OMS Volumen 2 (`select_ucod_who_vol2`):** aplica Principio General (`D → C → B → A`), Reglas de Selección 1–3 y Reglas de Modificación A–F (descarte de mecanismos terminales `I46`, `J96`, `R57`, `R99`, `FMO`; ligaduras `HTA+IC→I110`, `HTA+ERC→I120`; prioridad de foco infeccioso sobre sepsis; especificidad `A972 > A979` y `J15/J12 > J189`). Resultado en `2024–2026` (`n = 501,780`): códigos basura/vacíos colapsan de **65–67% → 6.5%** y las defunciones por dengue pasan de `169 → 771` en 2026 (`110 → 433` en 1–22 dic.).

---

## 5. Atribución causal de 5 vías (Panel Quasi-Poisson + Contrafactual Shapley)

- **Control negativo:** comparación paralela de muertes violentas (`MUERTE_VIOLENTA`) y vía pública frente a muertes naturales, tanto en nivel (`+2.6%` vs. `+43.6%`) como en correlación diaria con calor (`r = -0.15, p = 0.23` vs. `r = +0.81, p < 10⁻¹⁶`).
- **Modelo de panel (`26 regiones × SE 01–51 de 2024–2026`, `n = 3,978` región-semanas):**
  - Variable dependiente: muertes naturales no-dengue explícitas (para evitar doble conteo con el dengue certificado).
  - Efectos fijos regionales + tendencia + 3 armónicos de Fourier.
  - **Exceso térmico fisiológico `> P95` regional** (`AppT` y `Tmin` nocturna sobre el percentil 95 de cada región en 2024–2025, siguiendo el estándar OMS/Lancet para evitar confundir inviernos cálidos inocuos con olas de calor letales).
  - **Intensidad del brote DGE Dengue** (rezago 1–2 semanas normalizado por mortalidad basal regional).
  - **Exceso de positividad Influenza WHO/OPS FluNet** (efecto nacional + interacción costera).
- **Descomposición simétrica de Shapley (3 jugadores + dengue directo):** asigna de forma invariante al orden el aporte de cada mecanismo en `SE 48–51` (`R² = 90.3%`).
