"""Formats des réponses de l'API (contrat D). FastAPI s'en sert pour la doc /docs."""
from datetime import date, datetime

from pydantic import BaseModel, Field


class Health(BaseModel):
    status: str
    db: str


class Station(BaseModel):
    id: str
    name: str | None
    city: str | None
    country: str
    lat: float
    lon: float
    station_type: str | None = Field(None, description="traffic / background / industrial")
    area: str | None = Field(None, description="urban / suburban / rural…")
    pollutant: str
    last_ts: datetime | None = Field(None, description="heure (UTC) de la dernière mesure propre")
    last_value: float | None = Field(None, description="µg/m³")
    mean_24h: float | None = Field(None, description="moyenne des 24 h précédant la dernière mesure, µg/m³")
    eaqi: int | None = Field(None, description="indice européen 1 (bon) à 6 (extrêmement mauvais), sur mean_24h")
    eaqi_label: str | None = None
    forecast_max_24h: float | None = Field(None, description="maximum prévu sur les 24 prochaines heures")


class Reading(BaseModel):
    ts: datetime
    value: float
    quality: str = Field(description="ok / suspect")
    flag: str | None = Field(None, description="raison si suspect : bloque, pic_isole, pm25_sup_pm10…")


class Point(BaseModel):
    ts: datetime
    value: float


class Forecast(BaseModel):
    station_id: str
    pollutant: str
    issued_at: datetime = Field(description="heure des dernières données utilisées")
    model_version: str
    values: list[Point] = Field(description="24 valeurs horaires prévues (t+1 h … t+24 h), µg/m³")


class CitySummary(BaseModel):
    city: str
    country: str
    pollutant: str
    day: date
    daily_mean: float | None
    n_stations: int
    n_hours: int
    who_limit: float | None = Field(None, description="ligne directrice OMS 2021 sur 24 h")
    eu2030_limit: float | None = Field(None, description="valeur limite journalière UE à partir de 2030")
    hours_above_limit: int = Field(description="heures où la moyenne de la ville dépasse la limite OMS")
    eaqi: int | None = None
    eaqi_label: str | None = None
