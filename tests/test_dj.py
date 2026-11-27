"""DJ de renta (djconsultarentaui) contra un SII simulado: presentadas e información de terceros."""
import json

import httpx
import pytest

from services.sii import dj, sesion
from tests.test_sii import CLAVE, SIIFalso


def _celda(v, colspan=1, span=False):
    return {"colspan": colspan, "rowspan": 1, "value": v, "esParteDeSpan": span}


def _tabla(*filas):
    """filas: (tipo, [celdas]) → forma real {"00": {"fila": {"00": celda…}, "tipoCelda": …}}."""
    return {f"{i:02d}": {"fila": {f"{j:02d}": c for j, c in enumerate(cs)}, "tipoCelda": t} for i, (t, cs) in enumerate(filas)}


TERCEROS = [
    {"title": "Sobre Retenciones Efectuadas Conforme A Los Arts. 42° N° 2", "formKey": 1,
     "listAgenteRetenedor": {"1879": {"resumen": {"tabla": _tabla(
         ("cabecera", [_celda("Cantidad de Informantes"), _celda("Monto Retenido Anual Actualizado", 2), _celda(None, span=True)]),
         ("cabecera", [_celda(None), _celda("Honorarios · Tasa 14.5%"), _celda("Directores")]),
         ("dato", [_celda("37"), _celda("3.791.160"), _celda("0")]))}}}},
    {"title": "Ingresos de Primera CategorÃ\xada según F29", "formKey": 2,          # mojibake + guion invisible reales
     "listAgenteRetenedor": {"29": {"resumen": {"tabla": _tabla(
         ("cabecera", [_celda("Formulario F29", 2), _celda(None, span=True)]),
         ("cabecera", [_celda("Cantidad de F29"), _celda("PPM Anual Actualizado")]),
         ("dato", [_celda("12"), _celda("29.560.711")]))}}}},
]
PRESENTADAS = [
    {"id": 1, "titulo": "Sobre Rentas Del Art 42 Nº 1 (Sueldos) ", "dj": 1887, "estados": {"2026": "Aceptada", "2025": "Aceptada"}},
    {"id": 2, "titulo": "Sobre Bienes Raíces Arrendados", "dj": 1835, "estados": {"2026": "Aceptada"}},
]

INTEGRAL_DETALLE = [
    {"id": 7, "titulo": "sobre Base Imponible de Primera CategorÃ­a Pro pyme transparente", "dj": 1947, "result": [
        {"key": 70, "estado": "Rectificada", "fecha": "2026-03-01T10:00:00", "mes": None, "folio": 100, "tipoDeclaracion": "Original", "casos": 1},
        {"key": 71, "estado": "Aceptada", "fecha": "2026-04-11T14:39:11", "mes": None, "folio": 101, "tipoDeclaracion": "Rectificatoria", "casos": 1}]},
    {"id": 8, "titulo": "Sobre Retenciones", "dj": 1879, "result": [{"key": 80, "estado": "Aceptada", "fecha": "2026-02-11T00:00:00",
                                                                    "mes": None, "folio": 2, "tipoDeclaracion": "Original", "casos": 4}]},
]
SECCION_B = {"SECCIÓN B": {"detalle": {"tabla": _tabla(
    ("cabecera", [_celda("Seccion B: DATOS DE LOS INFORMADOS (propietarios)", 7)] + [_celda(None, span=True)] * 6),
    ("cabecera", [_celda("N°"), _celda("RUT del titular", 3), _celda(None, span=True), _celda(None, span=True),
                  _celda("Base Imponible a tributar con impuestos finales"), _celda("DATOS INFORMATIVOS · Retiros, remesas o distribuciones del ejercicio"),
                  _celda("PPM puesto a disposición de los propietarios")]),
    ("dato", [_celda("1"), _celda("11111111"), _celda("-"), _celda("1"), _celda("1.481.459"), _celda("0"), _celda("222.102")]))}}}


class SIIDj(SIIFalso):
    def __init__(self, error=None, **kw):
        super().__init__(**kw)
        self.error, self.dj_pedidos = error, []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.host == "www4.sii.cl" and req.url.path.startswith("/djconsultarentaui/"):
            sid = req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0]
            if sid not in self.validas:
                return httpx.Response(401, text="<html>HTTP Status 401</html>")
            metodo = req.url.path.rsplit("/", 1)[-1]
            if req.method == "GET":
                return httpx.Response(200, text="<html>app</html>")
            self.dj_pedidos.append((metodo, json.loads(req.content) if req.content else None))
            if metodo == "obtenerPeriodo":
                return httpx.Response(200, text="2026")
            if self.error:
                return httpx.Response(200, json={"metaData": {"errors": [{"descripcion": self.error}]}, "data": None})
            datos = {"getDjIntegralAnual": PRESENTADAS, "getAgenteRetenedor": TERCEROS, "getDjIntegralAnualDetalle": INTEGRAL_DETALLE,
                     "getDjDetalle": {"listDetalle": SECCION_B}}[metodo]
            # la API del SII responde en UTF-8 salvo excepciones: aquí, latin-1 como en las páginas viejas
            return httpx.Response(200, content=json.dumps({"metaData": {"errors": None}, "data": datos}, ensure_ascii=False).encode("utf-8"),
                                  headers={"content-type": "application/json"})
        return super().__call__(req)


