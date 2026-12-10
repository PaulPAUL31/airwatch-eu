"""Prévision : charge le dernier modèle de chaque polluant, calcule les 24 prochaines heures pour chaque
station des pays du modèle et les écrit (contrat C) dans data/clean/forecasts/ et en base (table forecast).

Usage :  python -m airwatch.ml.predict           (tous les pays couverts par les modèles)
         python -m airwatch.ml.predict --no-db
À lancer toutes les heures après le collecteur (c'est ce que fait `python -m airwatch.pipeline hourly`).
"""
from __future__ import annotations

import argparse
import logging
from datetime import UTC, datetime, timedelta

import joblib
import lightgbm as lgb
import pandas as pd
import psycopg

from airwatch import config
from airwatch.ml import features, preprocess
from airwatch.ml.train import MODELS_DIR, predict

log = logging.getLogger(__name__)
FORECAST_DIR = config.CLEAN_DIR / "forecasts"
LOOKBACK_DAYS = 10  # assez pour les variables les plus longues (7 jours)


PROFILE_RANK = {"test": 0, "small": 1, "full": 2, "max": 3}


def load_model(pollutant: str) -> dict:
    """Le meilleur modèle disponible pour ce polluant (fichiers models/<polluant>-<pays>-<profil>-<date>.joblib) :
    celui qui couvre le plus de pays, puis le profil le plus gros, puis le plus récent. Ainsi, des modèles
    « max » entraînés sur une autre machine et copiés dans models/ passent devant les petits modèles locaux."""
    best, best_key = None, None
    for f in MODELS_DIR.glob(f"{pollutant}-*.joblib"):
        try:
            art = joblib.load(f)
        except (OSError, EOFError, ValueError):
            log.warning("modèle illisible ignoré : %s", f.name)
            continue
        key = (len(art.get("countries", [])), PROFILE_RANK.get(art.get("profile"), 0),
               str(art.get("trained_until", "")), f.stat().st_mtime)
        if best_key is None or key > best_key:
            best, best_key = art, key
    if best is None:
        raise FileNotFoundError(f"aucun modèle {pollutant} : lancer python -m airwatch.ml.train")
    best["booster"] = lgb.Booster(model_str=best["model"])
    return best


def forecast_all(pollutants: tuple[str, ...] = ("pm25", "pm10"), write_db: bool = True) -> pd.DataFrame:
    models = {p: load_model(p) for p in pollutants}
    countries = sorted({c for m in models.values() for c in m["countries"]})
    con = preprocess.connect()
    now = datetime.now(UTC)
    preprocess.build_grid(con, countries, now - timedelta(days=LOOKBACK_DAYS), now + timedelta(hours=1),
                          extend_to_last=True)
    preprocess.build_stations(con)
    # Chaque pays a sa propre « dernière heure publiée » (certains réseaux publient plus tard)
    origins = {c: t.replace(tzinfo=UTC) for c, t in con.execute(
        "SELECT country, CAST(max(ts) AS TIMESTAMP) FROM grid GROUP BY 1").fetchall()}
    out = []
    for pol, art in models.items():
        features.build_origin_features(con, pol)
        features.ensure_station_mean(con, pol, values=art["station_mean"])
        for country in art["countries"]:
            if country not in origins:
                log.warning("%s : aucune donnée récente pour %s", pol, country)
                continue
            origin = origins[country]
            pairs = con.sql(features.pairs_sql(pol, origin, origin + timedelta(hours=1), mode="all",
                                               with_target=False)).df()
            pairs = pairs[pairs["country"] == country]
            if pairs.empty:
                continue
            out.append(pd.DataFrame({
                "station_id": pairs["station_id"], "pollutant": pol, "issued_at": pairs["ts"],
                "target_ts": pairs["target_ts"],
                "value": predict(art["booster"], pairs, art.get("blend")).round(2),
                "model_version": art["version"],
            }))
            log.info("%s %s : %d stations × 24 h (données jusqu'à %s, modèle %s)", pol, country,
                     pairs["station_id"].nunique(), origin, art["version"])
    if not out:
        log.warning("aucune prévision produite")
        return pd.DataFrame()
    fc = pd.concat(out, ignore_index=True)

    FORECAST_DIR.mkdir(parents=True, exist_ok=True)
    path = FORECAST_DIR / f"{max(origins.values()):%Y%m%d%H}.parquet"
    fc.to_parquet(path, index=False)
    log.info("prévisions → %s", path)
    if write_db:
        from airwatch.storage import repository

        try:
            repository.insert_forecasts(fc)
            log.info("prévisions écrites en base")
        except psycopg.Error as e:  # la base peut être éteinte : le fichier suffit
            log.warning("base indisponible, prévisions seulement dans le fichier (%s)", e)
    return fc


def forecast_station(station_id: str, pollutant: str) -> list[dict]:
    fc = forecast_all((pollutant,), write_db=False)
    return fc[fc["station_id"] == station_id].to_dict(orient="records")


def main() -> None:
    p = argparse.ArgumentParser(description="Prévisions des 24 prochaines heures")
    p.add_argument("--no-db", action="store_true")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    forecast_all(write_db=not a.no_db)


if __name__ == "__main__":
    main()
