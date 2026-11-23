"""Variables du modèle, calculées avec DuckDB sur la grille horaire (voir preprocess.py).

Un exemple d'entraînement = (station, heure d'émission t, horizon h) → cible : valeur à t+h.
Toutes les variables n'utilisent que des données ≤ t (pas de fuite du futur), sauf le calendrier
de l'heure visée (connu à l'avance).

Variables, à l'heure t :
- la station : valeurs à t, t-1, t-2, t-3, t-6, t-12, t-24 ; moyennes 3 h / 6 h / 24 h / 7 j ;
  écart-type, min, max sur 24 h ; nb d'heures disponibles sur 24 h ;
- l'autre polluant (PM10 pour prévoir PM2.5 et inversement) : valeur à t, moyenne 24 h ;
- les 5 stations voisines : moyenne à t et t-3, moyenne 24 h (épisodes régionaux) ;
- tout le pays : moyenne à t et t-3, moyenne 24 h (épisodes nationaux, ex. poussières du Sahara) ;
- l'heure visée : même heure la veille (t+h-24), l'avant-veille (t+h-48), la semaine d'avant (t+h-168) ;
- calendrier de l'heure visée (heure locale, jour de semaine, mois) ; horizon h ;
  (le mois plutôt que le jour de l'année : avec le jour exact + la moyenne nationale, le modèle
  « reconnaît » une date précise du passé et apprend par cœur ce qui s'est passé ensuite → surapprentissage)
- la station elle-même : type (trafic / fond / industriel), zone, altitude, lat/lon, niveau moyen.
"""
from __future__ import annotations

from datetime import datetime

import duckdb

OTHER = {"pm25": "pm10", "pm10": "pm25"}

FEATURES = [
    "h",
    "y0", "y1", "y2", "y3", "y6", "y12", "y24",
    "m3", "m6", "m24", "m168", "s24", "min24", "max24", "n24",
    "o0", "om24",
    "nb0", "nb3", "nbm24",
    "nat0", "nat3", "natm24",
    "yd24", "yd48", "yd168",
    "hour_local", "dow", "month", "weekend",
    "type_code", "area_code", "altitude", "lat", "lon", "smean",
]
CATEGORICAL = ["type_code", "area_code"]
LABELS = {  # noms lisibles pour les graphiques du rapport
    "h": "horizon (h)", "y0": "valeur à t", "y1": "valeur à t-1", "y2": "valeur à t-2", "y3": "valeur à t-3",
    "y6": "valeur à t-6", "y12": "valeur à t-12", "y24": "valeur à t-24", "m3": "moyenne 3 h",
    "m6": "moyenne 6 h", "m24": "moyenne 24 h", "m168": "moyenne 7 jours", "s24": "écart-type 24 h",
    "min24": "min 24 h", "max24": "max 24 h", "n24": "heures dispo. sur 24 h", "o0": "autre polluant à t",
    "om24": "autre polluant, moy. 24 h", "nb0": "voisins à t", "nb3": "voisins à t-3",
    "nbm24": "voisins, moy. 24 h", "nat0": "moyenne nationale à t", "nat3": "moyenne nationale à t-3",
    "natm24": "moyenne nationale 24 h", "yd24": "même heure la veille", "yd48": "même heure avant-veille",
    "yd168": "même heure, sem. précédente", "hour_local": "heure locale visée", "dow": "jour de la semaine",
    "month": "mois", "weekend": "week-end", "type_code": "type de station", "area_code": "zone (urbain…)",
    "altitude": "altitude", "lat": "latitude", "lon": "longitude", "smean": "niveau moyen de la station",
}


def _win(fn: str, col: str, hours: int) -> str:
    return (f"CAST({fn}({col}) OVER (PARTITION BY station_id ORDER BY ts "
            f"ROWS BETWEEN {hours - 1} PRECEDING AND CURRENT ROW) AS FLOAT)")


