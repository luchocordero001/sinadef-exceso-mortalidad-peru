-- ============================================================================
-- 03_audit_views.sql
-- Vistas de Auditoría Forense, Triángulo de Rezago y Series Semanales por PCM
-- ============================================================================

-- 1. Triángulo de rezago de notificación (reporting triangle para nowcasting)
CREATE OR REPLACE VIEW `sinadef_vigilancia.v_audit_reporting_triangle` AS
SELECT
  DATE_TRUNC(fecha_defuncion, WEEK(MONDAY)) AS semana_defuncion,
  tipologia_pcm,
  CASE
    WHEN reporting_delay_days <= 0 THEN '00_mismo_dia'
    WHEN reporting_delay_days <= 3 THEN '01_1a3_dias'
    WHEN reporting_delay_days <= 7 THEN '02_4a7_dias'
    WHEN reporting_delay_days <= 14 THEN '03_8a14_dias'
    WHEN reporting_delay_days <= 30 THEN '04_15a30_dias'
    WHEN reporting_delay_days <= 60 THEN '05_31a60_dias'
    ELSE '06_mas_60_dias'
  END AS tramo_rezago,
  COUNT(*) AS n_registros
FROM `sinadef_vigilancia.sinadef_consolidado`
WHERE first_seen_date > (SELECT MIN(first_seen_date) FROM `sinadef_vigilancia.sinadef_consolidado`)
GROUP BY 1, 2, 3;

-- 2. Auditoría de desaparecidos y mutaciones por territorio y tipología PCM
CREATE OR REPLACE VIEW `sinadef_vigilancia.v_audit_lifecycle_by_territory` AS
SELECT
  departamento_inei,
  tipologia_pcm,
  COUNT(*) AS total_consolidado,
  COUNTIF(record_status = 'ACTIVE') AS activos,
  COUNTIF(record_status = 'DISAPPEARED') AS desaparecidos,
  COUNTIF(record_status = 'REAPPEARED') AS reaparecidos,
  COUNTIF(mutation_count > 0) AS mutados,
  ROUND(100.0 * COUNTIF(record_status = 'DISAPPEARED') / NULLIF(COUNT(*), 0), 3) AS pct_desaparecidos
FROM `sinadef_vigilancia.sinadef_consolidado`
GROUP BY 1, 2;

-- 3. Serie semanal consolidada por Tipología PCM (compara activos vs. total histórico incluyendo desaparecidos)
CREATE OR REPLACE VIEW `sinadef_vigilancia.v_weekly_deaths_by_pcm` AS
SELECT
  iso_year,
  iso_week,
  DATE_TRUNC(fecha_defuncion, WEEK(MONDAY)) AS week_start,
  tipologia_pcm,
  categoria_pcm,
  departamento_inei,
  grupo_edad,
  COUNTIF(record_status != 'DISAPPEARED') AS fallecidos_activos,
  COUNT(*) AS fallecidos_consolidados_total,
  COUNTIF(record_status = 'DISAPPEARED') AS fallecidos_desaparecidos,
  COUNTIF(UPPER(COALESCE(muerte_violenta, '')) NOT IN ('', 'SIN REGISTRO', 'NO SE CONOCE', 'NINGUNO')) AS muertes_violentas
FROM `sinadef_vigilancia.sinadef_consolidado`
WHERE fecha_defuncion BETWEEN '2017-01-01' AND CURRENT_DATE('America/Lima')
  AND ubigeo_match_method != 'FOREIGN'
GROUP BY 1, 2, 3, 4, 5, 6, 7;

-- 4. Detección SQL base de anomalías semanales (P-score & Z-score vs. línea base 2024-2025 por Tipología PCM)
CREATE OR REPLACE VIEW `sinadef_vigilancia.v_excess_mortality_pcm_weekly` AS
WITH weekly AS (
  SELECT
    iso_year,
    iso_week,
    week_start,
    tipologia_pcm,
    SUM(fallecidos_consolidados_total) AS observed
  FROM `sinadef_vigilancia.v_weekly_deaths_by_pcm`
  WHERE iso_week BETWEEN 1 AND 52
  GROUP BY 1, 2, 3, 4
),
baseline AS (
  SELECT
    tipologia_pcm,
    iso_week,
    AVG(observed) AS expected_mean,
    STDDEV_SAMP(observed) AS expected_sd
  FROM weekly
  WHERE iso_year IN (2024, 2025)
  GROUP BY 1, 2
)
SELECT
  w.iso_year,
  w.iso_week,
  w.week_start,
  w.tipologia_pcm,
  w.observed,
  ROUND(b.expected_mean, 1) AS expected_mean,
  ROUND(w.observed - b.expected_mean, 1) AS excess_deaths,
  ROUND(100.0 * (w.observed - b.expected_mean) / NULLIF(b.expected_mean, 0), 2) AS p_score_pct,
  ROUND((w.observed - b.expected_mean) / NULLIF(GREATEST(b.expected_sd, SQRT(b.expected_mean)), 0), 2) AS z_score,
  CASE
    WHEN (w.observed - b.expected_mean) / NULLIF(GREATEST(b.expected_sd, SQRT(b.expected_mean)), 0) >= 2.58 THEN 'ANOMALIA_99'
    WHEN (w.observed - b.expected_mean) / NULLIF(GREATEST(b.expected_sd, SQRT(b.expected_mean)), 0) >= 1.96 THEN 'ALERTA_95'
    WHEN (w.observed - b.expected_mean) / NULLIF(GREATEST(b.expected_sd, SQRT(b.expected_mean)), 0) <= -1.96 THEN 'POSIBLE_REZAGO'
    ELSE 'NORMAL'
  END AS anomaly_flag
FROM weekly w
LEFT JOIN baseline b
  ON w.tipologia_pcm = b.tipologia_pcm AND w.iso_week = b.iso_week;
