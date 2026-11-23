# Architecture d'AirWatch EU

## Vue d'ensemble

```
            ┌───────────────┐   ┌───────────────┐   ┌──────────────┐   ┌──────────┐   ┌─────────────┐
 OpenAQ v3 ─►  1. ingest    ├──►  2. processing ├──►  3. storage   ├──►  4. ml    ├──►  5. api      ├──► frontend
 S3 / EEA  ─►  (collecte)   │   │  (nettoyage)  │   │ (TimescaleDB)│   │ (prévis.)│   │  (FastAPI)  │   (carte, graphes)
            └───────────────┘   └───────────────┘   └──────────────┘   └──────────┘   └─────────────┘
                 Javokhir            Javokhir             les deux           Paul           Paul            Paul
```

Chaque bloc ne parle au suivant QUE par les formats définis plus bas (« contrats »).
Tant que ces formats sont respectés, chacun peut changer l'intérieur de son bloc.

## Les deux chemins
- **MVP (à faire en premier)** : collecteur Python → nettoyage pandas → TimescaleDB → modèle → API → carte.
  Doit marcher de bout en bout avant d'ajouter le reste.
- **Version big data (si le temps le permet)** : Kafka entre ingest et processing, Spark Streaming
  pour le nettoyage, Delta Lake pour l'historique, Spark MLlib pour le modèle.
  Les dossiers `processing/spark_jobs/` et le profil `bigdata` de docker-compose sont prévus pour ça.

