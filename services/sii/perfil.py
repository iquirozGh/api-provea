"""Perfil del contribuyente: la ficha que muestra "Mi SII".

Dos fuentes de misiir.sii.cl, con la misma sesión:
- Portada `siihome.cgi`: trae embebido `DatosCntrNow = {...}` (datos del contribuyente,
  domicilios y atributos: régimen, segmento, facturador, etc.).
- `CViewCarta.cgi` con `opc=112` (POST): actividades económicas con código, representantes
  legales, socios con su participación y documentos autorizados (timbrajes).
- Historial, también por `CViewCarta.cgi`: `opc=21` actividades terminadas, `opc=20` domicilios
  eliminados, `opc=31` sociedades donde participa y `opc=115` trámites ante el SII.

Rarezas observadas:
- La portada se declara ISO-8859-1, pero el JSON embebido viene en UTF-8.
- Sin sesión, opc=112 responde 200 `{"codigoResp": -2, "glosaRespuesta": "Error: Autenticacion"}`.
- Las listas vacías vienen como una fila con `codigoError = "1"` ("no posee …").
- Es la ficha del RUT de login: Mi SII no permite consultar otro RUT.
"""
from services.sii import misii
from services.sii.misii import fecha as _fecha
from services.sii.sesion import SesionSII, SinAutorizacion

# Motivo de término de una actividad (tipoTermino). "Z" = el SII cambió su tabla de códigos
# (CIIU4.CL, 01-11-2018) y dio por terminados los códigos antiguos.
MOTIVOS_TERMINO = {"T": "término", "Z": "reclasificación de códigos SII (2018)"}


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


def _historial(s: SesionSII) -> dict:
    giros = misii.carta(s, "year=&opc=21&VIEW=1").get("listHistoricoGiros") or []
    dirs = misii.carta(s, "year=&opc=20&VIEW=1").get("direccionesHistoricas") or []
    return {
        "actividades_terminadas": [{
            "codigo": g.get("tacnCodigo"),
            "descripcion": g.get("tacnDesc"),
            "categoria": _numero(g.get("categoriaTributaria")),
            "afecta_iva": str(g.get("afectaIva") or "").upper() == "S",
            "desde": _fecha(g.get("fechaInicio")),
            "hasta": _fecha(g.get("fechaTermino")),
            "tipo_termino": g.get("tipoTermino"),
            "motivo": MOTIVOS_TERMINO.get(g.get("tipoTermino")),
        } for g in giros],
        "domicilios_eliminados": [{
            "tipo": _texto(d.get("descripcion")),
            "direccion": _texto(d.get("dir")),
            "comuna": _texto(d.get("cmna")),
            "fecha": _fecha(d.get("histfechaevento")),
            "evento": d.get("evento"),
        } for d in dirs],
    }


def _participaciones(s: SesionSII) -> list[dict]:
    return [{
        "rut": f"{x['rutSociedad']}-{x.get('dvSociedad')}" if x.get("rutSociedad") else None,
        "nombre": _nombre(x),
        "desde": _fecha(x.get("fechaIncorpacion")),
        "hasta": _fecha(x.get("fechaFinParticipacion")),
        "participacion_capital": _numero(x.get("participacionCapital")),
        "participacion_utilidades": _numero(x.get("participacionUtilidades")),
    } for x in misii.carta(s, "year=&opc=31&VIEW=1").get("listParticipSocio") or []]


def _tramites(s: SesionSII) -> list[dict]:
    js = misii.carta(s, "opc=115&VIEW=1")
    salida = []
    for vigente, lista in ((True, js.get("vigentes")), (False, js.get("noVigentes"))):
        for x in lista or []:
            salida.append({
                "folio": x.get("triacFolio"),
                "tipo": x.get("tiposTramite"),
                "estado": x.get("estadoTramite"),
                "vigente": vigente,
                "fecha": _fecha(x.get("triacFechaCreacion")),
                "fecha_estado": _fecha(x.get("triacFechaCambioEst")),
                "comentario": _texto(x.get("comentario")),
            })
    return sorted(salida, key=lambda x: x["fecha"] or "", reverse=True)


def perfil(s: SesionSII, rut: str, dv: str) -> dict:
    """Solo para el RUT de login."""
    if rut != s.rut:
        raise SinAutorizacion("Mi SII solo entrega la ficha del RUT con que se inicia sesión.")
    portada = misii.portada(s)
    c = portada.get("contribuyente") or {}
    if str(c.get("rut") or "") != rut:
        raise SinAutorizacion(f"Mi SII entregó la ficha de otro RUT, no del {rut}-{dv}.")
    ficha = misii.carta(s, "opc=112")

    actividades = [{
        "codigo": a.get("codigo"),
        "descripcion": a.get("descripcion"),
        "categoria": _numero(a.get("categoriaTributaria")),
        "afecta_iva": str(a.get("afectoIva") or "").upper() == "S",
        "desde": _fecha(a.get("fechaInicio")),
    } for a in misii.actividades(ficha)]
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
        "participaciones": _participaciones(s),
        "historial": _historial(s),
        "tramites": _tramites(s),
    }
