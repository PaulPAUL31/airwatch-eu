"""Data lake Parquet → TimescaleDB (les données récentes, servies par l'API).

Usage :
    python -m airwatch.storage.loader                        # les DB_HISTORY_DAYS derniers jours
    python -m airwatch.storage.loader --since 2024-01-01 --countries FR,DE

Le chargement se fait mois par mois (COPY en CSV par paquets de 200 000 lignes) : la mémoire
utilisée reste la même qu'on charge 1 million ou 200 millions de lignes, et un crash ne fait
perdre que le mois en cours. Relancer est sans risque (ON CONFLICT).
"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import date, timedelta

from airwatch import config
from airwatch.processing.eea_lake import READINGS_GLOB, STATIONS, connect
from airwatch.storage import repository

log = logging.getLogger(__name__)


def _month_starts(since: date, until: date):
    d = since.replace(day=1)
    while d <= until:
        yield d
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def load(countries: list[str] | None = None, since: date | None = None) -> int:
    con = connect()
    stations = con.sql(f"SELECT * FROM '{STATIONS.as_posix()}'").to_arrow_table()
    log.info("stations : %d envoyées", repository.upsert_stations(stations))

    since = since or date.today() - timedelta(days=config.DB_HISTORY_DAYS)
    where = f"country IN ({', '.join(repr(c.upper()) for c in countries)})" if countries else "TRUE"
    total = 0
    for month in _month_starts(since, date.today()):
        nxt = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        lo = max(month, since)
        t0 = time.time()
        rel = con.sql(f"""
            SELECT station_id, pollutant, strftime(ts, '%Y-%m-%d %H:%M:%S+00') AS ts, value, quality, flag
            FROM read_parquet('{READINGS_GLOB}', hive_partitioning = true)
            WHERE year = {month.year} AND month = {month.month} AND {where}
              AND ts >= TIMESTAMPTZ '{lo}' AND ts < TIMESTAMPTZ '{nxt}'
        """)
        n = repository.insert_reading_batches(rel.to_arrow_reader(200_000))
        total += n
        log.info("%s : %d mesures (%.0f s)", month.strftime("%Y-%m"), n, time.time() - t0)
    log.info("chargement terminé : %d mesures, %d au total en base", total, repository.count_readings())
    return total


def main() -> None:
    p = argparse.ArgumentParser(description="Data lake → TimescaleDB")
    p.add_argument("--since", type=date.fromisoformat, help=f"défaut : il y a {config.DB_HISTORY_DAYS} jours")
    p.add_argument("--countries", help="ex. FR,DE (défaut : tous)")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load(a.countries.split(",") if a.countries else None, a.since)


if __name__ == "__main__":
    main()
