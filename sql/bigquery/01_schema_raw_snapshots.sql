-- ============================================================================
-- 01_schema_raw_snapshots.sql
-- BigQuery DDL para Ingesta Diaria, Consolidación SCD-2 y Auditoría SINADEF
-- Dataset sugerido: sinadef_vigilancia (región US o southamerica-west1)
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS `sinadef_vigilancia`
OPTIONS (
  description = 'Vigilancia diaria, auditoría forense y exceso de mortalidad SINADEF-MINSA con Tipología de Distritos PCM (RVM 001-2025-PCM/DVGT).'
);

-- 1. Snapshots crudos diarios (inmutables, particionados por fecha de descarga)
CREATE TABLE IF NOT EXISTS `sinadef_vigilancia.raw_sinadef_snapshots` (
  snapshot_date            DATE NOT NULL,
  ingested_at              TIMESTAMP NOT NULL,
  source_filename          STRING,
  sinadef_n                INT64 NOT NULL,
  dep_fallecimiento        STRING,
  prov_fallecimiento       STRING,
  dist_fallecimiento       STRING,
  tipo_cdef                STRING,
  tipo_seguro              STRING,
  sexo                     STRING,
  edad_raw                 STRING,
  tiempo_edad              STRING,
  estado_civil             STRING,
  nivel_instruccion        STRING,
  etnia                    STRING,
  ocupacion                STRING,
  cod_ubigeo_domicilio_raw STRING,
  ubigeo_reniec            STRING,
  pais_domicilio           STRING,
  departamento_domicilio   STRING,
  provincia_domicilio      STRING,
  distrito_domicilio       STRING,
  fecha_defuncion          DATE,
  anio                     INT64,
  mes                      INT64,
  tipo_lugar               STRING,
  institucion              STRING,
  muerte_violenta          STRING,
  necropsia                STRING,
  causa_a                  STRING,
  causa_a_cie10            STRING,
  causa_b                  STRING,
  causa_b_cie10            STRING,
  causa_c                  STRING,
  causa_c_cie10            STRING,
  causa_d                  STRING,
  causa_d_cie10            STRING,
  causa_e                  STRING,
  causa_e_cie10            STRING,
  causa_f                  STRING,
  causa_f_cie10            STRING,
  record_fingerprint       STRING NOT NULL
)
PARTITION BY snapshot_date
CLUSTER BY fecha_defuncion, ubigeo_reniec, sinadef_n
OPTIONS (
  description = 'Cortes diarios crudos de SINADEF descargados de datosabiertos.gob.pe. Cada partición preserva la foto exacta del día.'
);

-- 2. Dimensión oficial de distritos: Tipología PCM (RVM 001-2025-PCM/DVGT) + Puente RENIEC <-> INEI
CREATE TABLE IF NOT EXISTS `sinadef_vigilancia.dim_distrito_pcm` (
  ubigeo_inei        STRING NOT NULL,
  ubigeo_reniec      STRING,
  departamento       STRING,
  provincia          STRING,
  distrito           STRING,
  tipologia_pcm      STRING NOT NULL,  -- A0, A1, A2, A3.1, A3.2, AB, B1, B2, B3
  categoria_pcm      STRING NOT NULL,  -- A, AB, B
  tipologia_desc     STRING,
  tipologia_orden    INT64,
  macroregion_inei   STRING,
  macroregion_minsa  STRING,
  superficie_km2     FLOAT64,
  pob_densidad_2020  FLOAT64,
  altitude_m         FLOAT64,
  latitude           FLOAT64,
  longitude          FLOAT64,
  idh_2019           FLOAT64,
  pct_pobreza_total  FLOAT64,
  fuente_norma       STRING
)
CLUSTER BY tipologia_pcm, ubigeo_reniec, ubigeo_inei;

