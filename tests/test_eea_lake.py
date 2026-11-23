"""Transformation EEA brut → contrat B, sur de petits fichiers fabriqués à la main."""
from datetime import datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from airwatch.processing import clean, eea_lake


def _raw(path, rows):
    cols = ["Samplingpoint", "Pollutant", "Start", "Value", "Unit", "AggType", "Validity", "ResultTime"]
    table = pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)})
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path)


@pytest.fixture
def lake(tmp_path, monkeypatch):
    sp = tmp_path / "sampling_points.parquet"
    pq.write_table(pa.table({
        "spo_id": ["SPO-A", "SPO-B", "SPO-C"],
        "station_id": ["eea:XX1", "eea:XX1", "eea:XX2"],
        "pollutant": ["pm10", "pm10", "pm25"],
        "tz_offset_h": [1, 1, 2],
    }), sp)
    monkeypatch.setattr(eea_lake, "SAMPLING_POINTS", sp)
    t, rt = datetime(2025, 3, 1, 10), datetime(2025, 3, 2)
    _raw(tmp_path / "e1a" / "XX" / "a.parquet", [
        ("XX/SPO-A", 5, t, 20.0, "ug.m-3", "hour", 1, rt),
        ("XX/SPO-A", 5, datetime(2025, 3, 1, 11), 99.0, "ug.m-3", "hour", -1, rt),  # invalide
        ("XX/SPO-A", 5, datetime(2025, 3, 1, 12), 5.0, "ug.m-3", "day", 1, rt),     # pas horaire
    ])
    _raw(tmp_path / "e2a" / "XX" / "a.parquet", [
        ("XX/SPO-A", 5, t, 25.0, "ug.m-3", "hour", 1, rt),  # même heure que E1a → ignorée
        ("XX/SPO-B", 5, t, 30.0, "ug.m-3", "hour", 1, rt),  # 2e appareil de la station XX1
        ("XX/SPO-C", 6001, t, -2.0, "ug.m-3", "hour", 1, rt),
        ("XX/SPO-Z", 6001, t, 8.0, "ug.m-3", "hour", 1, rt),  # absent des métadonnées
    ])
    con = eea_lake.connect()
    globs = [(tmp_path / d / "XX" / "*.parquet").as_posix() for d in ("e1a", "e2a")]
    return con.execute(f"""
        SELECT station_id, pollutant, strftime(ts, '%Y-%m-%d %H:%M') AS ts, value, quality, flag, n_points, verified
        FROM ({clean.flags_sql(eea_lake.readings_sql(globs))}) ORDER BY station_id
    """).fetchall()


def test_output(lake):
    assert lake == [
        # E1a (20) prioritaire sur E2a (25), moyenné avec SPO-B (30) ; UTC+01 → 09:00 UTC
        ("eea:XX1", "pm10", "2025-03-01 09:00", 25.0, "ok", None, 2, False),
        # UTC+02 → 08:00 UTC ; valeur négative → suspect
        ("eea:XX2", "pm25", "2025-03-01 08:00", -2.0, "suspect", "negatif", 1, False),
    ]
