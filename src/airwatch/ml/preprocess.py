"""Prétraitement pour le ML : data lake nettoyé (contrat B) → grille horaire régulière.

Le nettoyage lui-même (négatifs, capteurs bloqués, pics isolés, PM2.5 > PM10…) est fait une fois pour
toutes dans le data lake par processing/clean.py ; ici on ne garde que les mesures quality = 'ok'.

Pourquoi une grille régulière : sur une série où chaque heure a sa ligne (même vide), « la valeur
il y a k heures » = LAG(k) — simple, rapide et sans erreur de décalage quand il manque des heures.

1. PM2.5 et PM10 côte à côte sur la même ligne (l'un aide à prévoir l'autre) ;
2. une ligne par station et par heure entre sa première et sa dernière mesure, trous = NULL ;
3. voisins : les K stations les plus proches (à vol d'oiseau, frontières comprises) → épisodes régionaux ;
4. fuseau horaire de chaque pays (pour l'heure locale : trafic, chauffage suivent l'heure locale).
"""
from __future__ import annotations

import logging
from datetime import datetime

import duckdb

from airwatch import config
from airwatch.processing.eea_lake import READINGS_GLOB, STATIONS

log = logging.getLogger(__name__)

N_NEIGHBOURS = 5
TIMEZONES = {  # pays EEA → fuseau IANA (heure locale réelle, avec heure d'été)
    "AD": "Europe/Andorra", "AL": "Europe/Tirane", "AT": "Europe/Vienna", "BA": "Europe/Sarajevo",
    "BE": "Europe/Brussels", "BG": "Europe/Sofia", "CH": "Europe/Zurich", "CY": "Asia/Nicosia",
    "CZ": "Europe/Prague", "DE": "Europe/Berlin", "DK": "Europe/Copenhagen", "EE": "Europe/Tallinn",
    "ES": "Europe/Madrid", "FI": "Europe/Helsinki", "FR": "Europe/Paris", "GB": "Europe/London",
    "GR": "Europe/Athens", "HR": "Europe/Zagreb", "HU": "Europe/Budapest", "IE": "Europe/Dublin",
    "IS": "Atlantic/Reykjavik", "IT": "Europe/Rome", "LI": "Europe/Vaduz", "LT": "Europe/Vilnius",
    "LU": "Europe/Luxembourg", "LV": "Europe/Riga", "ME": "Europe/Podgorica", "MK": "Europe/Skopje",
    "MT": "Europe/Malta", "NL": "Europe/Amsterdam", "NO": "Europe/Oslo", "PL": "Europe/Warsaw",
    "PT": "Europe/Lisbon", "RO": "Europe/Bucharest", "RS": "Europe/Belgrade", "SE": "Europe/Stockholm",
    "SI": "Europe/Ljubljana", "SK": "Europe/Bratislava", "TR": "Europe/Istanbul", "XK": "Europe/Belgrade",
}


def connect(memory_limit: str = "12GB") -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    tmp = config.DATA_DIR / ".duckdb_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET memory_limit = '{memory_limit}'")
    con.execute(f"SET temp_directory = '{tmp.as_posix()}'")
    con.execute("SET TimeZone = 'UTC'")
    con.execute("SET enable_progress_bar = false")
    con.execute("SET preserve_insertion_order = false")
    return con


