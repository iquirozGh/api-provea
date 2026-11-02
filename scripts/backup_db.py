"""Respaldo en caliente de la BD de un entorno (API de backup de SQLite).

Uso:  python scripts/backup_db.py --env test
Guarda en data/backups/ y conserva los últimos CONSERVAR respaldos.
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

CONSERVAR = 14


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True, choices=["dev", "test", "prod"])
    a = ap.parse_args()
    os.environ["PROVEA_ENV"] = a.env

    from app import config
    if not config.DB_PATH.exists():
        print("Sin BD todavía: nada que respaldar.")
        return
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    destino = config.BACKUP_DIR / f"{config.DB_PATH.stem}-{datetime.now():%Y%m%d-%H%M%S}.db"
    with sqlite3.connect(config.DB_PATH) as origen, sqlite3.connect(destino) as copia:
        origen.backup(copia)
    viejos = sorted(config.BACKUP_DIR.glob(f"{config.DB_PATH.stem}-*.db"))[:-CONSERVAR]
    for v in viejos:
        v.unlink()
    print(f"Respaldo: {destino.name}")


if __name__ == "__main__":
    main()
