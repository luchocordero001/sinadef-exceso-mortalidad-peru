-- ============================================================================
-- 02_consolidate_scd2_merge.sql  (v2 - Llave inmutable entity_key)
-- Consolidación diaria incremental SINADEF:
--   Llave estable: entity_key = SHA256(fecha|sexo|edad|ubigeo_dom|lugar_fall) + '#' + rank
--   Inmune a renumeraciones de la columna secuencial N en REUNIS y capaz de detectar:
--   1) Registros NUEVOS reales (con su rezago exacto de publicación)
--   2) Registros DESAPARECIDOS reales (estaban activos y faltan hoy)
--   3) Registros REAPARECIDOS reales (habían desaparecido y regresaron)
--   4) Registros MUTADOS reales (cambió causa, CIE-10, necropsia, instrucción, ocupación, etc.)
-- ============================================================================

DECLARE v_snapshot_date DATE DEFAULT CURRENT_DATE('America/Lima');

-- 1. Construir staging limpio del corte del día + entity_key estable + cruce RENIEC -> INEI -> Tipología PCM
CREATE TEMP TABLE tmp_today_enriched AS
WITH dedup_raw AS (
  SELECT
    *,
    ROW_NUMBER() OVER (PARTITION BY sinadef_n ORDER BY ingested_at DESC) AS rn
  FROM `sinadef_vigilancia.raw_sinadef_snapshots`
  WHERE snapshot_date = v_snapshot_date
),
clean_base AS (
  SELECT
    * EXCEPT(rn),
    TO_HEX(SHA256(CONCAT(
      COALESCE(CAST(fecha_defuncion AS STRING), ''), '|',
      UPPER(TRIM(COALESCE(sexo, ''))), '|',
      UPPER(TRIM(COALESCE(edad_raw, ''))), '|',
      UPPER(TRIM(COALESCE(tiempo_edad, ''))), '|',
      UPPER(TRIM(COALESCE(cod_ubigeo_domicilio_raw, ''))), '|',
      UPPER(TRIM(COALESCE(dep_fallecimiento, ''))), '|',
      UPPER(TRIM(COALESCE(prov_fallecimiento, ''))), '|',
      UPPER(TRIM(COALESCE(dist_fallecimiento, ''))), '|',
      UPPER(TRIM(COALESCE(tipo_lugar, '')))
    ))) AS person_core_key
  FROM dedup_raw
  WHERE rn = 1
),
clean AS (
  SELECT
    *,
    CONCAT(
      person_core_key, '#',
      CAST(ROW_NUMBER() OVER (PARTITION BY person_core_key ORDER BY record_fingerprint, sinadef_n) AS STRING)
    ) AS entity_key
  FROM clean_base
),
norm_pcm AS (
  SELECT
    *,
    UPPER(TRIM(REGEXP_REPLACE(NORMALIZE(departamento, NFD), r'\pM', ''))) AS dep_norm,
    UPPER(TRIM(REGEXP_REPLACE(NORMALIZE(provincia, NFD), r'\pM', ''))) AS prov_norm,
    UPPER(TRIM(REGEXP_REPLACE(NORMALIZE(distrito, NFD), r'\pM', ''))) AS dist_norm
  FROM `sinadef_vigilancia.dim_distrito_pcm`
),
pcm_by_reniec AS (
  SELECT * FROM norm_pcm
  WHERE ubigeo_reniec IS NOT NULL
  QUALIFY ROW_NUMBER() OVER (PARTITION BY ubigeo_reniec ORDER BY ubigeo_inei) = 1
),
pcm_by_name AS (
  SELECT * FROM norm_pcm
  WHERE dep_norm != ''
  QUALIFY ROW_NUMBER() OVER (PARTITION BY dep_norm, prov_norm, dist_norm ORDER BY ubigeo_inei) = 1
),
matched AS (
  SELECT
    c.*,
    COALESCE(p_ren.ubigeo_inei, p_nom.ubigeo_inei) AS ubigeo_inei,
    CASE
      WHEN UPPER(TRIM(COALESCE(c.pais_domicilio, ''))) NOT IN ('PERU', 'PERÚ', '', 'SIN REGISTRO') THEN 'FOREIGN'
      WHEN p_ren.ubigeo_inei IS NOT NULL THEN 'EXACT_RENIEC'
      WHEN p_nom.ubigeo_inei IS NOT NULL THEN 'NAME_FALLBACK'
      ELSE 'UNMAPPED'
    END AS ubigeo_match_method,
    COALESCE(p_ren.departamento, p_nom.departamento, c.departamento_domicilio) AS departamento_inei,
    COALESCE(p_ren.provincia, p_nom.provincia, c.provincia_domicilio) AS provincia_inei,
    COALESCE(p_ren.distrito, p_nom.distrito, c.distrito_domicilio) AS distrito_inei,
    COALESCE(p_ren.tipologia_pcm, p_nom.tipologia_pcm, 'SIN_CLASIFICAR') AS tipologia_pcm,
    COALESCE(p_ren.categoria_pcm, p_nom.categoria_pcm, 'SIN_CLASIFICAR') AS categoria_pcm,
    COALESCE(p_ren.macroregion_minsa, p_nom.macroregion_minsa, 'SIN_CLASIFICAR') AS macroregion_minsa,
    CASE
      WHEN SAFE_CAST(c.edad_raw AS FLOAT64) IS NULL THEN NULL
      WHEN UPPER(TRIM(c.tiempo_edad)) LIKE 'AÑO%' OR UPPER(TRIM(c.tiempo_edad)) LIKE 'ANO%' THEN SAFE_CAST(c.edad_raw AS FLOAT64)
      WHEN UPPER(TRIM(c.tiempo_edad)) LIKE 'MES%' THEN SAFE_CAST(c.edad_raw AS FLOAT64) / 12.0
      WHEN UPPER(TRIM(c.tiempo_edad)) LIKE 'DIA%' OR UPPER(TRIM(c.tiempo_edad)) LIKE 'DÍA%' THEN SAFE_CAST(c.edad_raw AS FLOAT64) / 365.25
      WHEN UPPER(TRIM(c.tiempo_edad)) LIKE 'HORA%' OR UPPER(TRIM(c.tiempo_edad)) LIKE 'MIN%' THEN 0.0
      ELSE NULL
    END AS edad_anios
  FROM clean c
  LEFT JOIN pcm_by_reniec p_ren
    ON c.ubigeo_reniec = p_ren.ubigeo_reniec
  LEFT JOIN pcm_by_name p_nom
    ON p_ren.ubigeo_inei IS NULL
    AND UPPER(TRIM(REGEXP_REPLACE(NORMALIZE(COALESCE(c.departamento_domicilio, ''), NFD), r'\pM', ''))) = p_nom.dep_norm
    AND UPPER(TRIM(REGEXP_REPLACE(NORMALIZE(COALESCE(c.provincia_domicilio, ''), NFD), r'\pM', ''))) = p_nom.prov_norm
    AND UPPER(TRIM(REGEXP_REPLACE(NORMALIZE(COALESCE(c.distrito_domicilio, ''), NFD), r'\pM', ''))) = p_nom.dist_norm
)
SELECT
  *,
  EXTRACT(ISOYEAR FROM fecha_defuncion) AS iso_year,
  EXTRACT(ISOWEEK FROM fecha_defuncion) AS iso_week,
  CASE
    WHEN edad_anios IS NULL OR edad_anios < 0 OR edad_anios > 120 THEN 'SIN_REGISTRO'
    WHEN edad_anios < 6 THEN '0-5'
    WHEN edad_anios < 21 THEN '6-20'
    WHEN edad_anios < 60 THEN '21-59'
    WHEN edad_anios < 80 THEN '60-79'
    ELSE '80+'
  END AS grupo_edad
