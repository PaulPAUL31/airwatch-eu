"""Entraînement du modèle de prévision à court terme (1 à 24 h).

Usage :
    python -m airwatch.ml.train                          # profil « small » : portable, ≈ 20 min pour DE+LV
    python -m airwatch.ml.train --profile max            # le plus gros modèle : machine puissante, une nuit
    python -m airwatch.ml.train --countries DE --pollutant pm25 --no-refit

Profils (PROFILES ; même méthode, seule la quantité de calcul change) :
- test  : vérification rapide du pipeline (quelques minutes) ;
- small : depuis 2022, 12 % des heures, petits arbres → portable ;
- full  : depuis 2018, 30 % des heures ;
- max   : depuis 2014, 35 % des heures, gros arbres, jusqu'à 10 000 arbres → machine puissante.
Si la mémoire ne suffit pas, les exemples sont sous-échantillonnés automatiquement (jamais de plantage).

Modèle : LightGBM (gradient boosting d'arbres), UN modèle global par polluant pour toutes les stations
de tous les pays, l'horizon h (1–24 h) étant une variable. Pourquoi LightGBM plutôt que le GradientBoosting
de scikit-learn : même famille d'algorithme, mais 10–100× plus rapide sur des millions de lignes, utilise
tous les cœurs et gère seul les valeurs manquantes (stations en panne, voisins absents…).

Cible : l'ÉCART à la persistance, en log : log(1 + y(t+h)) − log(1 + y(t)). Le modèle part donc de
« ça ne change pas » et apprend seulement la correction. Le log tient compte de la distribution très
asymétrique des PM (pics rares mais énormes). Perte L1 = on optimise directement l'erreur absolue (MAE).
Enfin, pour chaque horizon, on mélange modèle et persistance avec un poids appris sur la validation
(à 1 h la persistance est quasi imbattable, à 24 h le modèle domine).
Ces choix viennent d'une comparaison sur la validation (voir docs/ml.md).

Étapes : 1. exemples écrits sur disque pays par pays (dataset.py)
         2. découpage temporel : train / validation (année n-1) / test (12 derniers mois)
         3. entraînement avec arrêt précoce sur la validation, poids du mélange par horizon
         4. évaluation sur le test (par morceaux) vs « persistance » et « pareil qu'hier » + graphiques
         5. ré-entraînement sur toutes les périodes → modèle de production
Sorties : models/<version>.joblib, models/reports/<version>/ (metrics.json, graphiques .png)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

import duckdb
import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd

from airwatch import config
from airwatch.ml import dataset, evaluate
from airwatch.ml.baseline import predict_persistence
from airwatch.ml.features import CATEGORICAL, FEATURES

log = logging.getLogger(__name__)

MODELS_DIR = config.MODELS_DIR
BASE_PARAMS = {
    "objective": "l1", "metric": "l1", "bagging_fraction": 0.7, "bagging_freq": 1,
    "max_bin": 255, "verbose": -1, "seed": 42, "force_col_wise": True,
}


@dataclass(frozen=True)
class Profile:
    name: str
    since: datetime
    frac: float                      # part des heures gardées comme exemples d'entraînement
    learning_rate: float
    num_leaves: int
    min_data_in_leaf: int
    feature_fraction: float
    lambda_l2: float
    max_rounds: int
    early_stopping: int
    test_origin_hours: tuple[int, ...]  # heures d'émission des prévisions évaluées sur le test

    @property
    def params(self) -> dict:
        return {**BASE_PARAMS, "learning_rate": self.learning_rate, "num_leaves": self.num_leaves,
                "min_data_in_leaf": self.min_data_in_leaf, "feature_fraction": self.feature_fraction,
                "lambda_l2": self.lambda_l2}


def _d(y: int) -> datetime:
    return datetime(y, 1, 1, tzinfo=UTC)


PROFILES = {
    "test": Profile("test", _d(2024), 0.05, 0.15, 31, 500, 0.8, 10.0, 150, 20, (0, 12)),
    "small": Profile("small", _d(2022), 0.12, 0.1, 31, 2000, 0.7, 10.0, 800, 50, (0, 12)),
    "full": Profile("full", _d(2018), 0.30, 0.05, 63, 3000, 0.7, 10.0, 4000, 100, (0, 6, 12, 18)),
    "max": Profile("max", _d(2014), 0.35, 0.04, 255, 2000, 0.6, 20.0, 10000, 200, (0, 6, 12, 18)),
}


# ---------------- cible et prévision ----------------
def _base(df: pd.DataFrame) -> np.ndarray:
    """Point de départ : log(1 + persistance)."""
    return np.log1p(predict_persistence(df).clip(lower=0).to_numpy())


def _xy(df: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray | None]:
    x = df[FEATURES].astype("float32")
    y = None
    if "y" in df and df["y"].notna().all():
        y = (np.log1p(df["y"].clip(lower=0).to_numpy()) - _base(df)).astype("float32")
    return x, y


def predict(booster: lgb.Booster, df: pd.DataFrame, blend: dict[int, float] | None = None) -> np.ndarray:
    """Prévision en µg/m³. blend[h] = poids du modèle (1 − poids pour la persistance)."""
    x, _ = _xy(df)
    pred = np.clip(np.expm1(booster.predict(x, num_threads=0) + _base(df)), 0, None)
    if blend:
        w = df["h"].map({int(k): v for k, v in blend.items()}).fillna(1.0).to_numpy()
        pred = w * pred + (1 - w) * predict_persistence(df).clip(lower=0).to_numpy()
    return pred


def fit_blend(pred: np.ndarray, df: pd.DataFrame) -> dict[int, float]:
    """Pour chaque horizon, le poids du modèle (0 à 1, pas de 0,05) qui minimise la MAE."""
    pers = predict_persistence(df).clip(lower=0).to_numpy()
    y, h = df["y"].to_numpy(), df["h"].to_numpy()
    grid = np.linspace(0, 1, 21)
    return {int(k): float(grid[np.argmin([np.mean(np.abs(w * pred[h == k] + (1 - w) * pers[h == k] - y[h == k]))
                                         for w in grid])]) for k in np.unique(h)}


# ---------------- mémoire ----------------
def available_ram() -> int:
    """Mémoire vive disponible (octets), sans dépendance externe."""
    try:
        if os.name == "nt":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
            m = MS()
            m.len = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return int(m.avail)
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, AttributeError, ValueError):
        return 8 * 1024**3


def _load(files: list[str], max_rows: int | None = None, extra: tuple[str, ...] = ()) -> pd.DataFrame:
    """Lit des fichiers d'exemples ; tirage aléatoire reproductible si plus de max_rows lignes."""
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'; SET enable_progress_bar = false")
    src = "read_parquet([" + ", ".join(f"'{f}'" for f in files) + "])"
    n = con.execute(f"SELECT count(*) FROM {src}").fetchall()[0][0]
    cols = ", ".join([*FEATURES, "y", *extra])
    sample = ""
    if max_rows and n > max_rows:
        log.warning("  mémoire : %d exemples → tirage de %d (%.0f %%)", n, max_rows, 100 * max_rows / n)
        sample = f"USING SAMPLE reservoir({max_rows} ROWS) REPEATABLE (42)"
    return con.sql(f"SELECT {cols} FROM {src} {sample}").df()