-- 3. Tabla Maestra Consolidada (Golden Record con trazabilidad de rezago, desapariciones y mutaciones)
-- Llave estable: entity_key = SHA256(fecha|sexo|edad|ubigeo_dom|lugar_fall) + '#' + occurrence_rank
-- (inmune a renumeraciones de la columna secuencial N cuando REUNIS inserta registros historicos)
CREATE TABLE IF NOT EXISTS `sinadef_vigilancia.sinadef_consolidado` (
  entity_key              STRING NOT NULL,
  sinadef_n               INT64 NOT NULL,   -- Ultimo N secuencial observado (puede desplazarse entre cortes)
  record_fingerprint      STRING NOT NULL,
  -- Ciclo de vida del registro
  first_seen_date         DATE NOT NULL,
  last_seen_date          DATE NOT NULL,
  disappeared_date        DATE,
  record_status           STRING NOT NULL,  -- ACTIVE | DISAPPEARED | REAPPEARED
  reappeared_count        INT64 NOT NULL,
  mutation_count          INT64 NOT NULL,
  last_mutated_date       DATE,
  reporting_delay_days    INT64,            -- DATE_DIFF(first_seen_date, fecha_defuncion, DAY)
  -- Atributos clínicos y demográficos vigentes (última versión observada)
  fecha_defuncion         DATE,
  anio                    INT64,
  mes                     INT64,
  iso_year                INT64,
  iso_week                INT64,
  sexo                    STRING,
  edad_anios              FLOAT64,
  grupo_edad              STRING,
  tipo_cdef               STRING,
  etnia                   STRING,
  ocupacion               STRING,
  dep_fallecimiento       STRING,
  prov_fallecimiento      STRING,
  dist_fallecimiento      STRING,
  tipo_seguro             STRING,
  estado_civil            STRING,
  nivel_instruccion       STRING,
  tipo_lugar              STRING,
  institucion             STRING,
  muerte_violenta         STRING,
  necropsia               STRING,
  causa_a                 STRING,
  causa_a_cie10           STRING,
  causa_b_cie10           STRING,
  causa_c_cie10           STRING,
  -- Geografía enriquecida con puente RENIEC -> INEI -> Tipología PCM
  pais_domicilio          STRING,
  ubigeo_reniec           STRING,
  ubigeo_inei             STRING,
  ubigeo_match_method     STRING,           -- EXACT_RENIEC | NAME_FALLBACK | FOREIGN | UNMAPPED
  departamento_inei       STRING,
  provincia_inei          STRING,
  distrito_inei           STRING,
  tipologia_pcm           STRING,
  categoria_pcm           STRING,
  macroregion_minsa       STRING
)
PARTITION BY DATE_TRUNC(fecha_defuncion, MONTH)
CLUSTER BY record_status, tipologia_pcm, departamento_inei, entity_key
OPTIONS (
  description = 'Tabla consolidada SCD-2 de fallecidos SINADEF con llave inmutable entity_key (inmune a desplazamientos de N).'
);

-- 4. Bitácora inmutable de eventos por registro (nuevos con rezago, desaparecidos, reaparecidos, mutados)
CREATE TABLE IF NOT EXISTS `sinadef_vigilancia.sinadef_record_events` (
  event_date            DATE NOT NULL,
  entity_key            STRING NOT NULL,
  sinadef_n             INT64 NOT NULL,
  event_type            STRING NOT NULL,  -- NEW | DISAPPEARED | REAPPEARED | MUTATED
  fecha_defuncion       DATE,
  reporting_delay_days  INT64,
  departamento_inei     STRING,
  tipologia_pcm         STRING,
  old_fingerprint       STRING,
  new_fingerprint       STRING,
  details               STRING
)
PARTITION BY event_date
CLUSTER BY event_type, departamento_inei;

-- 5. Bitácora diaria de auditoría de ingesta
CREATE TABLE IF NOT EXISTS `sinadef_vigilancia.sinadef_daily_audit_log` (
  snapshot_date               DATE NOT NULL,
  executed_at                 TIMESTAMP NOT NULL,
  source_filename             STRING,
  raw_row_count               INT64,
  distinct_n_count            INT64,
  new_records                 INT64,
  disappeared_records         INT64,
  reappeared_records          INT64,
  mutated_records             INT64,
  max_fecha_defuncion         DATE,
  publication_lag_days        INT64,
  median_new_delay_days       FLOAT64,
  pct_ubigeo_matched_peru     FLOAT64,
  pct_cie10_a_valid           FLOAT64
)
PARTITION BY snapshot_date;
