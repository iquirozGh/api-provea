"""RCV (Registro de Compras y Ventas): resumen por tipo de documento y detalle por documento.

Extractor puro: recibe una sesión, devuelve un dict. No guarda nada.
"""
import uuid
from datetime import datetime

import httpx

from services.sii.sesion import (ConsultaDiferida, ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion,
                                 sesion_rechazada)

_BASE = "https://www4.sii.cl/consdcvinternetui/services/data/facadeService"
_NS = "cl.sii.sdi.lob.diii.consdcv.data.api.interfaces.FacadeService"
URL_RESUMEN = f"{_BASE}/getResumen"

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


def _consultar(s: SesionSII, metodo: str, data: dict, rut: str, dv: str) -> list:
    """POST a una API del RCV; devuelve la lista `data` o lanza el error que corresponda."""
    payload = {
        "metaData": {"namespace": f"{_NS}/{metodo}", "conversationId": s.conversation_id,
                     "transactionId": str(uuid.uuid4()), "page": None},
        "data": data,
    }
    try:
        r = s.client.post(f"{_BASE}/{metodo}", json=payload, headers=HEADERS_RCV)
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        js = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"El RCV no respondió ({type(exc).__name__}).") from None

    est = js.get("respEstado") or {}
    cod = est.get("codRespuesta")
    if cod in _OK:
        return js.get("data") or []
    if cod in _SIN_DATOS:
        return []
    if cod in _SIN_AUTORIZACION:
        # El 99 sirve para dos cosas: sin permiso, o "debe ser de forma diferida" (el
        # detalle de un período con demasiados documentos no se entrega en línea).
        if "diferida" in (est.get("msgeRespuesta") or "").lower():
            raise ConsultaDiferida("El SII exige descarga diferida para este detalle (demasiados documentos).")
        raise SinAutorizacion(f"La clave no tiene permiso para consultar el RUT {rut}-{dv}.")
    raise ErrorSII(f"El RCV respondió código {cod}: {est.get('msgeRespuesta') or 'sin detalle'}")


def _operacion(s: SesionSII, rut: str, dv: str, periodo: str, operacion: str, estado: str = "REGISTRO") -> list[dict]:
    datos = _consultar(s, "getResumen", {"rutEmisor": rut, "dvEmisor": dv, "ptributario": periodo,
                                         "estadoContab": estado, "operacion": operacion,
                                         "busquedaInicial": True}, rut, dv)
    return [_fila(i) for i in datos]


def resumen(s: SesionSII, rut: str, dv: str, periodo: str) -> dict:
    """periodo = 'AAAAMM'. Ventas y compras: detalle tal como lo informa el SII
    (montos positivos + `signo`) y totales netos (notas de crédito restando).
    `compras_pendientes`: compras recibidas aún sin aceptar (pestaña «Pendientes» del RCV; no están en el registro
    ni en la propuesta del F29). None si el SII no la entregó: nunca hace fallar el resumen."""
    salida = {"rut": f"{rut}-{dv}", "periodo": periodo}
    for operacion, clave in (("VENTA", "ventas"), ("COMPRA", "compras")):
        filas = _operacion(s, rut, dv, periodo, operacion)
        salida[clave] = {
            "detalle": filas,
            "totales": _totales(filas),
        }
    try:
        filas = _operacion(s, rut, dv, periodo, "COMPRA", "PENDIENTE")
        salida["compras_pendientes"] = {"detalle": filas, "totales": _totales(filas)}
    except SesionExpirada:
        raise
    except ErrorSII:
        salida["compras_pendientes"] = None
    return salida


# ── Detalle ──────────────────────────────────────────────────────────
# Tipos que el RCV informa solo como totales (boletas, etc.): no tienen detalle por
# documento (las boletas por día están en ventas_diarias).
TIPOS_SOLO_RESUMEN = {35, 38, 39, 41, 48, 105, 139, 141, 906, 919, 920, 922, 924}
_DETALLE = {   # operación -> (método, parámetros propios del SII)
    "COMPRA": ("getDetalleCompra", {"operacion": "COMPRA", "estadoContab": "REGISTRO",
                                    "accionRecaptcha": "RCV_DETC"}),
    "VENTA": ("getDetalleVenta", {"operacion": "", "estadoContab": "", "accionRecaptcha": "RCV_DETV"}),
}
_MONTOS_DETALLE = ("exento", "neto", "iva", "otros_impuestos_total", "total")


def _fecha(texto: str | None) -> str | None:
    """'31/10/2026' -> '2026-10-31'; '30/10/2026 22:00:23' -> '2026-10-30T22:00:23'."""
    if not texto:
        return None
    for fmt, largo in (("%d/%m/%Y %H:%M:%S", 19), ("%d/%m/%Y", 10)):
        try:
            d = datetime.strptime(texto[:largo], fmt)
            return d.isoformat() if largo == 19 else d.date().isoformat()
        except ValueError:
            continue
    return texto


