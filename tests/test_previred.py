"""Previred por HTTP: lectores con HTML de ejemplo, recorrido completo con un Previred simulado, PDF unido, frenos de
clave y que nunca se toquen pantallas de escritura. Datos ficticios (nunca se llama a Previred real)."""
import io
from urllib.parse import parse_qs

import httpx
import pytest
from pypdf import PdfReader, PdfWriter

from services.previred import consultas, sesion

ROLES = '<form id="form1"><input type="hidden" name="web_rut" id="web_rut" value="16758048"/>' \
        '<input type="hidden" name="web_id_context" id="web_id_context" value="ctx123"/></form>'
LOGIN = '<form id="form1"><input type="hidden" name="token" id="token" value="tk"/>' \
        '<input type="password" id="web_password" name="web_password"/></form>'
LISTADO = """<form id="form1"><input type="hidden" id="web_rut_pagador" name="web_rut_pagador" value=""/>
<input type="hidden" id="web_cod_division" name="web_cod_division" value=""/></form><table>
<tr><td>11.111.111-1</td><td>PANADERIA LA ESPIGA</td><td>Modificar</td><td><button id="empresa#11111111#00#true" class="ingresar">Ingresar</button></td></tr>
<tr><td>76.222.333-3</td><td>FERRETERIA DEL SUR LIMITADA</td><td><button id="empresa#76222333#00#false" class="ingresar">Ingresar</button></td></tr>
</table>"""
NOMINAS = """<form id="form1"><input type="hidden" id="web_periodo" name="web_periodo" value="202611"/>
<input type="hidden" id="web_rut_pagador" name="web_rut_pagador" value="{rut}"/></form><table>
<tr><td><input type="checkbox" name="web_check_nominas#900" id="web_check_nominas#900" value="900"/></td>
<td> REMUNERACIONES </td><td> Rem </td><td><div id="texto_total#900"><div><strong>$ 20.084</strong></div></div></td>
<td><a id="elimina#900#16#1">Eliminar</a></td></tr></table>"""
PP = '<form id="form1"><input type="hidden" id="web_periodo" name="web_periodo" value="202611"/>' \
     '<input type="hidden" id="web_rut_pagador" name="web_rut_pagador" value="{rut}"/></form>'
BARRA = '<input type="hidden" id="web_funcionalidad" value="REMUNERACIONES"/><input type="hidden" id="web_opcion_item" value="nominas_actuales"/>'
NOMINAS_PAGADAS = '<select id="combo_nominas"><option value="-1">Seleccione</option><option value="777">REMUNERACIONES</option></select>'
RESULTADO = """<input type="hidden" id="web_id_nomina" value="777"/><table>
<tr><td colspan="2"><span style="x"><strong>SEGURO SOCIAL</strong></span></td><td>$ 3.136</td></tr>
<tr class="b"><td></td><td colspan="2"><label>Seguro Social</label></td><td><label>2006261100001</label></td><td>$ 3.136</td>
<td><img id="planilla_individual#2006261100001#0#CIF1=#Seguro Social"/></td></tr>
<tr><td colspan="2"><span><strong>AFP</strong></span></td><td>$ 10.490</td></tr>
<tr class="b"><td></td><td colspan="2"><label>Habitat</label></td><td><label>2002202611002</label></td><td>$ 10.490</td>
<td><img id="planilla_individual#2002202611002#1#CIF2=#Habitat"/></td></tr>
<tr><td><label><strong>Subtotal AFP</strong></label></td><td><strong>$ 10.490</strong></td></tr></table>"""
DNPA = """<p>Informaci&oacute;n actualizada al: <strong>10/12/2026</strong></p><table>
<tr class="encabezado"><td>RUT</td><td>NOMBRE</td><td>Instituci&oacute;n</td><td>Per&iacute;odo</td></tr>
<tr id="tr_dnpa#1" class="b"><td id="col_a#1"><input type="checkbox" value="1"/></td><td id="col_b#1">22.222.222-2</td>
<td id="col_c#1">JUAN PEREZ SOTO</td><td id="col_d#1">Modelo</td><td id="col_e#1">Ago 2026</td><td id="col_f#1"><a>Ver Detalle</a></td></tr>
<tr><td colspan="6"><div>Conceptos adeudados para JUAN PEREZ SOTO</div></td></tr>
<tr id="tr_dnpa#2" class="b"><td id="col_a#2"></td><td id="col_b#2">33.333.333-3</td><td id="col_c#2">ANA ROJAS</td>
<td id="col_d#2">Modelo</td><td id="col_e#2">Ago 2026</td><td id="col_f#2"></td></tr>
<tr id="tr_dnpa#3" class="b"><td id="col_a#3"></td><td id="col_b#3">22.222.222-2</td><td id="col_c#3">JUAN PEREZ SOTO</td>
<td id="col_d#3">FONASA</td><td id="col_e#3">Jul 2026</td><td id="col_f#3"></td></tr></table>"""
PROHIBIDOS = {"prgmaletinpagoatrasado", "prgactualizadatospagador", "prgenviocorreoverificacion", "prgliberaempresa",
              "prgmodificacionempresa", "prgseleccionafoliobancodnp", "prgcheckfoliosbancocont"}


