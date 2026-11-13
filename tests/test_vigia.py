"""Vigía: sondas al SII sin claves, análisis de tráfico y avisos al fallar/recuperarse."""
from datetime import datetime, timedelta

import httpx
import pytest

from app.database import conectar
from services import vigia

FORM_OK = ('<form class="form-inline" method="post" action="/cgi_AUT2000/CAutInicio.cgi" name="myform" '
           'id="myform"><input type="hidden" id="rut" name="rut"><input type="hidden" id="dv" name="dv">'
           '<input type="hidden" id="referencia" value="" name="referencia"><input type="hidden" id="code" '
           'name="411"><input id="rutcntr" name="rutcntr"><input id="clave" type="password" name="clave"></form>')


def sii_sondas(form=FORM_OK, api_status=401, loa_movido=False, zeus_cortes=0, gwt_roto=False):
    cortes = [zeus_cortes]

    def responder(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith(".nocache.js"):                     # cargador público de las apps GWT
            return httpx.Response(200, text="" if gwt_roto else "var a='0123456789ABCDEF0123456789ABCDEF';")
        if req.url.path.endswith(".cache.html"):
            return httpx.Response(200, text="")
        if req.headers.get("content-type", "").startswith("text/x-gwt-rpc"):
            return httpx.Response(200, text='//EX[2,1,["x","302|https://zeusr.sii.cl/AUT2000/x"],0,7]')
        if req.url.host == "zeus.sii.cl":
            if cortes[0]:
                cortes[0] -= 1
                raise httpx.RemoteProtocolError("Server disconnected")
            if loa_movido:
                return httpx.Response(200, text="<html>Request Rejected</html>")
            return httpx.Response(200, content="<html>Usted no se encuentra autenticado</html>".encode("iso-8859-1"))
        if req.url.host == "misiir.sii.cl":
            if loa_movido:
                return httpx.Response(200, text="<html>Request Rejected</html>")
            if req.url.path.endswith("client001.cgi"):
                return httpx.Response(200, text="<script SRC='/AUT2000/js/manejaAutenticacion.js'></script>")
            return httpx.Response(200, json={"codigoResp": -2, "glosaRespuesta": "Error: Autenticacion"})
        if req.url.host == "zeusr.sii.cl":
            return httpx.Response(200, text=f"<html>{form}</html>")
        if req.url.host in ("www4.sii.cl", "www2.sii.cl"):
            return httpx.Response(api_status, text="x")
        if loa_movido:
            return httpx.Response(200, text="<html>Request Rejected</html>")
        return httpx.Response(302, headers={"location": "https://loa.sii.cl/AUT2000/InicioAutenticacion/x"})
    return httpx.MockTransport(responder)


@pytest.fixture
def con():
    c = conectar()
    c.execute("DELETE FROM tb_vigia")
    c.execute("DELETE FROM tb_auditoria")
    c.commit()
    yield c
    c.close()


def _estado(lista):
    return {c["id"]: c["estado"] for c in lista}


# ── Sondas ───────────────────────────────────────────────────────────
def test_sondas_todo_ok():
    est = _estado(vigia.sondas_sii(sii_sondas()))
    assert set(est.values()) == {"ok"} and len(est) == 13


def test_detecta_cambio_en_las_apps_gwt():
    est = _estado(vigia.sondas_sii(sii_sondas(gwt_roto=True)))
    assert est["gwt_integral"] == est["gwt_giros"] == "falla" and est["login_formulario"] == "ok"


def test_detecta_cambio_en_formulario_de_login():
    sin_clave = FORM_OK.replace('name="clave"', 'name="password"')
    c = [x for x in vigia.sondas_sii(sii_sondas(form=sin_clave)) if x["id"] == "login_formulario"][0]
    assert c["estado"] == "falla" and "clave" in c["detalle"]


def test_detecta_api_caida_y_pagina_movida():
    est = _estado(vigia.sondas_sii(sii_sondas(api_status=500, loa_movido=True)))
    assert est["api_rcv"] == est["api_f29"] == est["api_ventas_diarias"] == est["api_giros"] == "falla"
    assert est["misii_ficha"] == est["misii_tablas"] == "falla"
    assert est["bhe_emitidas"] == est["bhe_recibidas"] == est["bte_terceros"] == "falla"
    assert est["login_formulario"] == "ok"


def test_sonda_bte_tolera_cortes_de_zeus(monkeypatch):
    monkeypatch.setattr(vigia.time, "sleep", lambda s: None)
    est = _estado(vigia.sondas_sii(sii_sondas(zeus_cortes=2)))
    assert est["bte_terceros"] == "ok"
    est = _estado(vigia.sondas_sii(sii_sondas(zeus_cortes=3)))
    assert est["bte_terceros"] == "falla"


# ── Tráfico ──────────────────────────────────────────────────────────
def _llamadas(con, ruta, errores):
    for e in errores:
        con.execute("INSERT INTO tb_auditoria (metodo, ruta, codigo, ms, error) VALUES ('POST', ?, ?, 1, ?)",
                    (ruta, 502 if e else 200, e))
    con.commit()


def test_trafico_falla_si_el_sii_responde_raro(con):
    _llamadas(con, "/v1/sii/rcv/resumen", ["sii_no_disponible"] * 3 + [None])
    c = vigia.trafico(con)[0]
    assert c["estado"] == "falla" and "3 de 4" in c["detalle"]


def test_trafico_ignora_errores_del_cliente(con):
    # Clave mala o sin permiso es problema del cliente, no un cambio del SII.
    _llamadas(con, "/v1/sii/rcv/resumen", ["sii_login_rechazado", "sii_sin_autorizacion", "sii_freno_login"])
    assert vigia.trafico(con)[0]["estado"] == "ok"


# ── Avisos ───────────────────────────────────────────────────────────
def test_avisa_al_fallar_una_vez_y_al_recuperarse(con):
    enviados = []
    avisar = lambda t: enviados.append(t) or True  # noqa: E731
    falla = [{"id": "x", "nombre": "Chequeo X", "estado": "falla", "detalle": "roto"}]
    ok = [{"id": "x", "nombre": "Chequeo X", "estado": "ok", "detalle": "bien"}]
    t0 = datetime(2026, 11, 2, 10, 0)

    vigia.procesar(con, falla, avisar, t0)
    vigia.procesar(con, falla, avisar, t0 + timedelta(minutes=30))     # sigue: no repite
    assert len(enviados) == 1 and "Falla: Chequeo X" in enviados[0]

    vigia.procesar(con, falla, avisar, t0 + timedelta(hours=7))         # 6 h después: recuerda
    assert len(enviados) == 2

    r = vigia.procesar(con, ok, avisar, t0 + timedelta(hours=8))
    assert r["recuperados"] == ["x"] and "Recuperado" in enviados[-1]
    vigia.procesar(con, ok, avisar, t0 + timedelta(hours=9))            # sigue ok: silencio
    assert len(enviados) == 3


def test_reintenta_si_telegram_fallo(con):
    falla = [{"id": "y", "nombre": "Y", "estado": "falla", "detalle": "roto"}]
    t0 = datetime(2026, 11, 2, 10, 0)
    vigia.procesar(con, falla, lambda t: False, t0)                     # Telegram caído
    enviados = []
    vigia.procesar(con, falla, lambda t: enviados.append(t) or True, t0 + timedelta(minutes=30))
    assert len(enviados) == 1


def test_estado_en_la_api(cliente, token, con):
    vigia.procesar(con, [{"id": "z", "nombre": "Z", "estado": "ok", "detalle": "bien"}], lambda t: True)
    js = cliente.get("/v1/estado", headers={"Authorization": f"Bearer {token}"}).json()
    assert js["vigia"][0]["chequeo"] == "z"
    assert "sesiones_activas" in js["sesiones"]
