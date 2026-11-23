"""Jeu d'entraînement sur disque, construit PAYS PAR PAYS (tient en mémoire même pour toute l'Europe).

Pour chaque pays : grille horaire de ses stations + de leurs voisines (éventuellement à l'étranger), variables
(features.py), puis les exemples sont écrits en Parquet :

    data/ml/<profil>/<polluant>/train/<pays>.parquet   entraînement (horizon tiré au hasard)
                               /valid/<pays>.parquet   validation (arrêt précoce, poids du mélange)
                               /test/<pays>.parquet    test : 24 horizons, prévisions émises à heures fixes
                               /recent/<pays>.parquet  période de test au format entraînement (ré-entraînement final)
                               /meta.json              périodes, pays, niveau moyen des stations

Chaque pays terminé est gardé : si le calcul s'arrête (coupure, plantage), il reprend où il en était.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from airwatch import config
from airwatch.ml import features, preprocess
from airwatch.ml.features import FEATURES
from airwatch.processing.eea_lake import READINGS_GLOB, STATIONS

log = logging.getLogger(__name__)
ML_DIR = config.DATA_DIR / "ml"
TEST_COLUMNS = ["station_id", "target_ts", "country"]   # en plus des variables et de la cible


@dataclass
class Periods:
    start: datetime
    valid_start: datetime
    test_start: datetime
    end: datetime

    def as_dict(self) -> dict:
        return {k: v.isoformat() for k, v in self.__dict__.items()}


def lake_end(countries: list[str]) -> datetime:
    """Dernière heure mesurée dans le lake pour ces pays."""
    con = preprocess.connect("2GB")
    in_list = ", ".join(f"'{c}'" for c in countries)
    last = con.execute(f"""
        SELECT CAST(max(ts) AS TIMESTAMP) FROM read_parquet('{READINGS_GLOB}', hive_partitioning = true)
        WHERE country IN ({in_list}) AND year >= year(current_date) - 1
    """).fetchone()[0]
    return last.replace(tzinfo=UTC)


def _station_table(con, countries: list[str], start: datetime) -> None:
    """Toutes les stations des pays choisis ayant des mesures PM depuis `start`, + leurs 5 voisines."""
    in_list = ", ".join(f"'{c}'" for c in countries)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE all_st AS
        SELECT s.id, s.country, s.lat, s.lon FROM '{STATIONS.as_posix()}' s
        WHERE s.id IN (SELECT DISTINCT station_id FROM read_parquet('{READINGS_GLOB}', hive_partitioning = true)
                       WHERE country IN ({in_list}) AND year >= {start.year})
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE all_nb AS
        WITH d AS (
            SELECT a.id, b.id AS nb_id,
                   2 * 6371 * asin(sqrt(pow(sin(radians(b.lat - a.lat) / 2), 2) + cos(radians(a.lat))
                        * cos(radians(b.lat)) * pow(sin(radians(b.lon - a.lon) / 2), 2))) AS km
            FROM all_st a, all_st b WHERE a.id <> b.id
        )
        SELECT id, nb_id FROM d QUALIFY row_number() OVER (PARTITION BY id ORDER BY km) <= {preprocess.N_NEIGHBOURS}
    """)


def build(pollutant: str, countries: list[str], profile, periods: Periods, out: Path) -> dict:
    """Écrit les exemples de chaque pays ; renvoie le niveau moyen de chaque station (période d'entraînement)."""
    day = timedelta(days=1)
    out.mkdir(parents=True, exist_ok=True)
    meta_path = out / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    if meta.get("periods") != periods.as_dict() or meta.get("profile") != profile.name:
        meta = {"periods": periods.as_dict(), "profile": profile.name, "done": [], "station_mean": {}}

    con = preprocess.connect()
    _station_table(con, countries, periods.start)
    feat_cols = ", ".join(FEATURES)
    splits = {
        "train": {"t_from": periods.start + 7 * day, "t_to": periods.valid_start - day, "frac": profile.frac},
        "valid": {"t_from": periods.valid_start, "t_to": periods.test_start - day, "frac": min(1.0, 2 * profile.frac)},
        "recent": {"t_from": periods.test_start, "t_to": periods.end - day, "frac": profile.frac},
        "test": {"t_from": periods.test_start, "t_to": periods.end - day, "mode": "all",
                     "origin_hours": profile.test_origin_hours},
    }
    for split in splits:
        (out / split).mkdir(exist_ok=True)

    for i, country in enumerate(countries, 1):
        if country in meta["done"]:
            continue
        t0 = time.time()
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE chunk AS
            SELECT id FROM all_st WHERE country = '{country}'
            UNION SELECT nb_id FROM all_nb WHERE id IN (SELECT id FROM all_st WHERE country = '{country}')
        """)
        chunk_countries = [r[0] for r in con.execute(
            "SELECT DISTINCT country FROM all_st WHERE id IN (SELECT id FROM chunk)").fetchall()]
        if not con.execute(f"SELECT count(*) FROM all_st WHERE country = '{country}'").fetchone()[0]:
            meta["done"].append(country)
            continue
        preprocess.build_grid(con, chunk_countries, periods.start, periods.end + day, only_stations="chunk")
        preprocess.build_stations(con)
        features.build_origin_features(con, pollutant)
        smean = features.ensure_station_mean(con, pollutant, until=periods.valid_start)
        n = {}
        for split, kw in splits.items():
            cols = f"{feat_cols}, y" + (", " + ", ".join(TEST_COLUMNS) if split == "test" else "")
            sql = features.pairs_sql(pollutant, country=country, **kw)
            dest = out / split / f"{country}.parquet"
            con.execute(f"COPY (SELECT {cols} FROM ({sql})) TO '{dest.as_posix()}' (FORMAT parquet, COMPRESSION zstd)")
            n[split] = con.execute(f"SELECT count(*) FROM '{dest.as_posix()}'").fetchone()[0]
        own = {s for (s,) in con.execute(f"SELECT id FROM all_st WHERE country = '{country}'").fetchall()}
        meta["station_mean"].update({s: m for s, m in smean.items() if s in own})
        meta["done"].append(country)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        log.info("[%s %d/%d] %s : %d stations, exemples train %d · valid %d · test %d (%.0f s)", pollutant, i,
                 len(countries), country, len(own), n["train"], n["valid"], n["test"], time.time() - t0)
    meta["complete"] = True
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    return meta["station_mean"]


def files(out: Path, split: str) -> list[str]:
    return sorted(p.as_posix() for p in (out / split).glob("*.parquet"))
