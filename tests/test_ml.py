"""Pièces du passage à l'échelle : évaluation par morceaux, découpage en mois, mémoire."""
from datetime import date

import numpy as np
import pandas as pd

from airwatch.ml import evaluate, train
from airwatch.processing.eea_lake import months_since


def _pairs(n, seed):
    rng = np.random.default_rng(seed)
    y0 = rng.uniform(1, 60, n)
    return pd.DataFrame({
        "y": y0 * rng.uniform(0.5, 1.5, n), "y0": y0, "m3": y0, "m24": y0,
        "yd24": y0 * rng.uniform(0.6, 1.4, n), "h": rng.integers(1, 25, n),
        "type_code": rng.integers(0, 3, n), "country": rng.choice(["DE", "LV"], n),
    })


def test_accumulator_equals_direct_computation():
    a, b = _pairs(5000, 1), _pairs(3000, 2)
    pa, pb = a["y0"].to_numpy() * 1.05, b["y0"].to_numpy() * 0.95
    acc = evaluate.Accumulator("pm25")
    acc.add(a, pa)
    acc.add(b, pb)
    rep = acc.report()
    both = pd.concat([a, b])
    pred = np.concatenate([pa, pb])
    assert rep["global"]["n"] == 8000
    assert np.isclose(rep["global"]["mae_model"], np.mean(np.abs(pred - both["y"])), atol=1e-3)
    de = both["country"].to_numpy() == "DE"
    assert np.isclose(rep["par_pays"]["DE"]["mae_model"], np.mean(np.abs(pred[de] - both["y"].to_numpy()[de])),
                      atol=1e-3)
    assert len(rep["par_horizon"]) == 24


def test_months_since():
    m = months_since(date(2025, 11, 20))
    assert m[:3] == [(2025, 11), (2025, 12), (2026, 1)]
    assert m == sorted(m) and len(set(m)) == len(m)


def test_profiles_and_ram():
    assert {"test", "small", "full", "max"} <= set(train.PROFILES)
    assert train.PROFILES["max"].num_leaves > train.PROFILES["small"].num_leaves
    assert train.available_ram() > 0 and train._max_rows() > 0
