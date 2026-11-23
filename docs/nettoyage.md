# Nettoyage des données (partie 2 — processing)

Code : `src/airwatch/processing/clean.py` (règles) appelé par `processing/eea_lake.py` (data lake).
Tests : `tests/test_clean.py` (une règle = un test). Rapport chiffré : `python -m airwatch.pipeline quality`
→ `data/clean/quality_report.json`.

## Où se fait quoi
```
fichiers bruts EEA ──► eea_lake.readings_sql ─────────────► clean.flags_sql ─────────────► data lake
                       • moyennes horaires seulement         • quality = ok / suspect       (contrat B)
                       • Validity ≤ 0 retiré (EEA)           • flag = la raison
                       • heure locale réseau → UTC           • −1 ≤ valeur < 0 ramenée à 0
                       • E1a (validé) prioritaire sur E2a
                       • plusieurs appareils → moyenne
```
Une seule implémentation en SQL (DuckDB) : la même s'applique aux 68 millions de lignes allemandes
(hors mémoire, ≈ 16 min) et à un petit DataFrame pandas (`clean.clean(df)`).
Une mesure **suspecte est gardée** (visible dans l'API avec `include_suspect=true`, utile pour étudier
les capteurs) mais **n'est jamais utilisée pour entraîner ou nourrir le modèle**.

## Les règles
| flag | règle | qualité | pourquoi |
|---|---|---|---|
| `negatif_corrige` | −1 ≤ valeur < 0 → ramenée à 0 | ok | bruit de l'appareil autour de zéro (air très propre) |
| `negatif` | valeur < −1 µg/m³ | suspect | au-delà du bruit : dérive ou défaut |
| `hors_limites` | valeur > 1000 µg/m³ | suspect | impossible en moyenne horaire hors incendie au capteur ; on a vu jusqu'à 2 700 |
| `bloque` | ≥ 24 h consécutives exactement à la même valeur, > 2 µg/m³ | suspect | capteur figé ; en dessous de 2, c'est souvent le plancher de détection (normal) |
| `pic_isole` | une seule heure > 4 × la médiane des ±3 h, > médiane + 40 (PM2.5) / 60 (PM10), et > 2 × l'heure d'avant **et** d'après | suspect | une vraie pollution monte et redescend sur plusieurs heures |
| — (exception) | nuit du 31/12 16 h au 1/1 6 h UTC : pas de `pic_isole` | ok | feux d'artifice du Nouvel An : pics réels (470 des 2 800 pics détectés en 2024–2026 en Allemagne tombaient le 31/12 à 23 h) |
| `pm25_sup_pm10` | PM2.5 > 1,1 × PM10 + 3 µg/m³, même station, même heure | suspect (les deux) | le PM2.5 est une partie du PM10 ; marge pour l'incertitude des appareils ; on ne sait pas lequel des deux est faux |
| (ligne retirée) | horodatage dans le futur | — | erreur d'horloge |

Les seuils ont été choisis en regardant les données allemandes 2024–2026 (17 millions de mesures) :
quantile 99,99 % des sauts d'une heure à l'autre = 170 µg/m³ (PM2.5) et 228 (PM10) ; 0,13 % des heures
ont PM2.5 > 1,1 × PM10 + 3.

## Résultat (novembre 2026)
| pays / polluant | mesures | stations | propres | complétude | principaux flags |
|---|---|---|---|---|---|
| DE PM10 | 42,1 M | 434 | 99,64 % | 97,2 % | pm25_sup_pm10 102 k · negatif 31 k · negatif_corrige 22 k · bloque 15 k · pic_isole 5 k · hors_limites 143 |
| DE PM2.5 | 25,7 M | 389 | 99,45 % | 98,1 % | pm25_sup_pm10 115 k · negatif 23 k · negatif_corrige 20 k · pic_isole 1,4 k · bloque 859 · hors_limites 17 |
| LV PM10 | 0,36 M | 9 | 99,40 % | 97,5 % | pm25_sup_pm10 1,7 k · negatif_corrige 408 · negatif 335 · pic_isole 105 |
| LV PM2.5 | 0,21 M | 5 | 98,11 % | 96,8 % | negatif 2 k · pm25_sup_pm10 1,9 k · negatif_corrige 1,8 k · pic_isole 30 |

Complétude = heures présentes / heures possibles entre la première et la dernière mesure de chaque station.

## Limites connues
- Les règles qui regardent les heures voisines (`pic_isole`) ne peuvent juger la toute dernière heure
  qu'au passage suivant du collecteur (l'heure d'après n'existe pas encore) : elle est revue à chaque
  reconstruction de l'année en cours.
- Pas encore de contrôle spatial (une station très différente de ses voisines) : une source locale
  réelle (chantier, incendie) serait alors marquée à tort.
