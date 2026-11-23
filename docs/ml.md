# Modèle de prévision à court terme (partie 4 — ML)

Périmètre actuel : **tous les pays présents dans le data lake** (aujourd'hui Allemagne + Lettonie),
**PM2.5 et PM10**, prévision horaire de t+1 h à t+24 h pour chaque station. Un modèle par polluant,
commun à toutes les stations de tous les pays.

## Commandes
| commande | rôle | durée (portable i7 4 cœurs, 32 Go) |
|---|---|---|
| `python -m airwatch.pipeline retrain` | profil **small** : entraînement + évaluation + modèle de production + prévisions | ≈ 21 min (DE + LV) |
| `python -m airwatch.pipeline retrain --profile full` | profil **full** : à lancer sur un PC puissant | ≈ 2 h ici (DE seule) |
| `python -m airwatch.ml.train --countries DE --pollutant pm25 --no-refit` | essai ciblé | — |
| `python -m airwatch.ml.predict` | 24 prochaines heures pour toutes les stations → `data/clean/forecasts/` + table `forecast` | < 10 s |

En temps réel, `python -m airwatch.pipeline hourly --loop` enchaîne collecte → nettoyage → base → prévisions
(≈ 4 min par passage ; ≈ 340 stations prévues par polluant en Allemagne, une station en retard de
publication repart de ses dernières valeurs).

### Profils (`ml/train.py`, `PROFILES`)
Même méthode ; seule la quantité de calcul change. Pour aller plus loin sur une machine puissante :
`--profile full`, ou modifier `PROFILES` (plus d'années, `frac` plus grand, plus d'arbres).
| | test | small | full | max |
|---|---|---|---|---|
| usage | vérifier que tout marche | portable | PC correct | machine puissante (une nuit) |
| historique utilisé | depuis 2024 | depuis 2022 | depuis 2018 | depuis 2014 |
| part des heures prises comme exemples | 5 % | 12 % | 30 % | 35 % |
| taux d'apprentissage / feuilles par arbre | 0,15 / 31 | 0,1 / 31 | 0,05 / 63 | 0,04 / 255 |
| arbres max (arrêt précoce) | 150 (20) | 800 (50) | 4000 (100) | 10 000 (200) |
| heures d'émission évaluées sur le test | 0, 12 h UTC | 0, 12 h UTC | 0, 6, 12, 18 h UTC | 0, 6, 12, 18 h UTC |

**Passage à l'échelle (toute l'Europe)** : les exemples sont construits **pays par pays** (avec les stations
voisines des pays limitrophes) et écrits sur disque dans `data/ml/<profil>/<polluant>/` ; chaque pays fini
est gardé, un calcul interrompu reprend où il en était. Au chargement, si les exemples dépassent ≈ 40 % de
la RAM libre, ils sont tirés au hasard (message dans le journal) : pas de plantage par manque de mémoire.
L'évaluation sur le test se fait aussi pays par pays (scores cumulés), quel que soit le volume.
Tout lancer d'un coup : `python run_all.py` (voir README).

Sorties : `models/<polluant>-<pays>-<profil>-<date>.joblib` (modèle + réglages ; `predict` prend le plus
récent) et `models/reports/<version>/` : `metrics.json`, `mae_par_horizon.png`, `importance_variables.png`,
`exemple_station.png`.

## Résultats du profil small (DE + LV, test du 23/11/2025 au 23/11/2026)
MAE en µg/m³ — notre modèle / persistance / « pareil qu'hier » :
| | PM2.5 | PM10 |
|---|---|---|
| global | **3,20** / 3,63 / 4,56 | **4,89** / 5,85 / 6,87 |
| gain vs persistance / vs « pareil qu'hier » | −11,9 % / −29,8 % | −16,5 % / −28,8 % |
| Allemagne | 3,18 / 3,61 / 4,54 | 4,83 / 5,79 / 6,80 |
| Lettonie | 4,54 / 5,12 / 6,03 (−11 % / −25 %) | 7,33 / 8,81 / 9,67 (−17 % / −24 %) |
| à 1 h | 0,99 / 1,01 / 4,36 | 1,85 / 1,92 / 6,44 |
| à 6 h | 2,80 / 3,11 / 4,68 | 4,71 / 5,59 / 7,33 |
| à 24 h | 3,95 / 4,49 / 4,49 | 5,66 / 6,65 / 6,65 |
| arbres / durée | 298 / 8 min | 543 / 13 min |

