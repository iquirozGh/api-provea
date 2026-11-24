"""Emisión BHE con un SII simulado: el borrador no emite, y la emisión solo ocurre si el borrador calza."""
import httpx
import pytest

from services.sii import bhe_emision
from services.sii.sesion import ErrorSII

PASO1 = """<script>var xml_values = new Array();
xml_values['rut_autentificado'] = "11111111"; xml_values['dv_autentificado'] = "1";
xml_values['rut_autorizador'] = "22222222"; xml_values['dv_autorizador'] = "2";</script>"""
PASO2 = """<script>xml_values['dia_actual'] = "03"; xml_values['mes_actual'] = "11"; xml_values['anio_actual'] = "2026";
xml_values['rut_autorizador'] = "22222222"; xml_values['dv_autorizador'] = "2"; xml_values['id_direccion'] = "99";
CampoOculto("dia_actual",xml_values['dia_actual']); CampoOculto("id_direccion",xml_values['id_direccion']);
CampoOculto("rut_autorizador",xml_values['rut_autorizador']); CampoOculto("glosa",xml_values['vacia']);</script>
<input name="desc_prestacion_1">"""
PASO1_NORMAL = """<script>xml_values['rut_autentificado'] = "11111111"; xml_values['dv_autentificado'] = "1";</script>"""
PASO2_NORMAL = """<script>xml_values['dia_actual'] = "03"; xml_values['mes_actual'] = "11"; xml_values['anio_actual'] = "2026";
xml_values['rut_arrastre'] = "11111111"; xml_values['dv_arrastre'] = "1"; xml_values['tipo_retencion'] = "RETRECEPTOR";
CampoOculto("rut_arrastre",xml_values['rut_arrastre']); CampoOculto("OptTipoRetencion" ,xml_values['tipo_retencion']);
arr_direcciones['iddir1'] = "079264667"; arr_direcciones['fono1'] = ""; arr_direcciones['fax1'] = "0";</script>
<select name="cbo_domicilio"></select><input name="desc_prestacion_1">"""
COMUNAS = 'comunas[10][10201] = "CASTRO";\ncomunas[13][13101] = "SANTIAGO";\ncomunas[16][8101] = "CHILLÁN";'


def borrador_html(form: dict, normal: bool = False) -> str:
    bruto = sum(int(form.get(f"valor_prestacion_{i}") or 0) for i in range(1, 15))
    ret = round(bruto * 0.1525 + 1e-9)
    filas = sum(1 for i in range(1, 15) if form.get(f"desc_prestacion_{i}"))
    det = "".join(f"arr_detalle_boleta['desc_prestacion_{i}'] = uppercase(\"{form[f'desc_prestacion_{i}']}\");"
                  f"arr_detalle_boleta['valor_prestacion_{i}'] = \"{form[f'valor_prestacion_{i}']}\";" for i in range(1, filas + 1))
    autorizador = "" if normal else """xml_values['rut_autorizador'] = "22222222"; xml_values['dv_autorizador'] = "2";"""
    ocultos = ("""CampoOculto("rut_arrastre",xml_values['rut_arrastre']); CampoOculto("cbo_domicilio",xml_values['id_domicilio']);
CampoOculto("OptTipoRetencion" ,xml_values['tipo_retencion']); CampoOculto("origen","SEPTIMO");""" if normal else
               """CampoOculto("rut_autorizador",xml_values['rut_autorizador']); CampoOculto("rut_autentificado",xml_values['rut_arrastre']);
CampoOculto("OptTipoRetencion" ,xml_values['tipo_retencion']); CampoOculto("origen","OCTAVO");""")
    return f"""<script>xml_values['rut_arrastre'] = "11111111"; xml_values['dv_arrastre'] = "1"; xml_values['id_domicilio'] = "079264667";
{autorizador} xml_values['nombres'] = uppercase("ANA");
xml_values['rut_destinatario'] = "{form['txt_rut_destinatario']}"; xml_values['dv_destinatario'] = uppercase("{form['txt_dv_destinatario']}");
xml_values['nombres_destinatario'] = uppercase("{form['txt_nombres_destinatario']}"); xml_values['domicilio_destinatario'] = uppercase("{form['txt_domicilio_destinatario']}");
xml_values['comuna_destinatario'] = uppercase("{form['txt_comuna_destinatario']}"); xml_values['tipo_retencion'] = "RETRECEPTOR";
xml_values['dia'] = "03"; xml_values['mes'] = "11"; xml_values['ano'] = "2026"; xml_values['PorcentajeRetencion'] = "15.25";
xml_values['Monto_Boleta'] = formatMiles("{bruto}","."); xml_values['Monto_Retencion'] = formatMiles("{ret}",".");
xml_values['Monto_Liquido'] = formatMiles("{bruto - ret}","."); CantidadFilas={filas} {det}
if (xml_values['es_sociedad_profesionales']=="SI") xml_values['tipo_retencion'] = "RETCONTRIBUYENTE";
CampoOculto("txt_rut_destinatario" ,xml_values['rut_destinatario']); CampoOculto("txt_domicilio_destinatario" ,xml_values['domicilio_destinatario']); {ocultos}
CampoOculto("CantidadFilas",CantidadFilas); CampoOculto("desc_prestacion_"+ i,arr_detalle_boleta['desc_prestacion_'+i]);</script>
<input name="cmdconfirmar" type="button">"""


