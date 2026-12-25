-- ============================================================================
-- BIGQUERY DDL: TABLA CURADA DE CAUSA BASICA DE DEFUNCION (UCOD OMS VOL. 2)
-- SINADEF Peru 2024-2026 (Normalizador + Consenso + Agente CIE-10 + Vol. 2)
-- ============================================================================

CREATE TABLE IF NOT EXISTS `sinadef_vigilancia.sinadef_ucod_2024_2026` (
  record_id_n          STRING    NOT NULL OPTIONS(description="Llave N del registro REUNIS SINADEF"),
  fecha_defuncion      DATE      NOT NULL OPTIONS(description="Fecha de defuncion (particion)"),
  anio                 INT64     NOT NULL,
  semana_iso           INT64     NOT NULL,
  region_26            STRING    NOT NULL OPTIONS(description="26 regiones (separa LIMA METROPOLITANA vs LIMA PROVINCIAS)"),
  provincia_fall       STRING,
  distrito_fall        STRING,
  ubigeo_inei_dom      STRING             OPTIONS(description="UBIGEO INEI 6 digitos desde RENIEC domicilio"),
  tipologia_pcm        STRING             OPTIONS(description="Tipologia distrital PCM RVM 001-2025 (A0..B3)"),
  sexo                 STRING,
  edad_anios           INT64,
  grupo_edad_dengue    STRING             OPTIONS(description="00-05 | 06-20 | 21-59 | 60-79 | 80+"),
  tipo_lugar           STRING             OPTIONS(description="EESS | DOMICILIO | VIA PUBLICA | OTRO"),
  institucion          STRING,
  tipo_cdef            STRING,
  muerte_violenta      STRING,
  -- Causas A..F completadas (original + recuperada por Normalizador/Consenso/Agente CIE-10)
  causa_a_cie_raw      STRING,
  causa_a_cie_filled   STRING,
  causa_a_source       STRING             OPTIONS(description="RAW | EMPIRICAL | AGENT_CIE10 | WHO_RULE | UNRESOLVED | EMPTY"),
  causa_b_cie_filled   STRING,
  causa_c_cie_filled   STRING,
  causa_d_cie_filled   STRING,
  causa_e_cie_filled   STRING,
  causa_f_cie_filled   STRING,
  n_mentions_recovered INT64              OPTIONS(description="Numero de slots A-F sin codigo recuperados"),
  -- Causa Basica de Defuncion (UCOD) segun OMS CIE-10 Volumen 2
  ucod_cie10           STRING             OPTIONS(description="Codigo CIE-10 seleccionado como Causa Basica (UCOD)"),
  ucod_3char           STRING             OPTIONS(description="Categoria CIE-10 de 3 caracteres"),
  ucod_chapter         STRING             OPTIONS(description="Letra de capitulo CIE-10"),
  ucod_bucket          STRING             OPTIONS(description="Agrupacion epidemiologica estandarizada (12 bloques)"),
  ucod_rule_who_vol2   STRING             OPTIONS(description="Regla OMS Vol. 2 aplicada (Principio General, Reglas 1-3, Mod. A-F)"),
  is_raw_a_garbage     BOOL               OPTIONS(description="TRUE si Causa A original era codigo basura, mal definido o vacio"),
  is_ucod_garbage      BOOL               OPTIONS(description="TRUE si UCOD final sigue siendo codigo basura o vacio"),
  pipeline_version     STRING,
  processed_at         TIMESTAMP
)
PARTITION BY fecha_defuncion
CLUSTER BY region_26, ucod_bucket, ucod_3char, tipologia_pcm
OPTIONS(
  description="Tabla curada SINADEF 2024-2026 con codificacion CIE-10 completada y Causa Basica de Defuncion (UCOD OMS Vol. 2)"
);

-- Vista analitica semanal por Region (26) x Bloque UCOD (2024-2026)
CREATE OR REPLACE VIEW `sinadef_vigilancia.vw_ucod_semanal_region` AS
SELECT
  anio,
  semana_iso,
  region_26,
  ucod_bucket,
  COUNT(*) AS defunciones,
  COUNTIF(tipo_lugar = 'EESS') AS defunciones_eess,
  COUNTIF(tipo_lugar = 'DOMICILIO') AS defunciones_domicilio,
  COUNTIF(grupo_edad_dengue IN ('60-79', '80+')) AS defunciones_60_mas,
  COUNTIF(is_raw_a_garbage) AS raw_a_garbage_n,
  COUNTIF(is_ucod_garbage) AS ucod_garbage_n,
  SUM(n_mentions_recovered) AS menciones_recuperadas
FROM `sinadef_vigilancia.sinadef_ucod_2024_2026`
GROUP BY 1, 2, 3, 4;

-- Vista de calidad de codificacion y reduccion de garbage codes por Region y Anio
CREATE OR REPLACE VIEW `sinadef_vigilancia.vw_ucod_calidad_codificacion` AS
SELECT
  anio,
  region_26,
  COUNT(*) AS total_defunciones,
  ROUND(100.0 * COUNTIF(is_raw_a_garbage) / COUNT(*), 2) AS pct_garbage_raw_a,
  ROUND(100.0 * COUNTIF(is_ucod_garbage) / COUNT(*), 2) AS pct_garbage_ucod,
  ROUND(100.0 * (COUNTIF(is_raw_a_garbage) - COUNTIF(is_ucod_garbage)) / COUNT(*), 2) AS pp_reduccion_garbage,
  COUNTIF(ucod_bucket = 'Dengue (A97/A90/A91)') AS dengue_ucod,
  COUNTIF(causa_a_cie_raw LIKE 'A97%' OR causa_a_cie_raw LIKE 'A90%' OR causa_a_cie_raw LIKE 'A91%') AS dengue_raw_a
FROM `sinadef_vigilancia.sinadef_ucod_2024_2026`
GROUP BY 1, 2;
