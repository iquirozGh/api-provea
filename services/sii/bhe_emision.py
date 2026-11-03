"""Emisión de boletas de honorarios electrónicas (BHE) por un usuario autorizado, sin navegador.

Flujo del SII (loa.sii.cl/cgi_IMT), igual que el formulario web:
  1. GET  TMBEUS_ValidaAutoriz.cgi?modo=1           → datos de quien emite (xml_values)
  2. POST TMBEUS_PresentaDatosBoleta.cgi             → tipo de retención (+ campos ocultos que agrega su JS)
  3. POST TMBEUS_ConfirmaTimbrajeUsu.cgi             → BORRADOR (no emite nada)
  4. POST TMBEUS_BoletaHonorariosElectronica.cgi     → EMITE la boleta (folio en xml_values['nombre_archivo'])

`borrador` llega hasta el paso 3. `emitir` hace los cuatro, pero antes de enviar el 4 comprueba que el
borrador del SII coincide con lo esperado (receptor y monto bruto). Después del paso 4 nunca se reintenta:
si algo falla ahí, el resultado es incierto y hay que revisarlo en el SII (no se arriesga una doble emisión).
"""
import re
import unicodedata

from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII

BASE = "https://loa.sii.cl/cgi_IMT/"
URL_COMUNAS = "https://loa.sii.cl/IMT/js/GLB_comunas.js"
MAX_ITEMS = 14
MAX_VALOR = 99_999_999
_DIRECCION_OK = re.compile(r"[^0-9A-Za-zÁÉÍÓÚáéíóúÑñÜü .,\-/]+")      # el SII rechaza #, °, & …
_comunas: list[tuple[str, str, str]] | None = None                   # [(region, codigo, nombre)] del propio SII


class DatosInvalidos(ErrorSII):
    codigo = "bhe_datos_invalidos"


class BorradorDistinto(ErrorSII):
    codigo = "bhe_borrador_distinto"


class ResultadoIncierto(ErrorSII):
    codigo = "bhe_resultado_incierto"


def _plano(t: str) -> str:
    t = unicodedata.normalize("NFD", (t or "").upper())
    return re.sub(r"\s+", " ", "".join(c for c in t if unicodedata.category(c) != "Mn")).strip()


def _asignaciones(html: str, arreglo: str) -> dict[str, str]:
    """arreglo['clave'] = "v" | uppercase("v") | formatMiles("v",…): como lo deja el JS del SII (uppercase → MAYÚSCULAS)."""
    patron = arreglo + r"\['(\w+)'\]\s*=\s*(uppercase\(|formatMiles\()?\"([^\"]*)\""
    return {k: (v.upper() if f == "uppercase(" else v) for k, f, v in re.findall(patron, html)}


def _xml(html: str) -> dict[str, str]:
    return _asignaciones(html, "xml_values")


def _html(r) -> str:
    return r.content.decode("latin-1", errors="replace")


def _error_sii(html: str) -> str | None:
    texto = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<script.*?</script>", " ", html)))
    m = re.search(r"No ha sido posible completar su solicitud.{0,200}", texto)
    if m:
        return m.group(0).strip()
    alerta = re.search(r"alert\(['\"]([^'\"]{5,200})['\"]\)", html)
    return alerta.group(1) if alerta and "cmdconfirmar" not in html else None


def comuna(s: SesionSII, nombre: str) -> tuple[str, str, str]:
    """(region, codigo, nombre oficial) de la comuna según la lista del propio SII."""
    global _comunas
    if _comunas is None:
        js = s.client.get(URL_COMUNAS).content.decode("utf-8", errors="replace")
        _comunas = re.findall(r'comunas\[(\d+)\]\s*\[\s*(\d+)\s*\]\s*=\s*"([^"]+)"', js)
    buscada = _plano(nombre)
    for region, codigo, oficial in _comunas:
        if _plano(oficial) == buscada:
            return region, codigo, oficial
    raise DatosInvalidos(f"La comuna «{nombre}» no está en la lista del SII.")


def _validar(datos: dict) -> None:
    items = datos.get("items") or []
    if not 1 <= len(items) <= MAX_ITEMS:
        raise DatosInvalidos(f"La boleta lleva entre 1 y {MAX_ITEMS} ítems.")
    for it in items:
        if not (it.get("descripcion") or "").strip():
            raise DatosInvalidos("Cada ítem necesita descripción.")
        if not 0 < int(it["valor"]) <= MAX_VALOR:
            raise DatosInvalidos("Valor de ítem fuera de rango.")
    if not _DIRECCION_OK.sub(" ", datos.get("domicilio") or "").strip():
        raise DatosInvalidos("Falta el domicilio del receptor.")


