"""F29: estado de la declaración de un período y la propuesta de códigos del SII.

Extractor puro: recibe una sesión, devuelve un dict. No guarda nada.
"""
import uuid
from datetime import datetime

import httpx

from services.sii.honorarios import _entero
from services.sii.sesion import (ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion,
                                 sesion_rechazada)

URL_ESTADO = ("https://www4.sii.cl/propuestaf29ui/services/data/"
              "facadeAdapterService/getDeclaracionConEstados")
NS_ESTADO = ("cl.sii.sdi.lob.iva.propuestaf29.data.api.interfaces."
             "FacadeAdapterService/getDeclaracionConEstados")
URL_PROPUESTA = ("https://www4.sii.cl/propuestaf29ui/services/data/"
                 "facadeAdapterService/getDeclaracionConCondicionesYTipoPropuesta")
NS_PROPUESTA = ("cl.sii.sdi.lob.iva.propuestaf29.data.api.interfaces."
                "FacadeAdapterService/getDeclaracionConCondicionesYTipoPropuesta")
HEADERS_F29 = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://www4.sii.cl",
    "Referer": "https://www4.sii.cl/propuestaf29ui/",
}


def _fecha_iso(texto: str | None) -> str | None:
    """'12/10/2026 10:50:36' -> '2026-10-12T10:50:36'."""
    if not texto:
        return None
    try:
        return datetime.strptime(texto, "%d/%m/%Y %H:%M:%S").isoformat()
    except ValueError:
        return texto


def _declaracion(item: dict) -> dict:
    return {
        "folio": item.get("folio"),
        "estado": item.get("estado"),
        "monto": int(item.get("monto") or 0),
        "fecha": _fecha_iso(item.get("declFechaCreacion")),
        "estado_id": item.get("estadoDeclaracionId"),
        "codigo": item.get("codigo"),
        "tipo_ingreso": item.get("tingcodingreso"),
    }


def _consultar(s: SesionSII, url: str, payload: dict, rut: str, dv: str) -> dict:
    """POST a una API del F29; devuelve `data` o lanza el error que corresponda."""
    try:
        r = s.client.post(url, json=payload, headers=HEADERS_F29)
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        js = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"El F29 no respondió ({type(exc).__name__}).") from None

    errores = (js.get("metaData") or {}).get("errors") or []
    if errores:
        texto = " ".join(str(e.get("descripcion") or "") for e in errores)
        if "no esta autorizado" in texto.lower():
            raise SinAutorizacion(f"La clave no tiene permiso para consultar el RUT {rut}-{dv}.")
        raise ErrorSII(f"El F29 respondió: {texto or 'error sin detalle'}")
    return js.get("data")


def estado(s: SesionSII, rut: str, dv: str, periodo: str) -> dict:
    """periodo = 'AAAAMM'. `vigente` es la declaración que rige (None si no declaró);
    `historial` trae todas las que informa el SII (rectificatorias, anuladas…)."""
    payload = {
        "metaData": {"namespace": NS_ESTADO, "conversationId": s.conversation_id,
                     "transactionId": str(uuid.uuid4())},
        # Esta API acepta mes y año como números (a diferencia de la propuesta F29).
        "data": {"rut": rut, "dv": dv, "formId": "2",
                 "mes": int(periodo[4:]), "anno": int(periodo[:4])},
    }
    historial = [_declaracion(i) for i in (_consultar(s, URL_ESTADO, payload, rut, dv) or [])]
    # La que rige: Vigente primero; si no hay, la más reciente (mismo criterio que ContaBach).
    ordenadas = sorted(historial, key=lambda d: (d["estado"] == "Vigente", d["fecha"] or ""), reverse=True)
    return {
        "rut": f"{rut}-{dv}",
        "periodo": periodo,
        "declarado": bool(historial),
        "vigente": ordenadas[0] if ordenadas else None,
        "historial": historial,
    }


def propuesta(s: SesionSII, rut: str, dv: str, periodo: str) -> dict:
    """periodo = 'AAAAMM'. Códigos que el SII propone para el F29 del período, con su valor."""
    payload = {
        "metaData": {"namespace": NS_PROPUESTA, "conversationId": s.conversation_id,
                     "transactionId": str(uuid.uuid4())},
        # Trampa del SII: aquí mes y año van como STRING y el mes con cero ("09"). Con
        # números responde 200 con la propuesta vacía, sin error.
        "data": {"rutContribuyente": rut, "dv": dv, "formCodigo": "2",
                 "mes": periodo[4:], "anno": periodo[:4]},
    }
    data = _consultar(s, URL_PROPUESTA, payload, rut, dv) or {}
    codigos = [{"codigo": int(c["codigo"]), "valor": _entero(c.get("valor"))}
               for c in (data.get("listCodPropuestos") or []) if str(c.get("codigo") or "").isdigit()]
    return {
        "rut": f"{rut}-{dv}",
        "periodo": periodo,
        "hay_propuesta": bool(codigos),
        "tipo_propuesta": data.get("tipopropuesta"),
        "codigos": sorted(codigos, key=lambda c: c["codigo"]),
    }
