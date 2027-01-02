# Reproducibilidad abierta — *Apuntes de vigilancia*

Este directorio contiene los programas de análisis estadístico de *Apuntes de vigilancia* ([Observatorio de Mortalidad Perú](https://dengue-peru-heatmap-2026.pages.dev/sinadef/apuntes/)).

## Reproducir el Apunte e03 (v3) directamente desde este repositorio

Los insumos diarios agregados y anonimizados necesarios para reproducir **íntegramente** las pruebas del Apunte `e03 (v3)` —sin requerir acceso a archivos locales privados ni a microdatos nominales— están incluidos en `data/apuntes/`:

- `data/apuntes/lima_daily_2024_2026.csv` (1 002 días, 1 abr. 2024 – 28 dic. 2026): conteos diarios agregados de SINADEF Lima Metropolitana (total, naturales, violentas, estratos de edad y lugar, menciones de dengue y neumonía), meteorología diaria Open-Meteo Archive API (*ERA5-Seamless/IFS* en La Molina y Lima Centro), positividad semanal de Influenza/VRS de **WHO/OPS FluNet Perú (INS–CDC)** y casos semanales de dengue **CDC/DGE** (2026).
- `data/apuntes/costa_norte_daily_2024_2026.csv` (3 006 filas): conteos diarios agregados de Piura, Chiclayo y Trujillo provincias + meteorología diaria Open-Meteo.

### Ejecución en un paso

```bash
git clone https://github.com/luchocordero001/sinadef-exceso-mortalidad-peru.git
cd sinadef-exceso-mortalidad-peru
pip install numpy pandas statsmodels scipy
python src/apuntes/reproduce_apunte_e03_v3.py
```

El script genera `data/apuntes/apunte3_v3_reproducible_results.json` con:
1. Auditoría de extrapolación térmica en Lima (La Molina y Centro) y Costa Norte (días por encima de P90, P95, P99 y máximo del entrenamiento).
2. Modelos Quasi-Poisson DLNM (rezagos 0–7 días) con intervalos de confianza comparables bajo **covarianza Quasi-Poisson clásica (QP)**, **covarianza HAC Newey-West (`maxlags=7`)** y **bootstrap por bloques móviles (MBB, B = 1 000, bloques de 7 y 14 días)**, incluyendo el IC 95 % de la diferencia noviembre–diciembre menos febrero–marzo (`Δ = Calor_ND26 − Calor_FM26`), sensibilidad con tendencia lineal (`fourier3_trend`) y validación pre-2026 (610 días).
3. Control negativo diario en Lima (defunciones violentas frente a naturales).
4. Modelo diario multivariable conjunto en Lima incorporando Influenza (WHO/OPS FluNet) y Dengue (SINADEF y DGE) junto a temperatura.

## Otros scripts de referencia histórica

- `export_apunte3_public_inputs.py`: regenera los CSV públicos en `data/apuntes/` a partir de la base local consolidada SINADEF DuckDB + Open-Meteo + FluNet + DGE.
- `build_apunte3_calor_stats.py` y `verify_apunte3_oos_and_interactions.py`: scripts originales de las versiones v1 y v2 del Apunte `e03` (conservados por trazabilidad histórica; leían la base local DuckDB).
- `build_apunte2_transaccional_stats.py`: estadísticas de oportunidad, cobertura y rezago del Apunte `e02`.
