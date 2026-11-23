"""Client du service de téléchargement de l'EEA (Agence européenne pour l'environnement).

Doc / Swagger : https://eeadmz1-downloads-api-appservice.azurewebsites.net/swagger
Pas de clé API. Le service ne renvoie pas les mesures directement : il renvoie une liste d'URL
de fichiers Parquet (un fichier = une série complète d'un point de mesure). On télécharge ensuite
ces fichiers tels quels dans data/raw/eea/ (contrat A : données brutes, jamais modifiées).

Pour tenir le volume (des milliers de fichiers, plusieurs Go) :
- téléchargements en parallèle, mais limités (config.DOWNLOAD_CONCURRENCY) ;
- écriture en streaming sur disque (rien n'est gardé en mémoire) dans un .part, renommé à la fin :
  un téléchargement interrompu ne laisse jamais un fichier corrompu ;
- reprise : un fichier déjà présent n'est pas retéléchargé, et pour les données qui changent
  (E2a) on envoie l'ETag connu → le serveur répond 304 si rien n'a changé ;
- nouvelles tentatives avec attente croissante en cas d'erreur réseau, 429 ou 5xx.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import zipfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from airwatch import config

log = logging.getLogger(__name__)

EEA_RAW_DIR = config.RAW_DIR / "eea"
METADATA_CSV = EEA_RAW_DIR / "metadata" / "DataExtract.csv"
_RETRY_STATUS = {429, 500, 502, 503, 504}


@dataclass
class DownloadStats:
    downloaded: int = 0
    unchanged: int = 0
    failed: int = 0
    bytes: int = 0

    def __add__(self, o: DownloadStats) -> DownloadStats:
        return DownloadStats(self.downloaded + o.downloaded, self.unchanged + o.unchanged,
                             self.failed + o.failed, self.bytes + o.bytes)


class EEAClient:
    def __init__(self) -> None:
        self.http = httpx.Client(base_url=config.EEA_API_URL, timeout=120)

    # ---------- catalogue ----------
    def countries(self) -> list[str]:
        """Codes ISO des pays disponibles (≈ 40 pays européens)."""
        r = self.http.get("/Country")
        r.raise_for_status()
        return sorted(c["countryCode"] for c in r.json())

    def parquet_urls(self, country: str, pollutant: str, dataset: int) -> list[str]:
        """URL des fichiers Parquet d'un pays, pour un polluant (code interne : pm25/pm10) et un jeu."""
        notation, _ = config.EEA_POLLUTANTS[pollutant]
        body = {"countries": [country], "cities": [], "pollutants": [notation], "dataset": dataset,
                "source": "API", "aggregationType": "hour"}
        r = _with_retry_sync(lambda: self.http.post("/ParquetFile/urls", json=body))
        return [line.strip() for line in r.text.splitlines() if line.strip().startswith("http")]

    def download_metadata(self) -> Path:
        """Fiche de chaque point de mesure : station, coordonnées, ville, fuseau horaire…"""
        r = _with_retry_sync(lambda: httpx.get(config.EEA_METADATA_URL, timeout=300, follow_redirects=True))
        METADATA_CSV.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
            tmp = METADATA_CSV.with_suffix(".part")
            with z.open(name) as src, open(tmp, "wb") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
            os.replace(tmp, METADATA_CSV)
        log.info("métadonnées EEA → %s", METADATA_CSV)
        return METADATA_CSV


def dataset_dir(dataset: int) -> Path:
    return EEA_RAW_DIR / config.EEA_DATASETS[dataset]


def local_path(url: str, dataset: int) -> Path:
    """.../airquality-p/FR/SPO-FR01012_5.parquet → data/raw/eea/e2a/FR/SPO-FR01012_5.parquet"""
    country, filename = url.rstrip("/").split("/")[-2:]
    return dataset_dir(dataset) / country / filename


def download_files(urls: list[str], dataset: int, check_updates: bool) -> DownloadStats:
    """Télécharge une liste de fichiers d'un même jeu. check_updates=False : saute les fichiers déjà là."""
    return asyncio.run(_download_all(urls, dataset, check_updates))


# ---------- implémentation ----------
def _with_retry_sync(call, attempts: int = 7) -> httpx.Response:
    import time

    for i in range(attempts):  # attentes : 2, 4, 8, 16, 32, 64 s
        try:
            r = call()
            if r.status_code not in _RETRY_STATUS:
                r.raise_for_status()
                return r
        except httpx.TransportError as e:
            if i == attempts - 1:
                raise
            log.warning("erreur réseau (%s), nouvel essai", e)
        time.sleep(2 ** (i + 1))
    r.raise_for_status()
    return r


def _load_etags(folder: Path) -> dict[str, str]:
    f = folder / "_etags.json"
    return json.loads(f.read_text()) if f.exists() else {}


def _save_etags(folder: Path, etags: dict[str, str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "_etags.json.part"
    tmp.write_text(json.dumps(etags, indent=0, sort_keys=True))
    os.replace(tmp, folder / "_etags.json")


async def _download_all(urls: list[str], dataset: int, check_updates: bool) -> DownloadStats:
    folders = {local_path(u, dataset).parent for u in urls}
    etags = {f: _load_etags(f) for f in folders}
    sem = asyncio.Semaphore(config.DOWNLOAD_CONCURRENCY)
    stats = DownloadStats()
    limits = httpx.Limits(max_connections=config.DOWNLOAD_CONCURRENCY)

    async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=300), limits=limits) as http:
        async def one(url: str) -> None:
            dest = local_path(url, dataset)
            known = etags[dest.parent].get(dest.name)
            if dest.exists() and known and not check_updates:
                stats.unchanged += 1
                return
            headers = {"If-None-Match": known} if dest.exists() and known else {}
            async with sem:
                for attempt in range(5):
                    try:
                        result = await _fetch(http, url, dest, headers)
                        break
                    except (httpx.TransportError, _Retry) as e:
                        if attempt == 4:
                            log.error("échec %s : %s", url, e)
                            stats.failed += 1
                            return
                        await asyncio.sleep(2 ** attempt)
            if result is None:
                stats.unchanged += 1
            else:
                etag, size = result
                etags[dest.parent][dest.name] = etag
                stats.downloaded += 1
                stats.bytes += size
            done = stats.downloaded + stats.unchanged + stats.failed
            if done % 200 == 0:
                log.info("  %d/%d fichiers (%.0f Mo téléchargés)", done, len(urls), stats.bytes / 1e6)

        await asyncio.gather(*(one(u) for u in urls))

    for folder, tags in etags.items():
        _save_etags(folder, tags)
    return stats


class _Retry(Exception):
    pass


async def _fetch(http: httpx.AsyncClient, url: str, dest: Path, headers: dict) -> tuple[str, int] | None:
    """Télécharge url → dest. Renvoie (etag, taille), ou None si inchangé (304)."""
    async with http.stream("GET", url, headers=headers) as r:
        if r.status_code == 304:
            return None
        if r.status_code in _RETRY_STATUS:
            raise _Retry(f"HTTP {r.status_code}")
        r.raise_for_status()
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        size = 0
        with open(tmp, "wb") as f:  # noqa: ASYNC230 (écriture disque locale, négligeable)
            async for chunk in r.aiter_bytes(1 << 16):
                f.write(chunk)
                size += len(chunk)
        os.replace(tmp, dest)
        return r.headers.get("etag", ""), size
