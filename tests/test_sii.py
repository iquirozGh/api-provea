"""Extractores SII contra un SII simulado (httpx.MockTransport): nunca se llama al real."""
import base64
import json

import httpx
import pytest

from app.database import conectar
from services.sii import giros as giros_sii
from services.sii import sesion
from services.sii.rut import calcular_dv, separar_rut

CLAVE = "clave-secreta-de-prueba"


class SIIFalso:
    """Imita las respuestas del SII. `clave_ok` decide si el login entrega sesión."""

    def __init__(self, clave_ok=True, cod_rcv=0, falla_red=False, f29="vigente", n_bhe=3,
                 bte=(), bte_paginas=1, zeus_cortes=0, rcv_diferida=False, multas=(),
                 anotacion=False, contribucion_vencida=False,
                 pagina_rechazo="<html><title>Autenticación</title><p>Rut o Clave incorrecta</p></html>"):
        self.clave_ok, self.cod_rcv, self.falla_red, self.f29 = clave_ok, cod_rcv, falla_red, f29
        self.pagina_rechazo = pagina_rechazo
        self.n_bhe = n_bhe
        self.bte, self.bte_paginas, self.zeus_cortes = list(bte), bte_paginas, zeus_cortes
        self.pedidos_bte = []
        self.rcv_diferida, self.multas = rcv_diferida, list(multas)
        self.anotacion, self.contribucion_vencida = anotacion, contribucion_vencida
        self.pedidos = []                  # (ruta, cuerpo) de las APIs JSON nuevas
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
            return httpx.Response(200, headers=cookies, text="<html>ok</html>" if ok else self.pagina_rechazo)
        if req.url.host != "zeusr.sii.cl" and req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0] \
                not in self.validas:
            # Sesión desconocida, como el SII real: las APIs JSON (www4) responden 401;
            # las páginas de loa redirigen a su propio /AUT2000/.
            if req.url.host in ("www4.sii.cl", "www2.sii.cl"):
                return httpx.Response(401, text="<html>HTTP Status 401</html>")
            if req.url.host == "misiir.sii.cl":       # portada sin datos; la ficha con -2
                if req.url.path.endswith("CViewCarta.cgi"):
                    return httpx.Response(200, json={"codigoResp": -2, "glosaRespuesta": "Error: Autenticacion"})
                return httpx.Response(200, text="<html>redirigiendo al login</html>")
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
        if req.url.path.endswith("getDeclaracionConCondicionesYTipoPropuesta"):
            cuerpo = json.loads(req.content)
            self.pedidos.append(("f29_propuesta", cuerpo))
            if cuerpo["data"]["rutContribuyente"] != "16458204":
                return httpx.Response(200, json={"data": None, "metaData": {"errors": [
                    {"id": "0", "descripcion": "Consulta RUT[15792098] no esta autorizado"}]}})
            # Trampa real: con mes/año numéricos responde OK pero sin códigos.
            texto = isinstance(cuerpo["data"]["mes"], str) and len(cuerpo["data"]["mes"]) == 2
            codigos = [{"codigo": "111", "valor": "185627"}, {"codigo": "110", "valor": "117"},
                       {"codigo": "x", "valor": "1"}] if texto else None
            return httpx.Response(200, json={"data": {"tipopropuesta": 40, "listCodPropuestos": codigos},
                                             "metaData": {"errors": None}})
        if req.url.path.endswith("obtieneListaBoletasMes"):
            cuerpo = json.loads(req.content)
            self.pedidos.append(("ventas_diarias", cuerpo))
            if cuerpo["data"]["rut"] != "16458204":
                return httpx.Response(200, json={"data": None, "metaData": {"errors": [
                    {"id": None, "descripcion": "Usuario 16458204 no esta autorizado para el rut 15792098-3"}]}})
            dias = {"39": [{"dia": 1, "totalDocumentos": "1", "montoNeto": "2731", "montoIva": "519",
                            "montoExento": "0", "iva3ros": "0", "opExentas": "0", "montoTotal": "3250"},
                           {"dia": 2, "totalDocumentos": "2", "montoNeto": "100", "montoIva": "19",
                            "montoExento": "0", "iva3ros": "0", "opExentas": "0", "montoTotal": "119"}],
                    "48": [{"dia": 1, "totalDocumentos": "82", "montoNeto": "323261", "montoIva": "61420",
                            "montoExento": "0", "iva3ros": "0", "opExentas": "0", "montoTotal": "384680"}]}
            return httpx.Response(200, json={"data": {"resultado": "OK",
                                                      "boletas": dias.get(cuerpo["data"]["tipoDocumento"], [])},
                                             "metaData": {"errors": None}})
        if req.url.path.endswith(("getDetalleCompra", "getDetalleVenta", "getOtrosImpuestos")):
            cuerpo = json.loads(req.content)
            metodo = req.url.path.rsplit("/", 1)[-1]
            self.pedidos.append((metodo, cuerpo))
            if metodo == "getOtrosImpuestos":
                return httpx.Response(200, json={"respEstado": {"codRespuesta": 0}, "data": [
                    {"detCodigo": None, "dtoiOtimCod": 19, "dtoiTasaImp": "12", "dtoiMntImp": 6408}]})
            if self.rcv_diferida:
                return httpx.Response(200, json={"respEstado": {"codRespuesta": 99, "msgeRespuesta":
                    "No es posible realizar esta consulta, no hay documentos o debe ser de forma diferida"},
                    "data": None})
            tipo = int(cuerpo["data"]["codTipoDoc"])
            doc = {"detCodigo": 111 + tipo, "detTipoDoc": tipo, "detNroDoc": 1000 + tipo, "detRutDoc": 99554560,
                   "detDvDoc": "8", "detRznSoc": "COMERCIAL CCU S.A.", "detFchDoc": "31/10/2026",
                   "detFecRecepcion": "30/10/2026 22:00:23", "detMntNeto": 500 if tipo == 33 else 100,
                   "detMntIVA": 95 if tipo == 33 else 19, "detMntTotal": 595 if tipo == 33 else 119,
                   "totalDtoiMontoImp": 6408 if tipo == 33 else 0, "descTipoTransaccion": "Del Giro"}
            return httpx.Response(200, json={"respEstado": {"codRespuesta": 0}, "data": [doc]})
        if req.url.host == "www2.sii.cl" and req.url.path.endswith("pagobanco-pdf"):
            self.pedidos.append((req.url.path, json.loads(req.content)))
            return httpx.Response(200, json={"nombre": "PagoGiroEnBanco", "filecontent": base64.b64encode(b"%PDF-falso").decode()})
        if req.url.host == "www2.sii.cl" and req.url.path.endswith(("pagar-giros", "valida-pago-trx")):
            raise AssertionError("la API nunca debe pagar giros")
        if req.url.host == "www2.sii.cl" and req.url.path.endswith("listar-ctacte"):
            return httpx.Response(200, json={"contribuyente": {"rut": 16458204, "dv": "3", "nombre": "FERNANDO"},
                                             "listCuentaCorriente": self.multas})
        if req.url.host == "misiir.sii.cl":
            if req.url.path.endswith("siihome.cgi"):
                datos = {"codigoError": 0, "contribuyente": {
                    "rut": "16458204", "dv": "3", "nombres": "FERNANDO MIGUEL", "apellidoPaterno": "RAMÍREZ",
                    "apellidoMaterno": "SOTO", "razonSocial": None, "personaEmpresa": "PERSONA",
                    "fechaInicioActividades": "2013-09-23 00:00:00.0", "glosaActividad": "ALMACEN",
                    "segmentoCodigo": "SGPM", "segmentoDescripcion": "PEQUENA EMPRESA", "capitalEnterado": "300"},
                    "direcciones": [{"codigoError": "0", "calle": "EL PERAL LT B 2", "comunaDescripcion": "EL TABO",
                                     "regionDescripcion": "REGION DE VALPARAISO     "}],
                    "atributos": [{"atrCodigo": "PCOV", "descAtrCodigo": "POSTERGACION PAGO IVA", "valor": "12",
                                   "fechaInicio": "30-03-2020", "fechaTermino": None},
                                  {"atrCodigo": "14TT", "descAtrCodigo": "REGIMEN PRO PYME TRANSPARENTE (14D N°8)",
                                   "valor": "CARGA", "fechaInicio": "01-01-2020", "fechaTermino": None}]}
                # Como el real: la página se declara latin-1 pero el JSON va en UTF-8.
                html = ("<html><meta charset=ISO-8859-1><script>var DatosCntrNow = "
                        + json.dumps(datos, ensure_ascii=False) + ";\nvar x = 1;</script></html>")
                return httpx.Response(200, content=html.encode("utf-8"))
            otra = self._misii(req)
            if otra is not None:
                return otra
            return httpx.Response(200, json={"codigoError": "0", "actEcos": [
                {"codigoError": "0", "codigo": "472101", "descripcion": "VENTA AL POR MENOR",
                 "categoriaTributaria": "1", "afectoIva": "S", "fechaInicio": "23-09-2013"},
                {"codigoError": "0", "codigo": "702000", "descripcion": "CONSULTORIA",
                 "categoriaTributaria": "2", "afectoIva": "N", "fechaInicio": "16-10-2025"}],
                "representantes": [{"codigoError": "1", "descripcionError": "no posee representantes"}],
                "socios": [{"codigoError": "0", "rut": "8366217", "dv": "4", "nombres": "ALVARO",
                            "apellidoPaterno": "ALIAGA", "apellidoMaterno": None, "vigente": "S",
                            "fechaIncorporacion": "2025-08-12 00:00:00.0", "aporteEnterado": "50",
                            "participacionCapital": "5", "participacionUtilidades": "5"}],
                "timbrajes": [{"codigoError": "0", "codigo": "39", "descripcion": "BOLETA ELECTRONICA",
                               "numeroInicial": "44005", "numeroFinal": "64004", "fechaLegalizacion": "26-08-2025"}]})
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

    def _misii(self, req: httpx.Request) -> httpx.Response | None:
        """Secciones de Mi SII (formas reales observadas); None = la ficha opc=112."""
        q = dict(x.split("=", 1) for x in req.content.decode().split("&") if "=" in x)
        opc, opt = q.get("opc"), q.get("OPT")
        if req.url.path.endswith("client001.cgi"):
            if opt == "8":
                return httpx.Response(200, content=(
                    "<table><tr><th>Fecha</th><th>Situación</th></tr><tr><td>20-07-2015</td>"
                    "<td>Contribuyente autorizado a llevar su contabilidad computacional</td>"
                    "<td>Está autorizado</td><td>Esta no es una situación anómala</td></tr></table>").encode("utf-8"))
            if opt == "10" and q.get("PERIODO") == "2024":
                return httpx.Response(200, content="<table></table><br>C&oacute;digo de error: -1.98.25".encode())
            if opt == "10":
                anio = q["PERIODO"]
                filas = "".join(
                    f"<tr><td>{anio}{m:02d}</td><td>{8000 + m}</td>"
                    f"<td>{'15-03-' + anio if m == 2 else f'12-{m + 1:02d}-{anio}' if m < 12 else '12-01-2026'}</td>"
                    f"<td></td><td>Vigente</td></tr>" for m in range(1, 13) if m != 7)
                return httpx.Response(200, content=(
                    "<table><thead><tr><th>Periodo</th></tr></thead>" + filas + "</table>").encode("utf-8"))
            return None
        if opc == "118":
            return httpx.Response(200, json={"estado": "Cumple sus obligaciones tributarias", "atributos": [
                {"atrCodigo": "NDIR", "cumple": "SI", "titulo": "No tener atrasos"},
                {"atrCodigo": "DQDT", "cumple": "SI", "titulo": "No tener denuncias"}]})
        if opc == "28":
            if not self.anotacion:
                return httpx.Response(200, json={"objSalida": None, "codigo": 97,
                                                 "descripcion": "Contribuyente no posee observaciones"})
            return httpx.Response(200, json={"codigo": 0, "objSalida": [{
                "taltCodigo": "4310", "fechaActivacion": "24-09-2026", "cantTaltCodigo": 2,
                "glosaSubstr": "Usted no ha presentado su F29. </p>\n\nPodría verse afectado.",
                "accionStr": "Envíe la declaración faltante."}]})
        if opc == "34":
            cuotas = {"2026-4": {"condicion": "PORVENCER", "agno": 2026, "cuota": 4,
                                 "fechaVencimiento": "30-11-2026", "totalPago": 22899}}
            if self.contribucion_vencida:
                cuotas["2026-3"] = {"condicion": "VENCIDA", "agno": 2026, "cuota": 3,
                                    "fechaVencimiento": "30-09-2026", "totalPago": 22899}
            return httpx.Response(200, json={"metaData": {"errors": None}, "data": {"8112-121-202": {
                "rol": "121-202", "descripcionComuna": "SAN NICOLAS", "direccion": "EL LITRE LOTE 2",
                "destino": "SITIO ERIAZO", "propietario": True, "cuotas": cuotas}}})
        if opc == "117":
            return httpx.Response(200, json={"state": "0", "historyDtos": {
                "totalElements": 439, "totalPages": 9, "content": [
                    {"evento": "AUT_LOGIN", "codigo": "P", "fechaHora": "2026-10-05T19:46:27.000-03:00",
                     "ipOrigen": "179.60.90.2", "origen": "Servicio de Impuestos Internos",
                     "descripcion": "SII-texto en evnt_descripcion"}]}})
        if opc == "21":
            return httpx.Response(200, json={"numRegistros": 1, "listHistoricoGiros": [
                {"tacnCodigo": "472101", "tacnDesc": "VENTA AL POR MENOR", "categoriaTributaria": "1",
                 "fechaInicio": "23-09-2013  00:00:00", "afectaIva": "S", "tipoTermino": "Z",
                 "fechaTermino": "01-11-2018  01:59:08"}]})
        if opc == "20":
            return httpx.Response(200, json={"numRegistros": 2, "direccionesHistoricas": [
                {"descripcion": "DOMICILIO", "dir": "AV. LAS BERMUDAS 26  COMUNA EL TABO", "cmna": "EL TABO",
                 "histfechaevento": "09-05-2025  12:01:32", "evento": "ELIMINADO"}]})
        if opc == "31":
            return httpx.Response(200, json={"codigoError": 0, "listParticipSocio": [
                {"rutSociedad": "76497170", "dvSociedad": "1", "razonSocial": "COMERCIAL MUJER LIMITADA",
                 "fechaIncorpacion": "2006-03-31", "participacionCapital": "90", "participacionUtilidades": "95"}]})
        if opc == "115":
            return httpx.Response(200, json={"vigentes": None, "noVigentes": [
                {"triacFolio": 1, "tiposTramite": "Inicio de Actividades", "estadoTramite": "Aprobado",
                 "triacFechaCreacion": "13-03-2025", "triacFechaCambioEst": "14-03-2025", "comentario": "Ok."},
                {"triacFolio": 2, "tiposTramite": "Verificación de Actividades", "estadoTramite": "Finalizado Internet",
                 "triacFechaCreacion": "09-05-2025", "triacFechaCambioEst": "09-05-2025", "comentario": None}]})
        return None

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


