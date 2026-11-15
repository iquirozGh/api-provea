"""Fase 4: reutilización de sesión, frenos de clave, cupo de logins y bitácora."""
import httpx
import pytest

from app.database import conectar
from services.sii import gestor as gestor_mod
from services.sii import sesion
from tests.test_sii import CLAVE, SIIFalso


@pytest.fixture
def sii(monkeypatch):
    falso = SIIFalso()
    monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
    return falso


def _pedir(cliente, token, ruta="/v1/sii/rcv/resumen", clave=CLAVE, rut_login="16.458.204-3"):
    return cliente.post(ruta, json={"rut_login": rut_login, "clave": clave, "periodo": "202609"},
                        headers={"Authorization": f"Bearer {token}"})


def _ultima_auditoria():
    con = conectar()
    try:
        return con.execute("SELECT * FROM tb_auditoria ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        con.close()


# ── Reutilización ────────────────────────────────────────────────────
def test_varias_consultas_un_solo_login(cliente, token, sii):
    for ruta in ("/v1/sii/rcv/resumen", "/v1/sii/f29/estado", "/v1/sii/honorarios/emitidas"):
        assert _pedir(cliente, token, ruta).status_code == 200
    assert sii.logins == 1
    assert _ultima_auditoria()["sesion_reusada"] == 1


def test_otra_clave_no_reutiliza_la_sesion(cliente, token, sii):
    assert _pedir(cliente, token).status_code == 200
    r = _pedir(cliente, token, clave="otra-clave")          # equivocada: el SII la rechaza
    assert r.status_code == 422
    assert sii.logins == 2                                  # no se coló por la sesión en caché


def test_sesion_vencida_se_renueva_sola(cliente, token, sii):
    assert _pedir(cliente, token).status_code == 200
    sii.expirar()
    assert _pedir(cliente, token).status_code == 200
    assert sii.logins == 2
    assert _ultima_auditoria()["sesion_reusada"] == 0


def test_sesion_vencida_en_honorarios_se_renueva(cliente, token, sii):
    assert _pedir(cliente, token, "/v1/sii/honorarios/emitidas").status_code == 200
    sii.expirar()
    assert _pedir(cliente, token, "/v1/sii/honorarios/emitidas").status_code == 200
    assert sii.logins == 2


def test_ttl_vencido_hace_login_nuevo(cliente, token, sii, monkeypatch):
    assert _pedir(cliente, token).status_code == 200
    monkeypatch.setattr(gestor_mod, "TTL", 0)
    assert _pedir(cliente, token).status_code == 200
    assert sii.logins == 2


# ── Frenos de clave ──────────────────────────────────────────────────
def test_clave_rechazada_no_se_reintenta(cliente, token, sii):
    assert _pedir(cliente, token, clave="mala").status_code == 422
    r = _pedir(cliente, token, clave="mala")
    assert r.status_code == 423 and r.json()["error"] == "sii_freno_login"
    assert sii.logins == 1                                  # el SII no vio el segundo intento


def test_dos_rechazos_pausan_el_rut(cliente, token, sii):
    assert _pedir(cliente, token, clave="mala-1").status_code == 422
    assert _pedir(cliente, token, clave="mala-2").status_code == 422
    r = _pedir(cliente, token, clave=CLAVE)                 # incluso la buena espera
    assert r.status_code == 423 and sii.logins == 2


def test_login_exitoso_limpia_los_fallos(cliente, token, sii):
    assert _pedir(cliente, token, clave="mala-1").status_code == 422
    assert _pedir(cliente, token).status_code == 200
    con = conectar()
    try:
        assert con.execute("SELECT COUNT(*) FROM tb_login_fallido").fetchone()[0] == 0
    finally:
        con.close()


def test_freno_no_guarda_la_clave(cliente, token, sii):
    _pedir(cliente, token, clave="mala-secreta")
    con = conectar()
    try:
        filas = [tuple(r) for r in con.execute("SELECT * FROM tb_login_fallido")]
    finally:
        con.close()
    assert filas and "mala-secreta" not in repr(filas)


# ── Cupo de logins ───────────────────────────────────────────────────
def test_cupo_de_logins_por_minuto(cliente, token, sii, monkeypatch):
    monkeypatch.setattr(gestor_mod, "LOGINS_POR_MINUTO", 2)
    ruts = ["11111111-1", "22222222-2", "33333333-3"]
    codigos = [_pedir(cliente, token, rut_login=r).status_code for r in ruts]
    assert codigos == [200, 200, 429]
    r = _pedir(cliente, token, rut_login="44444444-4")
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    assert r.json()["error"] == "limite_sii"


# ── Bitácora ─────────────────────────────────────────────────────────
def test_bitacora_anota_el_error(cliente, token, sii):
    _pedir(cliente, token, clave="mala")
    fila = _ultima_auditoria()
    assert fila["codigo"] == 422 and fila["error"] == "sii_login_rechazado"


# ── Tipos de falla de login ──────────────────────────────────────────
def _retroceder_fallos(minutos):
    con = conectar()
    try:
        con.execute("UPDATE tb_login_fallido SET at = datetime(at, ?)", (f"-{minutos} minutes",))
        con.commit()
    finally:
        con.close()


def test_falla_dudosa_se_puede_reintentar_mas_tarde(cliente, token, sii):
    sii.pagina_rechazo = "<html><title>Error</title><p>Servicio no disponible, intente más tarde</p></html>"
    r = _pedir(cliente, token, clave="cualquiera")
    assert r.status_code == 502 and r.json()["error"] == "sii_login_incierto"
    assert "Servicio no disponible" in r.json()["mensaje"]
    r = _pedir(cliente, token, clave="cualquiera")                   # al tiro: freno corto
    assert r.status_code == 423 and sii.logins == 1
    _retroceder_fallos(51)
    assert _pedir(cliente, token, clave="cualquiera").json()["error"] == "sii_login_incierto"
    assert sii.logins == 2


def test_clave_bloqueada_no_se_reintenta(cliente, token, sii):
    sii.pagina_rechazo = "<html><p>Su clave se encuentra bloqueada</p></html>"
    r = _pedir(cliente, token, clave="mala")
    assert r.status_code == 422 and r.json()["error"] == "sii_login_bloqueado"
    _retroceder_fallos(120)
    assert _pedir(cliente, token, clave="mala").status_code == 423 and sii.logins == 1


def test_intento_forzado_se_salta_el_freno_de_la_clave(cliente, token, sii):
    assert _pedir(cliente, token, clave="mala").status_code == 422
    assert _pedir(cliente, token, clave="mala").status_code == 423      # frenada: el SII no lo ve
    r = cliente.post("/v1/sii/rcv/resumen", json={"rut_login": "16.458.204-3", "clave": "mala", "periodo": "202609",
                                                  "forzar_login": True}, headers={"Authorization": f"Bearer {token}"})
    assert r.json()["error"] == "sii_login_rechazado" and sii.logins == 2   # intento manual forzado: sí llega al SII
