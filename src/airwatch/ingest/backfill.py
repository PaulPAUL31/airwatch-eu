"""Historique : télécharge toutes les données EEA (PM2.5 / PM10) de toute l'Europe.

Usage :
    python -m airwatch.ingest.backfill                     # toute l'Europe, 2013 → maintenant
    python -m airwatch.ingest.backfill --countries LV,FR   # pour tester sur un petit périmètre
    python -m airwatch.ingest.backfill --airbase           # ajoute 2002–2012 (≈ +1,9 Go)
    python -m airwatch.ingest.backfill --db                # charge aussi la base à la fin

Étapes : 1. téléchargement brut (data/raw/eea/)  2. data lake propre (data/clean/)  3. base (option).
Relancer la commande ne retélécharge que ce qui manque : on peut l'interrompre sans risque.
"""
from __future__ import annotations

import argparse
import logging
import time

import httpx

from airwatch import config
from airwatch.ingest.eea_client import METADATA_CSV, DownloadStats, EEAClient, download_files

log = logging.getLogger(__name__)


def metadata_countries() -> set[str]:
    """Pays ayant des points de mesure PM dans les métadonnées EEA (code ISO = 2 premières lettres du code
    station). Nécessaire car la liste /Country de l'API oublie des pays qui ont pourtant des données
    (Turquie, Kosovo en novembre 2026)."""
    if not METADATA_CSV.exists():
        return set()
    import duckdb

    notations = ", ".join(f"'{n}'" for n, _ in config.EEA_POLLUTANTS.values())
    rows = duckdb.sql(f"""
        SELECT DISTINCT left("Air Quality Station EoI Code", 2) FROM read_csv('{METADATA_CSV.as_posix()}',
            all_varchar = true) WHERE "Air Pollutant" IN ({notations})
    """).fetchall()
    return {r[0].upper() for r in rows if r[0]}


def resolve_countries(client: EEAClient, countries: list[str] | None) -> list[str]:
    available = sorted(set(client.countries()) | metadata_countries())
    wanted = [c.upper() for c in (countries or config.COUNTRIES)] or available
    unknown = sorted(set(wanted) - set(available))
    if unknown:
        log.warning("pays inconnus de l'EEA, ignorés : %s", ", ".join(unknown))
    return [c for c in wanted if c in available]


def download(countries: list[str] | None = None, datasets: tuple[int, ...] = (2, 1),
             refresh_metadata: bool = False, check_updates: bool = False) -> list[str]:
    """Télécharge les fichiers bruts. Renvoie la liste des pays traités."""
    client = EEAClient()
    if refresh_metadata or not METADATA_CSV.exists():
        try:
            client.download_metadata()
        except httpx.HTTPError as e:   # le serveur des métadonnées est parfois en panne quelques minutes
            if not METADATA_CSV.exists():
                raise
            log.warning("métadonnées EEA indisponibles (%s) : on garde la version déjà téléchargée", e)
    countries = resolve_countries(client, countries)
    log.info("%d pays : %s", len(countries), ",".join(countries))

    for ds in datasets:
        total = DownloadStats()
        for country in countries:
            try:
                urls = [u for p in config.POLLUTANTS for u in client.parquet_urls(country, p, ds)]
            except httpx.HTTPError as e:   # un pays en échec ne doit pas arrêter toute l'Europe
                log.error("[%s] %s : liste des fichiers indisponible (%s), pays sauté — relancer plus tard",
                          config.EEA_DATASETS[ds], country, e)
                continue
            if not urls:
                continue
            # E2a change toutes les heures → on vérifie l'ETag ; E1a / Airbase sont figés
            stats = download_files(urls, ds, check_updates=check_updates or ds == 1)
            log.info("[%s] %s : %d nouveaux, %d inchangés, %d échecs (%.0f Mo)", config.EEA_DATASETS[ds],
                     country, stats.downloaded, stats.unchanged, stats.failed, stats.bytes / 1e6)
            total += stats
        log.info("== %s terminé : %d fichiers téléchargés, %.2f Go, %d échecs", config.EEA_DATASETS[ds],
                 total.downloaded, total.bytes / 1e9, total.failed)
    return countries


def backfill(countries: list[str] | None = None, airbase: bool = False, load_db: bool = False) -> None:
    from airwatch.processing import eea_lake

    t0 = time.time()
    datasets = (3, 2, 1) if airbase else (2, 1)
    countries = download(countries, datasets)
    eea_lake.build_stations()
    eea_lake.build_readings(countries)
    if load_db:
        from airwatch.storage import loader

        loader.load(countries=countries)
    log.info("backfill terminé en %.1f min", (time.time() - t0) / 60)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--countries", help="ex. FR,DE,LV (défaut : COUNTRIES du .env, sinon toute l'Europe)")
    p.add_argument("--airbase", action="store_true", help="ajoute l'historique 2002–2012")
    p.add_argument("--db", action="store_true", help="charge aussi TimescaleDB à la fin")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    backfill(a.countries.split(",") if a.countries else None, airbase=a.airbase, load_db=a.db)


if __name__ == "__main__":
    main()