def test_rcv_compras_pendientes(cliente, token, sii):
    falso = sii()
    js = _pedir(cliente, token).json()
    assert [p["data"]["estadoContab"] for p in falso.pedidos_rcv] == ["REGISTRO", "REGISTRO", "PENDIENTE"]
    assert falso.pedidos_rcv[2]["data"]["operacion"] == "COMPRA"
    assert js["compras_pendientes"]["totales"]["documentos"] == 3


def test_rcv_sin_datos_pendientes_vacias(cliente, token, sii):
    sii(cod_rcv=3)
    assert _pedir(cliente, token).json()["compras_pendientes"] == {"detalle": [], "totales": {
        "documentos": 0, "exento": 0, "neto": 0, "iva": 0, "iva_no_recuperable": 0, "iva_uso_comun": 0, "total": 0}}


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
    assert b1["retencion"] == 15250 and b1["retencion_emisor"] == 15250 and b1["contraparte_rut"] == "22222222-2"
    assert falso.pedidos_bhe[0]["cbmesinformemensual"] == "09"


def test_bhe_anulada_por_fecha_aunque_estado_s(cliente, token, sii):
    sii()
    js = _pedir_bhe(cliente, token, "emitidas").json()
    b2 = js["boletas"][1]
    assert b2["estado"] == "S" and b2["anulada"] is True and b2["fecha_anulacion"] == "2026-10-07"
    assert js["totales"] == {"vigentes": 2, "anuladas": 1, "bruto": 200000,
                             "retencion": 30500, "retencion_emisor": 30500, "liquido": 169500}


