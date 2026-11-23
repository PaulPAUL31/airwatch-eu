"""Client de l'API OpenAQ v3.

Doc : https://docs.openaq.org — clé gratuite à créer sur explore.openaq.org,
envoyée dans l'en-tête `X-API-Key`. Respecter la limite de requêtes (gérer le code 429).
"""
import httpx

from airwatch import config


class OpenAQClient:
    def __init__(self, api_key: str = config.OPENAQ_API_KEY):
        self.http = httpx.Client(base_url=config.OPENAQ_BASE_URL, headers={"X-API-Key": api_key}, timeout=30)

    def locations(self, country: str) -> list[dict]:
        """Toutes les stations d'un pays (gérer la pagination : page / limit)."""
        raise NotImplementedError

    def latest(self, location_id: int) -> list[dict]:
        """Dernière valeur de chaque capteur d'une station."""
        raise NotImplementedError

    def hours(self, sensor_id: int, date_from: str, date_to: str) -> list[dict]:
        """Moyennes horaires d'un capteur sur une période (pour l'historique)."""
        raise NotImplementedError