FROM matched;

-- 2. Registrar eventos forenses reales del día (NEW, DISAPPEARED, REAPPEARED, MUTATED)
DELETE FROM `sinadef_vigilancia.sinadef_record_events`
WHERE event_date = v_snapshot_date;

INSERT INTO `sinadef_vigilancia.sinadef_record_events`
-- 2a. Nuevos (incluye rezago real de publicación)
SELECT
  v_snapshot_date AS event_date,
  s.entity_key,
  s.sinadef_n,
  'NEW' AS event_type,
  s.fecha_defuncion,
  DATE_DIFF(v_snapshot_date, s.fecha_defuncion, DAY) AS reporting_delay_days,
  s.departamento_inei,
  s.tipologia_pcm,
  NULL AS old_fingerprint,
  s.record_fingerprint AS new_fingerprint,
  CONCAT('Apareció con rezago de ', CAST(DATE_DIFF(v_snapshot_date, s.fecha_defuncion, DAY) AS STRING), ' días') AS details
FROM tmp_today_enriched s
LEFT JOIN `sinadef_vigilancia.sinadef_consolidado` t
  ON s.entity_key = t.entity_key
WHERE t.entity_key IS NULL

UNION ALL

-- 2b. Desaparecidos reales (estaban ACTIVE/REAPPEARED ayer y hoy no aparecen)
SELECT
  v_snapshot_date AS event_date,
  t.entity_key,
  t.sinadef_n,
  'DISAPPEARED' AS event_type,
  t.fecha_defuncion,
  DATE_DIFF(v_snapshot_date, t.fecha_defuncion, DAY) AS reporting_delay_days,
  t.departamento_inei,
  t.tipologia_pcm,
  t.record_fingerprint AS old_fingerprint,
  NULL AS new_fingerprint,
  CONCAT('Última vez visto el ', CAST(t.last_seen_date AS STRING)) AS details
