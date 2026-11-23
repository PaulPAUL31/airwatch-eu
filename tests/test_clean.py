"""Règles de nettoyage (processing/clean.py), une par test, sur des séries fabriquées à la main."""
import numpy as np
import pandas as pd

from airwatch.processing import clean
from airwatch.processing.clean import CLEAN_COLUMNS


def _series(values, pollutant="pm10", start="2025-03-01 00:00", station="eea:X"):
    ts = pd.date_range(start, periods=len(values), freq="h", tz="UTC")
    return pd.DataFrame({"station_id": station, "pollutant": pollutant, "ts": ts, "value": values})


def _none(xs):
    return [None if pd.isna(x) else x for x in xs]


def _flags(df):
    out = clean.flag_outliers(df).sort_values(["pollutant", "ts"])
    return _none(out["flag"]), list(out["quality"]), list(out["value"])


def test_contract_b_columns_and_types():
    raw = _series([10.0, 12.0, 11.0]).assign(unit="ug.m-3")
    out = clean.clean(raw)
    assert list(out.columns[: len(CLEAN_COLUMNS)]) == CLEAN_COLUMNS
    assert set(out["quality"]) <= {"ok", "suspect"}
    assert str(out["ts"].dt.tz) == "UTC"


def test_negative_values():
    flags, quality, values = _flags(_series([5.0, -0.5, -3.0, 5.0]))
    assert flags == [None, "negatif_corrige", "negatif", None]
    assert quality == ["ok", "ok", "suspect", "ok"]
    assert values[1] == 0.0  # petit négatif ramené à 0


def test_out_of_range():
    flags, _, _ = _flags(_series([20.0, 1500.0, 20.0]))
    assert flags[1] == "hors_limites"


def test_stuck_sensor():
    vals = [10.0] * 3 + [17.0] * 30 + [11.0, 9.0]
    flags, _, _ = _flags(_series(vals))
    assert flags[3:33] == ["bloque"] * 30
    assert flags[0] is None and flags[-1] is None
    # au plancher de détection (≤ 2 µg/m³) : on ne touche pas
    flags, _, _ = _flags(_series([1.0] * 30))
    assert set(flags) == {None}


def test_isolated_spike_but_not_new_year():
    vals = [20.0, 22.0, 21.0, 400.0, 23.0, 20.0, 22.0]
    flags, _, _ = _flags(_series(vals))
    assert flags == [None, None, None, "pic_isole", None, None, None]
    # même pic la nuit du Nouvel An : ce sont les feux d'artifice, c'est réel
    flags, _, _ = _flags(_series(vals, start="2025-12-31 20:00"))
    assert set(flags) == {None}
    # un épisode qui dure plusieurs heures n'est pas un pic isolé
    flags, _, _ = _flags(_series([20.0, 22.0, 150.0, 400.0, 300.0, 120.0, 22.0]))
    assert set(flags) == {None}


def test_pm25_greater_than_pm10():
    df = pd.concat([_series([10.0, 30.0], "pm25"), _series([20.0, 20.0], "pm10")])
    out = clean.flag_outliers(df).sort_values(["ts", "pollutant"])
    assert _none(out["flag"]) == [None, None, "pm25_sup_pm10", "pm25_sup_pm10"]


def test_units_and_time():
    raw = pd.DataFrame({
        "station_id": ["eea:X", "eea:X"], "pollutant": ["pm10", "no2"],
        "ts": ["2025-03-01 10:20", "2025-03-01 10:00"], "tz_offset_h": [1, 1],
        "value": [0.02, 10.0], "unit": ["mg.m-3", "ppb"],
    })
    out = clean.normalize_time(clean.normalize_units(raw)).sort_values("pollutant")
    assert np.allclose(out["value"], [10.0 * 46.01 / 24.04, 20.0])
    assert (out["ts"] == pd.Timestamp("2025-03-01 09:00", tz="UTC")).all()


def test_deduplicate_keeps_latest():
    df = pd.DataFrame({"station_id": "eea:X", "pollutant": "pm10",
                       "ts": pd.to_datetime(["2025-03-01 10:00"] * 2, utc=True),
                       "value": [10.0, 12.0], "fetched_at": pd.to_datetime(["2025-03-01", "2025-03-02"])})
    assert list(clean.deduplicate(df)["value"]) == [12.0]