class SII:
    def __init__(self):
        self.pedidos, self.ultimo_form, self.emision = [], None, "ok"

    def __call__(self, req: httpx.Request) -> httpx.Response:
        ruta = req.url.path
        self.pedidos.append(ruta.rsplit("/", 1)[-1])
        if ruta.endswith("GLB_comunas.js"):
            return httpx.Response(200, content=COMUNAS.encode("utf-8"))
        normal = "TMBECN_" in ruta
        if "ValidaAutoriz" in ruta or "ValidaTimbrajeContrib" in ruta:
            return httpx.Response(200, content=(PASO1_NORMAL if normal else PASO1).encode("latin-1"))
        form = dict(httpx.QueryParams(req.content.decode()))
        if "PresentaDatosBoleta" in ruta:
            ok = form.get("rut_arrastre") == "11111111" and (form.get("rut_autorizador") is None) == normal
            return httpx.Response(200, content=((PASO2_NORMAL if normal else PASO2) if ok else "No ha sido posible completar su solicitud. I015").encode("latin-1"))
        if "ConfirmaTimbraje" in ruta:
            self.ultimo_form = form
            if normal and form.get("cbo_domicilio") != "079264667":
                return httpx.Response(200, content=b"No ha sido posible completar su solicitud. host no definido")
            return httpx.Response(200, content=borrador_html(form, normal).encode("latin-1"))
        if "BoletaHonorariosElectronica" in ruta:
            self.ultimo_form = form
            if self.emision == "caida":
                raise httpx.ReadTimeout("sin respuesta")
            return httpx.Response(200, content=b"<script>xml_values['nombre_archivo'] = \"22222222-2-1781\"; xml_values['cod_barras'] = \"ABC123\";</script>"
                                               b"<a href=\"TMBEUS_VerBoleta.cgi?x=1\">ver</a>")
        return httpx.Response(404)


class Sesion:
    def __init__(self, sii):
        self.client = httpx.Client(transport=httpx.MockTransport(sii), base_url="https://loa.sii.cl")


@pytest.fixture
def sii(monkeypatch):
    monkeypatch.setattr(bhe_emision, "_comunas", None)
    return SII()


DATOS = {"rut_receptor": "77.925.665-0", "nombre_receptor": "NEXUS LTDA", "domicilio": "Calle #12 N° 5", "comuna": "Castro",
         "tipo_retencion": 1, "items": [{"descripcion": "Asesoría octubre", "valor": 48_600}]}


def test_borrador_no_emite_y_trae_los_montos_del_sii(sii):
    b = bhe_emision.borrador(Sesion(sii), DATOS)
    assert (b["bruto"], b["retencion"], b["liquido"]) == (48_600, 7_412, 41_188)
    assert b["receptor"]["rut"] == "77925665-0" and b["emisor"]["rut"] == "22222222-2"
    assert "TMBEUS_BoletaHonorariosElectronica.cgi" not in sii.pedidos
    f = sii.ultimo_form
    assert (f["cod_region"], f["cbo_comuna"], f["txt_comuna_destinatario"]) == ("10", "10201", "CASTRO")
    assert f["txt_domicilio_destinatario"] == "Calle 12 N 5"                     # sin los caracteres que el SII rechaza
    assert "glosa" not in f and f["id_direccion"] == "99"                         # ocultos vacíos no se envían


def test_emitir_solo_si_el_borrador_calza(sii):
    with pytest.raises(bhe_emision.BorradorDistinto):
        bhe_emision.emitir(Sesion(sii), DATOS, bruto_esperado=48_599)
    assert "TMBEUS_BoletaHonorariosElectronica.cgi" not in sii.pedidos
    r = bhe_emision.emitir(Sesion(sii), DATOS, bruto_esperado=48_600)
    assert (r["folio"], r["cod_barras"]) == ("1781", "ABC123") and "TMBEUS_VerBoleta.cgi?x=1" in r["enlaces"]
    f = sii.ultimo_form
    assert (f["txt_rut_destinatario"], f["valor_prestacion_1"], f["origen"], f["CantidadFilas"]) == ("77925665", "48600", "OCTAVO", "1")
    assert (f["rut_autorizador"], f["rut_autentificado"], f["OptTipoRetencion"]) == ("22222222", "11111111", "RETRECEPTOR")
    assert (f["desc_prestacion_1"], f["txt_domicilio_destinatario"]) == ("ASESORÍA OCTUBRE", "CALLE 12 N 5")   # como lo envía el JS


