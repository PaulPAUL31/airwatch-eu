"""Nettoyage des mesures → mesures propres (contrat B, voir docs/architecture.md).

Une seule logique, écrite en SQL (DuckDB), utilisée à deux échelles :
- sur le data lake entier (des centaines de millions de lignes, hors mémoire) par processing/eea_lake.py ;
- sur un petit DataFrame pandas avec `clean(df)` (tests, notebooks, futures sources).

Étapes (chacune = une fonction testable ; réponses aux questions 6–7 du devoir) :
1. normalize_units : tout en µg/m³ (mg/m³ ×1000 ; ppb → µg/m³ pour les gaz ; CO reste en mg/m³)
2. normalize_time  : heure UTC, arrondie au début de l'heure
3. deduplicate     : même station + polluant + heure → une seule ligne (la plus récente si connue)
4. flag_outliers   : chaque mesure reçoit `quality` (ok / suspect) et `flag` (la raison, NULL si propre)

Règles de flag_outliers (seuils mesurés sur les données allemandes 2024–2026, voir docs/nettoyage.md) :
| flag             | règle                                                                        | qualité |
|------------------|------------------------------------------------------------------------------|---------|
| negatif_corrige  | −1 ≤ valeur < 0 : bruit de l'appareil autour de zéro → ramenée à 0           | ok      |
| negatif          | valeur < −1                                                                  | suspect |
| hors_limites     | valeur > 1000 µg/m³ (impossible en moyenne horaire, hors incendie au capteur) | suspect |
| bloque           | ≥ 24 h consécutives exactement à la même valeur, au-dessus de 2 µg/m³         | suspect |
| pic_isole        | 1 seule heure > 4× la médiane des ±3 h, et > médiane + 40 (PM2.5) / 60 (PM10), | suspect |
|                  | et > 2× chacune des heures voisines — SAUF nuit du Nouvel An (feux d'artifice)|         |
| pm25_sup_pm10    | PM2.5 > 1,1 × PM10 + 3 à la même station et la même heure (le PM2.5 est une   | suspect |
|                  | partie du PM10 : physiquement impossible au-delà de l'incertitude des appareils)|        |
| (ligne retirée)  | horodatage dans le futur                                                      | —       |
Une mesure « suspect » est gardée (on peut l'afficher, l'étudier) mais n'est PAS utilisée pour le ML.
"""
from __future__ import annotations

import duckdb
import pandas as pd

NEG_TOLERANCE = 1.0
MAX_VALUE = 1000.0
STUCK_HOURS = 24
STUCK_MIN_VALUE = 2.0
SPIKE_RATIO = 4.0
SPIKE_MIN_EXCESS = {"pm25": 40.0, "pm10": 60.0}
SPIKE_DEFAULT_EXCESS = 60.0
PM_RATIO, PM_MARGIN = 1.1, 3.0

# Masses molaires (g/mol) pour ppb → µg/m³ à 20 °C, 1013 hPa (volume molaire 24,04 L)
MOLAR_MASS = {"no2": 46.01, "o3": 48.00, "so2": 64.07, "co": 28.01, "no": 30.01}
MOLAR_VOLUME = 24.04

CLEAN_COLUMNS = ["station_id", "pollutant", "ts", "value", "quality", "flag"]


# ---------- briques SQL (s'appliquent à n'importe quelle requête source) ----------
def units_sql(src: str) -> str:
    """src : station_id, pollutant, ts, value, unit (+ autres colonnes conservées)."""
    mm = " ".join(f"WHEN '{p}' THEN {m}" for p, m in MOLAR_MASS.items())
    return f"""
        SELECT * EXCLUDE (value, unit),
            CAST(CASE
                WHEN lower(unit) IN ('ug.m-3', 'µg/m³', 'ug/m3', 'µg/m3') OR unit IS NULL THEN value
                WHEN lower(unit) IN ('mg.m-3', 'mg/m³', 'mg/m3') THEN
                     CASE WHEN pollutant = 'co' THEN value ELSE value * 1000 END
                WHEN lower(unit) = 'ppb' THEN value * (CASE pollutant {mm} END) / {MOLAR_VOLUME}
                     / CASE WHEN pollutant = 'co' THEN 1000 ELSE 1 END
                WHEN lower(unit) = 'ppm' THEN value * (CASE pollutant {mm} END) / {MOLAR_VOLUME}
                     * CASE WHEN pollutant = 'co' THEN 1 ELSE 1000 END
            END AS DOUBLE) AS value
        FROM ({src})
        WHERE value IS NOT NULL
    """


def dedup_sql(src: str, order_col: str | None = None) -> str:
    order = f"ORDER BY {order_col} DESC NULLS LAST" if order_col else ""
    return f"""
        SELECT * FROM ({src})
        QUALIFY row_number() OVER (PARTITION BY station_id, pollutant, ts {order}) = 1
    """