def _documento(d: dict, tipo: int) -> dict:
    rut = d.get("detRutDoc")
    tipo = d.get("detTipoDoc") or tipo
    return {
        "tipo_doc": tipo,
        "folio": d.get("detNroDoc"),
        "contraparte_rut": f"{rut}-{d.get('detDvDoc')}" if rut is not None else None,
        "contraparte_nombre": d.get("detRznSoc"),
        "fecha": _fecha(d.get("detFchDoc")),
        "fecha_recepcion": _fecha(d.get("detFecRecepcion")),
        "exento": d.get("detMntExe") or 0,
        "neto": d.get("detMntNeto") or 0,
        "iva": d.get("detMntIVA") or 0,
        "iva_no_recuperable": d.get("detMntIVANoRec") or 0,
        "iva_uso_comun": d.get("detIVAUsoComun") or 0,
        "monto_activo_fijo": d.get("detMntActFijo") or 0,
        "monto_sin_credito": d.get("detMntSinCredito") or 0,
        "iva_propio": d.get("detIVAPropio") or 0,
        "iva_terceros": d.get("detIVATerceros") or 0,
        "otros_impuestos_total": d.get("totalDtoiMontoImp") or 0,
        "total": d.get("detMntTotal") or 0,
        "signo": -1 if tipo in NOTAS_CREDITO else 1,
        "tipo_transaccion": d.get("descTipoTransaccion"),
        "evento_receptor": d.get("detEventoReceptorLeyenda") or d.get("detEventoReceptor"),
        "referencia": ({"tipo_doc": d.get("detTipoDocRef"), "folio": d.get("detFolioDocRef")}
                       if d.get("detFolioDocRef") else None),
        "anulado": bool(d.get("detAnulado")),
        "otros_impuestos": [],
        "id_sii": d.get("detCodigo"),
    }


ESTADOS_COMPRA = ("REGISTRO", "PENDIENTE", "NO_INCLUIR", "RECLAMADO")


def detalle(s: SesionSII, rut: str, dv: str, periodo: str, operacion: str, tipos: list[int] | None = None,
            estados: list[str] | None = None, desglose: bool = True) -> dict:
    """operacion = 'COMPRA' | 'VENTA'. Documento por documento, solo de los tipos con movimiento según el resumen
    de cada estado. `tipos`: solo esos. `estados` (solo compras; por defecto REGISTRO): cada documento lleva su
    `estado`; un estado que el SII no entrega queda en `errores` sin cortar los demás. `desglose`: pedir el detalle de
    otros impuestos documento por documento (una consulta más por documento que los tenga)."""
    metodo, propios = _DETALLE[operacion]
    if operacion != "COMPRA":
        estados = ["REGISTRO"]
    documentos, solo_resumen, errores = [], [], {}
    for estado in estados or ["REGISTRO"]:
        try:
            filas = _operacion(s, rut, dv, periodo, operacion, estado)
            for f in filas:
                if not f["documentos"] or (tipos and f["tipo_doc"] not in tipos):
                    continue
                if f["tipo_doc"] in TIPOS_SOLO_RESUMEN:
                    if estado == "REGISTRO":
                        solo_resumen.append({"tipo_doc": f["tipo_doc"], "nombre": f["nombre"], "documentos": f["documentos"]})
                    continue
                parametros = {"rutEmisor": rut, "dvEmisor": dv, "ptributario": periodo, "codTipoDoc": str(f["tipo_doc"]),
                              "tokenRecaptcha": "t-o-k-e-n-web", **propios}
                if operacion == "COMPRA":
                    parametros["estadoContab"] = estado
                for d in _consultar(s, metodo, parametros, rut, dv):
                    doc = _documento(d, f["tipo_doc"]) | {"estado": estado}
                    if desglose and doc["otros_impuestos_total"] and doc["id_sii"]:
                        otros = _consultar(s, "getOtrosImpuestos", {"detCodigo": doc["id_sii"], "rutEmisor": rut}, rut, dv)
                        doc["otros_impuestos"] = [{"codigo": o.get("dtoiOtimCod"), "tasa": o.get("dtoiTasaImp"),
                                                   "monto": o.get("dtoiMntImp") or 0} for o in otros]
                    documentos.append(doc)
        except SesionExpirada:
            raise
        except ErrorSII as exc:
            if estado == "REGISTRO":
                raise                                   # el registro es lo esencial: su error manda
            errores[estado] = str(exc)
    registro = [d for d in documentos if d["estado"] == "REGISTRO"]
    return {
        "rut": f"{rut}-{dv}",
        "periodo": periodo,
        "operacion": operacion,
        "documentos": documentos,
        # Lo que el RCV solo informa en totales (ver resumen / ventas diarias).
        "solo_resumen": solo_resumen,
        "errores": errores,
        "totales": {"documentos": len(registro),
                    **{k: sum(d[k] * d["signo"] for d in registro) for k in _MONTOS_DETALLE}},
    }