def test_boleta_normal_a_nombre_propio(sii):
    normal = DATOS | {"modalidad": "normal"}
    b = bhe_emision.borrador(Sesion(sii), normal)
    assert b["emisor"]["rut"] == "11111111-1" and b["tipo_retencion"] == 1 and b["liquido"] == 41_188
    assert sii.ultimo_form["cbo_domicilio"] == "079264667" and "rut_autorizador" not in sii.ultimo_form
    assert not any(x.startswith("TMBEUS_") for x in sii.pedidos) and "TMBECN_BoletaHonorariosElectronica.cgi" not in sii.pedidos
    r = bhe_emision.emitir(Sesion(sii), normal, bruto_esperado=48_600)
    f = sii.ultimo_form
    assert r["folio"] == "1781" and sii.pedidos[-1] == "TMBECN_BoletaHonorariosElectronica.cgi"
    assert (f["origen"], f["cbo_domicilio"], f["rut_arrastre"]) == ("SEPTIMO", "079264667", "11111111") and "rut_autorizador" not in f
    with pytest.raises(bhe_emision.DatosInvalidos):
        bhe_emision.borrador(Sesion(sii), DATOS | {"modalidad": "otra"})


def test_falla_tras_enviar_es_incierta_y_no_se_reintenta(sii):
    sii.emision = "caida"
    with pytest.raises(bhe_emision.ResultadoIncierto):
        bhe_emision.emitir(Sesion(sii), DATOS, bruto_esperado=48_600)
    assert sii.pedidos.count("TMBEUS_BoletaHonorariosElectronica.cgi") == 1


def test_comuna_desconocida_y_demasiados_items(sii):
    with pytest.raises(bhe_emision.DatosInvalidos):
        bhe_emision.borrador(Sesion(sii), DATOS | {"comuna": "Narnia"})
    with pytest.raises(bhe_emision.DatosInvalidos):
        bhe_emision.borrador(Sesion(sii), DATOS | {"items": [{"descripcion": "x", "valor": 1}] * 15})
    assert bhe_emision.comuna(Sesion(sii), "chillan")[1] == "8101"               # sin tildes ni mayúsculas


def test_comunas_que_el_sii_escribe_abreviadas(monkeypatch):
    """El SII escribe «EST CENTRAL», «P AGUIRRE CERDA», «CON CON», «LLAY-LLAY»… (lista real, nov-2026)."""
    monkeypatch.setattr(bhe_emision, "_comunas", [
        ("13", "14157", "EST CENTRAL"), ("13", "16162", "P AGUIRRE CERDA"), ("13", "16303", "SAN JOSE MAIPO"),
        ("5", "5309", "CON CON"), ("5", "5606", "LLAY-LLAY"), ("13", "14203", "TIL-TIL"),
        ("11", "11302", "O'HIGGINS"), ("13", "15128", "LA FLORIDA"), ("8", "8204", "FLORIDA"),
    ])
    for nombre, codigo in [("Estación Central", "14157"), ("Pedro Aguirre Cerda", "16162"),
                           ("San José de Maipo", "16303"), ("Concón", "5309"), ("Llaillay", "5606"),
                           ("Tiltil", "14203"), ("OHiggins", "11302"), ("La Florida", "15128"), ("Florida", "8204")]:
        assert bhe_emision.comuna(None, nombre)[1] == codigo, nombre
    with pytest.raises(bhe_emision.DatosInvalidos):
        bhe_emision.comuna(None, "San Pedro")


def test_rutas_exigen_token_y_confirmacion(cliente, token):
    h = {"Authorization": f"Bearer {token}"}
    cuerpo = {"rut_login": "11111111-1", "clave": "x", "rut_receptor": "77925665-0", "nombre_receptor": "N",
              "domicilio": "Calle 1", "comuna": "Castro", "items": [{"descripcion": "a", "valor": 1000}]}
    assert cliente.post("/v1/sii/bhe/borrador", json=cuerpo).status_code == 401
    r = cliente.post("/v1/sii/bhe/emitir", json=cuerpo | {"bruto_esperado": 1000}, headers=h)
    assert r.status_code == 422                                                   # falta confirmo_emision: true
    _ = ErrorSII



def test_pdf_de_una_boleta(sii, monkeypatch):
    class PDF:
        def __call__(self, req):
            if req.url.params.get("txt_codigobarras") == "16758048017934B75F61":
                return httpx.Response(200, content=b"%PDF-1.4 ...")
            return httpx.Response(200, content=b"No ha sido posible completar su solicitud. codigo : I099")
    s = Sesion(PDF())
    assert bhe_emision.pdf(s, "16758048017934B75F61").startswith(b"%PDF")
    with pytest.raises(ErrorSII):
        bhe_emision.pdf(s, "16758048017934B75F62")
    with pytest.raises(bhe_emision.DatosInvalidos):
        bhe_emision.pdf(s, "x'; drop")
