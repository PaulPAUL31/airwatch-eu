"""Routes /map : données de la carte interactive (frontend/).

Lit le data lake (historique complet depuis 2013) et le dernier fichier de prévisions, pas la base :
la base ne garde que les données récentes. Réponses compactes (listes parallèles) car la carte en
demande une à chaque mouvement de la barre de temps.
"""
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response

from airwatch import config
from airwatch.storage import lake

router = APIRouter(prefix="/map", tags=["map"])
Pollutant = Literal["pm25", "pm10"]


def _iso(ts: datetime | None) -> str | None:
    if ts is None:
        return None
    ts = ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@router.get("/meta")
def meta(pollutant: Pollutant = "pm25") -> dict:
    """Pays couverts, période disponible, prévision en cours, bandes de couleur (indice EAQI)."""
    first, last = lake.time_range(pollutant)
    fc = lake.forecast_info(pollutant)
    return {
        "pollutant": pollutant,
        "countries": lake.countries_with_data(pollutant),
        "first_ts": _iso(first), "last_ts": _iso(last),
        "forecast": {"issued_at": _iso(fc["issued_at"]), "until": _iso(fc["until"]),
                     "model_version": fc["model_version"]} if fc else None,
        "bands": config.EAQI_BANDS[pollutant], "labels": config.EAQI_LABELS,
        "limits_24h": config.DAILY_LIMITS.get(pollutant),
    }


@router.get("/stations")
def stations(pollutant: Pollutant = "pm25") -> dict:
    """Toutes les stations ayant mesuré ce polluant, en GeoJSON."""
    feats = [{"type": "Feature", "id": i, "geometry": {"type": "Point", "coordinates": [s["lon"], s["lat"]]},
              "properties": {k: s[k] for k in ("id", "name", "city", "country", "station_type", "area")}}
             for i, s in enumerate(lake.stations(pollutant))]
    return {"type": "FeatureCollection", "features": feats}


@router.get("/snapshot")
def snapshot(response: Response, pollutant: Pollutant = "pm25",
             ts: Annotated[datetime, Query(description="heure UTC, ex. 2024-01-15T12:00:00Z")] = ...) -> dict:
    """Valeur de chaque station à une heure donnée : mesurée (passé) ou prévue (24 h à venir)."""
    ts = (ts if ts.tzinfo else ts.replace(tzinfo=UTC)).astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    _, last = lake.time_range(pollutant)
    kind = "mesure"
    if last is not None and ts > last:
        ids, vals = lake.forecast_snapshot(pollutant, ts)
        kind = "prevision"
    else:
        ids, vals = lake.snapshot(pollutant, ts)
    if last is not None and last - ts > lake.RECENT:   # le passé lointain ne change plus : cache navigateur
        response.headers["Cache-Control"] = "public, max-age=86400"
    vals_ok = [v for v in vals if v is not None]
    return {"ts": _iso(ts), "kind": kind, "ids": ids, "values": vals,
            "stats": {"n": len(vals_ok), "mean": round(sum(vals_ok) / len(vals_ok), 1) if vals_ok else None,
                      "max": max(vals_ok) if vals_ok else None}}


@router.get("/series/{station_id}")
def series(station_id: str, pollutant: Pollutant = "pm25",
           center: Annotated[datetime | None, Query(description="heure au centre ; défaut : maintenant")] = None,
           hours: Annotated[int, Query(ge=6, le=24 * 31)] = 72) -> dict:
    """Courbe d'une station autour d'une heure : mesures (±hours) + dernière prévision si elle tombe dedans."""
    center = center or datetime.now(UTC)
    center = center if center.tzinfo else center.replace(tzinfo=UTC)
    start, end = center - timedelta(hours=hours), center + timedelta(hours=hours)
    measured = lake.series(station_id, pollutant, start, end)
    fc = [(t, v) for t, v in lake.forecast_series(station_id, pollutant) if start <= t <= end + timedelta(hours=24)]
    if not measured and not fc and station_id not in {s["id"] for s in lake.stations(pollutant)}:
        raise HTTPException(404, f"station inconnue : {station_id}")
    return {"station_id": station_id, "pollutant": pollutant,
            "measured": [[_iso(t), v] for t, v in measured], "forecast": [[_iso(t), v] for t, v in fc]}