def _hasta_borrador(s: SesionSII, datos: dict) -> str:
    """Pasos 1 a 3. Devuelve el HTML del borrador del SII."""
    _validar(datos)
    p1 = _html(s.client.get(BASE + "TMBEUS_ValidaAutoriz.cgi?modo=1"))
    x1 = _xml(p1)
    if "rut_autentificado" not in x1:
        if "manejaAutenticacion" in p1 and "xml_values" not in p1:
            raise SesionExpirada("La sesión del SII venció.")
        raise ErrorSII(_error_sii(p1) or "El SII no mostró el formulario de emisión (¿usuario sin autorización para emitir?).")
    retencion = "RETRECEPTOR" if int(datos.get("tipo_retencion", 1)) == 1 else "RETCONTRIBUYENTE"
    p2 = _html(s.client.post(BASE + "TMBEUS_PresentaDatosBoleta.cgi", data={
        "rut_arrastre": x1["rut_autentificado"], "dv_arrastre": x1["dv_autentificado"],
        "rut_autorizador": x1["rut_autorizador"], "dv_autorizador": x1["dv_autorizador"],
        "sin_destinatario": "NO", "OptTipoRetencion": retencion}))
    if "desc_prestacion_1" not in p2:
        raise ErrorSII(_error_sii(p2) or "El SII no mostró el formulario de datos de la boleta.")
    x2 = _xml(p2)
    ocultos = {n: x2.get(k, "") for n, k in re.findall(r'CampoOculto\(\s*"(\w+)"\s*,\s*xml_values\[\'(\w+)\'\]\)', p2)}
    ocultos = {k: v for k, v in ocultos.items() if v != ""} | {"sin_destinatario": "NO"}

    region, cod_comuna, nombre_comuna = comuna(s, datos["comuna"])
    rut, dv = datos["rut_receptor"].replace(".", "").upper().split("-")
    items = datos["items"]
    dia, mes, anio = x2.get("dia_actual"), x2.get("mes_actual"), x2.get("anio_actual")
    form = ocultos | {
        "cantidad_filas_ingreso": str(max(4, len(items))),
        "cbo_dia_boleta": dia, "cbo_mes_boleta": mes, "cbo_anio_boleta": anio,
        "txt_rut_destinatario": rut, "txt_dv_destinatario": dv,
        "txt_nombres_destinatario": (datos.get("nombre_receptor") or "")[:50],
        "txt_domicilio_destinatario": re.sub(r"\s+", " ", _DIRECCION_OK.sub(" ", datos["domicilio"])).strip()[:100],
        "cod_region": region, "cbo_comuna": cod_comuna, "txt_comuna_destinatario": nombre_comuna,
    }
    for i in range(1, max(4, len(items)) + 1):
        it = items[i - 1] if i <= len(items) else None
        form[f"desc_prestacion_{i}"] = it["descripcion"].strip()[:100] if it else ""
        form[f"valor_prestacion_{i}"] = str(int(it["valor"])) if it else ""
    borrador = _html(s.client.post(BASE + "TMBEUS_ConfirmaTimbrajeUsu.cgi", data=form))
    if "cmdconfirmar" not in borrador:
        raise ErrorSII(f"El SII rechazó los datos: {_error_sii(borrador) or 'sin detalle'}")
    return borrador


def _resumen(html: str) -> dict:
    x = _xml(html)
    numero = lambda k: int((x.get(k) or "0").replace(".", "") or 0)  # noqa: E731
    filas = int((re.search(r"CantidadFilas\s*=\s*(\d+)", html) or [0, 0])[1])
    detalle = _asignaciones(html, "arr_detalle_boleta")
    return {
        "emisor": {"rut": f"{x.get('rut_autorizador')}-{x.get('dv_autorizador')}",
                   "nombre": " ".join(v for v in (x.get("nombres"), x.get("apellido_paterno"), x.get("apellido_materno")) if v),
                   "glosa": x.get("glosa_actividad")},
        "usuario": f"{x.get('rut_arrastre')}-{x.get('dv_arrastre')}",
        "receptor": {"rut": f"{x.get('rut_destinatario')}-{x.get('dv_destinatario')}", "nombre": x.get("nombres_destinatario"),
                     "domicilio": x.get("domicilio_destinatario"), "comuna": x.get("comuna_destinatario"),
                     "registrado_en_sii": x.get("uso_destinatario") != "SI"},
        "fecha": f"{x.get('ano')}-{x.get('mes')}-{x.get('dia')}",
        "tipo_retencion": 1 if x.get("tipo_retencion") == "RETRECEPTOR" else 2,
        "porcentaje": float(x.get("PorcentajeRetencion") or 0),
        "items": [{"descripcion": detalle.get(f"desc_prestacion_{i}"), "valor": int(detalle.get(f"valor_prestacion_{i}") or 0)}
                  for i in range(1, filas + 1)],
        "bruto": numero("Monto_Boleta"), "retencion": numero("Monto_Retencion"), "liquido": numero("Monto_Liquido"),
        "_x": x, "_filas": filas, "_detalle": detalle,
    }


def borrador(s: SesionSII, datos: dict) -> dict:
    r = _resumen(_hasta_borrador(s, datos))
    return {k: v for k, v in r.items() if not k.startswith("_")}


