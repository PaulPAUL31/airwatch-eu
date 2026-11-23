"""Rapport de qualité des données du data lake (pour le rapport, question 6).

Usage :  python -m airwatch.processing.quality            → data/clean/quality_report.json + tableau

Par pays et polluant : nombre de mesures et de stations, période couverte, part des mesures propres,
nombre de mesures par règle de nettoyage (flag), complétude (heures présentes / heures possibles).
"""
from __future__ import annotations

import json
import logging

from airwatch import config
from airwatch.processing.eea_lake import READINGS_GLOB, connect

log = logging.getLogger(__name__)
REPORT = config.CLEAN_DIR / "quality_report.json"


def build_report() -> dict:
    con = connect()
    con.execute(f"CREATE TEMP VIEW r AS SELECT * FROM read_parquet('{READINGS_GLOB}', hive_partitioning = true)")
    rows = con.execute("""
        WITH s AS (
            SELECT country, pollutant, station_id, count(*) AS n,
                   date_diff('hour', min(ts), max(ts)) + 1 AS possible
            FROM r GROUP BY ALL
        )
        SELECT r.country, r.pollutant, count(*) AS mesures, count(DISTINCT r.station_id) AS stations,
               strftime(min(r.ts), '%Y-%m-%d') AS debut, strftime(max(r.ts), '%Y-%m-%d %H:%M') AS fin,
               round(100 * avg(CAST(r.quality = 'ok' AS DOUBLE)), 3) AS pct_ok,
               (SELECT round(100 * sum(n) / sum(possible), 1) FROM s
                WHERE s.country = r.country AND s.pollutant = r.pollutant) AS completude_pct
        FROM r GROUP BY ALL ORDER BY 1, 2
    """).fetchall()
    flags = con.execute("""
        SELECT country, pollutant, flag, count(*) FROM r WHERE flag IS NOT NULL GROUP BY ALL ORDER BY 1, 2, 4 DESC
    """).fetchall()
    report = {}
    for country, pol, n, st, d0, d1, pct_ok, compl in rows:
        report.setdefault(country, {})[pol] = {
            "mesures": n, "stations": st, "debut": d0, "fin": d1, "pct_ok": pct_ok,
            "completude_pct": compl, "flags": {},
        }
    for country, pol, flag, n in flags:
        report[country][pol]["flags"][flag] = n
    config.CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def print_report(report: dict) -> None:
    for country, pols in report.items():
        for pol, r in pols.items():
            flags = ", ".join(f"{k} {v:,}".replace(",", " ") for k, v in r["flags"].items()) or "aucun"
            print(f"{country} {pol:5s} {r['mesures']:>12,} mesures  {r['stations']:>4} stations  "
                  f"{r['debut']} → {r['fin']}  propres {r['pct_ok']:.2f} %  complétude {r['completude_pct']} %"
                  .replace(",", " "))
            print(f"         flags : {flags}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    print_report(build_report())
    log.info("rapport → %s", REPORT)


if __name__ == "__main__":
    main()
