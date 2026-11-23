"""Fichiers bruts EEA → data lake Parquet propre (contrat B), avec DuckDB.

Pourquoi DuckDB et pas pandas : on parle de centaines de millions de lignes. DuckDB lit les Parquet
directement sur disque, en parallèle, sans tout charger en RAM, et déborde sur disque (temp_directory)
au lieu de planter quand la mémoire (config.DUCKDB_MEMORY_LIMIT) est pleine.

Usage :
    python -m airwatch.processing.eea_lake                       # tous les pays téléchargés
    python -m airwatch.processing.eea_lake --countries FR --since 2026-10-01

Sorties :
    data/clean/sampling_points.parquet   point de mesure EEA → station, polluant, fuseau horaire
    data/clean/stations.parquet          une ligne par station (id, nom, ville, pays, lat, lon, type…)
    data/clean/readings/pollutant=pm25/year=2024/month=3/country=FR/data_0.parquet
        (un fichier par polluant, mois et pays, trié par heure : la carte ne lit que le mois affiché,
        et la mise à jour horaire ne réécrit que les derniers mois)
        colonnes : station_id, ts (UTC, début de l'heure), value (µg/m³), quality, flag, n_points, verified
        (pollutant, year, month, country sont dans le chemin : DuckDB/pandas/Spark les relisent comme colonnes)

Règles de transformation (à reprendre dans le rapport, questions 6–7) :
- seules les moyennes horaires (AggType = hour) sont gardées ;
- Validity <= 0 (invalide, maintenance, calibration) → ligne retirée ;
- les horaires EEA sont dans le fuseau déclaré par chaque réseau (UTC, UTC+01, UTC+02…, sans heure
  d'été) → converties en UTC grâce aux métadonnées ;
- une même heure peut venir de E1a (validé) et E2a (provisoire) → on garde E1a ;
- plusieurs appareils d'une même station mesurant le même polluant → moyenne (n_points = nb d'appareils) ;
- puis les règles de nettoyage de processing/clean.py (négatifs, capteurs bloqués, pics isolés,
  PM2.5 > PM10…) → colonnes quality (ok / suspect) et flag (la raison).
"""
from __future__ import annotations

import argparse
import logging
import shutil
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

from airwatch import config
from airwatch.ingest.eea_client import EEA_RAW_DIR, METADATA_CSV
from airwatch.processing import clean

log = logging.getLogger(__name__)

SAMPLING_POINTS = config.CLEAN_DIR / "sampling_points.parquet"
STATIONS = config.CLEAN_DIR / "stations.parquet"
READINGS_DIR = config.CLEAN_DIR / "readings"
READINGS_GLOB = (READINGS_DIR / "**" / "*.parquet").as_posix()


def connect() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    tmp = config.DATA_DIR / ".duckdb_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET memory_limit = '{config.DUCKDB_MEMORY_LIMIT}'")
    con.execute(f"SET temp_directory = '{tmp.as_posix()}'")
    con.execute("SET TimeZone = 'UTC'")
    con.execute("SET enable_progress_bar = false")
    return con


def _pollutant_case(column: str) -> str:
    """SQL : notation ou code EEA → nos codes (pm25, pm10)."""
    whens = " ".join(f"WHEN {column} IN ('{n}', '{c}') THEN '{p}'" for p, (n, c) in config.EEA_POLLUTANTS.items())
    return f"CASE {whens} END"