def test_bhe_recibidas_contraparte_es_el_emisor(cliente, token, sii):
    sii()
    b = _pedir_bhe(cliente, token, "recibidas").json()["boletas"][0]
    assert b["contraparte_rut"] == "11111111-1" and b["contraparte_nombre"] == "Ñuñoa Asesorías"
    assert b["retencion"] == 15250 and b["retencion_emisor"] == 0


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


# ── F29 propuesta ────────────────────────────────────────────────────
def _post(cliente, token, ruta, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, **extra}
    return cliente.post(ruta, json=cuerpo, headers={"Authorization": f"Bearer {token}"})


def test_f29_propuesta_manda_mes_como_texto(cliente, token, sii):
    falso = sii()
    js = _post(cliente, token, "/v1/sii/f29/propuesta", periodo="202609").json()
    assert js["hay_propuesta"] is True and js["tipo_propuesta"] == 40
    assert js["codigos"] == [{"codigo": 110, "valor": 117}, {"codigo": 111, "valor": 185627}]
    datos = falso.pedidos[0][1]["data"]
    assert datos["mes"] == "09" and datos["anno"] == "2026"


@pytest.mark.parametrize("texto, valor", [("0,125", 0.125), ("0,1", 0.1), ("0.125", 0.125), ("1", 1), ("1,5", 1.5),
                                          ("185627", 185627), ("1.234.567", 1234567), ("-500", -500), ("", 0), (None, 0)])
