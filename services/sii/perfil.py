"""Perfil del contribuyente: la ficha que muestra "Mi SII".

Dos fuentes de misiir.sii.cl, con la misma sesión:
- Portada `siihome.cgi`: trae embebido `DatosCntrNow = {...}` (datos del contribuyente,
  domicilios y atributos: régimen, segmento, facturador, etc.).
- `CViewCarta.cgi` con `opc=112` (POST): actividades económicas con código, representantes
  legales, socios con su participación y documentos autorizados (timbrajes).

Rarezas observadas:
- La portada se declara ISO-8859-1, pero el JSON embebido viene en UTF-8.
- Sin sesión, opc=112 responde 200 `{"codigoResp": -2, "glosaRespuesta": "Error: Autenticacion"}`.
- Las listas vacías vienen como una fila con `codigoError = "1"` ("no posee …").
- Es la ficha del RUT de login: Mi SII no permite consultar otro RUT.
"""
import json
import re
from datetime import datetime

import httpx

from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion

URL_HOME = "https://misiir.sii.cl/cgi_misii/siihome.cgi"
URL_CARTA = "https://misiir.sii.cl/cgi_misii/CViewCarta.cgi"
HEADERS_AJAX = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": URL_HOME,
}


def _fecha(texto) -> str | None:
    """'2013-09-23 00:00:00.0' / '23-09-2013' -> '2013-09-23'."""
    if not texto:
        return None
    texto = str(texto).strip()
    for fmt, largo in (("%Y-%m-%d", 10), ("%d-%m-%Y", 10), ("%d/%m/%Y", 10)):
        try:
            return datetime.strptime(texto[:largo], fmt).date().isoformat()
        except ValueError:
            continue
    return texto


def _texto(v) -> str | None:
    """El SII rellena con espacios ('REGION METROPOLITANA     ')."""
    return str(v).strip() or None if v is not None else None


def _numero(v) -> float | int | None:
    if v in (None, ""):
        return None
    try:
        f = float(str(v).replace(",", "."))
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


def _filas(lista) -> list[dict]:
    """Descarta la fila de relleno que el SII pone cuando no hay datos."""
    return [x for x in (lista or []) if isinstance(x, dict) and str(x.get("codigoError", "0")) == "0"]


def _nombre(d: dict) -> str | None:
    if d.get("razonSocial"):
        return d["razonSocial"].strip()
    partes = [d.get("nombres"), d.get("apellidoPaterno"), d.get("apellidoMaterno")]
    return " ".join(p.strip() for p in partes if p) or None


def _vigente(d: dict) -> bool:
    return str(d.get("vigente") or "").upper() == "S" or (d.get("vigente") is None and not d.get("fechaTermino"))


def _portada(s: SesionSII) -> dict:
    try:
        r = s.client.get(URL_HOME, headers={"Accept": "text/html"})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise SIINoDisponible(f"Mi SII no respondió ({type(exc).__name__}).") from None
    m = re.search(rb"DatosCntrNow\s*=\s*(\{.*?\});\s*\n", r.content, re.S)
    if not m:
        raise SesionExpirada("Mi SII no entregó los datos del contribuyente (¿sesión vencida?).")
    try:
        return json.loads(m.group(1).decode("utf-8", "replace"))
    except ValueError:
        raise ErrorSII("Mi SII cambió el formato de los datos del contribuyente.") from None


def _ficha(s: SesionSII) -> dict:
    try:
        r = s.client.post(URL_CARTA, data={"opc": "112"}, headers=HEADERS_AJAX)
        r.raise_for_status()
        js = json.loads(r.content.decode("utf-8", "replace"))
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"La ficha de Mi SII no respondió ({type(exc).__name__}).") from None
    if js.get("codigoResp") == -2:
        raise SesionExpirada("Mi SII dio por vencida la sesión.")
    return js