FROM `sinadef_vigilancia.sinadef_consolidado` t
LEFT JOIN tmp_today_enriched s
  ON t.entity_key = s.entity_key
WHERE s.entity_key IS NULL
  AND t.record_status IN ('ACTIVE', 'REAPPEARED')

UNION ALL

-- 2c. Reaparecidos reales (habían desaparecido y volvieron hoy)
SELECT
  v_snapshot_date AS event_date,
  s.entity_key,
  s.sinadef_n,
  'REAPPEARED' AS event_type,
  s.fecha_defuncion,
  DATE_DIFF(v_snapshot_date, s.fecha_defuncion, DAY) AS reporting_delay_days,
  s.departamento_inei,
  s.tipologia_pcm,
  t.record_fingerprint AS old_fingerprint,
  s.record_fingerprint AS new_fingerprint,
  CONCAT('Desaparecido desde ', CAST(t.disappeared_date AS STRING)) AS details
FROM tmp_today_enriched s
JOIN `sinadef_vigilancia.sinadef_consolidado` t
  ON s.entity_key = t.entity_key
WHERE t.record_status = 'DISAPPEARED'

UNION ALL

-- 2d. Mutados reales (misma persona entity_key, pero cambió causa, CIE-10, instrucción, ocupación, necropsia, etc.)
SELECT
  v_snapshot_date AS event_date,
  s.entity_key,
  s.sinadef_n,
  'MUTATED' AS event_type,
  s.fecha_defuncion,
  DATE_DIFF(v_snapshot_date, s.fecha_defuncion, DAY) AS reporting_delay_days,
  s.departamento_inei,
  s.tipologia_pcm,
  t.record_fingerprint AS old_fingerprint,
  s.record_fingerprint AS new_fingerprint,
  CONCAT(
    IF(COALESCE(t.causa_a_cie10, '') != COALESCE(s.causa_a_cie10, ''), CONCAT('CIE_A:', COALESCE(t.causa_a_cie10,''), '->', COALESCE(s.causa_a_cie10,''), '; '), ''),
    IF(COALESCE(t.causa_a, '') != COALESCE(s.causa_a, ''), CONCAT('TXT_A:', SUBSTR(COALESCE(t.causa_a,''),1,32), '->', SUBSTR(COALESCE(s.causa_a,''),1,32), '; '), ''),
    IF(COALESCE(t.nivel_instruccion, '') != COALESCE(s.nivel_instruccion, ''), CONCAT('INST:', COALESCE(t.nivel_instruccion,''), '->', COALESCE(s.nivel_instruccion,''), '; '), ''),
    IF(COALESCE(t.ocupacion, '') != COALESCE(s.ocupacion, ''), CONCAT('OCU:', COALESCE(t.ocupacion,''), '->', COALESCE(s.ocupacion,''), '; '), ''),
    IF(COALESCE(t.necropsia, '') != COALESCE(s.necropsia, ''), CONCAT('NECR:', COALESCE(t.necropsia,''), '->', COALESCE(s.necropsia,''), '; '), '')
  ) AS details