def test_f29_propuesta_tasas_con_decimales(texto, valor):
    """Trampa nov-2026: la tasa PPM (115) «0,125» se leía como 125 y «0,1» como 1."""
    from services.sii.f29 import _numero
    assert _numero(texto) == valor


def test_f29_propuesta_otro_rut_sin_permiso(cliente, token, sii):
    sii()
    r = _post(cliente, token, "/v1/sii/f29/propuesta", periodo="202609", rut="15792098")
    assert r.status_code == 403 and r.json()["error"] == "sii_sin_autorizacion"


# ── Ventas diarias ───────────────────────────────────────────────────
def test_ventas_diarias(cliente, token, sii):
    falso = sii()
    js = _post(cliente, token, "/v1/sii/ventas-diarias", periodo="202610").json()
    assert [t["tipo_doc"] for t in js["tipos"]] == [39, 48]            # solo los con movimiento
    b39 = js["tipos"][0]
    assert b39["dias"][0] == {"dia": 1, "fecha": "2026-10-01", "documentos": 1, "exento": 0, "neto": 2731,
                              "iva": 519, "iva_terceros": 0, "op_exentas": 0, "total": 3250}
    assert b39["totales"]["total"] == 3369 and b39["totales"]["documentos"] == 3
    assert js["totales"]["total"] == 3369 + 384680 and js["totales"]["documentos"] == 85
    assert sorted(c["data"]["tipoDocumento"] for _, c in falso.pedidos) == ["35", "38", "39", "41", "48"]


