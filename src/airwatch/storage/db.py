"""Connexion à TimescaleDB.  `python -m airwatch.storage.db init` crée les tables."""
import sys
from pathlib import Path

import psycopg

from airwatch import config


def connect() -> psycopg.Connection:
    return psycopg.connect(config.DATABASE_URL, connect_timeout=5)


def init_schema() -> None:
    sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    with connect() as conn:
        conn.execute(sql)


if __name__ == "__main__" and sys.argv[1:] == ["init"]:
    init_schema()
    print("schéma créé")