def _pdf(texto_pagina: int = 1) -> bytes:
    w = PdfWriter()
    for _ in range(texto_pagina):
        w.add_blank_page(100, 100)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


class Previred:
    """Previred simulado: responde según la ruta y el reqName, y anota todo lo pedido."""

    def __init__(self, clave_ok="Clave.123", roles=ROLES):
        self.clave_ok, self.roles, self.pedidos, self.pdf_folio = clave_ok, roles, [], None
        self.rut, self.fallas, self.actualizar = "", {}, set()
        self.trabar, self.trabada = set(), False  # trabar: RUT en que la sesión queda en «no lo podemos atender» hasta reingresar          # fallas: {rut: n.º de veces que Previred devuelve el listado en vez de las nóminas}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        datos = {k: v[0] for k, v in parse_qs(req.content.decode()).items()} if req.method == "POST" else {}
        q = {k: v[0] for k, v in parse_qs(req.url.query.decode()).items()}
        prg = datos.get("reqName")
        self.pedidos.append((req.url.path, prg))
        assert prg not in PROHIBIDOS
        if req.url.path == "/wPortal/login/login.jsp":
            return httpx.Response(200, text=LOGIN)
        if req.url.path == "/wPortal/CtrlFce":
            if prg == "prgloginvalidaexpiracion":
                self.trabada = False
                return httpx.Response(200, text=self.roles if datos.get("web_password") == self.clave_ok else
                                      LOGIN + "<div class='error'>RUT o clave incorrecta</div>")
            return httpx.Response(200, text="ok")
        if req.url.path.endswith("/seleccionEmpresa/"):
            return httpx.Response(200, json={"programa": "prgrmpdnpa", "opcionMenu": "x"})
        if req.url.path == "/wDeudas/CtrlFce" and prg == "prgrmpdnpa":
            return httpx.Response(200, text=DNPA)
        if req.url.path.startswith("/wDeudas/rest/"):
            pag = [{"rutPagador": 76222333, "dvPagador": "3", "codDivision": "00", "razonSocial": "FERRETERIA", "numeroEmpleados": 3}]
            return httpx.Response(200, json={"resultado": "OK", "pagadores": pag if "verDNPA" in req.url.path else []})
        if req.url.path == "/wEmpresas/include/barra_menu_empresa.jsp":
            return httpx.Response(200, text=BARRA)
        if req.url.path == "/wEmpresas/CtrlPdf":
            if req.method == "POST":
                self.pdf_folio = q.get("pdf_folio")
                return httpx.Response(200, text="/CtrlPdf")
            return httpx.Response(200, content=_pdf(2), headers={"content-type": "application/pdf"})
        if req.url.path in ("/wEmpresas/CtrlFce", "/wDeudas/CtrlFce"):
            if prg == "prglistadonominasremuneraciones" and self.rut in self.trabar:
                self.trabar.discard(self.rut)
                self.trabada = True
            if self.trabada and prg != "prglogoff":
                return httpx.Response(200, text="<h1>PREVIRED</h1>En estos Momentos no lo podemos Atender <a>REINTENTAR</a>")
            if prg == "prgnominaspagadasperiodorem":
                assert datos.get("web_funcionalidad") == "REMUNERACIONES"       # sin el menú lateral Previred la da vacía
                return httpx.Response(200, text=NOMINAS_PAGADAS if datos.get("periodo_busqueda") == "202610" else "<select></select>")
            if prg == "prgconsultaplanillaspagadas" and datos.get("web_id_nomina"):
                return httpx.Response(200, text=RESULTADO)
            if prg == "prgseleccionmodalidad":
                self.rut = datos.get("web_rut_pagador", "")
                if self.rut in self.actualizar:
                    return httpx.Response(200, text="<h2>Actualizaci&oacute;n Datos de Empresa</h2><form id='form1'></form>")
            if prg == "prglistadonominasremuneraciones" and self.fallas.get(self.rut):
                self.fallas[self.rut] -= 1
                return httpx.Response(200, text=LISTADO)
            pagina = {"prglogin": LISTADO, "prglistadoempresas": LISTADO, "prgseleccionmodalidad": "<form id='form1'></form>",
                      "prglistadonominasremuneraciones": NOMINAS.replace("{rut}", self.rut),
                      "prgconsultaplanillaspagadas": PP.replace("{rut}", self.rut)}.get(prg, "<form id='form1'></form>")
            return httpx.Response(200, text=pagina)
        return httpx.Response(404, text="?")