def _max_rows() -> int:
    """Combien d'exemples on peut charger : ~40 % de la RAM libre, ≈ 4 octets × 40 colonnes × 3 copies."""
    return int(0.4 * available_ram() / (4 * (len(FEATURES) + 1) * 3))


# ---------------- entraînement ----------------
def default_countries() -> list[str]:
    """Pays choisis dans .env (COUNTRIES), sinon tous ceux présents dans le data lake."""
    from airwatch.processing.eea_lake import available_countries

    lake = config.CLEAN_DIR / "readings"
    in_lake = {p.name.split("=")[1] for p in lake.glob("pollutant=*/year=*/month=*/country=*")}
    return [c.upper() for c in config.COUNTRIES] or sorted(in_lake) or available_countries()


def _scope(countries: list[str]) -> str:
    return "-".join(sorted(countries)) if len(countries) <= 4 else f"{len(countries)}pays"


def train(pollutant: str, countries: list[str], profile: str = "small", refit: bool = True,
          periods: dataset.Periods | None = None) -> str:
    """Construit les exemples, entraîne, évalue contre les naïfs, sauvegarde. Renvoie la version du modèle."""
    t_start = time.time()
    prof = PROFILES[profile]
    if periods is None:
        end = dataset.lake_end(countries)
        valid_start, test_start = evaluate.time_split(end)
        periods = dataset.Periods(prof.since, valid_start, test_start, end)
    version = f"{pollutant}-{_scope(countries)}-{profile}-{datetime.now(UTC):%Y%m%d-%H%M}"
    report_dir = MODELS_DIR / "reports" / version
    report_dir.mkdir(parents=True, exist_ok=True)
    log.info("[%s] train %s → %s | validation → %s | test → %s | %d pays", version, periods.start.date(),
             periods.valid_start.date(), periods.test_start.date(), periods.end.date(), len(countries))

    data_dir = dataset.ML_DIR / profile / pollutant
    smean = dataset.build(pollutant, countries, prof, periods, data_dir)

    # ----- entraînement avec arrêt précoce -----
    t0 = time.time()
    cap = _max_rows()
    tr = _load(dataset.files(data_dir, "train"), cap)
    va = _load(dataset.files(data_dir, "valid"), cap // 3)
    log.info("  %d exemples d'entraînement, %d de validation (RAM libre %.0f Go)", len(tr), len(va),
             available_ram() / 1024**3)
    dtr = lgb.Dataset(*_xy(tr), feature_name=FEATURES, categorical_feature=CATEGORICAL, free_raw_data=True)
    dva = lgb.Dataset(*_xy(va), reference=dtr)
    del tr
    booster = lgb.train(prof.params, dtr, prof.max_rounds, valid_sets=[dva], valid_names=["validation"],
                        callbacks=[lgb.early_stopping(prof.early_stopping, verbose=False),
                                   lgb.log_evaluation(250)])
    best_iter = booster.best_iteration
    blend = fit_blend(predict(booster, va), va)
    log.info("entraînement : %d arbres (%.1f min) ; poids du modèle par horizon : %s", best_iter,
             (time.time() - t0) / 60, {k: blend[k] for k in (1, 2, 3, 6, 12, 24) if k in blend})
    del va, dtr, dva

    # ----- test, par morceaux (un pays à la fois) -----
    t0 = time.time()
    acc = evaluate.Accumulator(pollutant)
    example = None
    for f in dataset.files(data_dir, "test"):
        te = _load([f], extra=tuple(dataset.TEST_COLUMNS))
        if te.empty:
            continue
        pred = predict(booster, te, blend)
        acc.add(te, pred)
        if example is None or len(te) > example[0]:
            example = (len(te), _example_rows(te, pred))
        del te, pred
    rep = acc.report()
    g = rep["global"]
    log.info("TEST MAE : modèle %.2f | persistance %.2f | pareil qu'hier %.2f µg/m³  → gain %.1f %% / %.1f %% "
             "(%d prévisions, %.1f min)", g["mae_model"], g["mae_persistence"], g["mae_yesterday"],
             g["gain_vs_persistence_%"], g["gain_vs_yesterday_%"], g["n"], (time.time() - t0) / 60)

    gains = booster.feature_importance("gain")
    # un graphique raté ne doit jamais faire perdre une nuit de calcul
    for what, draw in (
        ("erreur par horizon", lambda: evaluate.plot_mae_by_horizon(rep, pollutant, report_dir / "mae_par_horizon.png")),
        ("importance", lambda: evaluate.plot_importance(FEATURES, gains, pollutant,
                                                        report_dir / "importance_variables.png")),
        ("exemple", lambda: example is not None and len(example[1])
         and _plot_example(example[1], pollutant, report_dir / "exemple_station.png")),
    ):
        try:
            draw()
        except Exception as e:  # noqa: BLE001
            log.warning("graphique « %s » non produit : %s", what, e)

    meta = {
        "version": version, "pollutant": pollutant, "countries": countries, "profile": profile,
        "profile_settings": {k: str(v) for k, v in asdict(prof).items()}, "params": prof.params,
        "best_iteration": best_iter, "features": FEATURES, "blend": blend,
        "periods": {"train": [str(periods.start.date()), str(periods.valid_start.date())],
                    "validation": [str(periods.valid_start.date()), str(periods.test_start.date())],
                    "test": [str(periods.test_start.date()), str(periods.end.date())]},
        "test": rep,
        "importance_gain_%": {f: round(100 * float(v) / gains.sum(), 2)
                              for f, v in sorted(zip(FEATURES, gains), key=lambda x: -x[1])},
    }

    # ----- modèle de production : ré-entraîné sur toutes les périodes, même nombre d'arbres (+10 %) -----
    if refit:
        t0 = time.time()
        full = _load(dataset.files(data_dir, "train") + dataset.files(data_dir, "valid")
                     + dataset.files(data_dir, "recent"), cap)
        dfull = lgb.Dataset(*_xy(full), feature_name=FEATURES, categorical_feature=CATEGORICAL)
        del full
        booster = lgb.train(prof.params, dfull, max(1, int(best_iter * 1.1)))
        meta["trained_until"] = str(periods.end)
        log.info("ré-entraînement sur toutes les données (%.1f min)", (time.time() - t0) / 60)
    else:
        meta["trained_until"] = str(periods.valid_start)

    (report_dir / "metrics.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False, default=str),
                                             encoding="utf-8")
    joblib.dump({"model": booster.model_to_string(), "station_mean": smean, **meta},
                MODELS_DIR / f"{version}.joblib", compress=3)
    log.info("modèle sauvegardé : models/%s.joblib (%.1f min au total)", version, (time.time() - t_start) / 60)
    return version


def _example_rows(te: pd.DataFrame, pred: np.ndarray) -> pd.DataFrame:
    """Une station trafic, horizon 24 h, sur les 3 semaines les plus polluées du test."""
    d = te[["station_id", "target_ts", "h", "y", "yd24", "y0", "m3", "type_code"]].copy()
    d["model"] = pred
    d = d[d["h"] == 24]
    if d.empty:
        return d
    counts = d[d["type_code"] == 1].groupby("station_id").size()
    station = counts.idxmax() if len(counts) else d["station_id"].value_counts().idxmax()
    s = d[d["station_id"] == station].sort_values("target_ts")
    s["yesterday"] = s["yd24"].fillna(s["y0"])
    roll = s.set_index("target_ts")["y"].rolling("21D").mean()
    t_end = roll.idxmax()
    return s[(s["target_ts"] > t_end - pd.Timedelta(days=21)) & (s["target_ts"] <= t_end)]


def _plot_example(s: pd.DataFrame, pollutant: str, path) -> None:
    station = s["station_id"].iloc[0]
    try:
        rows = duckdb.sql(f"SELECT name FROM '{dataset.STATIONS.as_posix()}' WHERE id = '{station}'").fetchall()
        name = rows[0][0] if rows and rows[0][0] else station
    except duckdb.Error:
        name = station
    evaluate.plot_example(s, f"{pollutant.upper()} — {name} : prévision émise 24 h à l'avance", path)


def train_all(countries: list[str] | None = None, profile: str = "small",
              pollutants: tuple[str, ...] = ("pm25", "pm10"), refit: bool = True) -> list[str]:
    countries = [c.upper() for c in (countries or default_countries())]
    log.info("entraînement « %s » sur %d pays : %s", profile, len(countries), ", ".join(countries))
    end = dataset.lake_end(countries)
    valid_start, test_start = evaluate.time_split(end)
    periods = dataset.Periods(PROFILES[profile].since, valid_start, test_start, end)
    return [_already_trained(pol, countries, profile, periods)
            or train(pol, countries, profile, refit=refit, periods=periods) for pol in pollutants]


def _already_trained(pollutant: str, countries: list[str], profile: str, periods: dataset.Periods) -> str | None:
    """Reprise : un modèle identique (mêmes pays, profil et données) déjà fini n'est pas refait."""
    for f in sorted(MODELS_DIR.glob(f"{pollutant}-{_scope(countries)}-{profile}-*.joblib"), reverse=True):
        try:
            art = joblib.load(f)
        except (OSError, EOFError, ValueError):
            continue
        if art.get("trained_until") == str(periods.end) and sorted(art.get("countries", [])) == sorted(countries):
            log.info("%s : modèle déjà entraîné sur ces données (%s), étape sautée", pollutant, art["version"])
            return art["version"]
    return None


def main() -> None:
    p = argparse.ArgumentParser(description="Entraîne le modèle de prévision à 24 h")
    p.add_argument("--pollutant", default="all", choices=["pm25", "pm10", "all"])
    p.add_argument("--countries", help="ex. DE,LV (défaut : COUNTRIES du .env, sinon tous ceux du lake)")
    p.add_argument("--profile", default="small", choices=list(PROFILES))
    p.add_argument("--no-refit", action="store_true", help="ne pas ré-entraîner sur toutes les données")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    train_all(a.countries.split(",") if a.countries else None, a.profile,
              ("pm25", "pm10") if a.pollutant == "all" else (a.pollutant,), refit=not a.no_refit)


if __name__ == "__main__":
    main()
