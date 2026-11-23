"""Lectures dans le data lake Parquet pour la carte (historique complet, depuis 2013).

La base TimescaleDB ne garde que les données récentes ; pour « remonter le temps » sur la carte on lit
directement le data lake avec DuckDB : une photo de toutes les stations à une heure donnée ne lit que la
partition polluant / mois concernée (fichiers triés par heure : quelques dizaines de ms).
Les prévisions viennent du dernier fichier data/clean/forecasts/*.parquet (écrit par ml/predict.py).
"""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import duckdb
import pandas as pd

from airwatch import config

READINGS_DIR = config.CLEAN_DIR / "readings"
STATIONS = config.CLEAN_DIR / "stations.parquet"
FORECAST_DIR = config.CLEAN_DIR / "forecasts"
RECENT = timedelta(hours=72)   # les photos plus récentes peuvent encore changer (collecte horaire)

_local = threading.local()


def _con() -> duckdb.DuckDBPyConnection:
    """Une connexion DuckDB par thread (FastAPI sert les requêtes en parallèle)."""
    con = getattr(_local, "con", None)
    if con is None:
        con = duckdb.connect()
        con.execute("SET TimeZone = 'UTC'")
        con.execute("SET memory_limit = '2GB'")
        con.execute("SET enable_progress_bar = false")
        _local.con = con
    return con


def _ttl_cache(seconds: int):
    """Petit cache avec durée de vie (les données changent au passage du collecteur)."""
    def deco(fn):
        store: dict = {}

        def wrapper(*args):
            hit = store.get(args)
            if hit and time.time() - hit[0] < seconds:
                return hit[1]
            val = fn(*args)
            store[args] = (time.time(), val)
            return val
        wrapper.cache_clear = store.clear
        return wrapper
    return deco


def _month_glob(pollutant: str, year: int, month: int) -> str | None:
    folder = READINGS_DIR / f"pollutant={pollutant}" / f"year={year}" / f"month={month}"
    return (folder / "*" / "*.parquet").as_posix() if folder.is_dir() else None


def _months(pollutant: str) -> list[tuple[int, int]]:
    return sorted((int(p.parent.name.split("=")[1]), int(p.name.split("=")[1]))
                  for p in READINGS_DIR.glob(f"pollutant={pollutant}/year=*/month=*"))


def _month_globs(pollutant: str, start: datetime, end: datetime) -> list[str]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        if g := _month_glob(pollutant, y, m):
            out.append(g)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _utc(ts: datetime) -> datetime:
    ts = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


# ---------------- métadonnées ----------------
@_ttl_cache(600)
def countries_with_data(pollutant: str) -> list[str]:
    return sorted({p.name.split("=")[1] for p in READINGS_DIR.glob(f"pollutant={pollutant}/year=*/month=*/country=*")})


@_ttl_cache(300)
def time_range(pollutant: str) -> tuple[datetime | None, datetime | None]:
    months = _months(pollutant)
    if not months:
        return None, None
    first = _con().execute(f"SELECT CAST(min(ts) AS TIMESTAMP) FROM '{_month_glob(pollutant, *months[0])}'"
                           " WHERE quality = 'ok'").fetchone()[0]
    last = _con().execute(f"SELECT CAST(max(ts) AS TIMESTAMP) FROM '{_month_glob(pollutant, *months[-1])}'"
                          " WHERE quality = 'ok'").fetchone()[0]
    return first.replace(tzinfo=UTC), last.replace(tzinfo=UTC)


@_ttl_cache(3600)
def stations(pollutant: str) -> list[dict]:
    """Stations qui ont au moins une mesure de ce polluant dans le lake."""
    ids = f"SELECT DISTINCT station_id FROM read_parquet('{(READINGS_DIR / f'pollutant={pollutant}').as_posix()}/*/*/*/*.parquet')"
    df = _con().execute(f"""
        SELECT id, name, city, country, lat, lon, station_type, area
        FROM '{STATIONS.as_posix()}' WHERE id IN ({ids}) ORDER BY id
    """).df()
    return df.astype(object).where(df.notna(), None).to_dict(orient="records")


# ---------------- mesures ----------------
_snap_cache: dict[tuple[str, datetime], tuple[float, list, list]] = {}


def snapshot(pollutant: str, ts: datetime) -> tuple[list[str], list[float]]:
    """Valeur propre de chaque station à l'heure ts (UTC). Renvoie (identifiants, valeurs)."""
    ts = _utc(ts)
    key = (pollutant, ts)
    hit = _snap_cache.get(key)
    recent = datetime.now(UTC) - ts < RECENT
    if hit and (not recent or time.time() - hit[0] < 300):
        return hit[1], hit[2]
    glob = _month_glob(pollutant, ts.year, ts.month)
    if glob is None:
        return [], []
    rows = _con().execute(f"""
        SELECT station_id, round(value, 1) FROM '{glob}'
        WHERE ts = ? AND quality = 'ok' ORDER BY station_id
    """, [ts]).fetchall()
    ids, vals = [r[0] for r in rows], [r[1] for r in rows]
    if len(_snap_cache) > 3000:
        _snap_cache.clear()
    _snap_cache[key] = (time.time(), ids, vals)
    return ids, vals


def series(station_id: str, pollutant: str, start: datetime, end: datetime) -> list[tuple[datetime, float]]:
    start, end = _utc(start), _utc(end)
    globs = _month_globs(pollutant, start, end)
    if not globs:
        return []
    files = "[" + ", ".join(f"'{g}'" for g in globs) + "]"
    return _con().execute(f"""
        SELECT CAST(ts AS TIMESTAMP), round(value, 1) FROM read_parquet({files})
        WHERE station_id = ? AND ts >= ? AND ts <= ? AND quality = 'ok' ORDER BY ts
    """, [station_id, start, end]).fetchall()


# ---------------- prévisions ----------------
@lru_cache(maxsize=4)
def _read_forecast(path: str, mtime: float) -> pd.DataFrame:
    df = pd.read_parquet(path)
    df["target_ts"] = pd.to_datetime(df["target_ts"], utc=True)
    df["issued_at"] = pd.to_datetime(df["issued_at"], utc=True)
    return df


def latest_forecast() -> pd.DataFrame | None:
    files = sorted(FORECAST_DIR.glob("*.parquet"), key=lambda f: f.stat().st_mtime)
    if not files:
        return None
    f: Path = files[-1]
    return _read_forecast(str(f), f.stat().st_mtime)


def forecast_info(pollutant: str) -> dict | None:
    fc = latest_forecast()
    if fc is None or fc.empty:
        return None
    fc = fc[fc["pollutant"] == pollutant]
    if fc.empty:
        return None
    return {"issued_at": fc["issued_at"].max().to_pydatetime(), "until": fc["target_ts"].max().to_pydatetime(),
            "model_version": str(fc["model_version"].iloc[0])}


def forecast_snapshot(pollutant: str, ts: datetime) -> tuple[list[str], list[float]]:
    fc = latest_forecast()
    if fc is None:
        return [], []
    sel = fc[(fc["pollutant"] == pollutant) & (fc["target_ts"] == pd.Timestamp(_utc(ts)))].sort_values("station_id")
    return sel["station_id"].tolist(), sel["value"].round(1).tolist()


def forecast_series(station_id: str, pollutant: str) -> list[tuple[datetime, float]]:
    fc = latest_forecast()
    if fc is None:
        return []
    sel = fc[(fc["pollutant"] == pollutant) & (fc["station_id"] == station_id)].sort_values("target_ts")
    return list(zip(sel["target_ts"].dt.to_pydatetime(), sel["value"].round(1)))