def test_ventas_diarias_otro_rut(cliente, token, sii):
    sii()
    r = _post(cliente, token, "/v1/sii/ventas-diarias", periodo="202610", rut="15792098")
    assert r.status_code == 403


# ── RCV detalle ──────────────────────────────────────────────────────
def test_rcv_detalle_compras(cliente, token, sii):
    falso = sii()
    js = _post(cliente, token, "/v1/sii/rcv/detalle", periodo="202610", operacion="compras").json()
    tipos = [d["tipo_doc"] for d in js["documentos"]]
    assert tipos == [33, 61]
    fac = js["documentos"][0]
    assert fac["contraparte_rut"] == "99554560-8" and fac["fecha"] == "2026-10-31"
    assert fac["fecha_recepcion"] == "2026-10-30T22:00:23"
    assert fac["otros_impuestos"] == [{"codigo": 19, "tasa": "12", "monto": 6408}]
    assert js["documentos"][1]["signo"] == -1 and js["documentos"][1]["otros_impuestos"] == []
    assert js["totales"] == {"documentos": 2, "exento": 0, "neto": 400, "iva": 76,
                             "otros_impuestos_total": 6408, "total": 476}
    metodos = [m for m, _ in falso.pedidos]
    assert metodos.count("getOtrosImpuestos") == 1                       # solo el doc que los tiene


def test_rcv_detalle_solo_algunos_tipos(cliente, token, sii):
    """`tipos`: solo las notas de crédito (no se piden las facturas al SII)."""
    falso = sii()
    js = _post(cliente, token, "/v1/sii/rcv/detalle", periodo="202610", operacion="compras", tipos=[56, 61]).json()
    assert [d["tipo_doc"] for d in js["documentos"]] == [61]
    detalles = [d for m, d in falso.pedidos if m in ("getDetalleCompra", "getDetalleVenta")]
    assert len(detalles) == 1


def test_rcv_detalle_varios_estados_sin_desglose(cliente, token, sii):
    """Libro de compras: registro + pendientes en una llamada; cada documento con su estado; sin otros impuestos."""
    falso = sii()
    js = _post(cliente, token, "/v1/sii/rcv/detalle", periodo="202610", operacion="compras",
               estados=["REGISTRO", "PENDIENTE"], desglose=False).json()
    assert [(d["tipo_doc"], d["estado"]) for d in js["documentos"]] == [(33, "REGISTRO"), (61, "REGISTRO"), (33, "PENDIENTE"), (61, "PENDIENTE")]
    assert js["totales"]["documentos"] == 2 and js["errores"] == {}           # los totales son solo del registro
    assert not any(m == "getOtrosImpuestos" for m, _ in falso.pedidos)
    assert {d["data"]["estadoContab"] for m, d in falso.pedidos if m == "getDetalleCompra"} == {"REGISTRO", "PENDIENTE"}


def test_rcv_detalle_diferida(cliente, token, sii):
    sii(rcv_diferida=True)
    r = _post(cliente, token, "/v1/sii/rcv/detalle", periodo="202610", operacion="ventas")
    assert r.status_code == 422 and r.json()["error"] == "sii_consulta_diferida"


def test_rcv_detalle_operacion_invalida(cliente, token, sii):
    sii()
    r = _post(cliente, token, "/v1/sii/rcv/detalle", periodo="202610", operacion="todo")
    assert r.status_code == 422 and r.json()["error"] == "pedido_invalido"


