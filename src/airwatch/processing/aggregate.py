"""Agrégats pour l'API et les KPI du slide 3 : moyenne journalière par ville, heures au-dessus d'une
limite, indice européen de qualité de l'air (EAQI). Versions pandas (notebooks, tests) ; l'API fait
les mêmes calculs en SQL dans storage/repository.py."""
from __future__ import annotations

import bisect

import pandas as pd

from airwatch import config


def eaqi_level(pollutant: str, value: float | None) -> int | None:
    """Indice européen 1 (bon) à 6 (extrêmement mauvais), d'après les bandes de config.EAQI_BANDS
    (à appliquer à une moyenne sur 24 h)."""
    if value is None or pd.isna(value) or pollutant not in config.EAQI_BANDS:
        return None
    return bisect.bisect_left(config.EAQI_BANDS[pollutant], value) + 1


def eaqi_label(level: int | None) -> str | None:
    return config.EAQI_LABELS[level - 1] if level else None


def daily_city_means(clean: pd.DataFrame, stations: pd.DataFrame) -> pd.DataFrame:
    """clean : contrat B ; stations : id, city, country. → city, country, pollutant, day, mean, n_stations."""
    df = clean[clean["quality"] == "ok"].merge(stations[["id", "city", "country"]], left_on="station_id",
                                               right_on="id")
    df["day"] = pd.to_datetime(df["ts"], utc=True).dt.floor("D")
    return (df.groupby(["city", "country", "pollutant", "day"])
              .agg(mean=("value", "mean"), n_stations=("station_id", "nunique")).reset_index())


def hours_above_limit(clean: pd.DataFrame, pollutant: str, limit: float) -> pd.DataFrame:
    """Nombre d'heures au-dessus de `limit` par station."""
    df = clean[(clean["pollutant"] == pollutant) & (clean["quality"] == "ok")]
    return (df.assign(above=df["value"] > limit).groupby("station_id")["above"].sum()
              .rename("hours_above").reset_index())
