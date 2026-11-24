"""RCV · cambio de tipo de compra contra un SII simulado: relee antes de cambiar, confirma RELEYENDO y exige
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
        self.cambios, self.rechazar_cambio, self.sin_confirmar, self.falla_tras_cambiar = [], False, False, False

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
        if self.falla_tras_cambiar:                     # el cambio quedó hecho, pero la respuesta se perdió
            return httpx.Response(500, text="<html>Error</html>")
        # Como el SII real (24-nov-2026): al cambiar, `data` viene como TEXTO, no con el documento.
        return httpx.Response(200, json={"data": "Registro modificado", "metaData": {"errors": None}})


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


# ── Aceptar compras pendientes ───────────────────────────────────────
class SIIPendientes(SIIComplementos):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.pendientes = {("33", "500", "76111111"), ("33", "501", "76111111")}
        self.envios, self.codigo, self.ignorar, self.respuesta = [], 0, False, None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        ruta = req.url.path
        if not ruta.startswith("/consdcvinternetui/") or not ruta.endswith(("getResumen", "getDetalleCompra", "ingresarAceptacionReclamoDocs")):
            return super().__call__(req)
        sid = req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0]
        if sid not in self.validas:
            return httpx.Response(401, text="<html>HTTP Status 401</html>")
        cuerpo = json.loads(req.content)
        d = cuerpo["data"]
        if ruta.endswith("getResumen"):
            if d["estadoContab"] != "PENDIENTE":
                return super().__call__(req)
            n = len(self.pendientes)
            return httpx.Response(200, json={"data": [{"rsmnTipoDocInteger": 33, "dcvNombreTipoDoc": "Factura", "rsmnTotDoc": n}] if n else [],
                                             "respEstado": {"codRespuesta": 0 if n else 3}})
        if ruta.endswith("getDetalleCompra"):
            assert d["estadoContab"] == "PENDIENTE"
            return httpx.Response(200, json={"data": [{"detTipoDoc": 33, "detNroDoc": int(f), "detRutDoc": int(r), "detDvDoc": "6",
                                                       "detRznSoc": "PROV", "detMntTotal": 1190} for _, f, r in sorted(self.pendientes)],
                                             "respEstado": {"codRespuesta": 0}})
        self.envios.append(d)
        if self.codigo:
            return httpx.Response(200, json={"respEstado": {"codRespuesta": self.codigo, "msgeRespuesta": "Plazo vencido"}})
        if not self.ignorar:
            for x in d["dteAcuRe"]:
                self.pendientes.discard((str(x["detTipoDoc"]), x["detNroDoc"], x["detRutDoc"]))
        if self.respuesta == "caida":                   # aceptó, pero la respuesta se perdió
            return httpx.Response(500, text="<html>Error</html>")
        if self.respuesta == "lista":
            return httpx.Response(200, json=[{"ok": True}])
        if self.respuesta == "texto":
            return httpx.Response(200, json={"eventosOk": len(d["dteAcuRe"]), "respEstado": {"codRespuesta": "0"}})
        return httpx.Response(200, json={"eventosOk": len(d["dteAcuRe"]), "respEstado": {"codRespuesta": 0}})


@pytest.fixture
def pend(monkeypatch):
    falso = SIIPendientes()
    monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
    return falso


def _aceptar(cliente, token, docs, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, "periodo": "202610", "documentos": docs, "confirmo_aceptacion": True} | extra
    return cliente.post("/v1/sii/rcv/aceptar", json=cuerpo, headers={"Authorization": f"Bearer {token}"})


PEND = [{"tipo_doc": 33, "folio": 500, "rut_contraparte": "76111111-6"}, {"tipo_doc": 33, "folio": 999, "rut_contraparte": "76111111-6"}]


def test_acepta_solo_lo_pendiente_y_confirma(cliente, token, pend):
    js = _aceptar(cliente, token, PEND).json()
    assert [d["resultado"] for d in js["documentos"]] == ["aceptado", "no_pendiente"] and js["aceptados"] == 1
    assert pend.envios == [{"dteAcuRe": [{"detRutDoc": "76111111", "detDvDoc": "6", "detTipoDoc": 33, "detNroDoc": "500",
                                          "dedCodEvento": "ERM"}], "rutAutenticado": "16458204", "dvAutenticado": "3"}]
    pend.envios.clear()
    assert _aceptar(cliente, token, PEND[:1]).json()["documentos"][0]["resultado"] == "no_pendiente" and pend.envios == []


def test_rechazo_e_incierto(cliente, token, pend):
    pend.codigo = 100
    d = _aceptar(cliente, token, PEND[:1]).json()["documentos"][0]
    assert d["resultado"] == "rechazado" and d["mensaje"] == "Plazo vencido"
    pend.codigo, pend.ignorar = 0, True
    assert _aceptar(cliente, token, PEND[:1]).json()["documentos"][0]["resultado"] == "incierto"


def test_aceptar_exige_confirmacion_y_tope(cliente, token, pend):
    assert _aceptar(cliente, token, PEND, confirmo_aceptacion=False).status_code == 422
    assert _aceptar(cliente, token, PEND * 13).status_code == 422                   # 26 > 25
    assert pend.envios == []


def test_respuesta_en_texto_o_perdida_se_confirma_releyendo(cliente, token, sii):
    """Caso real 24-nov-2026: el SII cambió el tipo y respondió `data` como texto; la API caía con 500 y el portal lo
    mostraba como error aunque el cambio estaba hecho. Ahora se confirma releyendo el documento."""
    js = _pedir(cliente, token, documentos=DOCS[:1], tipo_compra=6).json()
    assert (js["documentos"][0]["resultado"], js["documentos"][0]["despues"]) == ("cambiado", 6)
    assert js["documentos"][0]["mensaje"] == "Registro modificado"
    sii.falla_tras_cambiar = True
    js = _pedir(cliente, token, tipo_compra=5).json()               # los dos: uno falla al responder, no corta el otro
    assert [(d["resultado"], d["despues"]) for d in js["documentos"]] == [("cambiado", 5), ("cambiado", 5)]
    assert js["cambiados"] == 2


@pytest.mark.parametrize("respuesta", ["texto", "lista", "caida"])
def test_aceptacion_se_confirma_releyendo_aunque_la_respuesta_cambie(cliente, token, pend, respuesta):
    """Como en el cambio de tipo (24-nov-2026): la forma de la respuesta del SII no decide; manda «Pendientes» releído.
    Antes, un código "0" en texto marcaba «rechazado» una aceptación hecha, y una lista hacía caer la API."""
    pend.respuesta = respuesta
    r = _aceptar(cliente, token, PEND[:1])
    assert r.status_code == 200, r.text
    assert r.json()["documentos"][0]["resultado"] == "aceptado" and r.json()["aceptados"] == 1