# ── Giros de multas ──────────────────────────────────────────────────
# Texto real (pypdf) de un giro impreso, con datos del contribuyente cambiados.
GIRO_DJ = ("GIRO Y COMPROBANTE DE PAGO DE IMPUESTO Y\nMULTAS\nFormulario 21\nSr.(a)\nEMPRESA DE PRUEBA SPA\n11.111.111 - 1\n"
           "Folio [007]: 13604707\nPeriodo Tributario Fecha de\nReliquidación801\n21\n003\n11.111.111 - 1\n015\n00/00/0000\n115\n"
           "03/2026\n815\n14/11/2026\nGlosa\nPor Declaracion Jurada F1948 Folio DJ = 3207118 presentada Fuera de Plazo - AT 2026\n"
           "Código de Unidad Emisora\nAño - Número Liquidación\nPlan de Fiscalización\n918\n900\n151\n  55555\n \n \n"
           "Número Formulario Origen\nFolio Formulario de Origen\nFecha Emisión Giro\nDiscriminante de Recargo\n020\n017\n215\n500\n"
           "1948\n  3207118\n  08/04/2026\n  -1\nMonto Interés\n931\n9311\n9312\n932\n  0\n  0\n  0\n  0\n"
           "% Condonación\nNúmero de resolución\nVigencia % Condonación\n060\n922\n915\n  50\n  555555005105214\n  30/11/2026\n"
           "Detalle de Impuesto o Multa a Pagar\nMultas en UTM y Otras Pago\nDiferido Decl. de Renta 258 34.944 (+)\nTotal Giro\n"
           "Reajuste (IPC)\nInterés y Multa\nCondonación SII\n091\n092\n093\n795\n  34.944\n  0\n  0\n  17.472\n(=)\n(+)\n(+)\n(-)\n"
           "Total a Pagar 094   17.472 (=)\nFirma y Timbre Cajero")
GIRO_F22 = ("Formulario 45\nFolio [007]: 49332416\n015\n30/04/2026\n415\n04/2026\n815\n14/11/2026\nGlosa\n"
            "F.Plazo Dif.Pago Fuera de Plazo\nCódigo de Unidad Emisora\n020\n017\n215\n500\n22\n  49332416\n  26/08/2026\n  777\n"
            "060\n922\n915\n  42\n  555555005105213\n  30/11/2026\nDetalle de Impuesto o Multa a Pagar\n"
            "Dif.pago F22 fuera de plazo 356 117.892 (+)\nTotal Giro\n091\n092\n093\n795\n  117.892\n  4.126\n  17.282\n  7.258\n"
            "Total a Pagar 094   132.042 (=)")
CUENTA_REAL = {"folio": 13604707, "fecEmision": "08-04-2026", "fecVencimiento": None, "annoVencimiento": "Sin Vencimiento",
               "negCodigo": "21004", "emisor": "DDJJ Renta", "totalGiro": "0", "enProceso": "NO", "deudaNeta": "34944",
               "totalPagar": "0", "moneda": "CLP", "estado": "POR PAGAR", "tipo": 21, "periodoTributario": "202603",
               "codigoParcial": 258, "montoDeudaActual": "34944", "movs": 1, "isPrintGiro": True}


def test_detalle_del_giro_impreso():
    d = giros_sii.detalle_impreso(GIRO_DJ)
    assert d["glosa"].startswith("Por Declaracion Jurada F1948") and d["periodo"] == "202603" and d["vencimiento_legal"] is None
    assert d["formulario_origen"] == 1948 and d["folio_origen"] == "3207118" and d["reliquidado"] == "2026-11-14"
    assert d["condonacion_pct"] == 50 and d["condonacion_hasta"] == "2026-11-30"
    assert d["conceptos"] == [{"concepto": "Multas en UTM y Otras Pago Diferido Decl. de Renta", "codigo": 258, "monto": 34944}]
    assert (d["giro"], d["condonacion"], d["total_pagar"]) == (34944, 17472, 17472)
    assert d["naturaleza"] == {"tipo": "dj_fuera_de_plazo", "texto": "Multa DJ 1948 fuera de plazo · AT 2026", "dj": 1948,
                               "folio_dj": "3207118", "anio_tributario": 2026}
    f = giros_sii.detalle_impreso(GIRO_F22)
    assert f["periodo"] == "202604" and f["vencimiento_legal"] == "2026-04-30" and f["formulario_origen"] == 22
    assert (f["giro"], f["reajuste"], f["interes_multa"], f["condonacion"], f["total_pagar"]) == (117892, 4126, 17282, 7258, 132042)
    assert f["naturaleza"] == {"tipo": "otro", "texto": "Dif.pago F22 fuera de plazo"}