@pytest.fixture
def previred(monkeypatch):
    falso = Previred()
    monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
    monkeypatch.setattr(sesion, "PAUSA_MIN", 0)
    sesion.reiniciar()
    return falso


def _cuerpo(**extra):
    return {"rut_login": "16.758.048-3", "clave": "Clave.123"} | extra


def test_lectores():
    assert consultas.leer_empresas(LISTADO) == [
        {"rut": "11111111-1", "division": "00", "razon_social": "PANADERIA LA ESPIGA", "ve_dnp": True},
        {"rut": "76222333-3", "division": "00", "razon_social": "FERRETERIA DEL SUR LIMITADA", "ve_dnp": False}]
    assert consultas.leer_nominas_actuales(NOMINAS) == [{"id": "900", "nombre": "REMUNERACIONES", "tipo": "Rem", "total": 20084}]
    assert consultas.leer_periodo_vigente(NOMINAS) == "202611"
    p = consultas.leer_planillas(RESULTADO)
    assert [(x["tipo"], x["institucion"], x["folio"], x["total"]) for x in p] == [
        ("SEGURO SOCIAL", "Seguro Social", "2006261100001", 3136), ("AFP", "Habitat", "2002202611002", 10490)]
    assert sesion.campos('<input type="checkbox" id="x" value="1"/><input id="a" name="b" value="&amp;"/>') == {"a": "&", "b": "&"}


def test_remuneraciones_un_ingreso(cliente, token, previred):
    r = cliente.post("/v1/previred/remuneraciones", headers={"Authorization": f"Bearer {token}"}, json=_cuerpo(periodo="202610"))
    assert r.status_code == 200, r.text
    e = r.json()["empresas"]
    assert [x["rut"] for x in e] == ["11111111-1", "76222333-3"]
    assert e[0]["periodo_vigente"] == "202611" and e[0]["por_pagar"][0]["total"] == 20084
    assert e[0]["total_pagado"] == 13626 and e[0]["pagadas"][0]["planillas"][1] == {
        "tipo": "AFP", "institucion": "Habitat", "folio": "2002202611002", "total": 10490}
    assert sum(1 for p in previred.pedidos if p[1] == "prgloginvalidaexpiracion") == 1
    assert previred.pedidos[-1][1] == "prglogoff"                                # cierra la sesión del módulo


