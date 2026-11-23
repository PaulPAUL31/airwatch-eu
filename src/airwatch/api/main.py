"""Point d'entrée FastAPI.  uvicorn airwatch.api.main:app --reload
→ carte : http://localhost:8000/   ·   doc de l'API : http://localhost:8000/docs"""
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from psycopg import OperationalError

from airwatch import config
from airwatch.api.routes import cities, mapdata, stations
from airwatch.api.schemas import Health
from airwatch.storage import repository

app = FastAPI(title="AirWatch EU API", version="0.3.0",
              description="Mesures (EEA, nettoyées) et prévisions à 24 h des PM2.5 / PM10 en Europe.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"], allow_headers=["*"])
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.include_router(stations.router)
app.include_router(cities.router)
app.include_router(mapdata.router)


@app.exception_handler(OperationalError)
def db_down(_: Request, exc: OperationalError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": "base de données indisponible"})


@app.get("/health", response_model=Health)
def health() -> Health:
    return Health(status="ok", db="ok" if repository.db_ok() else "indisponible")


# L'interface (frontend/) est servie par l'API elle-même en développement : un seul serveur à lancer.
FRONTEND = config.ROOT_DIR / "frontend"
if FRONTEND.is_dir():
    app.mount("/ui", StaticFiles(directory=FRONTEND, html=True), name="ui")

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/ui/")
