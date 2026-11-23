"""Routes /stations : liste pour la carte, séries pour les graphes, prévisions."""
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query

from airwatch.api.schemas import Forecast, Point, Reading, Station
from airwatch.processing.aggregate import eaqi_label, eaqi_level
from airwatch.storage import repository

router = APIRouter(prefix="/stations", tags=["stations"])
Pollutant = Literal["pm25", "pm10"]


def _check_station(station_id: str) -> None:
    if repository.get_station(station_id) is None:
        raise HTTPException(404, f"station inconnue : {station_id}")


@router.get("", response_model=list[Station])
def list_stations(country: Annotated[str | None, Query(description="code ISO, ex. DE")] = None,
                  pollutant: Pollutant = "pm25"):
    """Stations ayant mesuré ce polluant dans les dernières 48 h, avec dernière valeur, indice EAQI
    et maximum prévu sur 24 h."""
    out = []
    for r in repository.get_latest_by_station(pollutant, country):
        level = eaqi_level(pollutant, r["mean_24h"])
        out.append(Station(**r, pollutant=pollutant, eaqi=level, eaqi_label=eaqi_label(level)))
    return out


@router.get("/{station_id}/readings", response_model=list[Reading])
def readings(station_id: str, pollutant: Pollutant = "pm25",
             start: Annotated[datetime | None, Query(description="défaut : il y a 7 jours")] = None,
             end: Annotated[datetime | None, Query(description="défaut : maintenant")] = None,
             include_suspect: Annotated[bool, Query(description="inclure les mesures suspectes")] = False):
    """Série horaire mesurée (UTC)."""
    _check_station(station_id)
    end = end or datetime.now(UTC)
    start = start or end - timedelta(days=7)
    if end - start > timedelta(days=400):
        raise HTTPException(400, "période trop longue (400 jours max)")
    return repository.get_readings(station_id, pollutant, start, end, include_suspect)


@router.get("/{station_id}/forecast", response_model=Forecast)
def forecast(station_id: str, pollutant: Pollutant = "pm25"):
    """Dernière prévision émise pour la station : 24 valeurs horaires."""
    _check_station(station_id)
    fc = repository.get_forecast(station_id, pollutant)
    if fc.empty:
        raise HTTPException(404, "pas de prévision pour cette station (pays non couvert par le modèle ?)")
    return Forecast(station_id=station_id, pollutant=pollutant, issued_at=fc["issued_at"].iloc[0],
                    model_version=fc["model_version"].iloc[0],
                    values=[Point(ts=t, value=v) for t, v in zip(fc["target_ts"], fc["value"])])