FROM tmp_today_enriched s
JOIN `sinadef_vigilancia.sinadef_consolidado` t
  ON s.entity_key = t.entity_key
WHERE t.record_fingerprint != s.record_fingerprint;

-- 3. MERGE atómico hacia la tabla maestra consolidada usando entity_key inmutable
MERGE `sinadef_vigilancia.sinadef_consolidado` AS T
USING tmp_today_enriched AS S
ON T.entity_key = S.entity_key

WHEN MATCHED THEN
  UPDATE SET
    sinadef_n = S.sinadef_n,
    last_seen_date = v_snapshot_date,
    record_status = IF(T.record_status = 'DISAPPEARED', 'REAPPEARED', 'ACTIVE'),
    disappeared_date = NULL,
    reappeared_count = T.reappeared_count + IF(T.record_status = 'DISAPPEARED', 1, 0),
    mutation_count = T.mutation_count + IF(T.record_fingerprint != S.record_fingerprint, 1, 0),
    last_mutated_date = IF(T.record_fingerprint != S.record_fingerprint, v_snapshot_date, T.last_mutated_date),
    record_fingerprint = S.record_fingerprint,
    fecha_defuncion = S.fecha_defuncion,
    anio = S.anio,
    mes = S.mes,
    iso_year = S.iso_year,
    iso_week = S.iso_week,
    sexo = S.sexo,
    edad_anios = S.edad_anios,
    grupo_edad = S.grupo_edad,
    tipo_cdef = S.tipo_cdef,
    etnia = S.etnia,
    ocupacion = S.ocupacion,
    dep_fallecimiento = S.dep_fallecimiento,
    prov_fallecimiento = S.prov_fallecimiento,
    dist_fallecimiento = S.dist_fallecimiento,
    tipo_seguro = S.tipo_seguro,
    estado_civil = S.estado_civil,
    nivel_instruccion = S.nivel_instruccion,
    tipo_lugar = S.tipo_lugar,
    institucion = S.institucion,
    muerte_violenta = S.muerte_violenta,
    necropsia = S.necropsia,
    causa_a = S.causa_a,
    causa_a_cie10 = S.causa_a_cie10,
    causa_b_cie10 = S.causa_b_cie10,
    causa_c_cie10 = S.causa_c_cie10,
    pais_domicilio = S.pais_domicilio,
    ubigeo_reniec = S.ubigeo_reniec,
    ubigeo_inei = S.ubigeo_inei,
    ubigeo_match_method = S.ubigeo_match_method,
    departamento_inei = S.departamento_inei,
    provincia_inei = S.provincia_inei,
    distrito_inei = S.distrito_inei,
    tipologia_pcm = S.tipologia_pcm,
    categoria_pcm = S.categoria_pcm,
    macroregion_minsa = S.macroregion_minsa

