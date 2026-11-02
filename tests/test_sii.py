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

    def __init__(self, clave_ok=True, cod_rcv=0, falla_red=False, f29="vigente", n_bhe=3,
                 bte=(), bte_paginas=1, zeus_cortes=0):
        self.clave_ok, self.cod_rcv, self.falla_red, self.f29 = clave_ok, cod_rcv, falla_red, f29
        self.n_bhe = n_bhe
        self.bte, self.bte_paginas, self.zeus_cortes = list(bte), bte_paginas, zeus_cortes
        self.pedidos_bte = []
        self.pedidos_bhe = []
        self.pedidos_rcv = []
        self.pedidos_f29 = []
        self.logins = 0
        self.validas: set[str] = set()     # sesiones que el SII todavía reconoce

    def expirar(self):
        """El SII olvida todas las sesiones (como al vencer por tiempo)."""
        self.validas.clear()

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if self.falla_red:
            raise httpx.ConnectError("sin red")
        if req.url.host == "zeus.sii.cl" and self.zeus_cortes:
            self.zeus_cortes -= 1
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        if req.url.path.endswith("CAutInicio.cgi"):
            self.logins += 1
            ok = self.clave_ok and f"clave={CLAVE}" in req.content.decode()
            sid = f"SESION{self.logins}"
            cookies = [("set-cookie", f"CSESSIONID={sid}; Domain=.sii.cl; Path=/")] if ok else []
            if ok:
                self.validas.add(sid)
            return httpx.Response(200, headers=cookies, text="<html>ok</html>")
        if req.url.host != "zeusr.sii.cl" and req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0] \
                not in self.validas:
            # Sesión desconocida, como el SII real: las APIs JSON (www4) responden 401;
            # las páginas de loa redirigen a su propio /AUT2000/.
            if req.url.host == "www4.sii.cl":
                return httpx.Response(401, text="<html>HTTP Status 401</html>")
            if req.url.host == "zeus.sii.cl":         # zeus no redirige: avisa en la página
                return httpx.Response(200, content="<html>Usted no se encuentra autenticado</html>"
                                      .encode("iso-8859-1"))
            return httpx.Response(302, headers={"location": "https://loa.sii.cl/AUT2000/InicioAutenticacion/IngresoRutClave.html"})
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
        if req.url.path.endswith("getDeclaracionConEstados"):
            self.pedidos_f29.append(json.loads(req.content))
            if self.f29 == "no_autorizado":       # forma real observada en el SII
                return httpx.Response(200, json={"data": None, "metaData": {"errors": [
                    {"id": "0", "descripcion": "Ocurrio un error de negocio. Consulta RUT[1] no esta autorizado"}]}})
            decl = []
            if self.f29 in ("vigente", "rectificada"):
                decl.append({"estadoDeclaracionId": 1, "monto": 111499.0, "folio": 9352741616,
                             "estado": "Vigente", "declFechaCreacion": "12/10/2026 10:50:36",
                             "enNegocio": True, "codigo": 886840117, "tingcodingreso": 41})
            if self.f29 == "rectificada":          # la original, posterior en la lista
                decl.append({"estadoDeclaracionId": 2, "monto": 90000.0, "folio": 9352000001,
                             "estado": "Rectificada", "declFechaCreacion": "20/10/2026 09:00:00"})
            return httpx.Response(200, json={"data": decl, "metaData": {"errors": None}})
        if "TMBCOC_InformeMensualBhe" in req.url.path:
            self.pedidos_bhe.append(dict(req.url.params))
            return httpx.Response(200, content=self._informe_bhe(req).encode("iso-8859-1"))
        if req.url.path.endswith("bte_indiv_cons2"):
            self.pedidos_bte.append(dict(req.url.params))
            return httpx.Response(200, content=self._informe_bte(req).encode("iso-8859-1"))
        return httpx.Response(200, text="<html>login</html>")

    def _informe_bte(self, req: httpx.Request) -> str:
        """Imita la tabla real del informe de BTE: el RUT de la sesión en el encabezado."""
        pagina = int(req.url.params["PAGINA"])
        filas = "".join(
            f"<tr><td><a href='x'><img></a></td><td><div><font>{folio}\n</font></div></td>"
            f"<td><font><a href='javascript:void(0);'>{estado}</a></font></td><td>18-09-2026\n</td>"
            f"<td>16458204-3</td><td>RICOPÁN</td><td>18-09-2026</td><td>22630837-7</td>"
            f"<td>CRISTÓBAL PÉREZ</td><td>70.796\n</td><td>10.796</td><td>60.000</td></tr>"
            for folio, estado in self.bte[(pagina - 1) * 10:pagina * 10])
        return ("<html><table><tr><td>RUT:</td><td><font> <b>16458204-3</b>\n</font></td></tr></table>"
                f"<table><tr><td>Total Boletas : {len(self.bte)}</td>"
                f"<td>P&aacute;gina {pagina} de {self.bte_paginas}</td></tr></table>"
                "<table><tr><td colspan='4'>Boleta</td></tr>" + filas +
                "<tr><td colspan='9'>(*)Totales</td><td>1</td><td>1</td><td>1</td></tr></table></html>")

    def _informe_bhe(self, req: httpx.Request) -> str:
        """Imita el HTML del informe mensual: 100 boletas por página, folios correlativos."""
        rut = req.url.params["rut_arrastre"]
        if rut != "16458204":                       # forma real: sin encabezado + código I082
            return "<html>No ha sido posible completar su solicitud. código : I082</html>"
        rec = req.url.path.endswith("Rec.cgi")
        pagina = int(req.url.params["pagina_solicitada"])
        desde = pagina * 100 + 1
        hasta = min(self.n_bhe, desde + 99)
        lineas = [f"xml_values['rut_arrastre'] = \"{rut}\";",
                  f"xml_values['cant_boletas'] = \"{self.n_bhe}\";"]
        for i, folio in enumerate(range(desde, hasta + 1), start=1):
            c = {"nroboleta": folio, "fecha_boleta": "23/09/2026", "totalhonorarios": "100.000",
                 "honorariosliquidos": "84.750", "estado": "N", "fechaanulacion": "",
                 "es_soc_profesional": "N"}
            if rec:
                c.update(rutemisor="11111111", dvemisor="1", nombre_emisor="Ñuñoa Asesorías",
                         retencion_receptor="15.250")
            else:
                c.update(rutreceptor="22222222", dvreceptor="2", nombrereceptor="Cliente",
                         retencion_emisor="15.250", retencion_receptor="")
            if folio == 2:                          # anulada con estado 'S' (trampa real del SII)
                c.update(estado="S", fechaanulacion="07/10/2026")
            for k, val in c.items():
                lineas.append(f"arr_informe_mensual['{k}_{i}'] = formatMiles(\"{val}\");")
        return "<html><script>" + "\n".join(lineas) + "</script></html>"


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
    assert falso.pedidos_rcv[0]["metaData"]["conversationId"] == "SESION1"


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


