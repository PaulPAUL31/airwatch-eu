"""Toutes les lectures / écritures en base. Les autres modules n'écrivent jamais de SQL."""
from __future__ import annotations

import io
from collections.abc import Iterable
from datetime import date, datetime

import pandas as pd
import psycopg
import pyarrow as pa
import pyarrow.csv as pacsv
from psycopg.rows import dict_row

from airwatch import config
from airwatch.storage.db import connect

STATION_COLUMNS = ["id", "name", "city", "country", "lat", "lon", "altitude", "area", "station_type", "source"]
READING_COLUMNS = ["station_id", "pollutant", "ts", "value", "quality", "flag"]
FORECAST_COLUMNS = ["station_id", "pollutant", "issued_at", "target_ts", "value", "model_version"]


# ======================= écritures =======================
def _copy_csv(cur: psycopg.Cursor, table: str, columns: list[str], batches: Iterable[pa.RecordBatch]) -> int:
    """COPY en CSV par paquets : des millions de lignes sans jamais tout avoir en mémoire."""
    n = 0
    opts = pacsv.WriteOptions(include_header=False)
    with cur.copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN (FORMAT csv)") as cp:
        for batch in batches:
            buf = io.BytesIO()
            pacsv.write_csv(batch, buf, opts)
            cp.write(buf.getvalue())
            n += batch.num_rows
    return n


def upsert_stations(stations: pd.DataFrame | pa.Table) -> int:
    table = stations if isinstance(stations, pa.Table) else pa.Table.from_pandas(stations, preserve_index=False)
    table = table.select(STATION_COLUMNS)
    cols = ", ".join(STATION_COLUMNS)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in STATION_COLUMNS if c != "id")
    with connect() as conn, conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE station_tmp (LIKE station) ON COMMIT DROP")
        n = _copy_csv(cur, "station_tmp", STATION_COLUMNS, table.to_batches(50_000))
        cur.execute(f"INSERT INTO station ({cols}) SELECT {cols} FROM station_tmp "
                    f"ON CONFLICT (id) DO UPDATE SET {updates}")
    return n


