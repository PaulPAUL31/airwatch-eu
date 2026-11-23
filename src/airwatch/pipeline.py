"""Chef d'orchestre : une commande pour chaque tâche du projet.

    python -m airwatch.pipeline everything [--profile max]
                                    TOUT d'un coup, sans base de données : téléchargement → nettoyage →
                                    rapport qualité → modèles → prévisions (c'est ce que lance run_all.py)
    python -m airwatch.pipeline init                    crée les tables (relançable)
    python -m airwatch.pipeline backfill [--countries DE,LV] [--airbase]
                                                        historique complet → data lake → base
    python -m airwatch.pipeline hourly [--loop] [--every 3]
                                    dernières mesures → nettoyage → base → prévisions (toutes les N heures)
    python -m airwatch.pipeline retrain [--profile small|full|max]
                                                        ré-entraîne les modèles puis refait les prévisions
    python -m airwatch.pipeline quality                 rapport de qualité des données

Toutes les étapes sont relançables sans risque (rien n'est dupliqué, ce qui est fait n'est pas refait).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("airwatch.pipeline")
HOUR = 3600
PROFILES = ["test", "small", "full", "max"]


def _split(s: str | None) -> list[str] | None:
    return [c.strip().upper() for c in s.split(",")] if s else None


def setup_logging(logfile: Path | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):   # consoles Windows : accents et flèches sans erreur
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if logfile:
        logfile.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(logfile, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S",
                        handlers=handlers, force=True)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def init() -> None:
    from airwatch.storage import db

    db.init_schema()
    log.info("schéma de la base à jour")


def backfill(countries: list[str] | None, airbase: bool, load_db: bool) -> None:
    from airwatch.ingest.backfill import backfill as run
    from airwatch.processing import quality

    run(countries, airbase=airbase, load_db=load_db)
    quality.print_report(quality.build_report())


def hourly(countries: list[str] | None, load_db: bool) -> None:
    """Un passage : collecte E2a → lake nettoyé (dernières semaines) → base (3 derniers jours) → prévisions."""
    from airwatch.ingest.collector import collect_once
    from airwatch.ml import predict

    t0 = time.time()
    collect_once(countries, load_db=load_db)
    try:
        predict.forecast_all(write_db=load_db)
    except FileNotFoundError as e:  # pas encore de modèle entraîné : la collecte suffit
        log.warning("%s", e)
    if load_db:
        from airwatch.storage import repository

        repository.purge_old_forecasts()
    log.info("passage terminé en %.0f s", time.time() - t0)


def retrain(countries: list[str] | None, profile: str, load_db: bool) -> None:
    from airwatch.ml import predict, train

    train.train_all(countries, profile)
    predict.forecast_all(write_db=load_db)


# ---------------- tout d'un coup ----------------
def _raw_signature() -> dict:
    from airwatch.ingest.eea_client import EEA_RAW_DIR

    files = list(EEA_RAW_DIR.glob("*/*/*.parquet"))
    return {"files": len(files), "newest": max((f.stat().st_mtime for f in files), default=0)}


def build_lake_if_needed(countries: list[str] | None) -> None:
    """(Re)construit le data lake nettoyé, sauf s'il est déjà à jour par rapport aux fichiers bruts."""
    from airwatch import config
    from airwatch.processing import eea_lake

    marker = config.CLEAN_DIR / "_lake_build.json"
    sig = {**_raw_signature(), "countries": countries or "all"}
    if marker.exists() and json.loads(marker.read_text(encoding="utf-8")) == sig:
        log.info("data lake déjà à jour : étape sautée")
        return
    eea_lake.build_stations()
    eea_lake.build_readings(countries)
    marker.write_text(json.dumps(sig), encoding="utf-8")


