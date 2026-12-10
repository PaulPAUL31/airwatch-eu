# AirWatch EU

Surveillance et prévision à court terme (1 à 24 h) de la qualité de l'air en Europe (PM2.5, PM10).
RTU — Information Retrieval (DE0939) — Paul Millien & Javokhir Elmurodov.

## ▶ Lancer tous les calculs en une commande

**Il faut** : [Python 3.11 ou plus récent](https://www.python.org/downloads/) (sous Windows, cocher
« Add python.exe to PATH » pendant l'installation), [Git](https://git-scm.com/downloads), internet,
≈ 80 Go libres (profil `max`). Rien d'autre : pas de Docker, pas de base de données.

Ouvrir un terminal (Windows : touche Windows, taper « PowerShell », Entrée) et coller **une seule ligne** :

- **Windows** :
  ```
  git clone https://github.com/PaulPAUL31/airwatch-eu.git airwatch-eu; cd airwatch-eu; python run_all.py
  ```
- **Mac / Linux** :
  ```
  git clone https://github.com/PaulPAUL31/airwatch-eu.git airwatch-eu && cd airwatch-eu && python3 run_all.py
  ```

(Si le dossier est déjà téléchargé : se placer dedans et taper `python run_all.py`.)

Le script fait tout seul : installation → téléchargement des mesures de toute l'Europe (≈ 7 Go) →
nettoyage → rapport de qualité → **plus gros modèle** (profil `max`) pour PM2.5 et PM10 → prévisions.
Compter **une nuit**. L'écran affiche les étapes (« ÉTAPE 3/5… ») ; le journal complet va dans `logs/`.

- S'il s'arrête (coupure, redémarrage, erreur réseau) : **relancer la même commande**, il reprend où il en était.
- À la fin : le résumé est dans `models/RESULTATS.md` ; **renvoyer tout le dossier `models/`**
  (modèles + graphiques) : il suffit de le copier dans le projet sur l'autre PC.
- Si les données ont été copiées à la main dans `data/` (disque externe…), elles ne sont pas retéléchargées.
- Options : `python run_all.py --quick` (vérification express, quelques minutes),
  `--profile small` (modèle léger), `--countries FR,DE` (quelques pays).

## ◀ Récupérer les modèles entraînés sur une autre machine

1. Copier les dossiers reçus dans le projet : `models/` → `models/`, et (pour l'historique complet sur la
   carte) `clean/` → `data/clean/`.
2. Une commande pour récupérer les mesures du jour et calculer les prévisions de toute l'Europe :
   ```
   python -m airwatch.pipeline hourly --no-db
   ```
   (sans `--no-db` si la base TimescaleDB tourne). Le modèle le plus complet est choisi automatiquement.
3. `uvicorn airwatch.api.main:app` → carte sur http://localhost:8000/

## Démarrage pour développer (VS Code)
1. Ouvre le dossier dans VS Code, accepte les extensions recommandées.
2. `python -m venv .venv` puis active-le (VS Code le propose tout seul).
3. `pip install -e ".[dev]"`
4. Copie `.env.example` en `.env` (pas de clé nécessaire pour l'EEA).
5. `docker compose up -d db` (lance TimescaleDB), puis `python -m airwatch.pipeline init`.
6. Données (historique → data lake nettoyé → base) :
   - test rapide : `python -m airwatch.pipeline backfill --countries LV` (≈ 1 min) ;
   - un grand pays : `python -m airwatch.pipeline backfill --countries DE` (≈ 30 min) ;
   - toute l'Europe : `python -m airwatch.pipeline backfill` (≈ 7 Go à télécharger, plusieurs heures).
7. Modèles de prévision : `python -m airwatch.pipeline retrain` (profil `small`, ≈ 20 min sur un portable),
   `--profile max` sur une machine puissante.
8. Mises à jour : `python -m airwatch.pipeline hourly --loop` (toute l'Europe : `--every 3`)
   (nouvelles mesures → nettoyage → base → prévisions).
9. `uvicorn airwatch.api.main:app --reload` → **carte interactive : http://localhost:8000/**
   (doc de l'API : http://localhost:8000/docs).

Tout en Docker : `docker compose up -d db api pipeline frontend` → carte sur http://localhost:8080.

## Documentation
- `docs/architecture.md` — vue d'ensemble, contrats entre les parties, API, commandes ;
- `docs/nettoyage.md` — règles de nettoyage et qualité des données ;
- `docs/ml.md` — prétraitement, modèle, évaluation, résultats ;
- `docs/interface.md` — la carte interactive : utilisation et fonctionnement.

## Utilisation de l'IA
Une assistance IA a été utilisée pour définir l'architecture et le squelette du projet.
Chaque utilisation est documentée dans le rapport (section « Outils »).
