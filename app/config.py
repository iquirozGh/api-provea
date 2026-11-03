"""Configuración por entorno (PROVEA_ENV = dev | test | prod).

Única fuente de rutas y parámetros. En local lee .env; en el VPS las variables
llegan por el EnvironmentFile de systemd (/etc/provea/api*.env).
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")   # no pisa variables ya definidas (systemd)

# En el servidor no se arranca "por defecto" en dev: se exige el entorno explícito.
if not os.environ.get("PROVEA_ENV") and str(BASE_DIR).startswith("/var/www/"):
    raise RuntimeError("Falta PROVEA_ENV (test | prod) en el servidor.")
ENV = (os.environ.get("PROVEA_ENV") or "dev").strip().lower()
if ENV not in ("dev", "test", "prod"):
    raise RuntimeError(f"PROVEA_ENV inválido: {ENV!r} (usar dev | test | prod)")

DATA_DIR = BASE_DIR / "data"
BACKUP_DIR = DATA_DIR / "backups"
MIGRATIONS_DIR = BASE_DIR / "migrations"

_DB_POR_ENV = {"dev": "api.dev.db", "test": "api.test.db", "prod": "api.db"}


def db_path_para(env: str) -> Path:
    """Ruta de la BD de un entorno. DB_PATH solo aplica al entorno actual."""
    explicito = (os.environ.get("DB_PATH") or "").strip()
    if explicito and env == ENV:
        return Path(explicito)
    return DATA_DIR / _DB_POR_ENV[env]


DB_PATH = db_path_para(ENV)

# Llave para el HMAC de los tokens: con la BD sola no se pueden forjar accesos.
SECRET_KEY = os.environ.get("SECRET_KEY") or ""
if ENV != "dev" and (not SECRET_KEY or SECRET_KEY == "cambia-esto"):
    raise RuntimeError("SECRET_KEY es obligatorio en test/prod.")
if not SECRET_KEY:
    SECRET_KEY = "dev-inseguro"

# Fuera de dev, la API solo atiende conexiones nacidas dentro del VPS (el portal
# o un túnel SSH). /salud es lo único visible desde afuera.
SOLO_LOCAL = ENV != "dev"
IPS_LOCALES = {"127.0.0.1", "::1"}
RUTAS_PUBLICAS = {"/salud"}

# Banco Central de Chile (SieteRestWS): fuente principal de indicadores. Opcional: sin ella se usa findic.cl.
BCCH_USER = os.environ.get("BCCH_USER") or ""
BCCH_PASS = os.environ.get("BCCH_PASS") or ""

VERSION = "0.1.0"