def everything(countries: list[str] | None, profile: str, download: bool = True) -> None:
    from airwatch import config
    from airwatch.ingest.backfill import download as dl
    from airwatch.ml import predict, train
    from airwatch.processing import quality

    t0 = time.time()
    steps = ["téléchargement", "nettoyage (data lake)", "rapport qualité", "modèles", "prévisions"]
    step = lambda i: log.info("========== ÉTAPE %d/%d : %s ==========", i, len(steps), steps[i - 1])

    step(1)
    if download:
        countries = dl(countries, datasets=(2, 1), refresh_metadata=True)
    else:
        log.info("téléchargement sauté (--no-download)")
    step(2)
    build_lake_if_needed(countries)
    step(3)
    quality.print_report(quality.build_report())
    step(4)
    versions = train.train_all(countries, profile)
    step(5)
    predict.forecast_all(write_db=False)

    summary = write_summary(versions, time.time() - t0)
    log.info("TERMINÉ en %.1f h. Résumé : %s", (time.time() - t0) / 3600, summary)
    log.info("À rapporter : le dossier %s (modèles + rapports + graphiques)", config.MODELS_DIR)


def write_summary(versions: list[str], seconds: float) -> Path:
    from airwatch import config

    lines = [f"# Résultats AirWatch EU — {datetime.now():%d/%m/%Y %H:%M}", "",
             f"Durée totale : {seconds / 3600:.1f} h", ""]
    for v in versions:
        m = json.loads((config.MODELS_DIR / "reports" / v / "metrics.json").read_text(encoding="utf-8"))
        g = m["test"]["global"]
        lines += [f"## {m['pollutant'].upper()} — {v}", "",
                  f"- pays : {len(m['countries'])} ({', '.join(m['countries'])})",
                  f"- arbres : {m['best_iteration']} ; test : {m['periods']['test'][0]} → {m['periods']['test'][1]}",
                  (f"- MAE modèle **{g['mae_model']:.2f}** µg/m³ | persistance {g['mae_persistence']:.2f} | "
                  f"pareil qu'hier {g['mae_yesterday']:.2f}"),
                  (f"- gain : {g['gain_vs_persistence_%']:.1f} % vs persistance, "
                  f"{g['gain_vs_yesterday_%']:.1f} % vs pareil qu'hier "
                  f"({format(int(g['n']), ',').replace(',', ' ')} prévisions évaluées)"),
                  f"- graphiques : models/reports/{v}/", ""]
    path = config.MODELS_DIR / "RESULTATS.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("everything")
    e.add_argument("--countries")
    e.add_argument("--profile", default="max", choices=PROFILES)
    e.add_argument("--no-download", action="store_true", help="utiliser seulement les fichiers déjà là")
    e.add_argument("--log", type=Path)
    sub.add_parser("init")
    b = sub.add_parser("backfill")
    b.add_argument("--countries")
    b.add_argument("--airbase", action="store_true")
    b.add_argument("--no-db", action="store_true")
    h = sub.add_parser("hourly")
    h.add_argument("--countries")
    h.add_argument("--loop", action="store_true", help="recommence en boucle")
    h.add_argument("--every", type=float, default=1.0,
                   help="heures entre deux passages (toute l'Europe : 3 conseillé, ≈ 1 Go par passage)")
    h.add_argument("--no-db", action="store_true")
    r = sub.add_parser("retrain")
    r.add_argument("--countries")
    r.add_argument("--profile", default="small", choices=PROFILES)
    r.add_argument("--no-db", action="store_true")
    sub.add_parser("quality")
    a = p.parse_args()
    setup_logging(getattr(a, "log", None))

    if a.cmd == "everything":
        everything(_split(a.countries), a.profile, download=not a.no_download)
    elif a.cmd == "init":
        init()
    elif a.cmd == "backfill":
        backfill(_split(a.countries), a.airbase, not a.no_db)
    elif a.cmd == "retrain":
        retrain(_split(a.countries), a.profile, not a.no_db)
    elif a.cmd == "quality":
        from airwatch.processing import quality

        quality.print_report(quality.build_report())
    elif a.cmd == "hourly":
        while True:
            start = time.time()
            try:
                hourly(_split(a.countries), not a.no_db)
            except Exception:
                if not a.loop:
                    raise
                log.exception("passage en échec, nouvel essai au prochain tour")
            if not a.loop:
                break
            time.sleep(max(60, a.every * HOUR - (time.time() - start)))


if __name__ == "__main__":
    main()
