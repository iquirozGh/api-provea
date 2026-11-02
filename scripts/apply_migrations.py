"""Aplica las migraciones pendientes de un entorno.

Uso:  python scripts/apply_migrations.py --env test
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True, choices=["dev", "test", "prod"])
    a = ap.parse_args()
    os.environ["PROVEA_ENV"] = a.env

    from app import config
    from app.database import aplicar_migraciones
    nuevas = aplicar_migraciones()
    print(f"BD {config.DB_PATH.name}: " + (", ".join(nuevas) if nuevas else "sin migraciones pendientes"))


if __name__ == "__main__":
    main()
