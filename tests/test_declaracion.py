"""F29 declarado: declaración completa (GWT findDeclaracionesByFolio) y PDF oficial (formCompacto), SII simulado."""
import httpx
import pytest

from services.sii import sesion
from tests.test_gwt import RUT, Escritor, SIIGwt, _post, modulos, _sin_cache  # noqa: F401  (fixtures)

XML = ('<?xml version="1.0"?><FormularioRfi><Formulario><Folio>9352741616</Folio><ListaCodigos>'
       '<Codigos nro="1"><Codigo>01</Codigo><Valor>EMPRESA DE PRUEBA &amp; CIA</Valor></Codigos>'
       '<Codigos nro="2"><Codigo>538</Codigo><Valor>20089263</Valor></Codigos>'
       '<Codigos nro="3"><Codigo>115</Codigo><Valor>3.5</Valor></Codigos>'
       '<Codigos nro="4"><Codigo>9925</Codigo><Valor>IF290242090412742332</Valor></Codigos>'
       '</ListaCodigos><EfrmCodigo>886840117</EfrmCodigo></Formulario></FormularioRfi>')
HTML = "<table><tr><td>24</td><td>TOTAL DÉBITOS</td><td>538</td><td>20.089.263</td></tr></table>"


class SIIDeclaracion(SIIGwt):
    def __init__(self, modulos, rut_respuesta=RUT, folio_respuesta=9352741616, **kw):
        super().__init__(modulos, **kw)
        self.rut_respuesta, self.folio_respuesta, self.pdf_pedidos = rut_respuesta, folio_respuesta, []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/rfiInternet/formCompacto":
            self.pdf_pedidos.append(dict(req.url.params))
            if not req.url.params.get("codInt"):
                return httpx.Response(200, text="<html><h1>Error</h1></html>")
            return httpx.Response(200, content=b"%PDF-1.4 falso", headers={"content-type": "application/pdf"})
        if req.method == "POST" and "|findDeclaracionesByFolio|" in req.content.decode(errors="ignore"):
            sid = req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0]
            if sid not in self.validas:
                return super().__call__(req)
            self.rpc.append(req.content.decode())
            fi = ("FormularioInterno", {
                "efrmFolio": self.folio_respuesta, "efrmRut": self.rut_respuesta, "efrmPeriodo": 202609, "efrmCodigo": 886840117,
                "etfrDescWebFisc": "Vigente", "descIngreso": "Propuesta Modificada - Complementada",
                "efrmFechaStr": "19/10/2026", "efrmHoraStr": "18:00:12", "efrmFechaEnvioTgrStr": "20/10/2026",
                "efrmHoraEnvioTgrStr": "12:08:10",
                "declaracionCnEstado": ("DeclaracionCnEstados", {"declXmldata": XML, "declaracionHtml": HTML}),
            })
            return httpx.Response(200, text=Escritor(self.mods["giros"]).respuesta(("arreglo", "FormularioInterno", [fi])))
        return super().__call__(req)


@pytest.fixture
def sii_decl(monkeypatch, modulos):
    def _instalar(**kw):
        falso = SIIDeclaracion(modulos, **kw)
        monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
        return falso
    return _instalar


def test_declaracion_completa(cliente, token, sii_decl):
    falso = sii_decl()
    js = _post(cliente, token, "/v1/sii/f29/declaracion", periodo="202609", con_html=True).json()
    assert js["folio"] == 9352741616 and js["cod_int"] == 886840117 and js["estado"] == "Vigente"
    assert js["fecha_presentacion"] == "2026-10-19 18:00:12" and js["fecha_envio_tgr"] == "2026-10-20 12:08:10"
    assert js["codigos"] == [{"codigo": 1, "valor": "EMPRESA DE PRUEBA & CIA"}, {"codigo": 538, "valor": 20089263},
                             {"codigo": 115, "valor": 3.5}, {"codigo": 9925, "valor": "IF290242090412742332"}]
    assert js["html"] == HTML and js["monto"] == 111499
    assert "|findDeclaracionesByFolio|" in falso.rpc[0]
    sin_html = _post(cliente, token, "/v1/sii/f29/declaracion", periodo="202609").json()
    assert "html" not in sin_html


def test_pdf_usa_el_codigo_interno_del_estado(cliente, token, sii_decl):
    falso = sii_decl()
    r = _post(cliente, token, "/v1/sii/f29/pdf", periodo="202609")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF")
    assert falso.pdf_pedidos == [{"folio": "9352741616", "rut": str(RUT), "form": "029", "codInt": "886840117"}]
    assert falso.rpc == []                                           # sin GWT: basta la API del estado


def test_sin_declaracion_es_404(cliente, token, sii_decl):
    sii_decl(f29="sin_declaracion")
    for ruta in ("/v1/sii/f29/pdf", "/v1/sii/f29/declaracion"):
        r = _post(cliente, token, ruta, periodo="202609")
        assert r.status_code == 404 and r.json()["error"] == "sii_sin_declaracion"


def test_folio_de_una_rectificada(cliente, token, sii_decl):
    falso = sii_decl(f29="rectificada", folio_respuesta=9352000001)
    assert _post(cliente, token, "/v1/sii/f29/pdf", periodo="202609", folio=9352000001).status_code == 200
    # la declaración antigua no trae su código interno en el estado: se toma de la declaración completa (GWT)
    assert falso.pdf_pedidos[-1] == {"folio": "9352000001", "rut": str(RUT), "form": "029", "codInt": "886840117"}
    assert "|findDeclaracionesByFolio|" in falso.rpc[-1]
    assert _post(cliente, token, "/v1/sii/f29/pdf", periodo="202609", folio=1).status_code == 404


def test_otro_rut_en_la_respuesta_se_rechaza(cliente, token, sii_decl):
    sii_decl(rut_respuesta=11111111)
    assert _post(cliente, token, "/v1/sii/f29/declaracion", periodo="202609").status_code == 403


def test_con_folio_no_consulta_el_estado(cliente, token, sii_decl):
    falso = sii_decl()
    js = _post(cliente, token, "/v1/sii/f29/declaracion", periodo="202609", folio=9352741616).json()
    assert js["folio"] == 9352741616 and falso.pedidos_f29 == []          # el estado del F29 lo limita el SII
    assert js["monto"] is None or isinstance(js["monto"], (int, float))
    assert _post(cliente, token, "/v1/sii/f29/declaracion", periodo="202609", folio=1).status_code == 404


def test_429_del_sii_es_limite(cliente, token, sii_decl, monkeypatch):
    falso = sii_decl()
    original = falso.__class__.__call__

    def limitado(self, req):
        if req.url.path.endswith("getDeclaracionConEstados"):
            return httpx.Response(429, text="Too Many Requests")
        return original(self, req)
    monkeypatch.setattr(falso.__class__, "__call__", limitado)
    r = _post(cliente, token, "/v1/sii/f29/pdf", periodo="202609")
    assert r.status_code == 429 and r.json()["error"] == "limite_sii" and r.headers["retry-after"] == "900"