WHEN NOT MATCHED BY TARGET THEN
  INSERT (
    entity_key, sinadef_n, record_fingerprint, first_seen_date, last_seen_date, disappeared_date,
    record_status, reappeared_count, mutation_count, last_mutated_date, reporting_delay_days,
    fecha_defuncion, anio, mes, iso_year, iso_week, sexo, edad_anios, grupo_edad,
    tipo_cdef, etnia, ocupacion, dep_fallecimiento, prov_fallecimiento, dist_fallecimiento,
    tipo_seguro, estado_civil, nivel_instruccion, tipo_lugar, institucion,
    muerte_violenta, necropsia, causa_a, causa_a_cie10, causa_b_cie10, causa_c_cie10,
    pais_domicilio, ubigeo_reniec, ubigeo_inei, ubigeo_match_method,
    departamento_inei, provincia_inei, distrito_inei, tipologia_pcm, categoria_pcm, macroregion_minsa
  )
  VALUES (
    S.entity_key, S.sinadef_n, S.record_fingerprint, v_snapshot_date, v_snapshot_date, NULL,
    'ACTIVE', 0, 0, NULL, DATE_DIFF(v_snapshot_date, S.fecha_defuncion, DAY),
    S.fecha_defuncion, S.anio, S.mes, S.iso_year, S.iso_week, S.sexo, S.edad_anios, S.grupo_edad,
    S.tipo_cdef, S.etnia, S.ocupacion, S.dep_fallecimiento, S.prov_fallecimiento, S.dist_fallecimiento,
    S.tipo_seguro, S.estado_civil, S.nivel_instruccion, S.tipo_lugar, S.institucion,
    S.muerte_violenta, S.necropsia, S.causa_a, S.causa_a_cie10, S.causa_b_cie10, S.causa_c_cie10,
    S.pais_domicilio, S.ubigeo_reniec, S.ubigeo_inei, S.ubigeo_match_method,
    S.departamento_inei, S.provincia_inei, S.distrito_inei, S.tipologia_pcm, S.categoria_pcm, S.macroregion_minsa
  )

WHEN NOT MATCHED BY SOURCE AND T.record_status IN ('ACTIVE', 'REAPPEARED') THEN
  UPDATE SET
    record_status = 'DISAPPEARED',
    disappeared_date = v_snapshot_date;

-- 4. Registrar resumen diario en bitácora de auditoría
DELETE FROM `sinadef_vigilancia.sinadef_daily_audit_log`
WHERE snapshot_date = v_snapshot_date;

INSERT INTO `sinadef_vigilancia.sinadef_daily_audit_log`
SELECT
  v_snapshot_date AS snapshot_date,
  CURRENT_TIMESTAMP() AS executed_at,
  ANY_VALUE(source_filename) AS source_filename,
  COUNT(*) AS raw_row_count,
  COUNT(DISTINCT entity_key) AS distinct_n_count,
  (SELECT COUNT(*) FROM `sinadef_vigilancia.sinadef_record_events` WHERE event_date = v_snapshot_date AND event_type = 'NEW') AS new_records,
  (SELECT COUNT(*) FROM `sinadef_vigilancia.sinadef_record_events` WHERE event_date = v_snapshot_date AND event_type = 'DISAPPEARED') AS disappeared_records,
  (SELECT COUNT(*) FROM `sinadef_vigilancia.sinadef_record_events` WHERE event_date = v_snapshot_date AND event_type = 'REAPPEARED') AS reappeared_records,
  (SELECT COUNT(*) FROM `sinadef_vigilancia.sinadef_record_events` WHERE event_date = v_snapshot_date AND event_type = 'MUTATED') AS mutated_records,
  MAX(fecha_defuncion) AS max_fecha_defuncion,
  DATE_DIFF(v_snapshot_date, MAX(fecha_defuncion), DAY) AS publication_lag_days,
  (SELECT APPROX_QUANTILES(reporting_delay_days, 2)[OFFSET(1)] FROM `sinadef_vigilancia.sinadef_record_events` WHERE event_date = v_snapshot_date AND event_type = 'NEW') AS median_new_delay_days,
  ROUND(100.0 * COUNTIF(ubigeo_match_method IN ('EXACT_RENIEC', 'NAME_FALLBACK')) / NULLIF(COUNTIF(ubigeo_match_method != 'FOREIGN'), 0), 2) AS pct_ubigeo_matched_peru,
  ROUND(100.0 * COUNTIF(REGEXP_CONTAINS(COALESCE(causa_a_cie10, ''), r'^[A-Z][0-9]{2}')) / NULLIF(COUNT(*), 0), 2) AS pct_cie10_a_valid
FROM tmp_today_enriched;
