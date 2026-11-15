"""Peticiones Administrativas (sispadinternet, GWT versión 5) contra un SII simulado.

El SII simulado sirve el JavaScript real de la aplicación (tests/fixtures/sii_gwt5, código de la app, sin datos) y
responde con respuestas reales ANONIMIZADAS (nombres, RUT, direcciones, correos y el texto de la solicitud cambiados).
Como el SII real: sin sesión, hasta el JavaScript redirige al login; con la política equivocada responde
IncompatibleRemoteServiceException; y los métodos que escriben NO deben llamarse nunca.
"""
import gzip
from pathlib import Path

import httpx
import pytest

from services.sii import gwt5, peticiones, sesion
from tests.test_sii import CLAVE, SIIFalso

FIX = Path(__file__).parent / "fixtures" / "sii_gwt5"
POL_PETICION, POL_MANTENEDOR = "598C9D524B940C07227C7D58BBBBDDFC", "D2923E2400290C678F3D245240B4847F"
ESCRITURA = ("agregarPeticion", "retirarPeticion", "generaPeticionAtravesBorrador", "borrarBorrador",
             "borrarArchivosServidor", "updateBorradorInternet", "updateCompletarAntecedentesInternet")
LOGIN = "https://zeusr.sii.cl/AUT2000/InicioAutenticacion/IngresoRutClave.html?https://www3.sii.cl/sispadinternet/"


@pytest.fixture(autouse=True)
def _sin_cache():
    gwt5._CACHE.clear()
    yield
    gwt5._CACHE.clear()


class SIIPeticiones(SIIFalso):
    def __init__(self, sin_peticiones=False, **kw):
        super().__init__(**kw)
        self.sin_peticiones, self.rpc = sin_peticiones, []

    def _con_sesion(self, req) -> bool:
        sid = req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0]
        return sid in self.validas

    def __call__(self, req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        if not u.startswith(peticiones.BASE):
            return super().__call__(req)
        if not self._con_sesion(req):                                  # hasta el JavaScript exige sesión
            return httpx.Response(302, headers={"location": LOGIN})
        if req.method == "GET":
            if u.endswith("sispadinternet.nocache.js"):
                return httpx.Response(200, text=(FIX / "sispad.nocache.js").read_text(encoding="utf-8"))
            if u.endswith(".cache.html"):
                return httpx.Response(200, text=gzip.decompress((FIX / "sispad.cache.html.gz").read_bytes()).decode("utf-8"))
            return httpx.Response(200, text="<html>Sistema de Peticiones Administrativas</html>")
        cuerpo = req.content.decode()
        self.rpc.append(cuerpo)
        assert not any(f"|{m}|" in cuerpo for m in ESCRITURA), "se llamó un método que escribe en el SII"
        assert cuerpo.startswith("5|0|"), "el SII de peticiones habla GWT versión 5"
        ajena = '//EX[2,1,["com.google.gwt.user.client.rpc.IncompatibleRemoteServiceException/3936916533","This application is out of date"],0,5]'
        if u.endswith("/mantenedor"):
            if POL_MANTENEDOR not in cuerpo:
                return httpx.Response(200, text=ajena)
            return httpx.Response(200, text=(FIX / "estados.txt").read_text(encoding="utf-8"))
        if u.endswith("/peticion"):
            if POL_PETICION not in cuerpo:
                return httpx.Response(500, text="The call failed on the server; see server log for details")
            if self.sin_peticiones:
                return httpx.Response(200, text='//OK[0,1,["[Lcl.sii.sdi.difsj.sispad.to.PeticionTo;/3425696742"],0,5]')
            return httpx.Response(200, text=(FIX / "peticiones.txt").read_text(encoding="utf-8"))
        return httpx.Response(404)


@pytest.fixture
def sii_pet(monkeypatch):
    def _instalar(**kw):
        falso = SIIPeticiones(**kw)
        monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
        return falso
    return _instalar


def _post(cliente, token, **extra):
    return cliente.post("/v1/sii/peticiones", json={"rut_login": "16.458.204-3", "clave": CLAVE, **extra},
                        headers={"Authorization": f"Bearer {token}"})


def test_estructura_sacada_del_javascript_real():
    js = gzip.decompress((FIX / "sispad.cache.html.gz").read_bytes()).decode("utf-8")
    m = gwt5.Modulo5.desde_js(peticiones.BASE, "P", js)
    assert POL_PETICION in m.politicas and POL_MANTENEDOR in m.politicas and len(m.politicas) == 5
    firma = "cl.sii.sdi.difsj.sispad.to.PeticionTo/4173812744"
    nombres = set(m.nombres(firma).values())
    assert {"petcFolio", "petcObservaciones", "historial", "materia", "petcFechaRecepcion"} <= nombres
    assert ("historial" in nombres) and all(t in ("texto", "objeto", "largo", "bool", "numero") for _, t in m.plan(firma))
    assert m.pedido(POL_PETICION, peticiones.INTERFAZ["peticion"], "peticionesUsuario",
                    [(peticiones.ENTERO, 16458204), (peticiones.TEXTO, "3")]).startswith("5|0|7|https://www3.sii.cl/sispadinternet/|")


def test_respuesta_que_no_calza_es_error():
    js = gzip.decompress((FIX / "sispad.cache.html.gz").read_bytes()).decode("utf-8")
    m = gwt5.Modulo5.desde_js(peticiones.BASE, "P", js)
    texto = (FIX / "estados.txt").read_text(encoding="utf-8")
    with pytest.raises(gwt5.ErrorGWT5):
        gwt5.decodificar(m, texto.replace("//OK[", "//OK[7,", 1))           # un valor de más: la estructura no calza


def test_peticiones(cliente, token, sii_pet):
    falso = sii_pet()
    r = _post(cliente, token)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["rut"] == "16458204-3" and len(d["estados"]) == 21
    assert {"id": 7, "nombre": "Resuelta"} in d["estados"] and {"id": 18, "nombre": "Cerrada"} in d["estados"]
    p = d["peticiones"][0]
    assert p["folio"] == "70000000001" and p["materia"] == "Condonaciones" and p["medio"] == "Internet"
    assert p["texto"].startswith("Solicito revisar la multa") and p["fecha_ingreso"] == "2026-11-14T19:13:37"
    assert (p["estado_id"], p["estado"], p["estado_fecha"]) == (2, "Recepcionada", "2026-11-14T19:22:04")
    assert p["funcionario"]["nombre"] == "María José Perez Soto" and p["funcionario"]["regional"] == "IX DIRECCIÓN REGIONAL TEMUCO"
    assert [h["mensaje"] for h in p["historial"]][0] == "Petición Recepcionada por el SII" and len(p["historial"]) == 3
    # Primera vez: prueba las políticas; luego usa la que sirvió.
    assert all(c.startswith("5|0|") for c in falso.rpc)
    n = len(falso.rpc)
    _post(cliente, token)
    assert len(falso.rpc) == n + 2                                        # estados + peticiones, sin volver a probar


def test_sin_peticiones(cliente, token, sii_pet):
    sii_pet(sin_peticiones=True)
    d = _post(cliente, token).json()
    assert d["peticiones"] == [] and len(d["estados"]) == 21


def test_solo_rut_de_login(cliente, token, sii_pet):
    sii_pet()
    r = _post(cliente, token, rut="76.093.184-5")
    assert r.status_code == 403 and r.json()["error"] == "sii_sin_autorizacion"


def test_solo_metodos_de_lectura():
    with pytest.raises(AssertionError):
        peticiones._llamar(None, "peticion", "retirarPeticion", [])
