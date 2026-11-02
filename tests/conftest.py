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


@pytest.fixture(autouse=True)
def _estado_limpio(monkeypatch):
    """Cada prueba parte sin sesiones en caché, sin frenos y sin pausas entre peticiones."""
    from services.sii import sesion
    from services.sii.gestor import gestor
    monkeypatch.setattr(sesion, "PAUSA_MIN", 0)
    gestor.reiniciar()
    con = conectar()
    try:
        con.execute("DELETE FROM tb_login_fallido")
        con.commit()
    finally:
        con.close()
    yield
    gestor.reiniciar()
