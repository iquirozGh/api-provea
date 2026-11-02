import os
import tempfile
from pathlib import Path

import pytest

# Antes de importar la app: entorno dev con una BD temporal (nunca la real).
_TMP = Path(tempfile.mkdtemp(prefix="provea-api-test-"))
os.environ["PROVEA_ENV"] = "dev"
os.environ["DB_PATH"] = str(_TMP / "api.test.db")

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.database import aplicar_migraciones, conectar  # noqa: E402
from app.main import app  # noqa: E402
from app.security import crear_cliente  # noqa: E402

aplicar_migraciones()


@pytest.fixture
def cliente():
    return TestClient(app)


@pytest.fixture
def token():
    con = conectar()
    try:
        return crear_cliente(con, "pruebas")
    finally:
        con.close()


@pytest.fixture
def solo_local(monkeypatch):
    """Simula test/prod: la app solo atiende conexiones desde el VPS."""
    monkeypatch.setattr(config, "SOLO_LOCAL", True)