def insert_reading_batches(batches: Iterable[pa.RecordBatch]) -> int:
    """Insère des mesures propres (contrat B, ts au format texte UTC). Met à jour si la valeur ou la qualité
    a changé (ex. donnée provisoire E2a remplacée par la validée E1a). Renvoie le nb de lignes reçues."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE reading_staging")
        n = _copy_csv(cur, "reading_staging", READING_COLUMNS, batches)
        # La jointure sur station évite de casser la clé étrangère si une station n'a pas de coordonnées
        cur.execute("""
            INSERT INTO reading (station_id, pollutant, ts, value, quality, flag)
            SELECT s.station_id, s.pollutant, s.ts, s.value, s.quality, s.flag
            FROM reading_staging s JOIN station st ON st.id = s.station_id
            ON CONFLICT (station_id, pollutant, ts) DO UPDATE
                SET value = EXCLUDED.value, quality = EXCLUDED.quality, flag = EXCLUDED.flag
                WHERE reading.value IS DISTINCT FROM EXCLUDED.value
                   OR reading.quality IS DISTINCT FROM EXCLUDED.quality
                   OR reading.flag IS DISTINCT FROM EXCLUDED.flag
        """)
        cur.execute("TRUNCATE reading_staging")
    return n


def insert_readings(clean: pd.DataFrame) -> int:
    """Insère des mesures propres (contrat B) depuis un DataFrame. Renvoie le nombre reçues."""
    df = clean.assign(flag=clean.get("flag"))[READING_COLUMNS].copy()
    df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.strftime("%Y-%m-%d %H:%M:%S+00")
    return insert_reading_batches(pa.Table.from_pandas(df, preserve_index=False).to_batches(100_000))


def insert_forecasts(forecasts: pd.DataFrame) -> int:
    """Écrit des prévisions (contrat C). Une prévision déjà émise pour la même heure est remplacée."""
    df = forecasts[FORECAST_COLUMNS].copy()
    for c in ("issued_at", "target_ts"):
        df[c] = pd.to_datetime(df[c], utc=True).dt.strftime("%Y-%m-%d %H:%M:%S+00")
    table = pa.Table.from_pandas(df, preserve_index=False)
    cols = ", ".join(FORECAST_COLUMNS)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("CREATE TEMP TABLE forecast_tmp (LIKE forecast) ON COMMIT DROP")
        n = _copy_csv(cur, "forecast_tmp", FORECAST_COLUMNS, table.to_batches(50_000))
        cur.execute(f"""
            INSERT INTO forecast ({cols})
            SELECT {cols} FROM forecast_tmp f WHERE EXISTS (SELECT 1 FROM station s WHERE s.id = f.station_id)
            ON CONFLICT (station_id, pollutant, issued_at, target_ts) DO UPDATE
                SET value = EXCLUDED.value, model_version = EXCLUDED.model_version
        """)
    return n


def purge_old_forecasts(keep_days: int = 30) -> int:
    with connect() as conn:
        return conn.execute("DELETE FROM forecast WHERE issued_at < now() - make_interval(days => %s)",
                            (keep_days,)).rowcount


# ======================= lectures (API) =======================
def _rows(sql: str, params: tuple | dict = ()) -> list[dict]:
    with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(sql, params).fetchall()


def db_ok() -> bool:
    try:
        with connect() as conn:
            conn.execute("SELECT 1")
        return True
    except psycopg.Error:
        return False


def count_readings() -> int:
    with connect() as conn:
        return conn.execute("SELECT count(*) FROM reading").fetchone()[0]


def get_station(station_id: str) -> dict | None:
    rows = _rows("SELECT * FROM station WHERE id = %s", (station_id,))
    return rows[0] if rows else None


def get_latest_by_station(pollutant: str = "pm25", country: str | None = None,
                          max_age_hours: int = 48) -> list[dict]:
    """Pour la carte : chaque station avec sa dernière mesure propre, la moyenne des 24 h précédentes
    (pour l'indice EAQI) et le maximum prévu sur les 24 prochaines heures."""
    return _rows("""
        WITH recent AS (
            SELECT station_id, ts, value FROM reading
            WHERE pollutant = %(p)s AND quality = 'ok' AND ts > now() - make_interval(hours => %(age)s)
        ),
        last AS (SELECT DISTINCT ON (station_id) station_id, ts, value FROM recent ORDER BY station_id, ts DESC),
        m24 AS (
            SELECT r.station_id, avg(r.value) AS mean_24h
            FROM recent r JOIN last l USING (station_id) WHERE r.ts > l.ts - INTERVAL '24 hours' GROUP BY 1
        ),
        fc AS (
            SELECT DISTINCT ON (station_id) station_id, issued_at FROM forecast
            WHERE pollutant = %(p)s AND issued_at > now() - INTERVAL '2 days' ORDER BY station_id, issued_at DESC
        ),
        fmax AS (
            SELECT f.station_id, max(f.value) AS forecast_max_24h
            FROM forecast f JOIN fc USING (station_id, issued_at) WHERE f.pollutant = %(p)s GROUP BY 1
        )
        SELECT s.id, s.name, s.city, s.country, s.lat, s.lon, s.station_type, s.area,
               last.ts AS last_ts, last.value AS last_value, m24.mean_24h, fmax.forecast_max_24h
        FROM station s
        JOIN last ON last.station_id = s.id
        LEFT JOIN m24 ON m24.station_id = s.id
        LEFT JOIN fmax ON fmax.station_id = s.id
        WHERE %(country)s::text IS NULL OR s.country = upper(%(country)s::text)
        ORDER BY s.id
    """, {"p": pollutant, "age": max_age_hours, "country": country})


def get_readings(station_id: str, pollutant: str, start: datetime, end: datetime,
                 include_suspect: bool = False) -> list[dict]:
    return _rows("""
        SELECT ts, value, quality, flag FROM reading
        WHERE station_id = %s AND pollutant = %s AND ts >= %s AND ts < %s
          AND (%s OR quality = 'ok')
        ORDER BY ts
    """, (station_id, pollutant, start, end, include_suspect))


def get_forecast(station_id: str, pollutant: str) -> pd.DataFrame:
    """Les 24 valeurs de la prévision la plus récente d'une station."""
    rows = _rows("""
        SELECT target_ts, value, issued_at, model_version FROM forecast
        WHERE station_id = %s AND pollutant = %s
          AND issued_at = (SELECT max(issued_at) FROM forecast WHERE station_id = %s AND pollutant = %s)
        ORDER BY target_ts
    """, (station_id, pollutant, station_id, pollutant))
    return pd.DataFrame(rows, columns=["target_ts", "value", "issued_at", "model_version"])


def get_city_summary(city: str, pollutant: str, day: date | None = None) -> dict | None:
    """Moyenne journalière (UTC) d'une ville, toutes stations confondues, et nb d'heures où la moyenne
    horaire de la ville dépasse la ligne directrice journalière de l'OMS. Jour par défaut : le dernier
    jour avec des mesures."""
    limit = config.DAILY_LIMITS.get(pollutant, {}).get("who")
    rows = _rows("""
        WITH st AS (SELECT id, city, country FROM station WHERE lower(city) = lower(%(city)s)),
        d AS (
            SELECT coalesce(%(day)s::date, (SELECT max(ts)::date FROM reading r JOIN st ON st.id = r.station_id
                                            WHERE r.pollutant = %(p)s AND r.ts > now() - INTERVAL '7 days')) AS day
        ),
        h AS (
            SELECT r.ts, avg(r.value) AS v, count(DISTINCT r.station_id) AS n
            FROM reading r JOIN st ON st.id = r.station_id, d
            WHERE r.pollutant = %(p)s AND r.quality = 'ok'
              AND r.ts >= d.day AND r.ts < d.day + INTERVAL '1 day'
            GROUP BY r.ts
        )
        SELECT (SELECT min(city) FROM st) AS city, (SELECT min(country) FROM st) AS country,
               (SELECT day FROM d) AS day, avg(v) AS daily_mean, max(n) AS n_stations, count(*) AS n_hours,
               count(*) FILTER (WHERE v > %(limit)s) AS hours_above_limit
        FROM h
    """, {"city": city, "p": pollutant, "day": day, "limit": limit})
    r = rows[0] if rows else None
    return r if r and r["city"] is not None else None
