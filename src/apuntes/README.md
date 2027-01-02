# Reproducibilidad abierta — *Apuntes de vigilancia*

Este directorio contiene los programas de análisis estadístico de *Apuntes de vigilancia* ([Observatorio de Mortalidad Perú](https://dengue-peru-heatmap-2026.pages.dev/sinadef/apuntes/)).

## Reproducir el Apunte e03 (v4) íntegramente desde este repositorio

Los insumos diarios agregados y anonimizados necesarios para reproducir **el 100 % de los cálculos estadísticos** del Apunte `e03 (v4)` —sin requerir acceso a archivos locales privados ni a microdatos nominales— están incluidos en `data/apuntes/`:

- `data/apuntes/lima_daily_2024_2026.csv` (1 002 días, 1 abr. 2024 – 28 dic. 2026): conteos diarios agregados de SINADEF Lima Metropolitana (total, naturales, violentas, estratos de edad y lugar, menciones de dengue y neumonía), meteorología diaria Open-Meteo Archive API (*ERA5-Seamless/IFS* en La Molina y Lima Centro), positividad semanal de Influenza/VRS de **WHO/OPS FluNet Perú (INS–CDC)** y casos semanales de dengue **CDC/DGE** (2026).
- `data/apuntes/costa_norte_daily_2024_2026.csv` (3 006 filas): conteos diarios agregados de Piura, Chiclayo y Trujillo provincias + meteorología diaria Open-Meteo.

### Ejecución en un paso

```bash
git clone https://github.com/luchocordero001/sinadef-exceso-mortalidad-peru.git
cd sinadef-exceso-mortalidad-peru
pip install numpy pandas statsmodels scipy
python src/apuntes/reproduce_apunte_e03_v4.py
```

El script genera `data/apuntes/apunte3_v4_reproducible_results.json` reproduciendo íntegramente:
1. Modelos principales de Lima (`914d`, `914d + tendencia lineal`, `610d pre-2026` y estratos de edad/lugar) con **QP**, **HAC Newey-West (`maxlags=7`)** y **bootstrap por bloques móviles (MBB, B = 1 000, L = 7 y 14 días)**, incluido el IC pareado de `Δ = Calor_ND − Calor_FM`.
2. Sensibilidad por **estación y termómetro en Lima**: **La Molina vs. Lima Centro** (`Tmax` y `Tmin`, sin tendencia y con tendencia lineal), todos con IC 95 % HAC.
3. Las **6 métricas térmicas** de Lima (`Tmax`, `Tmin`, `Tmean`, `AppMax`, conjunto `Tmax + Tmin` y racha de noches cálidas), todas con IC 95 % HAC.
4. Contraste formal de **interacción domicilio vs. hospital** (Altman y Bland, 2003) con errores estándar QP y HAC.
5. Riesgo acumulado a **21 días (`0–21 d`, compensación / *harvesting*)** con IC QP y HAC.
6. **Costa Norte** (Piura, Chiclayo, Trujillo y modelo pooled de 3 ciudades, `AppMax > P75`) con IC HAC.
7. **Auditoría de inestabilidad del reparto dentro de muestra** (calor, influenza y dengue) demostrando que los datos agregados concurrentes no permiten repartir de forma estable el exceso de noviembre–diciembre.

## Otros scripts de referencia histórica

- `export_apunte3_public_inputs.py`: regenera los CSV públicos en `data/apuntes/` a partir de la base local consolidada SINADEF DuckDB + Open-Meteo + FluNet + DGE.
- `build_apunte3_calor_stats.py` y `verify_apunte3_oos_and_interactions.py`: scripts originales de las versiones v1 y v2 del Apunte `e03` (conservados por trazabilidad histórica; leían la base local DuckDB).
- `build_apunte2_transaccional_stats.py`: estadísticas de oportunidad, cobertura y rezago del Apunte `e02`.