def build_grid(con: duckdb.DuckDBPyConnection, countries: list[str], start: datetime, end: datetime,
               table: str = "grid", extend_to_last: bool = False, only_stations: str | None = None) -> int:
    """Crée la table `table` (station_id, country, ts, pm25, pm10) pour des pays et une période.

    extend_to_last : prolonge chaque station jusqu'à la dernière heure connue de son pays (prévision en
    temps réel : une station qui publie avec 1–2 h de retard est quand même prévue, à partir de ses
    dernières valeurs).
    only_stations : nom d'une table (colonne id) pour ne garder que certaines stations (calcul par pays)."""
    in_list = ", ".join(f"'{c.upper()}'" for c in countries)
    station_filter = f"AND station_id IN (SELECT id FROM {only_stations})" if only_stations else ""
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table}_obs AS
        SELECT station_id, any_value(country) AS country, ts,
               CAST(max(value) FILTER (WHERE pollutant = 'pm25') AS FLOAT) AS pm25,
               CAST(max(value) FILTER (WHERE pollutant = 'pm10') AS FLOAT) AS pm10
        FROM read_parquet('{READINGS_GLOB}', hive_partitioning = true)
        WHERE country IN ({in_list}) AND pollutant IN ('pm25', 'pm10') AND quality = 'ok' {station_filter}
          AND year BETWEEN {start.year} AND {end.year}
          AND ts >= TIMESTAMPTZ '{start.isoformat()}' AND ts < TIMESTAMPTZ '{end.isoformat()}'
        GROUP BY station_id, ts
    """)
    last = ("(SELECT max(ts) FROM " + table + "_obs o WHERE o.country = b0.country)"
            if extend_to_last else "b0.t1")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        WITH b0 AS (SELECT station_id, any_value(country) AS country, min(ts) AS t0, max(ts) AS t1
                    FROM {table}_obs GROUP BY station_id),
        b AS (SELECT station_id, country, t0, {last} AS t1 FROM b0),
        g AS (SELECT station_id, country, unnest(generate_series(t0, t1, INTERVAL 1 HOUR)) AS ts FROM b)
        SELECT g.station_id, g.country, g.ts, o.pm25, o.pm10
        FROM g LEFT JOIN {table}_obs o USING (station_id, ts)
        ORDER BY station_id, ts
    """)
    con.execute(f"DROP TABLE {table}_obs")
    for country, st, n, n25, n10 in con.execute(f"""
            SELECT country, count(DISTINCT station_id), count(*), count(pm25), count(pm10)
            FROM {table} GROUP BY 1 ORDER BY 1""").fetchall():
        log.info("grille %s : %d stations, %d heures-station (pm25 %d, pm10 %d valeurs)", country, st, n, n25, n10)
    return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def build_stations(con: duckdb.DuckDBPyConnection, grid: str = "grid", k: int = N_NEIGHBOURS) -> None:
    """Tables `stations_ml` (variables fixes de chaque station) et `neighbours` (K plus proches)."""
    tz_case = " ".join(f"WHEN '{c}' THEN '{tz}'" for c, tz in TIMEZONES.items())
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE stations_ml AS
        SELECT id AS station_id, country, CASE country {tz_case} ELSE 'Europe/Brussels' END AS tz,
               lat, lon, coalesce(altitude, 0) AS altitude,
               CASE station_type WHEN 'traffic' THEN 1 WHEN 'industrial' THEN 2 ELSE 0 END AS type_code,
               CASE WHEN area LIKE 'urban%' THEN 2 WHEN area LIKE 'suburban%' THEN 1 ELSE 0 END AS area_code,
               station_type, area, name, city
        FROM '{STATIONS.as_posix()}'
        WHERE id IN (SELECT DISTINCT station_id FROM {grid})
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE neighbours AS
        WITH d AS (
            SELECT a.station_id, b.station_id AS nb_id,
                   2 * 6371 * asin(sqrt(pow(sin(radians(b.lat - a.lat) / 2), 2) + cos(radians(a.lat))
                        * cos(radians(b.lat)) * pow(sin(radians(b.lon - a.lon) / 2), 2))) AS km
            FROM stations_ml a, stations_ml b WHERE a.station_id <> b.station_id
        )
        SELECT * FROM d QUALIFY row_number() OVER (PARTITION BY station_id ORDER BY km) <= {k}
    """)
    km = con.execute("SELECT median(km), max(km) FROM neighbours").fetchone()
    log.info("voisins : %d par station (distance médiane %.0f km, max %.0f km)", k, km[0], km[1])
