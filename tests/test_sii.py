"""Extractores SII contra un SII simulado (httpx.MockTransport): nunca se llama al real."""
import json

import httpx
import pytest

from app.database import conectar
from services.sii import sesion
from services.sii.rut import calcular_dv, separar_rut

CLAVE = "clave-secreta-de-prueba"


class SIIFalso:
    """Imita las respuestas del SII. `clave_ok` decide si el login entrega sesión."""

    def __init__(self, clave_ok=True, cod_rcv=0, falla_red=False):
        self.clave_ok, self.cod_rcv, self.falla_red = clave_ok, cod_rcv, falla_red
        self.pedidos_rcv = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.falla_red:
            raise httpx.ConnectError("sin red")
        if req.url.path.endswith("CAutInicio.cgi"):
            ok = self.clave_ok and f"clave={CLAVE}" in req.content.decode()
            cookies = [("set-cookie", "CSESSIONID=SESION123; Domain=.sii.cl; Path=/")] if ok else []
            return httpx.Response(200, headers=cookies, text="<html>ok</html>")
        if req.url.path.endswith("getResumen"):
            cuerpo = json.loads(req.content)
            self.pedidos_rcv.append(cuerpo)
            datos = []
            if self.cod_rcv == 0:
                monto = 1000 if cuerpo["data"]["operacion"] == "VENTA" else 500
                datos = [{"rsmnTipoDocInteger": 33, "dcvNombreTipoDoc": "Factura Electrónica",
                          "rsmnTotDoc": 2, "rsmnMntNeto": monto, "rsmnMntIVA": monto * 19 // 100,
                          "rsmnMntTotal": monto * 119 // 100, "rsmnMntExe": None}]
                if cuerpo["data"]["operacion"] == "COMPRA":     # el SII la informa en positivo
                    datos.append({"rsmnTipoDocInteger": 61, "dcvNombreTipoDoc": "Nota de Crédito",
                                  "rsmnTotDoc": 1, "rsmnMntNeto": 100, "rsmnMntIVA": 19,
                                  "rsmnMntTotal": 119})
            return httpx.Response(200, json={"respEstado": {"codRespuesta": self.cod_rcv,
                                                            "msgeRespuesta": "msg"},
                                             "data": datos})
        return httpx.Response(200, text="<html>login</html>")


@pytest.fixture
def sii(monkeypatch):
    def _instalar(**kw):
        falso = SIIFalso(**kw)
        monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
        return falso
    return _instalar


def _pedir(cliente, token, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, "periodo": "202610", **extra}
    return cliente.post("/v1/sii/rcv/resumen", json=cuerpo,
                        headers={"Authorization": f"Bearer {token}"})


# ── RUT ──────────────────────────────────────────────────────────────
def test_rut():
    assert separar_rut("16.458.204-3") == ("16458204", "3")
    assert separar_rut("016458204") == ("16458204", "3")
    assert calcular_dv("15792098") == "7"
    with pytest.raises(ValueError):
        separar_rut("16.458.204-9")


# ── RCV resumen ──────────────────────────────────────────────────────
def test_rcv_resumen_ok(cliente, token, sii):
    falso = sii()
    r = _pedir(cliente, token)
    assert r.status_code == 200
    js = r.json()
    assert js["rut"] == "16458204-3" and js["periodo"] == "202610"
    assert js["ventas"]["totales"]["neto"] == 1000 and js["ventas"]["totales"]["total"] == 1190
    assert js["compras"]["detalle"][0]["tipo_doc"] == 33
    assert js["compras"]["detalle"][0]["exento"] == 0          # None del SII -> 0
    # conversationId = la cookie de sesión
    assert falso.pedidos_rcv[0]["metaData"]["conversationId"] == "SESION123"


def test_notas_de_credito_restan(cliente, token, sii):
    sii()
    compras = _pedir(cliente, token).json()["compras"]
    nc = compras["detalle"][1]
    assert nc["tipo_doc"] == 61 and nc["neto"] == 100 and nc["signo"] == -1   # detalle tal cual
    assert compras["totales"]["neto"] == 500 - 100
    assert compras["totales"]["total"] == 595 - 119
    assert compras["totales"]["documentos"] == 3                            # se cuentan igual


def test_rcv_otro_rut(cliente, token, sii):
    falso = sii()
    assert _pedir(cliente, token, rut="15792098").status_code == 200
    assert falso.pedidos_rcv[0]["data"]["rutEmisor"] == "15792098"
    assert falso.pedidos_rcv[0]["data"]["dvEmisor"] == "7"


def test_rcv_sin_datos(cliente, token, sii):
    sii(cod_rcv=3)
    js = _pedir(cliente, token).json()
    assert js["ventas"]["detalle"] == [] and js["ventas"]["totales"]["total"] == 0


def test_login_rechazado(cliente, token, sii):
    sii(clave_ok=False)
    r = _pedir(cliente, token)
    assert r.status_code == 422 and r.json()["error"] == "sii_login_rechazado"


def test_sin_autorizacion(cliente, token, sii):
    sii(cod_rcv=99)
    r = _pedir(cliente, token)
    assert r.status_code == 403 and r.json()["error"] == "sii_sin_autorizacion"


def test_sii_caido(cliente, token, sii):
    sii(falla_red=True)
    r = _pedir(cliente, token)
    assert r.status_code == 502 and r.json()["error"] == "sii_no_disponible"


def test_requiere_token(cliente, sii):
    sii()
    r = cliente.post("/v1/sii/rcv/resumen",
                     json={"rut_login": "16458204-3", "clave": CLAVE, "periodo": "202610"})
    assert r.status_code == 401


# ── La clave nunca sale de vuelta ni queda registrada ────────────────
def test_pedido_invalido_no_repite_la_clave(cliente, token, sii):
    sii()
    r = _pedir(cliente, token, periodo="2026-10")
    assert r.status_code == 422
    assert CLAVE not in r.text
    assert r.json()["detalle"][0]["campo"] == "periodo"
    r = _pedir(cliente, token, rut_login="16.458.204-9")
    assert r.status_code == 422 and CLAVE not in r.text


def test_clave_no_queda_en_la_bd(cliente, token, sii):
    sii()
    _pedir(cliente, token)
    con = conectar()
    try:
        filas = [tuple(r) for r in con.execute("SELECT * FROM tb_auditoria")]
    finally:
        con.close()
    assert filas and CLAVE not in repr(filas)