# ── F29 estado ───────────────────────────────────────────────────────
def _pedir_f29(cliente, token, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, "periodo": "202609", **extra}
    return cliente.post("/v1/sii/f29/estado", json=cuerpo,
                        headers={"Authorization": f"Bearer {token}"})


def test_f29_vigente(cliente, token, sii):
    falso = sii()
    js = _pedir_f29(cliente, token).json()
    assert js["declarado"] is True
    v = js["vigente"]
    assert v["folio"] == 9352741616 and v["monto"] == 111499 and v["estado"] == "Vigente"
    assert v["fecha"] == "2026-10-12T10:50:36"
    assert falso.pedidos_f29[0]["data"]["mes"] == 9 and falso.pedidos_f29[0]["data"]["anno"] == 2026


def test_f29_sin_declarar(cliente, token, sii):
    sii(f29="vacio")
    js = _pedir_f29(cliente, token).json()
    assert js == {"rut": "16458204-3", "periodo": "202609", "declarado": False,
                  "vigente": None, "historial": []}


def test_f29_vigente_manda_sobre_la_mas_reciente(cliente, token, sii):
    sii(f29="rectificada")
    js = _pedir_f29(cliente, token).json()
    assert len(js["historial"]) == 2 and js["vigente"]["estado"] == "Vigente"


def test_f29_no_autorizado(cliente, token, sii):
    sii(f29="no_autorizado")
    r = _pedir_f29(cliente, token, rut="15792098")
    assert r.status_code == 403 and r.json()["error"] == "sii_sin_autorizacion"


# ── Honorarios ───────────────────────────────────────────────────────
def _pedir_bhe(cliente, token, tipo, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, "periodo": "202609", **extra}
    return cliente.post(f"/v1/sii/honorarios/{tipo}", json=cuerpo,
                        headers={"Authorization": f"Bearer {token}"})


def test_bhe_emitidas(cliente, token, sii):
    falso = sii()
    js = _pedir_bhe(cliente, token, "emitidas").json()
    assert len(js["boletas"]) == 3
    b1 = js["boletas"][0]
    assert b1["folio"] == 1 and b1["fecha"] == "2026-09-23" and b1["bruto"] == 100000
    assert b1["retencion"] == 15250 and b1["contraparte_rut"] == "22222222-2"
    assert falso.pedidos_bhe[0]["cbmesinformemensual"] == "09"