## Source de données : EEA (choix de novembre 2026)
Pour l'instant une seule source, l'**EEA** (Agence européenne pour l'environnement). Elle centralise
les stations officielles de tous les pays européens (≈ 40 pays, ≈ 6 600 stations PM), sans clé API.
Polluants retenus pour commencer : **PM2.5 et PM10**.

| jeu EEA | contenu | volume PM (nov. 2026) |
|---|---|---|
| E2a (dataset 1) | année en cours, provisoire, mis à jour toutes les heures | ≈ 5 100 fichiers, 0,9 Go |
| E1a (dataset 2) | 2013 → année dernière, validé | ≈ 9 500 fichiers, 5,7 Go |
| Airbase (dataset 3, option `--airbase`) | 2002–2012 | ≈ 6 200 fichiers, 1,9 Go |

Ordre de grandeur : plusieurs centaines de millions de mesures horaires. D'où le découpage en 3 couches :

```
 EEA ──► data/raw/eea/       (fichiers Parquet d'origine, jamais modifiés)          ← ingest
           │  DuckDB (hors mémoire, déborde sur disque)
           ▼
         data/clean/readings/ (data lake Parquet, contrat B, TOUT l'historique)     ← processing/eea_lake
           │  COPY mois par mois
           ▼
         TimescaleDB          (les DB_HISTORY_DAYS derniers jours, compressés)      ← storage/loader
           │
           ├──► ml/predict : 24 h de prévisions par station → table forecast + data/clean/forecasts/
           └──► api (FastAPI) → frontend
```
Le nettoyage (`processing/clean.py`) est appliqué pendant la construction du data lake : voir
`docs/nettoyage.md`. Le modèle (`ml/`) lit l'historique directement dans le data lake : voir `docs/ml.md`.
- Le **data lake** est la référence : le ML lira l'historique directement avec DuckDB (ou Spark).
- **TimescaleDB** ne sert que les données récentes à l'API ; chunks > 30 jours compressés (≈ 5× moins).
- Tout est **relançable** : fichiers déjà téléchargés sautés, ETag pour E2a, ON CONFLICT en base.

Commandes (toutes relançables) — le point d'entrée normal est `airwatch.pipeline` :
| commande | rôle |
|---|---|
| `python -m airwatch.pipeline init` | crée / met à jour les tables |
| `python -m airwatch.pipeline backfill [--countries DE,LV] [--airbase]` | historique complet → lake nettoyé → base |
| `python -m airwatch.pipeline hourly [--loop]` | dernières mesures → lake → base → prévisions (toutes les heures) |
| `python -m airwatch.pipeline retrain [--profile small\|full]` | ré-entraîne les modèles, puis prévoit |
| `python -m airwatch.pipeline quality` | rapport de qualité des données |
| `python -m airwatch.processing.eea_lake [--countries] [--years]` | (détail) reconstruire le data lake |
| `python -m airwatch.storage.loader [--since 2024-01-01]` | (détail) data lake → base |

En Docker : `docker compose up -d db api pipeline` (le service `pipeline` tourne en boucle toutes les heures).

## Contrats entre les parties

### A. Mesure brute (sortie de `ingest`)
Fichiers d'origine de la source, sans modification.
EEA : un fichier Parquet par point de mesure dans `data/raw/eea/{e1a,e2a,airbase}/{pays}/`
(colonnes EEA : `Samplingpoint`, `Pollutant`, `Start`, `End`, `Value`, `Unit`, `AggType`, `Validity`,
`Verification`, `ResultTime`…). Métadonnées des stations : `data/raw/eea/metadata/DataExtract.csv`.
(Version big data : publiés sur le topic Kafka `raw-readings`.)

### B. Mesure propre (sortie de `processing`) — LE contrat central
| champ | type | règle |
|---|---|---|
| station_id | str | identifiant stable, préfixé par la source (`eea:FR04014`, `openaq:12345`) |
| pollutant | str | `pm25`, `pm10`, `no2`, `o3`, `so2`, `co` |
| ts | datetime UTC | début de l'heure de mesure, arrondi à l'heure |
| value | float | toujours en **µg/m³** (sauf `co` en mg/m³) |
| quality | str | `ok` / `suspect` |
| flag | str \| null | raison si suspect (`bloque`, `pic_isole`, `pm25_sup_pm10`, `negatif`, `hors_limites`) ou `negatif_corrige` |

Colonnes en plus dans le data lake (ignorables) : `n_points` (nb d'appareils moyennés dans la station),
`verified` (donnée validée E1a/Airbase ou provisoire E2a), et `country`, `year` (dans le chemin).
Lecture : `duckdb.sql("SELECT * FROM read_parquet('data/clean/readings/**/*.parquet', hive_partitioning=true)")`.
Rangement : `data/clean/readings/pollutant=pm25/year=2024/month=3/country=FR/` — un fichier par polluant, mois et pays,
trié par heure (la carte ne lit que le mois affiché ; la mise à jour horaire ne réécrit que les 3 dernières semaines).
Stations : `data/clean/stations.parquet` (id, name, city, country, lat, lon, altitude, area, station_type, source).

Règles appliquées aux données EEA (détail dans `processing/eea_lake.py`) : moyennes horaires seulement ;
`Validity <= 0` retiré ; heure locale du réseau (UTC, UTC+01… sans heure d'été) convertie en UTC ;
E1a prioritaire sur E2a ; plusieurs appareils d'une station → moyenne ; puis règles de nettoyage
(`docs/nettoyage.md`).

### C. Prévision (sortie de `ml`)
`station_id`, `pollutant`, `issued_at` (heure des dernières données utilisées), `target_ts` (issued_at + 1…24 h),
`value` (µg/m³), `model_version` (ex. `pm25-DE-LV-small-20261123-1710`).

### D. API REST (sortie de `api`)
| méthode | route | renvoie |
|---|---|---|
| GET | `/stations?country=DE&pollutant=pm25` | stations actives (48 h) : coordonnées, dernière valeur, moyenne 24 h, indice EAQI (1–6 + libellé), max prévu sur 24 h |
| GET | `/stations/{id}/readings?pollutant=pm25&start=&end=&include_suspect=false` | série horaire mesurée (défaut : 7 derniers jours ; ts, value, quality, flag) |
| GET | `/stations/{id}/forecast?pollutant=pm25` | `{issued_at, model_version, values: [24 × {ts, value}]}` |
| GET | `/cities/{city}/summary?pollutant=pm25&day=` | moyenne du jour de la ville vs limites OMS / UE 2030 (24 h), heures au-dessus, indice EAQI |
| GET | `/health` | `{status, db}` |
| GET | `/map/meta?pollutant=pm25` | pays couverts, première / dernière heure mesurée, prévision en cours, seuils EAQI |
| GET | `/map/stations?pollutant=pm25` | toutes les stations ayant mesuré ce polluant (GeoJSON) |
| GET | `/map/snapshot?pollutant=pm25&ts=…` | valeur de chaque station à une heure : mesurée (depuis 2013) ou prévue (+24 h) |
| GET | `/map/series/{id}?pollutant=pm25&center=…&hours=72` | courbe d'une station autour d'une heure (mesures + prévision) |

Les routes `/map/*` lisent le data lake (historique complet) et le dernier fichier de prévisions, pas la
base (qui ne garde que les données récentes) : `storage/lake.py`. L'interface est servie sur `/ui/`.

Doc interactive : http://localhost:8000/docs. Codes : 404 station / ville inconnue, 422 paramètre invalide,
503 base indisponible. Polluants acceptés : `pm25`, `pm10`. Heures en UTC.

## Base de données
Voir `src/airwatch/storage/schema.sql` (reprend le modèle ER du slide 5 :
STATION, POLLUTANT, READING, FORECAST). `reading` et `forecast` sont des hypertables Timescale.

## Correspondance avec le devoir individuel
| Questions | Où trouver la réponse dans le code |
|---|---|
| 5–7 (données, nettoyage, transformation) | `ingest/`, `processing/`, `notebooks/01_exploration` |
| 8 (visualisations) | `frontend/js/`, `notebooks/` |
| 9–13 (modèle, entraînement, évaluation) | `ml/` |
| 14–16 (UI ↔ backend ↔ modèle ↔ base) | `api/`, `storage/` |
| 17 (déploiement) | `docker-compose.yml`, `.gitlab-ci.yml` |
