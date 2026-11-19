"""RCV · cambio de tipo de compra contra un SII simulado: relee antes de cambiar, confirma con la respuesta y exige
confirmación explícita. Nunca se llama al SII real."""
import json

import httpx
import pytest

from services.sii import sesion
from tests.test_sii import CLAVE, SIIFalso


class SIIComplementos(SIIFalso):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.docs = {("33", "100", "76111111"): "1", ("61", "7", "76222222"): "1"}
        self.cambios, self.rechazar_cambio, self.sin_confirmar = [], False, False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if not req.url.path.startswith("/complementoscvui/"):
            return super().__call__(req)
        sid = req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0]
        if sid not in self.validas:
            return httpx.Response(401, text="<html>HTTP Status 401</html>")
        if req.method == "GET":
            return httpx.Response(200, text="<html>complementos</html>")
        metodo = req.url.path.rsplit("/", 1)[-1]
        cuerpo = json.loads(req.content)
        assert cuerpo["metaData"]["namespace"].endswith(f"FacadeServiceCompCompra/{metodo}")
        d = cuerpo["data"]
        clave = (d["tipoDocumento"], d["numeroDocumento"], d["rutContraparte"])
        if metodo == "obtieneDetalleDocumento":
            if clave not in self.docs:
                return httpx.Response(200, json={"data": None, "metaData": {"errors": [{"descripcion": "Documento no existe"}]}})
            return httpx.Response(200, json={"data": {"det_tipo_transaccion": self.docs[clave], "det_tipo_doc": int(d["tipoDocumento"])},
                                             "metaData": {"errors": None}})
        assert metodo == "cambiaTipoCompra"
        self.cambios.append((clave, d["tipoCompra"]))
        if self.rechazar_cambio:
            return httpx.Response(200, json={"data": None, "metaData": {"errors": [{"descripcion": "Periodo cerrado"}]}})
        if self.sin_confirmar:
            return httpx.Response(200, json={"data": None, "metaData": {"errors": None}})
        self.docs[clave] = d["tipoCompra"]
        return httpx.Response(200, json={"data": {"det_tipo_transaccion": d["tipoCompra"]}, "metaData": {"errors": None}})


@pytest.fixture
def sii(monkeypatch):
    falso = SIIComplementos()
    monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
    return falso


DOCS = [{"tipo_doc": 33, "folio": 100, "rut_contraparte": "76.111.111-6"}, {"tipo_doc": 61, "folio": 7, "rut_contraparte": "76222222-1"}]


def _pedir(cliente, token, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, "periodo": "202610", "documentos": DOCS, "tipo_compra": 7,
              "confirmo_cambio": True} | extra
    return cliente.post("/v1/sii/rcv/tipo-compra", json=cuerpo, headers={"Authorization": f"Bearer {token}"})


def test_cambia_y_confirma(cliente, token, sii):
    r = _pedir(cliente, token)
    assert r.status_code == 200, r.text
    js = r.json()
    assert js["cambiados"] == 2 and js["descripcion"] == "No Corresp. Incluir"
    assert [(d["antes"], d["despues"], d["resultado"]) for d in js["documentos"]] == [(1, 7, "cambiado"), (1, 7, "cambiado")]
    assert sii.cambios == [(("33", "100", "76111111"), "7"), (("61", "7", "76222222"), "7")]


def test_no_repite_lo_ya_cambiado(cliente, token, sii):
    _pedir(cliente, token)
    sii.cambios.clear()
    js = _pedir(cliente, token).json()
    assert [d["resultado"] for d in js["documentos"]] == ["sin_cambio", "sin_cambio"] and sii.cambios == []


def test_documento_inexistente_rechazo_e_incierto(cliente, token, sii):
    js = _pedir(cliente, token, documentos=[{"tipo_doc": 33, "folio": 999, "rut_contraparte": "76111111-6"}]).json()
    assert js["documentos"][0]["resultado"] == "no_encontrado" and "no existe" in js["documentos"][0]["mensaje"]
    sii.rechazar_cambio = True
    js = _pedir(cliente, token, documentos=DOCS[:1]).json()
    assert js["documentos"][0]["resultado"] == "rechazado"
    assert js["documentos"][0]["mensaje"] == "Periodo cerrado"
    sii.rechazar_cambio, sii.sin_confirmar = False, True
    assert _pedir(cliente, token, documentos=DOCS[:1]).json()["documentos"][0]["resultado"] == "incierto"


def test_exige_confirmacion_y_tipo_valido(cliente, token, sii):
    assert _pedir(cliente, token, confirmo_cambio=False).status_code == 422
    assert _pedir(cliente, token, tipo_compra=8).status_code == 422
    assert sii.cambios == []


def test_sesion_vencida_no_duplica(cliente, token, sii):
    _pedir(cliente, token, documentos=DOCS[:1])
    sii.expirar()                                           # el gestor renueva la sesión y reintenta
    sii.cambios.clear()
    js = _pedir(cliente, token, documentos=DOCS[:1], tipo_compra=6).json()
    assert js["documentos"][0]["resultado"] == "cambiado" and len(sii.cambios) == 1
