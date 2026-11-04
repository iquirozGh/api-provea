"""Boletas de honorarios electrónicas (BHE) del mes: emitidas o recibidas.

Fuente: informe mensual de loa.sii.cl (HTML con los datos en un arreglo JS
`arr_informe_mensual['campo_N']`), paginado de a 100. Extractor puro.
"""
import re
from datetime import datetime

import httpx

from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion

URLS = {
    "emitidas": "https://loa.sii.cl/cgi_IMT/TMBCOC_InformeMensualBhe.cgi",
    "recibidas": "https://loa.sii.cl/cgi_IMT/TMBCOC_InformeMensualBheRec.cgi",
}
# La contraparte: en emitidas, a quién se le emitió; en recibidas, quién la emitió.
_CONTRAPARTE = {
    "emitidas": ("rutreceptor", "dvreceptor", "nombrereceptor"),
    "recibidas": ("rutemisor", "dvemisor", "nombre_emisor"),
}
HEADERS_HTML = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}
POR_PAGINA = 100
MAX_PAGINAS = 50


def _entero(s: str | None) -> int:
    limpio = re.sub(r"[^\d-]", "", s or "")
    return int(limpio) if limpio not in ("", "-") else 0


def _fecha_iso(s: str | None) -> str | None:
    if not s:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return s


def _valor(html: str, campo: str, i: int) -> str | None:
    """arr_informe_mensual['campo_i'] = "x"  (también envuelto en formatMiles(...))."""
    m = re.search(r"arr_informe_mensual\['" + re.escape(campo) + "_" + str(i)
                  + r"'\]\s*=\s*(?:formatMiles\()?\"([^\"]*)\"", html)
    return m.group(1).strip() if m else None


def _resumen_pagina(html: str, campo: str) -> str | None:
    m = re.search(r"xml_values\['" + campo + r"'\]\s*=\s*\"([^\"]*)\"", html)
    return m.group(1).strip() if m else None


def _boletas(html: str, tipo: str) -> list[dict]:
    rut_c, dv_c, nombre_c = _CONTRAPARTE[tipo]
    nums = {int(x) for x in re.findall(r"arr_informe_mensual\['nroboleta_(\d+)'\]", html)}
    salida = []
    for i in sorted(nums):
        v = lambda campo: _valor(html, campo, i)  # noqa: E731
        estado = v("estado") or ""
        # Trampa del SII: una boleta anulada puede venir con estado 'S' y la
        # anulación marcada SOLO en 'fechaanulacion'.
        anulada = estado.upper().startswith("A") or bool((v("fechaanulacion") or "").strip())
        retencion = _entero(v("retencion_receptor"))
        propia = _entero(v("retencion_emisor")) if tipo == "emitidas" else 0      # la paga el emisor en su F29
        retencion = propia or retencion
        rut = v(rut_c)
        salida.append({
            "folio": _entero(v("nroboleta")),
            "fecha": _fecha_iso(v("fecha_boleta")),
            "contraparte_rut": f"{rut}-{v(dv_c)}" if rut else None,
            "contraparte_nombre": v(nombre_c),
            "bruto": _entero(v("totalhonorarios")),
            "retencion": retencion,
            "retencion_emisor": propia,
            "liquido": _entero(v("honorariosliquidos")),
            "estado": estado,
            "anulada": anulada,
            "fecha_anulacion": _fecha_iso(v("fechaanulacion")),
            "sociedad_profesional": (v("es_soc_profesional") or "").upper() == "S",
        })
    return salida


def _pagina(s: SesionSII, tipo: str, rut: str, dv: str, periodo: str, pagina: int) -> str:
    params = {"cbanoinformemensual": periodo[:4], "cbmesinformemensual": periodo[4:],
              "dv_arrastre": dv, "pagina_solicitada": pagina, "rut_arrastre": rut}
    try:
        r = s.client.get(URLS[tipo], params=params, headers=HEADERS_HTML, follow_redirects=False)
    except httpx.HTTPError as exc:
        raise SIINoDisponible(f"El informe de honorarios no respondió ({type(exc).__name__}).") from None
    if r.status_code in (301, 302, 303):
        raise SesionExpirada("El SII pidió volver a iniciar sesión en honorarios.")
    if r.status_code != 200:
        raise SIINoDisponible(f"El informe de honorarios respondió HTTP {r.status_code}.")
    r.encoding = "iso-8859-1"
    html = r.text
    if _resumen_pagina(html, "rut_arrastre") is None:
        # Sin el encabezado del informe: el SII no lo entregó. Si se consultaba otro
        # RUT, es la respuesta que da cuando la clave no tiene permiso (código I082).
        codigo = re.search(r"c[oó]digo\s*:\s*([A-Z]\d+)", html)
        if rut != s.rut:
            raise SinAutorizacion(f"La clave no tiene permiso para consultar el RUT {rut}-{dv}.")
        raise ErrorSII("El SII no entregó el informe de honorarios"
                       + (f" (código {codigo.group(1)})." if codigo else "."))
    return html


def informe(s: SesionSII, tipo: str, rut: str, dv: str, periodo: str) -> dict:
    """tipo = 'emitidas' | 'recibidas'; periodo = 'AAAAMM'. Totales sin anuladas."""
    boletas: dict[int, dict] = {}
    for pagina in range(MAX_PAGINAS):
        html = _pagina(s, tipo, rut, dv, periodo, pagina)
        nuevas = _boletas(html, tipo)
        for b in nuevas:
            boletas.setdefault(b["folio"], b)          # sin duplicar entre páginas
        if len(nuevas) < POR_PAGINA:
            break
    lista = sorted(boletas.values(), key=lambda b: b["folio"])
    vigentes = [b for b in lista if not b["anulada"]]
    return {
        "rut": f"{rut}-{dv}",
        "periodo": periodo,
        "tipo": tipo,
        "boletas": lista,
        "totales": {
            "vigentes": len(vigentes),
            "anuladas": len(lista) - len(vigentes),
            "bruto": sum(b["bruto"] for b in vigentes),
            "retencion": sum(b["retencion"] for b in vigentes),
            "retencion_emisor": sum(b["retencion_emisor"] for b in vigentes),
            "liquido": sum(b["liquido"] for b in vigentes),
        },
    }