def build_stations(con: duckdb.DuckDBPyConnection | None = None) -> None:
    """Métadonnées EEA → sampling_points.parquet et stations.parquet."""
    con = con or connect()
    config.CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    notations = ", ".join(f"'{n}'" for n, _ in config.EEA_POLLUTANTS.values())
    con.execute(f"""
        CREATE OR REPLACE TEMP VIEW meta AS
        SELECT "Sampling Point Id" AS spo_id,
               'eea:' || "Air Quality Station EoI Code" AS station_id,
               {_pollutant_case('"Air Pollutant"')} AS pollutant,
               coalesce(TRY_CAST("Year" AS INT), 0) AS year,   -- parfois vide dans le fichier EEA
               upper(trim("Timezone")) AS tz,
               "Air Quality Station EoI Code" AS eoi,
               nullif(trim("Air Quality Station Name", '" '), '') AS name,
               nullif(trim("Municipality", '" '), '') AS city,
               TRY_CAST("Latitude" AS DOUBLE) AS lat,
               TRY_CAST("Longitude" AS DOUBLE) AS lon,
               TRY_CAST("Altitude" AS DOUBLE) AS altitude,
               "Air Quality Station Area" AS area,
               "Air Quality Station Type" AS station_type
        FROM read_csv('{METADATA_CSV.as_posix()}', all_varchar = true, header = true)
        WHERE "Air Pollutant" IN ({notations})
    """)
    # Fuseau : celui de l'année la plus récente, le plus fréquent si plusieurs lignes se contredisent
    con.execute(f"""
        COPY (
            WITH last AS (
                SELECT * FROM meta QUALIFY year = max(year) OVER (PARTITION BY spo_id)
            )
            SELECT spo_id, any_value(station_id) AS station_id, any_value(pollutant) AS pollutant,
                   coalesce(
                       mode(CASE WHEN tz = 'UTC' THEN 0
                                 ELSE TRY_CAST(regexp_extract(tz, 'UTC([+-]\\d{{1,2}})', 1) AS INT) END),
                       1) AS tz_offset_h
            FROM last GROUP BY spo_id
        ) TO '{SAMPLING_POINTS.as_posix()}' (FORMAT parquet)
    """)
    con.execute(f"""
        COPY (
            SELECT station_id AS id,
                   arg_max(name, year) AS name,
                   arg_max(city, CASE WHEN city IS NULL THEN -1 ELSE year END) AS city,
                   left(any_value(eoi), 2) AS country,
                   arg_max(lat, year) AS lat, arg_max(lon, year) AS lon,
                   arg_max(altitude, year) AS altitude,
                   arg_max(area, year) AS area, arg_max(station_type, year) AS station_type,
                   'eea' AS source,
                   list(DISTINCT pollutant ORDER BY pollutant) AS pollutants
            FROM meta
            WHERE lat IS NOT NULL AND lon IS NOT NULL
            GROUP BY station_id
            ORDER BY id
        ) TO '{STATIONS.as_posix()}' (FORMAT parquet)
    """)
    n_spo = con.execute(f"SELECT count(*) FROM '{SAMPLING_POINTS.as_posix()}'").fetchone()[0]
    n_st = con.execute(f"SELECT count(*) FROM '{STATIONS.as_posix()}'").fetchone()[0]
    log.info("métadonnées : %d points de mesure, %d stations", n_spo, n_st)


def _raw_globs(country: str) -> list[str]:
    globs = []
    for ds in config.EEA_DATASETS.values():
        folder = EEA_RAW_DIR / ds / country
        if folder.is_dir() and any(folder.glob("*.parquet")):
            globs.append((folder / "*.parquet").as_posix())
    return globs


def readings_sql(globs: list[str], window: tuple[date, date] | None = None) -> str:
    """Requête : fichiers bruts → mesures horaires par station, en UTC, sans doublon (avant nettoyage).
    window = (premier jour, lendemain du dernier jour) : on lit 2 jours de plus de chaque côté pour que
    les règles de nettoyage qui regardent les heures voisines aient leur contexte."""
    files = "[" + ", ".join(f"'{g}'" for g in globs) + "]"
    codes = ", ".join(str(c) for _, c in config.EEA_POLLUTANTS.values())
    window_filter = ""
    if window:
        lo, hi = window[0] - timedelta(days=2), window[1] + timedelta(days=2)
        window_filter = f"AND Start >= TIMESTAMP '{lo}' AND Start < TIMESTAMP '{hi}'"
    return f"""
        WITH raw AS (
            SELECT split_part(Samplingpoint, '/', 2) AS spo_id,
                   {_pollutant_case('CAST(Pollutant AS VARCHAR)')} AS pollutant,
                   Start, CAST(Value AS DOUBLE) AS value, ResultTime,
                   CASE WHEN filename LIKE '%/e1a/%' THEN 3
                        WHEN filename LIKE '%/airbase/%' THEN 2 ELSE 1 END AS prio
            FROM read_parquet({files}, union_by_name = true, filename = true)
            WHERE AggType = 'hour' AND Validity > 0 AND Value IS NOT NULL
              AND Pollutant IN ({codes}) AND coalesce(Unit, 'ug.m-3') = 'ug.m-3'
              {window_filter}
        ),
        dedup AS (   -- même point de mesure, même heure dans 2 jeux : on garde le plus fiable
            SELECT * FROM raw
            QUALIFY row_number() OVER (PARTITION BY spo_id, Start
                                       ORDER BY prio DESC, ResultTime DESC NULLS LAST) = 1
        ),
        utc AS (
            SELECT sp.station_id, d.pollutant,
                   CAST(date_trunc('hour', d.Start - to_hours(sp.tz_offset_h)) AS TIMESTAMPTZ) AS ts,
                   d.value, d.prio
            FROM dedup d JOIN '{SAMPLING_POINTS.as_posix()}' sp USING (spo_id)
        )
        SELECT station_id, pollutant, ts,
               avg(value) AS value,
               CAST(count(*) AS SMALLINT) AS n_points,
               bool_and(prio >= 2) AS verified
        FROM utc
        GROUP BY ALL
    """