def test_giros_multas(cliente, token, sii, monkeypatch):
    monkeypatch.setattr(giros_sii, "_texto_pdf", lambda contenido: GIRO_DJ)
    falso = sii(multas=[CUENTA_REAL])
    js = _post(cliente, token, "/v1/sii/giros/multas").json()
    g = js["giros"][0]
    assert g["folio"] == "13604707" and g["saldo"] == 34944 and g["fecha_emision"] == "2026-04-08" and g["fecha_vencimiento"] is None
    assert g["negocio"] == "DDJJ Renta" and g["periodo"] == "202603" and g["codigo"] == 258 and g["formulario"] == 21
    assert g["detalle"]["naturaleza"]["dj"] == 1948 and g["detalle"]["total_pagar"] == 17472
    assert js["total_saldo"] == 34944 and js["total_pagar_sii"] == 17472
    assert [p for p, _ in falso.pedidos if p.endswith("pagobanco-pdf")]              # imprimió el giro (en memoria)
    sin = _post(cliente, token, "/v1/sii/giros/multas", detalle=False).json()
    assert sin["giros"][0]["detalle"] is None


def test_giros_multas_solo_rut_de_login(cliente, token, sii):
    sii()
    r = _post(cliente, token, "/v1/sii/giros/multas", rut="15792098")
    assert r.status_code == 403


def test_giros_sesion_vencida_se_renueva(cliente, token, sii):
    falso = sii()
    assert _post(cliente, token, "/v1/sii/giros/multas").status_code == 200
    falso.expirar()                                                       # www2 responde 401
    assert _post(cliente, token, "/v1/sii/giros/multas").status_code == 200 and falso.logins == 2


# ── Perfil del contribuyente ─────────────────────────────────────────
def test_perfil(cliente, token, sii):
    sii()
    js = _post(cliente, token, "/v1/sii/contribuyente/perfil").json()
    assert js["nombre"] == "FERNANDO MIGUEL RAMÍREZ SOTO"                # UTF-8 bien leído
    assert js["fecha_inicio_actividades"] == "2013-09-23" and js["capital_enterado"] == 300
    assert js["regimen"] == {"codigo": "14TT", "descripcion": "REGIMEN PRO PYME TRANSPARENTE (14D N°8)",
                             "desde": "2020-01-01"}
    assert js["categoria_tributaria"] == "primera_y_segunda"
    assert js["direcciones"][0]["region"] == "REGION DE VALPARAISO"
    assert js["actividades"][0] == {"codigo": "472101", "descripcion": "VENTA AL POR MENOR", "categoria": 1,
                                    "afecta_iva": True, "desde": "2013-09-23"}
    assert js["representantes"] == []                                     # fila de relleno descartada
    assert js["socios"][0]["rut"] == "8366217-4" and js["socios"][0]["participacion_capital"] == 5
    assert js["socios"][0]["nombre"] == "ALVARO ALIAGA" and js["socios"][0]["vigente"] is True
    assert js["documentos_autorizados"][0]["folio_hasta"] == 64004


def test_perfil_solo_rut_de_login(cliente, token, sii):
    sii()
    r = _post(cliente, token, "/v1/sii/contribuyente/perfil", rut="15792098")
    assert r.status_code == 403


def test_perfil_sesion_vencida_se_renueva(cliente, token, sii):
    falso = sii()
    assert _post(cliente, token, "/v1/sii/contribuyente/perfil").status_code == 200
    falso.expirar()                                                       # portada sin DatosCntrNow
    assert _post(cliente, token, "/v1/sii/contribuyente/perfil").status_code == 200 and falso.logins == 2


# ── Perfil: historial, participaciones, trámites ─────────────────────
def test_perfil_historial_y_tramites(cliente, token, sii):
    sii()
    js = _post(cliente, token, "/v1/sii/contribuyente/perfil").json()
    act = js["historial"]["actividades_terminadas"][0]
    assert act["codigo"] == "472101" and act["hasta"] == "2018-11-01"
    assert act["motivo"] == "reclasificación de códigos SII (2018)"
    dom = js["historial"]["domicilios_eliminados"][0]
    assert dom["fecha"] == "2025-05-09" and dom["comuna"] == "EL TABO"
    assert js["participaciones"] == [{"rut": "76497170-1", "nombre": "COMERCIAL MUJER LIMITADA", "desde": "2006-03-31",
                                      "hasta": None, "participacion_capital": 90, "participacion_utilidades": 95}]
    assert [x["folio"] for x in js["tramites"]] == [2, 1]                # más recientes primero
    assert js["tramites"][1]["tipo"] == "Inicio de Actividades"


