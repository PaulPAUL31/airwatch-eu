-- Modèle ER du slide 5. Exécuté par : python -m airwatch.storage.db init  (relançable sans risque)
-- La base sert les données RÉCENTES à l'API (config.DB_HISTORY_DAYS) ; l'historique complet
-- vit dans le data lake Parquet (data/clean/readings), lu directement par DuckDB pour le ML.
CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS pollutant (
    code        TEXT PRIMARY KEY,          -- pm25, pm10, no2, o3…
    unit        TEXT NOT NULL,             -- µg/m³
    who_limit   REAL,                      -- moyenne annuelle, OMS 2021
    eu2030_limit REAL                      -- moyenne annuelle, directive UE 2024/2881
);
INSERT INTO pollutant VALUES
    ('pm25', 'µg/m³', 5, 10),
    ('pm10', 'µg/m³', 15, 20)
ON CONFLICT (code) DO NOTHING;

CREATE TABLE IF NOT EXISTS station (
    id           TEXT PRIMARY KEY,         -- 'eea:FR04014', 'openaq:12345'
    name         TEXT,
    city         TEXT,
    country      CHAR(2) NOT NULL,
    lat          DOUBLE PRECISION NOT NULL,
    lon          DOUBLE PRECISION NOT NULL,
    altitude     REAL,
    area         TEXT,                     -- urban / suburban / rural…
    station_type TEXT,                     -- traffic / background / industrial
    source       TEXT NOT NULL DEFAULT 'eea'
);
CREATE INDEX IF NOT EXISTS station_country_idx ON station (country);

CREATE TABLE IF NOT EXISTS reading (
    station_id TEXT NOT NULL REFERENCES station(id),
    pollutant  TEXT NOT NULL REFERENCES pollutant(code),
    ts         TIMESTAMPTZ NOT NULL,
    value      REAL NOT NULL,
    quality    TEXT NOT NULL DEFAULT 'ok',   -- ok / suspect (processing/clean.py)
    flag       TEXT,                         -- raison si suspect : bloque, pic_isole, pm25_sup_pm10…
    PRIMARY KEY (station_id, pollutant, ts)
);
SELECT create_hypertable('reading', 'ts', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);
ALTER TABLE reading ADD COLUMN IF NOT EXISTS flag TEXT;   -- bases créées avant l'ajout de la colonne

CREATE TABLE IF NOT EXISTS forecast (
    station_id    TEXT NOT NULL REFERENCES station(id),
    pollutant     TEXT NOT NULL REFERENCES pollutant(code),
    issued_at     TIMESTAMPTZ NOT NULL,
    target_ts     TIMESTAMPTZ NOT NULL,
    value         REAL NOT NULL,
    model_version TEXT NOT NULL,
    PRIMARY KEY (station_id, pollutant, issued_at, target_ts)
);
SELECT create_hypertable('forecast', 'target_ts', if_not_exists => TRUE);

-- Compression Timescale : les semaines de plus de 30 jours sont compressées (~10× moins de place).
-- Regrouper par station + polluant = une série compacte, rapide à relire pour un graphique.
DO $$
BEGIN
    IF NOT (SELECT compression_enabled FROM timescaledb_information.hypertables
            WHERE hypertable_name = 'reading') THEN
        ALTER TABLE reading SET (timescaledb.compress,
                                 timescaledb.compress_segmentby = 'station_id, pollutant',
                                 timescaledb.compress_orderby = 'ts DESC');
    END IF;
END $$;
SELECT add_compression_policy('reading', INTERVAL '30 days', if_not_exists => TRUE);

-- Table tampon pour les chargements massifs (COPY), sans journal = rapide
CREATE UNLOGGED TABLE IF NOT EXISTS reading_staging (LIKE reading INCLUDING DEFAULTS);
ALTER TABLE reading_staging ADD COLUMN IF NOT EXISTS flag TEXT;

-- Dernière mesure propre de chaque station (lue par GET /stations : la carte)
CREATE INDEX IF NOT EXISTS reading_station_ts_idx ON reading (station_id, pollutant, ts DESC);
CREATE INDEX IF NOT EXISTS forecast_issued_idx ON forecast (station_id, pollutant, issued_at DESC);
