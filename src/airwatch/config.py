"""Réglages lus dans .env — un seul endroit pour toute la config."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


ROOT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.getenv("DATA_DIR", ROOT_DIR / "data"))
RAW_DIR = DATA_DIR / "raw"      # copies exactes des fichiers sources (jamais modifiées)
CLEAN_DIR = DATA_DIR / "clean"  # data lake Parquet au format du contrat B

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://airwatch:airwatch@localhost:5432/airwatch")

# Pays (codes ISO à 2 lettres). Vide = toute l'Europe couverte par l'EEA.
COUNTRIES = _list("COUNTRIES", "")
POLLUTANTS = _list("POLLUTANTS", "pm25,pm10")

# --- EEA (Agence européenne pour l'environnement) ---
EEA_API_URL = "https://eeadmz1-downloads-api-appservice.azurewebsites.net"
EEA_METADATA_URL = (
    "https://discomap.eea.europa.eu/App/AQViewer/download?fqn=Airquality_Dissem.b2g.measurements&f=csv"
)
# Nos codes de polluants → notation EEA et code numérique (vocabulaire dd.eionet.europa.eu)
EEA_POLLUTANTS = {"pm25": ("PM2.5", 6001), "pm10": ("PM10", 5)}
# Jeux de données EEA : 1 = E2a (année en cours, non validé, mis à jour toutes les heures)
#                      2 = E1a (2013 → année dernière, validé)   3 = Airbase (2002–2012)
EEA_DATASETS = {1: "e2a", 2: "e1a", 3: "airbase"}

DOWNLOAD_CONCURRENCY = int(os.getenv("DOWNLOAD_CONCURRENCY", "8"))
# Mémoire max pour DuckDB : au-delà il écrit sur disque au lieu de planter
DUCKDB_MEMORY_LIMIT = os.getenv("DUCKDB_MEMORY_LIMIT", "4GB")
# La base ne garde que les données récentes (l'historique complet reste dans le data lake)
DB_HISTORY_DAYS = int(os.getenv("DB_HISTORY_DAYS", "730"))

# --- OpenAQ (non utilisé pour l'instant, gardé pour plus tard) ---
OPENAQ_API_KEY = os.getenv("OPENAQ_API_KEY", "")
OPENAQ_BASE_URL = "https://api.openaq.org/v3"

KAFKA_BOOTSTRAP =os.getenv("KAFKA_BOOTSTRAP", "localhost:9092")

MODELS_DIR = Path(os.getenv("MODELS_DIR", ROOT_DIR / "models"))

# Limites en µg/m³ (moyenne annuelle) — utilisées par l'API et le rapport
LIMITS = {
    "pm25": {"who": 5, "eu_2030": 10},
    "pm10": {"who": 15, "eu_2030": 20},
    "no2": {"who": 10, "eu_2030": 20},
}
# Limites journalières (moyenne sur 24 h) : lignes directrices OMS 2021 et directive (UE) 2024/2881
DAILY_LIMITS = {
    "pm25": {"who": 15, "eu_2030": 25},
    "pm10": {"who": 45, "eu_2030": 45},
}
# Indice européen de qualité de l'air (EAQI, EEA), bornes hautes des niveaux 1 à 5 (au-delà : 6),
# appliquées à la moyenne glissante sur 24 h. Bandes révisées en 2024 (alignées sur l'OMS 2021) :
# À VÉRIFIER avant le rendu sur https://airindex.eea.europa.eu (rapport ETC HE 2024/17).
EAQI_BANDS = {
    "pm25": [5, 15, 50, 90, 140],
    "pm10": [15, 45, 120, 195, 270],
}
EAQI_LABELS = ["bon", "correct", "moyen", "mauvais", "très mauvais", "extrêmement mauvais"]