@pytest.fixture
def sii_dj(monkeypatch):
    def _instalar(**kw):
        falso = SIIDj(**kw)
        monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
        return falso
    return _instalar


def _post(cliente, token, ruta, **extra):
    return cliente.post(ruta, json={"rut_login": "16.458.204-3", "clave": CLAVE, **extra},
                        headers={"Authorization": f"Bearer {token}"})


def test_presentadas(cliente, token, sii_dj):
    falso = sii_dj()
    js = _post(cliente, token, "/v1/sii/dj/presentadas").json()
    assert js["anio_tributario"] == 2026 and js["anios"] == [2026, 2025, 2024]
    assert [d["dj"] for d in js["declaraciones"]] == [1835, 1887]
    assert js["declaraciones"][1] == {"dj": 1887, "titulo": "Sobre Rentas Del Art 42 Nº 1 (Sueldos)",
                                      "estados": {"2026": "Aceptada", "2025": "Aceptada"}}
    metodo, cuerpo = falso.dj_pedidos[-1]
    assert metodo == "getDjIntegralAnual" and cuerpo["data"] == {"periodo": "2026", "rut": "16458204", "dv": "3"}
    assert cuerpo["metaData"]["namespace"].endswith("FacadeService/getDjIntegralAnual") and cuerpo["metaData"]["conversationId"]


def test_terceros_aplana_tablas(cliente, token, sii_dj):
    falso = sii_dj()
    js = _post(cliente, token, "/v1/sii/dj/terceros", anio=2025).json()
    assert js["anio_tributario"] == 2025 and falso.dj_pedidos[-1][1]["data"] == {"periodo": "202500"}
    hon, ppm = js["secciones"]
    assert hon["codigo"] == "1879" and hon["columnas"] == ["Cantidad de Informantes",
                                                         "Monto Retenido Anual Actualizado · Honorarios · Tasa 14.5%",
                                                         "Monto Retenido Anual Actualizado · Directores"]
    assert hon["filas"] == [[37, 3791160, 0]] and hon["valores"]["Monto Retenido Anual Actualizado · Honorarios · Tasa 14.5%"] == 3791160
    assert ppm["titulo"] == "Ingresos de Primera Categoría según F29"                  # mojibake arreglado
    assert ppm["valores"] == {"Formulario F29 · Cantidad de F29": 12, "Formulario F29 · PPM Anual Actualizado": 29560711}
    assert "obtenerPeriodo" not in [m for m, _ in falso.dj_pedidos]                        # con año explícito no lo pide


def test_nunca_llama_acciones_de_escritura():
    assert not {"anularDJ", "createMessage", "updateMessage"} & dj._PERMITIDOS


def test_error_del_sii_y_solo_rut_de_login(cliente, token, sii_dj):
    sii_dj(error="Servicio no disponible")
    r = _post(cliente, token, "/v1/sii/dj/presentadas")
    assert r.status_code == 502 and "Servicio no disponible" in r.json()["mensaje"]
    assert _post(cliente, token, "/v1/sii/dj/terceros", rut="11.111.111-1").status_code == 403


def test_textos():
    assert dj._texto("Compra de vehÃ­culo") == "Compra de vehículo"                 # UTF-8 leído como latin-1
    assert dj._texto("Categorí­a según  F29 ") == "Categoría según F29"             # guion invisible real


def test_numeros():
    assert dj._numero("3.008.985") == 3008985 and dj._numero("-1.234") == -1234 and dj._numero("0") == 0
    assert dj._numero("0,7") == 0.7 and dj._numero("Sí") == "Sí" and dj._numero(None) is None


def test_detalle_de_la_dj_vigente(cliente, token, sii_dj):
    falso = sii_dj()
    js = _post(cliente, token, "/v1/sii/dj/detalle", anio=2026, formularios=[1947]).json()
    assert js["anio_tributario"] == 2026 and [d["dj"] for d in js["declaraciones"]] == [1947]
    d = js["declaraciones"][0]
    assert d["folio"] == 101 and d["estado"] == "Aceptada" and d["presentaciones"] == 2      # la vigente: la última aceptada
    assert d["titulo"].startswith("sobre Base Imponible de Primera Categoría")
    reg = d["secciones"][0]["registros"][0]
    assert d["secciones"][0]["nombre"] == "SECCIÓN B"
    assert reg == {"N°": 1, "RUT del titular": "11111111-1", "Base Imponible a tributar con impuestos finales": 1481459,
                   "DATOS INFORMATIVOS · Retiros, remesas o distribuciones del ejercicio": 0,
                   "PPM puesto a disposición de los propietarios": 222102}
    metodo, cuerpo = falso.dj_pedidos[-1]
    assert metodo == "getDjDetalle" and cuerpo["data"] == {"periodo": "202600", "rut": "16458204", "dv": "3", "dj": 1947, "key": 71,
                                                           "page": 1, "seccion": "", "tipoConsulta": 1}
    todas = _post(cliente, token, "/v1/sii/dj/detalle", anio=2026).json()
    assert [d["dj"] for d in todas["declaraciones"]] == [1879, 1947]
