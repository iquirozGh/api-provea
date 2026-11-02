"""Ventas diarias: boletas y comprobantes de pago electrónico del mes, día por día.

Fuente: API de "complementos" del RCV (www4.sii.cl/complementoscvui), con la misma
sesión. Una llamada por tipo de documento (fijos). Extractor puro.
"""
import uuid

import httpx

from services.sii.honorarios import _entero
from services.sii.rcv import HEADERS_RCV
from services.sii.sesion import (ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion,
                                 sesion_rechazada)

URL = ("https://www4.sii.cl/complementoscvui/services/data/"
       "facadeServiceBoletasDiarias/obtieneListaBoletasMes")
NS = ("cl.sii.sdi.lob.diii.dcv.data.impl.boletasdiarias."
      "FacadeSettingApplicationService/obtieneListaBoletasMes")
HEADERS = dict(HEADERS_RCV, Referer="https://www4.sii.cl/complementoscvui/")

TIPOS = {
    35: "Boleta",
    38: "Boleta exenta",
    39: "Boleta electrónica",
    41: "Boleta exenta electrónica",
    48: "Comprobante de pago electrónico",
}
_MONTOS = ("documentos", "exento", "neto", "iva", "iva_terceros", "op_exentas", "total")


def _dia(b: dict, periodo: str) -> dict:
    dia = int(b.get("dia") or 0)
    return {
        "dia": dia,
        "fecha": f"{periodo[:4]}-{periodo[4:]}-{dia:02d}" if dia else None,
        "documentos": _entero(b.get("totalDocumentos")),
        "exento": _entero(b.get("montoExento")),
        "neto": _entero(b.get("montoNeto")),
        "iva": _entero(b.get("montoIva")),
        "iva_terceros": _entero(b.get("iva3ros")),
        "op_exentas": _entero(b.get("opExentas")),
        "total": _entero(b.get("montoTotal")),
    }


def _tipo(s: SesionSII, rut: str, dv: str, periodo: str, tipo: int) -> list[dict]:
    payload = {
        "metaData": {"namespace": NS, "conversationId": s.conversation_id,
                     "transactionId": str(uuid.uuid4()), "page": {"pageSize": 1, "pageIndex": 1}},
        "data": {"rut": rut, "dv": dv, "periodo": periodo, "tipoDocumento": str(tipo)},
    }
    try:
        r = s.client.post(URL, json=payload, headers=HEADERS)
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        js = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"Ventas diarias no respondió ({type(exc).__name__}).") from None

    errores = (js.get("metaData") or {}).get("errors") or []
    if errores:
        texto = " ".join(str(e.get("descripcion") or "") for e in errores)
        if "no esta autorizado" in texto.lower():
            raise SinAutorizacion(f"La clave no tiene permiso para consultar el RUT {rut}-{dv}.")
        raise ErrorSII(f"Ventas diarias respondió: {texto or 'error sin detalle'}")
    dias = {}
    for b in (js.get("data") or {}).get("boletas") or []:
        d = _dia(b, periodo)
        dias.setdefault(d["dia"], d)
    return sorted(dias.values(), key=lambda d: d["dia"])


def _sumar(filas: list[dict]) -> dict:
    return {k: sum(f[k] for f in filas) for k in _MONTOS}


def boletas(s: SesionSII, rut: str, dv: str, periodo: str) -> dict:
    """periodo = 'AAAAMM'. Solo los tipos con movimiento; totales por tipo y del mes."""
    tipos = []
    for tipo, nombre in TIPOS.items():
        dias = _tipo(s, rut, dv, periodo, tipo)
        if dias:
            tipos.append({"tipo_doc": tipo, "nombre": nombre, "dias": dias, "totales": _sumar(dias)})
    return {
        "rut": f"{rut}-{dv}",
        "periodo": periodo,
        "tipos": tipos,
        "totales": _sumar([t["totales"] for t in tipos]),
    }
