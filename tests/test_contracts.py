"""Tests des contrats entre parties. Si ces tests passent, les blocs s'emboîtent."""

CLEAN_COLUMNS = {"station_id", "pollutant", "ts", "value", "quality"}


def test_clean_output_matches_contract_b():
    """Le détail des règles est dans test_clean.py ; ici seulement le format de sortie."""
    import pandas as pd

    from airwatch.processing import clean

    raw = pd.DataFrame({"station_id": ["eea:X"] * 3, "pollutant": "pm25", "unit": "ug.m-3", "value": [3.0, 4.0, 5.0],
                        "ts": pd.date_range("2025-01-01", periods=3, freq="h", tz="UTC")})
    out = clean.clean(raw)
    assert CLEAN_COLUMNS <= set(out.columns) and set(out["quality"]) <= {"ok", "suspect"}


def _features_at(future_seed: int, t_star):
    """Variables à l'heure t* quand les valeurs APRÈS t* sont tirées au hasard (graine future_seed)."""
    from datetime import UTC, datetime

    import numpy as np
    import pandas as pd

    from airwatch.ml import features, preprocess

    ts = pd.date_range("2025-01-01", periods=400, freq="h", tz="UTC")
    rng_past, rng_future = np.random.default_rng(0), np.random.default_rng(future_seed)
    rows = []
    for st in ("eea:A", "eea:B"):
        past = rng_past.uniform(1, 50, (len(ts), 2))
        fut = rng_future.uniform(1, 50, (len(ts), 2))
        vals = np.where((ts > t_star)[:, None], fut, past)
        rows.append(pd.DataFrame({"station_id": st, "country": "DE", "ts": ts,
                                  "pm25": vals[:, 0], "pm10": vals[:, 1]}))
    grid = pd.concat(rows)  # noqa: F841 (lu par DuckDB)
    con = preprocess.connect("1GB")
    con.execute("CREATE TEMP TABLE grid AS SELECT station_id, country, ts, CAST(pm25 AS FLOAT) pm25, "
                "CAST(pm10 AS FLOAT) pm10 FROM grid")
    con.execute("CREATE TEMP TABLE stations_ml AS SELECT * FROM (VALUES "
                "('eea:A', 'DE', 'Europe/Berlin', 50.0, 8.0, 100.0, 1, 2), "
                "('eea:B', 'DE', 'Europe/Berlin', 50.1, 8.1, 120.0, 0, 1)) "
                "t(station_id, country, tz, lat, lon, altitude, type_code, area_code)")
    con.execute("CREATE TEMP TABLE neighbours AS SELECT * FROM (VALUES ('eea:A', 'eea:B', 10.0), "
                "('eea:B', 'eea:A', 10.0)) t(station_id, nb_id, km)")
    features.build_origin_features(con, "pm25")
    features.ensure_station_mean(con, "pm25", values={"eea:A": 10.0, "eea:B": 12.0})
    t = t_star.to_pydatetime().replace(tzinfo=UTC)
    df = con.sql(features.pairs_sql("pm25", t, t + (datetime(2000, 1, 1, 1) - datetime(2000, 1, 1)),
                                    mode="all")).df()
    return df.sort_values(["station_id", "h"]).reset_index(drop=True)


def test_features_do_not_leak_future():
    import pandas as pd

    from airwatch.ml.features import FEATURES

    t_star = pd.Timestamp("2025-01-10 12:00", tz="UTC")
    a, b = _features_at(1, t_star), _features_at(2, t_star)
    assert len(a) == 48  # 2 stations × 24 horizons
    assert not a["y"].equals(b["y"])  # la cible (future) change bien…
    pd.testing.assert_frame_equal(a[FEATURES], b[FEATURES])  # …mais aucune variable ne bouge
