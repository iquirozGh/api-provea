"""F29 declarado: la declaración completa (todos los códigos y el formulario completo) y su PDF oficial.

Mismo origen que la pantalla «Consulta de declaraciones» del SII (rfiInternet/consulta):
  · folio y código interno (codInt = efrmCodigo) de la declaración vigente: API JSON del estado del F29 (f29.estado).
  · declaración completa: GWT `FormularioFacade.findDeclaracionesByFolio(Long folio, Integer 29)` → FormularioInterno
    con `declaracionCnEstado.declXmldata` (XML: <Codigos><Codigo>…<Valor>…, todos los códigos declarados, incluso los
    internos 8xxx/9xxx) y `declaracionHtml` (el «Formulario Completo» que muestra el SII, las 151 líneas).
  · PDF: GET `rfiInternet/formCompacto?folio=&rut=&form=029&codInt=` → «Formulario Compacto» con el timbre
    «Recibida y pagada por internet». Sin codInt el SII responde una página de error.
Solo lectura y solo para el RUT de login.
"""
import html
import re

import httpx

from services.sii import f29, integral
from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion, sesion_rechazada

PDF_URL = "https://www4.sii.cl/rfiInternet/formCompacto"


class SinDeclaracion(ErrorSII):
    """El período no tiene un F29 declarado (o no el folio pedido): no es una falla del SII (404)."""
    codigo = "sii_sin_declaracion"


def _vigente(s: SesionSII, rut: str, dv: str, periodo: str, folio: int | None, sin_estado: bool = False) -> dict:
    """Declaración a usar. Con folio y `sin_estado`, no se consulta el estado del F29 (el SII lo limita por volumen:
    429 visto el 13-nov); el resto sale de la declaración completa (GWT, otro servicio)."""
    if folio and sin_estado:
        return {"folio": int(folio)}
    est = f29.estado(s, rut, dv, periodo)
    decl = est["historial"] if folio else [est["vigente"]] if est["vigente"] else []
    d = next((x for x in decl if x and (not folio or str(x.get("folio")) == str(folio))), None)
    if not d or not d.get("folio"):
        raise SinDeclaracion(f"El SII no muestra un F29 declarado para {periodo}" + (f" con folio {folio}." if folio else "."))
    return d


def _valor(v: str):
    t = (v or "").strip()
    if re.fullmatch(r"-?\d+", t) and not (len(t) > 1 and t.startswith("0")):
        return int(t)
    if re.fullmatch(r"-?\d+\.\d+", t):
        return float(t)
    return html.unescape(t)


def _codigos(xml: str | None) -> list[dict]:
    salida = []
    for bloque in re.findall(r"<Codigos\b[^>]*>(.*?)</Codigos>", xml or "", re.S):
        c = re.search(r"<Codigo>([^<]*)</Codigo>", bloque)
        v = re.search(r"<Valor>([^<]*)</Valor>", bloque)
        if c:
            cod = c.group(1).strip()
            salida.append({"codigo": int(cod) if cod.isdigit() else cod, "valor": _valor(v.group(1) if v else "")})
    return salida


def declaracion(s: SesionSII, rut: str, dv: str, periodo: str, folio: int | None = None, con_html: bool = False) -> dict:
    """Declaración vigente del período (o la del folio pedido): todos los códigos declarados y, si se pide, el HTML
    del formulario completo."""
    if rut != s.rut:
        raise SinAutorizacion("La consulta de declaraciones solo entrega las del RUT con que se inicia sesión.")
    d = _vigente(s, rut, dv, periodo, folio, sin_estado=True)
    r = integral._llamar(s, integral.BASE_GIROS, "rfi", "formularioFacade", integral.FACADE, "findDeclaracionesByFolio",
                         [("long", int(d["folio"])), ("int", 29)])
    forms = [x for x in (r or []) if isinstance(x, dict) and str(x.get("efrmFolio")) == str(d["folio"])]
    if not forms:
        raise SinDeclaracion(f"El SII no muestra una declaración con folio {d['folio']} para {periodo}.")
    fi = forms[0]
    if str(fi.get("efrmRut")) != rut:
        raise SinAutorizacion("El SII entregó una declaración de otro RUT.")
    dce = fi.get("declaracionCnEstado") or {}
    salida = {
        "rut": f"{rut}-{dv}",
        "periodo": str(fi.get("efrmPeriodo") or periodo),
        "folio": fi.get("efrmFolio"),
        "cod_int": fi.get("efrmCodigo"),
        "estado": (fi.get("etfrDescWebFisc") or d.get("estado") or "").strip() or None,
        "tipo_ingreso": (fi.get("descIngreso") or "").strip() or None,
        "fecha_presentacion": _fecha_hora(fi.get("efrmFechaStr"), fi.get("efrmHoraStr")),
        "fecha_envio_tgr": _fecha_hora(fi.get("efrmFechaEnvioTgrStr"), fi.get("efrmHoraEnvioTgrStr")),
        "codigos": _codigos(dce.get("declXmldata")),
    }
    salida["monto"] = d.get("monto") if d.get("monto") is not None else next(
        (c["valor"] for c in salida["codigos"] if c["codigo"] == 91 and isinstance(c["valor"], (int, float))), None)
    if con_html:
        salida["html"] = dce.get("declaracionHtml")
    return salida


def _fecha_hora(f: str | None, h: str | None) -> str | None:
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", (f or "").strip())
    if not m:
        return None
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" + (f" {h.strip()}" if h and h.strip() else "")


def pdf(s: SesionSII, rut: str, dv: str, periodo: str, folio: int | None = None) -> bytes:
    """PDF oficial («Formulario Compacto») de la declaración vigente del período (o la del folio)."""
    if rut != s.rut:
        raise SinAutorizacion("La consulta de declaraciones solo entrega las del RUT con que se inicia sesión.")
    d = _vigente(s, rut, dv, periodo, folio)
    cod_int = d.get("codigo")
    if not cod_int:                                       # respaldo: el codInt desde la declaración completa
        cod_int = declaracion(s, rut, dv, periodo, d["folio"])["cod_int"]
    try:
        r = s.client.get(PDF_URL, params={"folio": d["folio"], "rut": rut, "form": "029", "codInt": cod_int})
    except httpx.HTTPError as exc:
        raise SIINoDisponible(f"El SII no entregó el PDF ({type(exc).__name__}).") from None
    if sesion_rechazada(r):
        raise SesionExpirada("La sesión del SII venció.")
    if not r.content.startswith(b"%PDF"):
        raise SIINoDisponible("El SII no entregó el PDF de la declaración.")
    return r.content
