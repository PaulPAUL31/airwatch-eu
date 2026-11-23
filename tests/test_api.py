"""API (contrat D). Les tests qui lisent la base sont sautés si TimescaleDB n'est pas lancée."""
import pytest
from fastapi.testclient import TestClient

from airwatch.api.main import app
from airwatch.processing.aggregate import eaqi_level
from airwatch.storage import lake, repository

client = TestClient(app)
needs_db = pytest.mark.skipif(not repository.db_ok(), reason="TimescaleDB non lancée")


def test_eaqi_levels():
    assert eaqi_level("pm25", 3) == 1
    assert eaqi_level("pm25", 5) == 1      # borne incluse dans le niveau inférieur
    assert eaqi_level("pm25", 12) == 2
    assert eaqi_level("pm25", 500) == 6
    assert eaqi_level("pm10", 100) == 3
    assert eaqi_level("pm25", None) is None


def test_health():
    r = client.get("/health").json()
    assert r["status"] == "ok" and r["db"] in {"ok", "indisponible"}


def test_unknown_pollutant_rejected():
    assert client.get("/stations", params={"pollutant": "xyz"}).status_code == 422


@needs_db
def test_stations_and_station_endpoints():
    stations = client.get("/stations", params={"country": "DE"}).json()
    if not stations:
        pytest.skip("aucune mesure récente en base")
    s = stations[0]
    assert {"id", "lat", "lon", "last_value", "eaqi"} <= s.keys()
    assert all(x["country"] == "DE" for x in stations)
    readings = client.get(f"/stations/{s['id']}/readings").json()
    assert readings and all(r["quality"] == "ok" for r in readings)
    fc = client.get(f"/stations/{s['id']}/forecast")
    if fc.status_code == 200:
        assert len(fc.json()["values"]) == 24


@needs_db
def test_unknown_station_404():
    assert client.get("/stations/eea:NEXISTEPAS/readings").status_code == 404


@needs_db
def test_city_summary():
    assert client.get("/cities/VilleQuiNExistePas/summary").status_code == 404
    r = client.get("/cities/Berlin/summary")
    if r.status_code == 200:
        body = r.json()
        assert body["who_limit"] == 15 and body["n_stations"] >= 1


# ---------- carte (lit le data lake, pas la base) ----------

needs_lake = pytest.mark.skipif(not lake.countries_with_data("pm25"), reason="data lake vide")


@needs_lake
def test_map_meta_and_stations():
    meta = client.get("/map/meta", params={"pollutant": "pm25"}).json()
    assert meta["countries"] and meta["first_ts"] < meta["last_ts"] and len(meta["bands"]) == 5
    geo = client.get("/map/stations", params={"pollutant": "pm25"}).json()
    assert geo["type"] == "FeatureCollection" and geo["features"]
    assert {"id", "name", "country"} <= geo["features"][0]["properties"].keys()


@needs_lake
def test_map_snapshot_past_and_future():
    meta = client.get("/map/meta").json()
    snap = client.get("/map/snapshot", params={"ts": meta["last_ts"]}).json()
    assert snap["kind"] == "mesure" and len(snap["ids"]) == len(snap["values"]) > 0
    old = client.get("/map/snapshot", params={"ts": "2019-06-01T12:00:00Z"}).json()
    assert old["kind"] == "mesure" and old["stats"]["n"] > 0
    if meta["forecast"]:
        fut = client.get("/map/snapshot", params={"ts": meta["forecast"]["until"]}).json()
        assert fut["kind"] == "prevision" and fut["stats"]["n"] > 0


@needs_lake
def test_map_series():
    meta = client.get("/map/meta").json()
    sid = client.get("/map/snapshot", params={"ts": meta["last_ts"]}).json()["ids"][0]
    r = client.get(f"/map/series/{sid}", params={"center": meta["last_ts"], "hours": 48}).json()
    assert r["measured"] and all(len(p) == 2 for p in r["measured"])
    assert client.get("/map/series/eea:NEXISTEPAS").status_code == 404


def test_ui_served():
    r = client.get("/ui/")
    assert r.status_code == 200 and "AirWatch EU" in r.text