def test_bhe_anulada_por_fecha_aunque_estado_s(cliente, token, sii):
    sii()
    js = _pedir_bhe(cliente, token, "emitidas").json()
    b2 = js["boletas"][1]
    assert b2["estado"] == "S" and b2["anulada"] is True and b2["fecha_anulacion"] == "2026-10-07"
    assert js["totales"] == {"vigentes": 2, "anuladas": 1, "bruto": 200000,
                             "retencion": 30500, "liquido": 169500}


def test_bhe_recibidas_contraparte_es_el_emisor(cliente, token, sii):
    sii()
    b = _pedir_bhe(cliente, token, "recibidas").json()["boletas"][0]
    assert b["contraparte_rut"] == "11111111-1" and b["contraparte_nombre"] == "Ñuñoa Asesorías"
    assert b["retencion"] == 15250


def test_bhe_pagina_de_a_100(cliente, token, sii):
    falso = sii(n_bhe=230)
    js = _pedir_bhe(cliente, token, "emitidas").json()
    assert len(js["boletas"]) == 230
    assert [p["pagina_solicitada"] for p in falso.pedidos_bhe] == ["0", "1", "2"]


def test_bhe_sin_boletas(cliente, token, sii):
    sii(n_bhe=0)
    js = _pedir_bhe(cliente, token, "recibidas").json()
    assert js["boletas"] == [] and js["totales"]["vigentes"] == 0


def test_bhe_otro_rut_sin_permiso(cliente, token, sii):
    sii()
    r = _pedir_bhe(cliente, token, "emitidas", rut="15792098")
    assert r.status_code == 403 and r.json()["error"] == "sii_sin_autorizacion"


# ── BTE de terceros ──────────────────────────────────────────────────
def _pedir_bte(cliente, token, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, "periodo": "202609", **extra}
    return cliente.post("/v1/sii/honorarios/terceros", json=cuerpo,
                        headers={"Authorization": f"Bearer {token}"})


def test_bte_emitidas(cliente, token, sii):
    falso = sii(bte=[(89, "VIG"), (90, "NUL")])
    js = _pedir_bte(cliente, token).json()
    b = js["boletas"][0]
    assert b == {"folio": 89, "estado": "VIG", "anulada": False, "fecha": "2026-09-18",
                 "fecha_emision": "2026-09-18", "prestador_rut": "22630837-7",
                 "prestador_nombre": "CRISTÓBAL PÉREZ", "bruto": 70796, "retencion": 10796, "liquido": 60000}
    assert js["boletas"][1]["anulada"] is True
    assert js["totales"] == {"vigentes": 1, "anuladas": 1, "bruto": 70796, "retencion": 10796, "liquido": 60000}
    assert falso.pedidos_bte[0]["MESM"] == "09" and falso.pedidos_bte[0]["ANOM"] == "2026"


def test_bte_varias_paginas(cliente, token, sii):
    falso = sii(bte=[(n, "VIG") for n in range(1, 26)], bte_paginas=3)
    js = _pedir_bte(cliente, token).json()
    assert len(js["boletas"]) == 25
    assert [p["PAGINA"] for p in falso.pedidos_bte] == ["1", "2", "3"]


def test_bte_sin_boletas(cliente, token, sii):
    sii()
    js = _pedir_bte(cliente, token).json()
    assert js["boletas"] == [] and js["totales"]["vigentes"] == 0


def test_bte_solo_rut_de_login(cliente, token, sii):
    falso = sii()
    r = _pedir_bte(cliente, token, rut="15792098")
    assert r.status_code == 403 and r.json()["error"] == "sii_sin_autorizacion"
    assert falso.pedidos_bte == []


def test_bte_reintenta_cortes_de_zeus(cliente, token, sii, monkeypatch):
    from services.sii import bte
    monkeypatch.setattr(bte, "PAUSA_REINTENTO", 0)
    sii(bte=[(89, "VIG")], zeus_cortes=3)
    assert _pedir_bte(cliente, token).status_code == 200


def test_bte_zeus_caido(cliente, token, sii, monkeypatch):
    from services.sii import bte
    monkeypatch.setattr(bte, "PAUSA_REINTENTO", 0)
    sii(zeus_cortes=4)
    r = _pedir_bte(cliente, token)
    assert r.status_code == 502 and r.json()["error"] == "sii_no_disponible"


def test_bte_renueva_sesion_vencida(cliente, token, sii):
    falso = sii(bte=[(89, "VIG")])
    assert _pedir_bte(cliente, token).status_code == 200
    falso.expirar()                       # zeus responde 200 "no se encuentra autenticado"
    r = _pedir_bte(cliente, token)
    assert r.status_code == 200 and falso.logins == 2