def test_pagina_equivocada_reintenta_y_si_no_es_error(cliente, token, previred):
    """Previred a veces devuelve el listado en vez de las nóminas: se reintenta una vez; si sigue, error de esa empresa
    (nunca «sin nóminas», que el portal tomaría como dato)."""
    previred.fallas = {"11111111": 1, "76222333": 2}                  # 1: basta reintentar; 2: hace falta reingresar
    r = cliente.post("/v1/previred/remuneraciones", headers={"Authorization": f"Bearer {token}"}, json=_cuerpo(periodo="202610")).json()
    e = r["empresas"]
    assert e[0]["por_pagar"][0]["total"] == 20084 and e[0]["total_pagado"] == 13626 and "error" not in e[0]
    assert "error" not in e[1] and r["reingresos"] == 1
    sesion.reiniciar()                                                  # (freno: 4 ingresos por minuto)
    previred.fallas = {"76222333": 99}                                  # nunca abre: error tras 2 reingresos
    e = cliente.post("/v1/previred/remuneraciones", headers={"Authorization": f"Bearer {token}"}, json=_cuerpo(periodo="202610")).json()["empresas"]
    assert "error" not in e[0] and "PreviredSesionPerdida" in e[1]["error"] and "por_pagar" not in e[1]


def test_sesion_trabada_reingresa_y_sigue(cliente, token, previred):
    """«No lo podemos atender» deja la sesión trabada: se vuelve a ingresar y se repite esa empresa."""
    previred.trabar = {"11111111"}
    r = cliente.post("/v1/previred/remuneraciones", headers={"Authorization": f"Bearer {token}"}, json=_cuerpo(periodo="202610")).json()
    assert all("error" not in e for e in r["empresas"]) and r["empresas"][0]["por_pagar"][0]["total"] == 20084
    assert r["reingresos"] == 1 and sum(1 for p in previred.pedidos if p[1] == "prgloginvalidaexpiracion") == 2


def test_empresa_con_datos_por_actualizar(cliente, token, previred):
    """La pantalla obligatoria «Actualización Datos de Empresa» se informa y NO se toca (es de escritura)."""
    previred.actualizar = {"76222333"}
    e = cliente.post("/v1/previred/remuneraciones", headers={"Authorization": f"Bearer {token}"}, json=_cuerpo(periodo="202610")).json()["empresas"]
    assert "error" not in e[0] and "PreviredDatosEmpresa" in e[1]["error"]
    assert sum(1 for p in previred.pedidos if p[1] == "prgseleccionmodalidad") == 2       # sin reintento


def test_deudas_y_empresas(cliente, token, previred):
    h = {"Authorization": f"Bearer {token}"}
    assert cliente.post("/v1/previred/deudas", headers=h, json=_cuerpo()).json() == {
        "deudas": [], "pagos": [], "dnpa": [{"rut": "76222333-3", "division": "00", "razon_social": "FERRETERIA", "empleados": 3}]}
    assert len(cliente.post("/v1/previred/empresas", headers=h, json=_cuerpo()).json()["empresas"]) == 2


def test_pdf_unido(cliente, token, previred):
    r = cliente.post("/v1/previred/planillas/pdf", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="11.111.111-1", periodo="202610"))
    assert r.status_code == 200 and r.headers["x-planillas"] == "2"
    assert len(PdfReader(io.BytesIO(r.content)).pages) == 4                       # 2 planillas × 2 páginas
    r = cliente.post("/v1/previred/planillas/pdf", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="11.111.111-1", periodo="202609"))
    assert r.status_code == 404 and r.json()["error"] == "previred_sin_planillas"
    r = cliente.post("/v1/previred/planillas/pdf", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="99.999.999-9", periodo="202610"))
    assert r.status_code == 404 and r.json()["error"] == "previred_sin_empresa"


