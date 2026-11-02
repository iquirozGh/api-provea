"""RCV (Registro de Compras y Ventas): resumen por tipo de documento de un período.

Extractor puro: recibe una sesión, devuelve un dict. No guarda nada.
"""
import uuid

import httpx

from services.sii.sesion import (ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion,
                                 sesion_rechazada)

URL_RESUMEN = "https://www4.sii.cl/consdcvinternetui/services/data/facadeService/getResumen"
NS_RESUMEN = "cl.sii.sdi.lob.diii.consdcv.data.api.interfaces.FacadeService/getResumen"

# La API del RCV exige los encabezados completos de Chrome; con menos responde
# HTTP 500 "No match for accept header".
HEADERS_RCV = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www4.sii.cl/consdcvinternetui/",
    "Origin": "https://www4.sii.cl",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}

# respEstado.codRespuesta del SII
_OK = (0, None)
_SIN_DATOS = (3,)
_SIN_AUTORIZACION = (99,)

_CAMPOS = {                      # nombre SII -> nombre en nuestra respuesta
    "rsmnTipoDocInteger": "tipo_doc",
    "dcvNombreTipoDoc": "nombre",
    "rsmnTotDoc": "documentos",
    "rsmnMntExe": "exento",
    "rsmnMntNeto": "neto",
    "rsmnMntIVA": "iva",
    "rsmnMntIVANoRec": "iva_no_recuperable",
    "rsmnIVAUsoComun": "iva_uso_comun",
    "rsmnMntTotal": "total",
}
_MONTOS = ("exento", "neto", "iva", "iva_no_recuperable", "iva_uso_comun", "total")
_SUMABLES = ("documentos",) + _MONTOS

# Las notas de crédito vienen del SII como filas POSITIVAS, pero restan: en los
# totales se aplican con signo negativo (mismo criterio que ContaBach).
NOTAS_CREDITO = {60, 61, 112}


def _fila(item: dict) -> dict:
    fila = {nuestro: item.get(sii) for sii, nuestro in _CAMPOS.items()}
    for k in _SUMABLES:
        fila[k] = fila[k] or 0
    fila["signo"] = -1 if fila["tipo_doc"] in NOTAS_CREDITO else 1
    return fila


def _totales(filas: list[dict]) -> dict:
    tot = {"documentos": sum(f["documentos"] for f in filas)}
    for k in _MONTOS:
        tot[k] = sum(f[k] * f["signo"] for f in filas)
    return tot


def _operacion(s: SesionSII, rut: str, dv: str, periodo: str, operacion: str) -> list[dict]:
    payload = {
        "metaData": {"namespace": NS_RESUMEN, "conversationId": s.conversation_id,
                     "transactionId": str(uuid.uuid4()), "page": None},
        "data": {"rutEmisor": rut, "dvEmisor": dv, "ptributario": periodo,
                 "estadoContab": "REGISTRO", "operacion": operacion, "busquedaInicial": True},
    }
    try:
        r = s.client.post(URL_RESUMEN, json=payload, headers=HEADERS_RCV)
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        js = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"El RCV no respondió ({type(exc).__name__}).") from None

    est = js.get("respEstado") or {}
    cod = est.get("codRespuesta")
    if cod in _OK:
        return [_fila(i) for i in (js.get("data") or [])]
    if cod in _SIN_DATOS:
        return []
    if cod in _SIN_AUTORIZACION:
        raise SinAutorizacion(f"La clave no tiene permiso para consultar el RUT {rut}-{dv}.")
    raise ErrorSII(f"El RCV respondió código {cod}: {est.get('msgeRespuesta') or 'sin detalle'}")


def resumen(s: SesionSII, rut: str, dv: str, periodo: str) -> dict:
    """periodo = 'AAAAMM'. Ventas y compras: detalle tal como lo informa el SII
    (montos positivos + `signo`) y totales netos (notas de crédito restando)."""
    salida = {"rut": f"{rut}-{dv}", "periodo": periodo}
    for operacion, clave in (("VENTA", "ventas"), ("COMPRA", "compras")):
        filas = _operacion(s, rut, dv, periodo, operacion)
        salida[clave] = {
            "detalle": filas,
            "totales": _totales(filas),
        }
    return salida
