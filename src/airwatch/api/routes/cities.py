"""Routes /cities : résumé du jour par ville, comparé aux limites OMS / UE 2030."""
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query

from airwatch import config
from airwatch.api.schemas import CitySummary
from airwatch.processing.aggregate import eaqi_label, eaqi_level
from airwatch.storage import repository

router = APIRouter(prefix="/cities", tags=["cities"])


@router.get("/{city}/summary", response_model=CitySummary)
def summary(city: str, pollutant: Literal["pm25", "pm10"] = "pm25",
            day: Annotated[date | None, Query(description="jour UTC ; défaut : le dernier mesuré")] = None):
    r = repository.get_city_summary(city, pollutant, day)
    if r is None:
        raise HTTPException(404, f"ville inconnue : {city}")
    limits = config.DAILY_LIMITS.get(pollutant, {})
    level = eaqi_level(pollutant, r["daily_mean"])
    return CitySummary(city=r["city"], country=r["country"], pollutant=pollutant, day=r["day"],
                       daily_mean=r["daily_mean"], n_stations=r["n_stations"] or 0, n_hours=r["n_hours"],
                       who_limit=limits.get("who"), eu2030_limit=limits.get("eu_2030"),
                       hours_above_limit=r["hours_above_limit"], eaqi=level, eaqi_label=eaqi_label(level))