def perfil(s: SesionSII, rut: str, dv: str) -> dict:
    """Solo para el RUT de login."""
    if rut != s.rut:
        raise SinAutorizacion("Mi SII solo entrega la ficha del RUT con que se inicia sesión.")
    portada = _portada(s)
    c = portada.get("contribuyente") or {}
    if str(c.get("rut") or "") != rut:
        raise SinAutorizacion(f"Mi SII entregó la ficha de otro RUT, no del {rut}-{dv}.")
    ficha = _ficha(s)

    actividades = [{
        "codigo": a.get("codigo"),
        "descripcion": a.get("descripcion"),
        "categoria": _numero(a.get("categoriaTributaria")),
        "afecta_iva": str(a.get("afectoIva") or "").upper() == "S",
        "desde": _fecha(a.get("fechaInicio")),
    } for a in _filas(ficha.get("actEcos"))]
    categorias = {a["categoria"] for a in actividades}
    atributos = [{
        "codigo": a.get("atrCodigo"),
        "descripcion": a.get("descAtrCodigo"),
        "valor": a.get("valor"),
        "desde": _fecha(a.get("fechaInicio")),
        "hasta": _fecha(a.get("fechaTermino")),
    } for a in (portada.get("atributos") or [])]
    regimen = next((a for a in atributos if not a["hasta"] and (a["descripcion"] or "").upper().startswith("REGIMEN")),
                   None)

    return {
        "rut": f"{rut}-{dv}",
        "nombre": _nombre(c),
        "razon_social": c.get("razonSocial"),
        "nombres": c.get("nombres"),
        "apellido_paterno": c.get("apellidoPaterno"),
        "apellido_materno": c.get("apellidoMaterno"),
        "persona_empresa": c.get("personaEmpresa"),
        "tipo": {"codigo": c.get("tipoContribuyenteCodigo"), "descripcion": c.get("tipoContribuyenteDescripcion")},
        "subtipo": {"codigo": c.get("subtipoContribuyenteCodigo"),
                    "descripcion": c.get("subtipoContribuyenteDescrip")},
        "fecha_inicio_actividades": _fecha(c.get("fechaInicioActividades")),
        "fecha_termino_giro": _fecha(c.get("fechaTerminoGiro")),
        "fecha_constitucion": _fecha(c.get("fechaConstitucion")),
        "email": c.get("eMail"),
        "telefono_movil": c.get("telefonoMovil"),
        "glosa_actividad": c.get("glosaActividad"),
        "categoria_tributaria": ("primera_y_segunda" if {1, 2} <= categorias else
                                 "primera" if 1 in categorias else "segunda" if 2 in categorias else None),
        "regimen": {"codigo": regimen["codigo"], "descripcion": regimen["descripcion"], "desde": regimen["desde"]}
        if regimen else None,
        "segmento": {"codigo": c.get("segmentoCodigo"), "descripcion": c.get("segmentoDescripcion")},
        "unidad_sii": {"codigo": c.get("unidadOperativaCodigo"), "descripcion": c.get("unidadOperativaDescripcion"),
                       "direccion": c.get("unidadOperativaDireccion")},
        "capital_enterado": _numero(c.get("capitalEnterado")),
        "capital_por_enterar": _numero(c.get("capitalPorEnterar")),
        "direcciones": [{
            "tipo": _texto(d.get("tipoDomicilioDescripcion")),
            "calle": _texto(d.get("calle")),
            "numero": _texto(d.get("numero")),
            "bloque": _texto(d.get("bloque")),
            "departamento": _texto(d.get("departamento")),
            "villa_poblacion": _texto(d.get("villaPoblacion")),
            "ciudad": _texto(d.get("ciudad")),
            "comuna": _texto(d.get("comunaDescripcion")),
            "comuna_codigo": _texto(d.get("comunaCodigo")),
            "region": _texto(d.get("regionDescripcion")),
            "region_codigo": _texto(d.get("regionCodigo")),
            "tipo_propiedad": _texto(d.get("tipoPropiedadDescripcion")),
        } for d in _filas(portada.get("direcciones"))],
        "actividades": actividades,
        "atributos": atributos,
        "representantes": [{
            "rut": f"{r['rut']}-{r.get('dv')}" if r.get("rut") else None,
            "nombre": _nombre(r),
            "desde": _fecha(r.get("fechaInicio")),
            "hasta": _fecha(r.get("fechaTermino")),
            "vigente": _vigente(r),
        } for r in _filas(ficha.get("representantes"))],
        "socios": [{
            "rut": f"{x['rut']}-{x.get('dv')}" if x.get("rut") else None,
            "nombre": _nombre(x),
            "desde": _fecha(x.get("fechaIncorporacion")),
            "hasta": _fecha(x.get("fechaFinParticipacion")),
            "aporte_enterado": _numero(x.get("aporteEnterado")),
            "aporte_por_enterar": _numero(x.get("aportePorEnterar")),
            "participacion_capital": _numero(x.get("participacionCapital")),
            "participacion_utilidades": _numero(x.get("participacionUtilidades")),
            "vigente": _vigente(x),
        } for x in _filas(ficha.get("socios"))],
        "documentos_autorizados": [{
            "tipo_doc": _numero(t.get("codigo")),
            "descripcion": t.get("descripcion"),
            "folio_desde": _numero(t.get("numeroInicial")),
            "folio_hasta": _numero(t.get("numeroFinal")),
            "fecha": _fecha(t.get("fechaLegalizacion")),
        } for t in _filas(ficha.get("timbrajes"))],
    }