def available_countries() -> list[str]:
    """Pays dont on a déjà téléchargé des fichiers bruts."""
    return sorted({p.name for ds in config.EEA_DATASETS.values()
                   for p in (EEA_RAW_DIR / ds).glob("*") if p.is_dir() and any(p.glob("*.parquet"))})


def months_since(since: date) -> list[tuple[int, int]]:
    """Liste des (année, mois) de `since` jusqu'au mois en cours."""
    out, y, m = [], since.year, since.month
    today = datetime.now().date()
    while (y, m) <= (today.year, today.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def build_readings(countries: list[str] | None = None, months: list[tuple[int, int]] | None = None) -> int:
    """(Re)construit le data lake pour ces pays (tout l'historique, ou seulement ces mois). Renvoie nb lignes."""
    con = connect()
    if not SAMPLING_POINTS.exists():
        build_stations(con)
    countries = countries or available_countries()
    # Ancien rangement (par année, sans mois) : incompatible avec le nouveau, on le retire partout
    old = sorted({p.name.split("=")[1] for p in READINGS_DIR.glob("pollutant=*/year=*/country=*")})
    if old:
        log.warning("ancien format du data lake retiré pour %s (relancer eea_lake pour ces pays si besoin)",
                    ", ".join(old))
        for p in READINGS_DIR.glob("pollutant=*/year=*/country=*"):
            shutil.rmtree(p)
    window, month_filter = None, ""
    if months:
        y, m = max(months)
        window = (date(*min(months), 1), date(y + 1, 1, 1) if m == 12 else date(y, m + 1, 1))
        month_filter = ("WHERE (year(ts) * 100 + month(ts)) IN ("
                        + ", ".join(str(y * 100 + m) for y, m in months) + ")")
    total = 0
    for country in countries:
        globs = _raw_globs(country)
        if not globs:
            log.info("%s : aucun fichier brut, ignoré", country)
            continue
        t0 = time.time()
        tmp = config.DATA_DIR / ".tmp_lake" / country
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        con.execute(f"""
            COPY (SELECT *, year(ts) AS year, month(ts) AS month
                  FROM ({clean.flags_sql(readings_sql(globs, window))}) {month_filter}
                  ORDER BY ts, station_id)
            TO '{tmp.as_posix()}' (FORMAT parquet, COMPRESSION zstd, PARTITION_BY (pollutant, year, month))
        """)
        n = _swap_partitions(con, tmp, country, months)
        total += n
        log.info("%s : %d mesures horaires écrites (%.0f s)", country, n, time.time() - t0)
    shutil.rmtree(config.DATA_DIR / ".tmp_lake", ignore_errors=True)
    return total


def _swap_partitions(con: duckdb.DuckDBPyConnection, tmp: Path, country: str,
                     months: list[tuple[int, int]] | None) -> int:
    """Remplace les dossiers du pays dans le lake par ceux qu'on vient de calculer."""
    for old in READINGS_DIR.glob(f"pollutant=*/year=*/country={country}"):   # ancien format (par année)
        shutil.rmtree(old)
    for old in READINGS_DIR.glob(f"pollutant=*/year=*/month=*/country={country}"):
        ym = (int(old.parent.parent.name.split("=")[1]), int(old.parent.name.split("=")[1]))
        if months is None or ym in months:
            shutil.rmtree(old)
    n = 0
    for part in tmp.glob("pollutant=*/year=*/month=*"):
        dest = READINGS_DIR / part.parent.parent.name / part.parent.name / part.name / f"country={country}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(part), str(dest))
        n += con.execute(f"SELECT count(*) FROM '{(dest / '*.parquet').as_posix()}'").fetchone()[0]
    return n


def main() -> None:
    p = argparse.ArgumentParser(description="Fichiers bruts EEA → data lake Parquet (contrat B)")
    p.add_argument("--countries", help="ex. FR,DE (défaut : tous les pays téléchargés)")
    p.add_argument("--since", type=date.fromisoformat, help="ex. 2026-10-01 : ne refait que les mois depuis")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    build_stations()
    build_readings(a.countries.split(",") if a.countries else None, months_since(a.since) if a.since else None)


if __name__ == "__main__":
    main()
