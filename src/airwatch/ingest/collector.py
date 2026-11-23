"""Collecteur : récupère les dernières mesures EEA (jeu E2a, mis à jour toutes les heures).

Usage :  python -m airwatch.ingest.collector                (un passage)
         python -m airwatch.ingest.collector --loop         (toutes les heures)
         python -m airwatch.ingest.collector --no-db        (sans charger la base)

Un passage : 1. retélécharge seulement les fichiers E2a qui ont changé (ETag)
             2. reconstruit les dernières semaines dans le data lake (nettoyage compris)
             3. charge les 3 derniers jours en base (ON CONFLICT : pas de doublon)
Version big data : publiera sur le topic Kafka `raw-readings` à la place de l'étape 2.
"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import UTC, date, datetime, timedelta

log = logging.getLogger(__name__)
INTERVAL_S = 3600


def collect_once(countries: list[str] | None = None, load_db: bool = True) -> int:
    """Met à jour les données récentes. Renvoie le nombre de mesures écrites dans le lake."""
    from airwatch import config
    from airwatch.ingest.backfill import download
    from airwatch.processing import eea_lake

    t0 = time.time()
    # Par défaut : les pays choisis dans .env, sinon ceux déjà présents localement (après un backfill
    # complet, c'est toute l'Europe ; sinon on ne télécharge pas l'Europe entière par surprise).
    countries = countries or config.COUNTRIES or eea_lake.available_countries() or None
    countries = download(countries, datasets=(1,))
    # On ne refait que les mois qui couvrent les 3 dernières semaines (les données E2a récentes changent)
    months = eea_lake.months_since(datetime.now(UTC).date() - timedelta(days=21))
    n = eea_lake.build_readings(countries, months=months)
    if load_db:
        from airwatch.storage import loader

        loader.load(countries=countries, since=date.today() - timedelta(days=3))
    log.info("passage terminé en %.0f s : %d mesures dans le lake", time.time() - t0, n)
    return n


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--loop", action="store_true", help="recommence toutes les heures")
    p.add_argument("--countries", help="ex. FR,DE (défaut : COUNTRIES du .env, sinon toute l'Europe)")
    p.add_argument("--no-db", action="store_true", help="n'écrit que dans le data lake")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    countries = a.countries.split(",") if a.countries else None
    while True:
        start = time.time()
        try:
            collect_once(countries, load_db=not a.no_db)
        except Exception:
            if not a.loop:
                raise
            log.exception("passage en échec, nouvel essai au prochain tour")
        if not a.loop:
            break
        time.sleep(max(60, INTERVAL_S - (time.time() - start)))


if __name__ == "__main__":
    main()