def test_clave_rechazada_frena_y_no_se_filtra(cliente, token, previred):
    h = {"Authorization": f"Bearer {token}"}
    r = cliente.post("/v1/previred/empresas", headers=h, json=_cuerpo(clave="Mala.999"))
    assert r.status_code == 422 and r.json()["error"] == "previred_login_rechazado" and "Mala.999" not in r.text
    antes = len(previred.pedidos)
    r = cliente.post("/v1/previred/empresas", headers=h, json=_cuerpo(clave="Mala.999"))
    assert r.status_code == 423 and r.json()["error"] == "sii_freno_login" and len(previred.pedidos) == antes   # ni lo intenta
    assert cliente.post("/v1/previred/empresas", headers=h, json=_cuerpo()).status_code == 200                # otra clave sí


def test_login_sin_sesion_es_incierto(cliente, token, monkeypatch):
    monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(lambda req: httpx.Response(200, text="<html>Mantención programada</html>")))
    sesion.reiniciar()
    r = cliente.post("/v1/previred/empresas", headers={"Authorization": f"Bearer {token}"}, json=_cuerpo())
    assert r.status_code == 502 and r.json()["error"] == "previred_login_incierto"


def test_historial_una_empresa_varios_meses_un_ingreso(cliente, token, previred):
    r = cliente.post("/v1/previred/historial", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="76.222.333-3", periodos=["202609", "202610", "202611"]))
    assert r.status_code == 200, r.text
    h = r.json()
    assert h["rut"] == "76222333-3" and h["periodo_vigente"] == "202611" and h["por_pagar"][0]["total"] == 20084
    assert [(m["periodo"], m["total_pagado"]) for m in h["meses"]] == [("202609", 0), ("202610", 13626), ("202611", 0)]
    assert h["sin_leer"] == [] and "error" not in h
    assert h["deudas"]["dnpa"][0]["rut"] == "76222333-3" and h["deudas"]["deudas"] == []
    assert sum(1 for p in previred.pedidos if p[1] == "prgloginvalidaexpiracion") == 2           # empresas + deudas
    assert sum(1 for p in previred.pedidos if p[1] == "prgseleccionmodalidad") == 1               # abre la empresa una vez


def test_historial_no_entrega_otras_empresas(cliente, token, previred):
    r = cliente.post("/v1/previred/historial", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="11.111.111-1", periodos=["202610"]))
    assert r.status_code == 200, r.text
    assert r.json()["deudas"]["dnpa"] == []                                     # la DNPA es de la otra empresa
    r = cliente.post("/v1/previred/historial", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="12.345.678-5", periodos=["202610"], con_deudas=False))
    assert r.status_code == 404 and r.json()["error"] == "previred_sin_empresa"


def test_historial_sesion_trabada_sigue_donde_iba(cliente, token, previred):
    previred.trabar.add("76222333")
    r = cliente.post("/v1/previred/historial", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="76.222.333-3", periodos=["202610", "202611"], con_deudas=False))
    assert r.status_code == 200, r.text
    assert r.json()["reingresos"] == 1 and [m["periodo"] for m in r.json()["meses"]] == ["202610", "202611"]


def test_dnpa_agregada_sin_nombres(cliente, token, previred):
    d = consultas.leer_dnpa(DNPA)
    assert d == {"trabajadores": 2, "actualizado": "10/12/2026", "detalle": [
        {"institucion": "FONASA", "periodo": "202607", "trabajadores": 1}, {"institucion": "Modelo", "periodo": "202608", "trabajadores": 2}]}
    r = cliente.post("/v1/previred/historial", headers={"Authorization": f"Bearer {token}"},
                     json=_cuerpo(empresa="76.222.333-3", periodos=["202610"]))
    assert r.status_code == 200, r.text
    assert r.json()["dnpa_detalle"]["trabajadores"] == 2
    assert "PEREZ" not in r.text and "22.222.222" not in r.text                 # nunca datos de trabajadores