# ── Situación ────────────────────────────────────────────────────────
def test_situacion_verde(cliente, token, sii):
    sii()
    js = _post(cliente, token, "/v1/sii/contribuyente/situacion").json()
    assert js["semaforo"] == "verde" and js["motivos"] == []
    assert js["cumplimiento"]["cumple"] is True and len(js["cumplimiento"]["requisitos"]) == 2
    assert js["observaciones"] == []
    assert js["situaciones"][0]["situacion"].startswith("Contribuyente autorizado")
    assert js["situaciones"][0]["fecha"] == "2015-07-20"
    assert js["contribuciones"][0]["rol"] == "121-202" and js["contribuciones"][0]["vencido"] == 0


def test_situacion_roja_por_anotacion_aunque_cumpla(cliente, token, sii):
    sii(anotacion=True)
    js = _post(cliente, token, "/v1/sii/contribuyente/situacion").json()
    assert js["semaforo"] == "rojo" and js["cumplimiento"]["cumple"] is True
    o = js["observaciones"][0]
    assert o["codigo"] == "4310" and o["desde"] == "2026-09-24" and "</p>" not in o["descripcion"]


def test_situacion_amarilla_por_contribuciones(cliente, token, sii):
    sii(contribucion_vencida=True)
    js = _post(cliente, token, "/v1/sii/contribuyente/situacion").json()
    assert js["semaforo"] == "amarillo" and js["motivos"] == ["Contribuciones vencidas por $22.899"]
    cuotas = js["contribuciones"][0]["cuotas"]
    assert [c["cuota"] for c in cuotas] == [3, 4] and cuotas[0]["condicion"] == "VENCIDA"


def test_situacion_solo_rut_de_login(cliente, token, sii):
    sii()
    assert _post(cliente, token, "/v1/sii/contribuyente/situacion", rut="15792098").status_code == 403


def test_situacion_sesion_vencida_se_renueva(cliente, token, sii):
    falso = sii()
    assert _post(cliente, token, "/v1/sii/contribuyente/situacion").status_code == 200
    falso.expirar()                                                       # CViewCarta -> codigoResp -2
    assert _post(cliente, token, "/v1/sii/contribuyente/situacion").status_code == 200 and falso.logins == 2


# ── F29 anual ────────────────────────────────────────────────────────
def test_f29_anual(cliente, token, sii):
    sii()
    js = _post(cliente, token, "/v1/sii/f29/anual", anio=2025).json()
    assert len(js["declaraciones"]) == 11 and js["meses_sin_declaracion"] == ["202507"]
    feb = js["declaraciones"][1]
    assert feb == {"periodo": "202502", "folio": 8002, "fecha_presentacion": "2025-03-15", "estado": "Vigente",
                   "plazo": "2025-03-20", "dias_atraso": 0}
    dic = js["declaraciones"][-1]
    assert dic["plazo"] == "2026-01-20" and dic["dias_atraso"] == 0     # diciembre vence en enero
    assert js["obligado_f29"] is True and js["inicio_actividades"] == "2013-09-23"


def test_f29_anual_atraso(cliente, token, sii, monkeypatch):
    from services.sii import f29
    monkeypatch.setattr(f29, "DIA_PLAZO", 12)                             # todas las del 12 quedan al día
    sii()
    js = _post(cliente, token, "/v1/sii/f29/anual", anio=2025).json()
    assert js["declaraciones"][1]["dias_atraso"] == 3 and js["atrasadas"] == 1


def test_f29_anual_error_del_sii(cliente, token, sii):
    sii()
    r = _post(cliente, token, "/v1/sii/f29/anual", anio=2024)
    assert r.status_code == 502 and r.json()["error"] == "sii_error" and "-1.98.25" in r.json()["mensaje"]


def test_f29_anual_valida_anio(cliente, token, sii):
    sii()
    assert _post(cliente, token, "/v1/sii/f29/anual", anio=1990).status_code == 422


# ── Accesos ──────────────────────────────────────────────────────────
def test_accesos(cliente, token, sii):
    falso = sii()
    js = _post(cliente, token, "/v1/sii/contribuyente/accesos", pagina=2, por_pagina=20).json()
    assert js["total"] == 439 and js["paginas"] == 9 and js["pagina"] == 2
    assert js["accesos"][0]["ip"] == "179.60.90.2" and js["accesos"][0]["origen"] == "Servicio de Impuestos Internos"
    assert falso.logins == 1


def test_accesos_por_pagina_maximo(cliente, token, sii):
    sii()
    assert _post(cliente, token, "/v1/sii/contribuyente/accesos", por_pagina=501).status_code == 422