def _form_emision(r: dict) -> dict:
    """Los campos que el botón «Emitir» reenvía desde el borrador (sus CampoOculto)."""
    x = r["_x"]
    pares = [("dia_actual", x.get("dia_actual")), ("mes_actual", x.get("mes_actual")), ("cantidad_filas_ingreso", str(r["_filas"])),
             ("anio_actual", x.get("anio_actual")), ("id_direccion", x.get("id_domicilio")),
             ("rut_autorizador", x.get("rut_autorizador")), ("dv_autorizador", x.get("dv_autorizador")),
             ("rut_autentificado", x.get("rut_arrastre")), ("dv_autentificado", x.get("dv_arrastre")),
             ("OptTipoRetencion", x.get("tipo_retencion")), ("CantidadFilas", str(r["_filas"])),
             ("cbo_dia_boleta", x.get("dia")), ("cbo_mes_boleta", x.get("mes")), ("cbo_anio_boleta", x.get("ano")),
             ("txt_rut_destinatario", x.get("rut_destinatario")), ("txt_dv_destinatario", x.get("dv_destinatario")),
             ("txt_domicilio_destinatario", x.get("domicilio_destinatario")), ("txt_comuna_destinatario", x.get("comuna_destinatario")),
             ("hdn_muestra_glosa", x.get("muestra_glosa")), ("hdn_glosa_actividad", x.get("glosa_actividad")),
             ("sin_destinatario", x.get("sin_destinatario")), ("origen", "OCTAVO")]
    for i in range(1, r["_filas"] + 1):
        pares += [(f"desc_prestacion_{i}", r["_detalle"].get(f"desc_prestacion_{i}")), (f"valor_prestacion_{i}", r["_detalle"].get(f"valor_prestacion_{i}"))]
    return {k: v for k, v in pares if v not in (None, "")}             # CampoOculto no escribe los vacíos


def emitir(s: SesionSII, datos: dict, bruto_esperado: int) -> dict:
    """Emite la boleta. Solo si el borrador del SII trae el receptor y el bruto esperados."""
    r = _resumen(_hasta_borrador(s, datos))
    rut_pedido = datos["rut_receptor"].replace(".", "").upper()
    if r["receptor"]["rut"].upper() != rut_pedido or r["bruto"] != int(bruto_esperado):
        raise BorradorDistinto(f"El borrador del SII no coincide (receptor {r['receptor']['rut']}, bruto {r['bruto']}); no se emitió.")
    # ── Desde aquí no hay vuelta atrás: el envío emite la boleta. Nunca se reintenta. ──
    try:
        resp = s.client.post(BASE + "TMBEUS_BoletaHonorariosElectronica.cgi", data=_form_emision(r),
                             headers={"Referer": BASE + "TMBEUS_ConfirmaTimbrajeUsu.cgi"})
        html = _html(resp)
    except Exception as exc:  # noqa: BLE001 — cualquier falla aquí deja la emisión en duda
        raise ResultadoIncierto(f"Se envió la emisión pero no llegó respuesta ({type(exc).__name__}). Revisa en el SII si la boleta quedó emitida.") from None
    x = _xml(html)
    archivo = x.get("nombre_archivo") or ""
    folio = archivo.split("-")[-1] if archivo else ""
    if not folio.isdigit():
        raise ResultadoIncierto(f"El SII no devolvió el folio ({_error_sii(html) or 'respuesta sin folio'}). Revisa en el SII si la boleta quedó emitida.")
    enlaces = sorted(set(re.findall(r"(?:href|action)\s*=\s*['\"]([^'\"#]+)['\"]", html)) | set(re.findall(r"window\.open\(['\"]([^'\"]+)", html)))
    return {"folio": folio, "cod_barras": x.get("cod_barras"), "nombre_archivo": archivo,
            "fecha": r["fecha"], "bruto": r["bruto"], "retencion": r["retencion"], "liquido": r["liquido"],
            "receptor": r["receptor"], "emisor": r["emisor"], "enlaces": enlaces[:30]}





def pdf(s: SesionSII, codigo_barras: str) -> bytes:
    """PDF de una boleta emitida, con la sesión del EMISOR (la usuaria autorizada no tiene acceso)."""
    if not re.fullmatch(r"[0-9A-Fa-f]{10,40}", codigo_barras or ""):
        raise DatosInvalidos("Código de barras inválido.")
    # Mismos parámetros que el enlace del informe de boletas emitidas (sin «origen» el SII responde «origen nulo»).
    r = s.client.get(BASE + "TMBCOT_ConsultaBoletaPdf.cgi",
                     params={"txt_codigobarras": codigo_barras, "veroriginal": "si", "origen": "PROPIOS", "enviar": "si"},
                     headers={"Referer": BASE + "TMBCOC_InformeMensualBhe.cgi"})
    if r.content[:4] == b"%PDF":
        return r.content
    html = _html(r)
    if "manejaAutenticacion" in html and "xml_values" not in html:
        raise SesionExpirada("La sesión del SII venció.")
    raise ErrorSII(f"El SII no entregó el PDF: {_error_sii(html) or 'sin detalle'}")