def build_origin_features(con: duckdb.DuckDBPyConnection, pollutant: str, grid: str = "grid",
                          table: str = "feat") -> None:
    """Table `table` : une ligne par (station, heure t) avec les variables qui ne dépendent pas de h."""
    p, o = pollutant, OTHER[pollutant]
    lags = ", ".join(f"CAST(lag(y, {k}) OVER w AS FLOAT) AS y{k}" for k in (1, 2, 3, 6, 12, 24))
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        WITH nat AS (SELECT country, ts, avg({p}) AS nat0 FROM {grid} GROUP BY ALL),  -- moyenne du pays
        nb AS (
            SELECT n.station_id, g.ts, avg(g.{p}) AS nb0
            FROM neighbours n JOIN {grid} g ON g.station_id = n.nb_id GROUP BY ALL
        ),
        base AS (
            SELECT g.station_id, g.country, g.ts, g.{p} AS y, g.{o} AS o, nat.nat0, nb.nb0
            FROM {grid} g LEFT JOIN nat USING (country, ts) LEFT JOIN nb USING (station_id, ts)
        )
        SELECT station_id, country, ts,
               CAST(y AS FLOAT) AS y0, {lags},
               {_win('avg', 'y', 3)} AS m3, {_win('avg', 'y', 6)} AS m6,
               {_win('avg', 'y', 24)} AS m24, {_win('avg', 'y', 168)} AS m168,
               {_win('stddev_samp', 'y', 24)} AS s24,
               {_win('min', 'y', 24)} AS min24, {_win('max', 'y', 24)} AS max24,
               {_win('count', 'y', 24)} AS n24,
               CAST(o AS FLOAT) AS o0, {_win('avg', 'o', 24)} AS om24,
               CAST(nb0 AS FLOAT) AS nb0, CAST(lag(nb0, 3) OVER w AS FLOAT) AS nb3,
               {_win('avg', 'nb0', 24)} AS nbm24,
               CAST(nat0 AS FLOAT) AS nat0, CAST(lag(nat0, 3) OVER w AS FLOAT) AS nat3,
               {_win('avg', 'nat0', 24)} AS natm24
        FROM base
        WINDOW w AS (PARTITION BY station_id ORDER BY ts)
    """)


def pairs_sql(pollutant: str, t_from: datetime, t_to: datetime, mode: str = "random",
              frac: float = 1.0, origin_hours: tuple[int, ...] | None = None, with_target: bool = True,
              grid: str = "grid", feat: str = "feat", country: str | None = None) -> str:
    """Requête des exemples (station, t, h).

    mode='random' : un horizon tiré au hasard par heure t (entraînement : diversité sans ×24 lignes)
    mode='all'    : les 24 horizons pour chaque t (évaluation, prévision)
    frac          : fraction des heures t gardées (tirage déterministe → reproductible)
    """
    p = pollutant
    if mode == "random":
        horizons = "SELECT f.*, CAST(1 + hash(f.station_id, f.ts) % 24 AS INT) AS h FROM f"
    else:
        horizons = "SELECT f.*, CAST(h.range AS INT) AS h FROM f, range(1, 25) h"
    where = [f"ts >= TIMESTAMPTZ '{t_from.isoformat()}'", f"ts < TIMESTAMPTZ '{t_to.isoformat()}'",
             "n24 >= 6"]
    if frac < 1:
        where.append(f"hash(station_id, ts, 'sample') % 100000 < {int(frac * 100000)}")
    if origin_hours:
        where.append(f"hour(ts) IN ({', '.join(map(str, origin_hours))})")
    if country:
        where.append(f"country = '{country}'")
    target_join = (f"JOIN {grid} gt ON gt.station_id = x.station_id AND gt.ts = x.target_ts AND gt.{p} IS NOT NULL"
                   if with_target else
                   f"LEFT JOIN {grid} gt ON gt.station_id = x.station_id AND gt.ts = x.target_ts")
    lag_join = "\n".join(
        f"LEFT JOIN {grid} g{k} ON g{k}.station_id = x.station_id AND g{k}.ts = x.target_ts - INTERVAL {k} HOUR"
        for k in (24, 48, 168))
    return f"""
        WITH f AS (SELECT * FROM {feat} WHERE {' AND '.join(where)}),
        x AS (SELECT *, ts + to_hours(h) AS target_ts FROM ({horizons})),
        s AS (SELECT * FROM stations_ml LEFT JOIN station_mean USING (station_id))
        SELECT x.station_id, x.ts, x.target_ts, gt.{p} AS y,
               x.* EXCLUDE (station_id, ts, target_ts, country),
               CAST(g24.{p} AS FLOAT) AS yd24, CAST(g48.{p} AS FLOAT) AS yd48,
               CAST(g168.{p} AS FLOAT) AS yd168,
               hour(timezone(s.tz, x.target_ts)) AS hour_local,
               isodow(timezone(s.tz, x.target_ts)) AS dow,
               CAST(isodow(timezone(s.tz, x.target_ts)) >= 6 AS INT) AS weekend,
               month(x.target_ts) AS month,
               s.country, s.type_code, s.area_code, CAST(s.altitude AS FLOAT) AS altitude,
               CAST(s.lat AS FLOAT) AS lat, CAST(s.lon AS FLOAT) AS lon, CAST(s.smean AS FLOAT) AS smean
        FROM x
        {target_join}
        {lag_join}
        JOIN s ON s.station_id = x.station_id
    """


def ensure_station_mean(con: duckdb.DuckDBPyConnection, pollutant: str, until: datetime | None = None,
                        values: dict[str, float] | None = None, grid: str = "grid") -> dict[str, float]:
    """Niveau moyen de chaque station (calculé sur la période d'entraînement seulement)."""
    if values is None:
        rows = con.execute(f"""SELECT station_id, avg({pollutant}) FROM {grid}
                               WHERE ts < TIMESTAMPTZ '{until.isoformat()}' GROUP BY 1""").fetchall()
        values = {s: float(m) for s, m in rows if m is not None}
    con.execute("CREATE OR REPLACE TEMP TABLE station_mean (station_id VARCHAR, smean DOUBLE)")
    if values:
        con.executemany("INSERT INTO station_mean VALUES (?, ?)", list(values.items()))
    return values