def flags_sql(src: str) -> str:
    """src : station_id, pollutant, ts (UTC, horaire, sans doublon), value (+ colonnes conservées).
    Sortie : mêmes colonnes + quality + flag, value corrigée si negatif_corrige."""
    excess = " ".join(f"WHEN '{p}' THEN {v}" for p, v in SPIKE_MIN_EXCESS.items())
    return f"""
        WITH s AS (
            SELECT *,
                   CASE WHEN value = lag(value) OVER w AND ts - lag(ts) OVER w = INTERVAL 1 HOUR
                        THEN 0 ELSE 1 END AS _new_run,
                   CASE WHEN ts - lag(ts) OVER w = INTERVAL 1 HOUR THEN lag(value) OVER w END AS _prev,
                   CASE WHEN lead(ts) OVER w - ts = INTERVAL 1 HOUR THEN lead(value) OVER w END AS _next,
                   median(value) OVER (PARTITION BY station_id, pollutant ORDER BY ts
                        RANGE BETWEEN INTERVAL 3 HOUR PRECEDING AND INTERVAL 3 HOUR FOLLOWING) AS _med,
                   max(value) FILTER (WHERE pollutant = 'pm10') OVER (PARTITION BY station_id, ts) AS _pm10,
                   max(value) FILTER (WHERE pollutant = 'pm25') OVER (PARTITION BY station_id, ts) AS _pm25
            FROM ({src})
            WHERE ts <= now() + INTERVAL 1 HOUR
            WINDOW w AS (PARTITION BY station_id, pollutant ORDER BY ts)
        ), r AS (
            SELECT *, sum(_new_run) OVER (PARTITION BY station_id, pollutant ORDER BY ts) AS _run FROM s
        ), n AS (
            SELECT *, count(*) OVER (PARTITION BY station_id, pollutant, _run) AS _run_len FROM r
        ), f AS (
            SELECT *,
                CASE
                    WHEN value < -{NEG_TOLERANCE} THEN 'negatif'
                    WHEN value < 0 THEN 'negatif_corrige'
                    WHEN value > {MAX_VALUE} THEN 'hors_limites'
                    WHEN _run_len >= {STUCK_HOURS} AND value > {STUCK_MIN_VALUE} THEN 'bloque'
                    WHEN value > {SPIKE_RATIO} * _med
                         AND value - _med > (CASE pollutant {excess} ELSE {SPIKE_DEFAULT_EXCESS} END)
                         AND value > 2 * _prev AND value > 2 * _next
                         AND NOT ((month(ts) = 12 AND day(ts) = 31 AND hour(ts) >= 16)
                                  OR (month(ts) = 1 AND day(ts) = 1 AND hour(ts) <= 6)) THEN 'pic_isole'
                    WHEN pollutant IN ('pm25', 'pm10') AND _pm25 > {PM_RATIO} * _pm10 + {PM_MARGIN}
                         THEN 'pm25_sup_pm10'
                END AS flag
            FROM n
        )
        SELECT * EXCLUDE (value, flag, _new_run, _prev, _next, _med, _pm10, _pm25, _run, _run_len),
               CASE WHEN flag = 'negatif_corrige' THEN 0.0 ELSE value END AS value,
               CASE WHEN flag IS NULL OR flag = 'negatif_corrige' THEN 'ok' ELSE 'suspect' END AS quality,
               flag
        FROM f
    """


# ---------- version pandas (même SQL) ----------
def _run(sql: str, **frames: pd.DataFrame) -> pd.DataFrame:
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    for name, df in frames.items():
        con.register(name, df)
    return con.sql(sql).df()


def normalize_units(df: pd.DataFrame) -> pd.DataFrame:
    if "unit" not in df:
        return df
    return _run(units_sql("SELECT * FROM df"), df=df)


def normalize_time(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    ts = pd.to_datetime(df["ts"], utc="tz_offset_h" not in df)
    if "tz_offset_h" in df:  # heure locale fixe (ex. EEA : UTC+01 sans heure d'été)
        ts = (ts - pd.to_timedelta(df["tz_offset_h"], unit="h")).dt.tz_localize("UTC")
        df = df.drop(columns="tz_offset_h")
    df["ts"] = ts.dt.floor("h")
    return df


def deduplicate(df: pd.DataFrame) -> pd.DataFrame:
    order = next((c for c in ("fetched_at", "ResultTime") if c in df), None)
    return _run(dedup_sql("SELECT * FROM df", order), df=df)


def flag_outliers(df: pd.DataFrame) -> pd.DataFrame:
    return _run(flags_sql("SELECT * FROM df"), df=df)


def clean(raw: pd.DataFrame) -> pd.DataFrame:
    """Pipeline complet. Sortie : station_id, pollutant, ts, value, quality, flag (+ colonnes en plus)."""
    out = raw.pipe(normalize_units).pipe(normalize_time).pipe(deduplicate).pipe(flag_outliers)
    extra = [c for c in out.columns if c not in CLEAN_COLUMNS]
    return out[CLEAN_COLUMNS + extra].sort_values(["station_id", "pollutant", "ts"]).reset_index(drop=True)