La Lettonie, avec seulement 5 à 9 stations, profite du modèle commun : le gain y est du même ordre qu'en
Allemagne. Les sections suivantes détaillent la méthode et l'expérience « full » sur l'Allemagne seule.

## 1. Prétraitement (`ml/preprocess.py`)
Données : data lake EEA nettoyé (voir `docs/nettoyage.md`) ; seules les mesures `quality = 'ok'` sont
utilisées (les capteurs bloqués, pics isolés, PM2.5 > PM10… sont donc exclus).
1. Fuseau horaire de chaque pays (heure locale réelle, avec heure d'été) pour les variables de calendrier.
2. Moyenne « nationale » calculée par pays.
3. **Grille horaire régulière** : une ligne par station et par heure (30 millions de lignes), trous = NULL.
   Ainsi « la valeur il y a k heures » = `LAG(k)`, sans risque de décalage quand des heures manquent.
4. PM2.5 et PM10 côte à côte (l'un aide à prévoir l'autre).
5. **Voisins** : les 5 stations les plus proches de chaque station, frontières comprises (distance médiane 21–24 km).

Le tout est fait en SQL avec DuckDB (hors mémoire) : ≈ 2 min pour la grille, ≈ 3 min pour les variables.

## 2. Variables (`ml/features.py`) — 38 variables
- station à l'heure t : valeurs à t, t-1, t-2, t-3, t-6, t-12, t-24 ; moyennes 3 h / 6 h / 24 h / 7 j ;
  écart-type, min, max sur 24 h ; nombre d'heures disponibles ;
- l'autre polluant : valeur à t, moyenne 24 h ;
- voisins (moyenne des 5) : à t, t-3, moyenne 24 h ; pays entier : idem (épisodes régionaux / nationaux) ;
- même heure que l'heure visée : la veille, l'avant-veille, la semaine précédente ;
- calendrier de l'heure visée : heure locale, jour de la semaine, week-end, mois ; horizon h ;
- station : type (trafic / fond / industriel), zone, altitude, latitude, longitude, niveau moyen (calculé
  sur la seule période d'entraînement).

**Pas de fuite du futur** : vérifié par un test automatique (`tests/test_contracts.py`) qui remplace
toutes les valeurs postérieures à t par d'autres et contrôle qu'aucune variable ne change.

## 3. Modèle (`ml/train.py`)
- **LightGBM** (gradient boosting d'arbres), un modèle global par polluant pour toutes les stations,
  l'horizon étant une variable. Préféré au GradientBoosting de scikit-learn : même famille, mais bien plus
  rapide sur des millions de lignes, et gère seul les valeurs manquantes.
- Exemples d'entraînement : 30 % des heures (tirage déterministe), un horizon tiré au hasard par heure
  → 4,2 millions d'exemples pour PM2.5, 6,3 millions pour PM10.
- **Cible = écart à la persistance en log** : `log(1+y(t+h)) − log(1+y(t))`, **perte L1** (= MAE).
- **Mélange par horizon** avec la persistance, poids appris sur la validation
  (PM2.5 : 0,45 à 1 h, 0,8 à 2 h, 0,9 à 3 h, ≈ 1 au-delà de 6 h ; PM10 : 0,6 à 1 h, ≈ 1 au-delà).
- 1 512 arbres (PM2.5) et 2 373 arbres (PM10), choisis par arrêt précoce sur la validation.

### Découpage temporel (jamais aléatoire)
| période | dates | usage |
|---|---|---|
| entraînement | 2018-01 → 2024-11-15 | apprentissage |
| validation | 2024-11-16 → 2025-11-15 | arrêt précoce, choix des variantes, poids du mélange |
| test | 2025-11-16 → 2026-11-15 | **évaluation finale uniquement** (une année complète) |

Le modèle de production est ensuite ré-entraîné sur toute la période avec le même nombre d'arbres (+10 %).

### Choix des réglages (sur la validation, jamais sur le test) — PM2.5
| variante | MAE | 1 h | 6 h | 24 h | biais |
|---|---|---|---|---|---|
| persistance | 4,68 | 1,38 | 3,92 | 5,96 | – |
| A. cible log, jour de l'année, 255 feuilles | 4,18 | 1,76 | 3,54 | 5,27 | −1,50 |
| B. cible = écart à la persistance | 4,12 | 1,63 | 3,49 | 5,22 | −1,45 |
| C. B + mois au lieu du jour de l'année + régularisation | 4,11 | 1,72 | 3,50 | 5,19 | −1,30 |
| **D. C + perte L1 (retenue)** | **4,00** | 1,46 | **3,37** | **5,12** | **−0,93** |
| E. C + perte Huber | 4,03 | 1,58 | 3,42 | 5,13 | −1,09 |

Constat de la variante A : arrêt précoce dès 180 arbres = surapprentissage. Avec le jour exact de l'année et
la moyenne nationale, le modèle reconnaît une date précise du passé et apprend « par cœur » ce qui a suivi
(toutes les stations partagent la même météo ce jour-là). Le mois, plus grossier, et des arbres plus
contraints corrigent ce problème.

## 4. Expérience « full » — Allemagne seule (test du 16/11/2025 au 16/11/2026)
Prévisions émises à 0 h, 6 h, 12 h et 18 h UTC, 24 horizons, toutes les stations
(≈ 11,6 millions de prévisions PM2.5, ≈ 12 millions PM10). Erreurs en µg/m³.

| | PM2.5 | PM10 |
|---|---|---|
| MAE notre modèle | **3,19** | **4,85** |
| MAE persistance | 3,73 | 6,03 |
| MAE « pareil qu'hier » (référence du slide 5) | 4,58 | 6,89 |
| **gain vs « pareil qu'hier »** | **−30,4 %** | **−29,6 %** |
| gain vs persistance | −14,5 % | −19,6 % |
| RMSE modèle / persistance / hier | 5,88 / 6,86 / 7,92 | 9,01 / 11,57 / 12,06 |
| biais du modèle | −0,81 | −1,04 |

Par horizon (MAE modèle / persistance / « pareil qu'hier ») :

| horizon | PM2.5 | PM10 |
|---|---|---|
| 1 h | 1,12 / 1,16 / 4,58 | 2,16 / 2,28 / 6,94 |
| 3 h | 2,01 / 2,19 / 4,53 | 3,30 / 3,81 / 6,73 |
| 6 h | 2,73 / 3,21 / 4,61 | 4,41 / 5,58 / 7,03 |
| 12 h | 3,40 / 4,07 / 4,61 | 5,22 / 6,62 / 7,03 |
| 24 h | 4,04 / 4,61 / 4,62 | 5,92 / 7,04 / 7,04 |

Le gain est le même pour les stations de fond, de trafic et industrielles (PM2.5 : −14 à −15 % vs
persistance ; PM10 : −18 à −21 %).

**Épisodes de pollution** (heures où la valeur mesurée ≥ 25 µg/m³ en PM2.5 / ≥ 50 en PM10, ≈ 5 % et 1,6 %
des cas) : le modèle sous-estime fortement (biais −12,6 et −34,3 µg/m³) et fait moins bien que la
persistance (MAE 13,2 vs 10,4 en PM2.5 ; 34,9 vs 29,7 en PM10). Attention, la comparaison avantage la
persistance (on sélectionne les heures *a posteriori* sur la valeur mesurée, or un épisode déjà en cours
se prolonge), mais le constat reste : sans météo, le modèle ne voit pas venir les pics.

Graphiques : `models/reports/<version>/mae_par_horizon.png`, `importance_variables.png`, `exemple_station.png`.
Variables les plus utiles (PM2.5) : valeur à t (22 %), horizon (9 %), moyenne nationale à t (8 %),
heure locale visée (7 %), mois (6 %), même heure la veille (5 %).

## 5. Limites et pistes
- **Pas de météo** : c'est le principal moteur des PM (vent, pluie, inversions de température). Les pics
  sont sous-estimés : sur les heures ≥ 25 µg/m³ (PM2.5), la persistance reste meilleure. Prochaine étape :
  historique ERA5 + prévisions météo (Open-Meteo, gratuit) aux coordonnées des stations.
- Les variables « voisins » et « pays » à l'heure t supposent que les autres stations ont déjà publié
  la même heure : en temps réel, quelques stations arrivent en retard.
- Le test 2026 utilise des données E2a (provisoires), l'entraînement des données E1a (validées).
