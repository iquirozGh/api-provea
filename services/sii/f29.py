"""F29: estado de la declaración de un período, la propuesta de códigos del SII y los F29 del año.

Extractor puro: recibe una sesión, devuelve un dict. No guarda nada.
"""
import re
import uuid
from datetime import date, datetime

import httpx

from services.sii import misii
from services.sii.honorarios import _entero
from services.sii.sesion import (ErrorSII, LimiteSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion,
                                 sesion_rechazada)

ESPERA_LIMITE = 900          # segundos sugeridos (Retry-After) cuando el SII responde 429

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
        if r.status_code == 429:                          # el SII limita por volumen (visto 13-nov tras ~400 consultas)
            raise LimiteSII("El SII limitó por volumen las consultas del F29: reintentar más tarde.", ESPERA_LIMITE)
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


def _numero(v) -> int | float:
    """Valor de un código propuesto. Los montos llegan enteros, pero las TASAS (115 PPM, etc.) traen decimales
    («0,125» o «0.125»): con _entero quedaban 125 (trampa vista en nov-2026: PPM 0,1 % leído como 1 %)."""
    if isinstance(v, (int, float)):
        return v
    t = (v or "").strip().replace(" ", "")
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if "," in t:                                          # coma decimal (y puntos de miles, si vienen)
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?[1-9]\d{0,2}(\.\d{3})+", t):     # 1.234.567: puntos de miles («0.125» no)
        return int(t.replace(".", ""))
    try:
        n = float(t)
    except ValueError:
        return _entero(t)
    return int(n) if n.is_integer() else n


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
    codigos = [{"codigo": int(c["codigo"]), "valor": _numero(c.get("valor"))}
               for c in (data.get("listCodPropuestos") or []) if str(c.get("codigo") or "").isdigit()]
    return {
        "rut": f"{rut}-{dv}",
        "periodo": periodo,
        "hay_propuesta": bool(codigos),
        "tipo_propuesta": data.get("tipopropuesta"),
        "codigos": sorted(codigos, key=lambda c: c["codigo"]),
    }


# ── F29 del año (Mi SII) ─────────────────────────────────────────────
DIA_PLAZO = 20      # declaración por internet con facturación electrónica: hasta el 20 del mes siguiente


def _plazo(periodo: str) -> date:
    anio, mes = int(periodo[:4]), int(periodo[4:])
    return date(anio + mes // 12, mes % 12 + 1, DIA_PLAZO)


def anual(s: SesionSII, rut: str, dv: str, anio: int, hoy: date | None = None) -> dict:
    """Los F29 del año según Mi SII (folio, fecha de presentación, estado), con días de atraso
    respecto del día 20 y los meses ya vencidos sin declaración. Solo para el RUT de login.

    Faltantes: solo entre el inicio de actividades y el término de giro (si hay), y solo si
    tiene alguna actividad de 1ª categoría (la 2ª categoría pura no está obligada al F29)."""
    if rut != s.rut:
        raise SinAutorizacion("Mi SII solo entrega los F29 del RUT con que se inicia sesión.")
    hoy = hoy or date.today()
    c = misii.portada(s).get("contribuyente") or {}
    inicio = misii.fecha(c.get("fechaInicioActividades"))
    termino = misii.fecha(c.get("fechaTerminoGiro"))
    obligado = any(str(a.get("categoriaTributaria")) == "1"
                   for a in misii.actividades(misii.carta(s, "opc=112")))
    declaraciones = []
    for f in misii.tabla(misii.client(s, f"OPT=10&FORM=29&VIEW=2&PERIODO={anio}")):
        if len(f) < 5 or not re.fullmatch(r"\d{6}", f[0]):
            continue
        presentada = misii.fecha(f[2])
        plazo = _plazo(f[0])
        atraso = (date.fromisoformat(presentada) - plazo).days if presentada and presentada[:2] == "20" else 0
        declaraciones.append({
            "periodo": f[0],
            "folio": int(f[1]) if f[1].isdigit() else f[1],
            "fecha_presentacion": presentada,
            "estado": f[4],
            "plazo": plazo.isoformat(),
            "dias_atraso": max(atraso, 0),
        })
    declarados = {d["periodo"] for d in declaraciones}
    desde = inicio[:7].replace("-", "") if inicio else "000000"
    hasta = termino[:7].replace("-", "") if termino else "999999"
    faltantes = [p for p in (f"{anio}{m:02d}" for m in range(1, 13))
                 if obligado and desde <= p <= hasta and _plazo(p) < hoy and p not in declarados]
    return {
        "rut": f"{rut}-{dv}",
        "anio": anio,
        "inicio_actividades": inicio,
        "termino_giro": termino,
        "obligado_f29": obligado,
        "declaraciones": sorted(declaraciones, key=lambda d: d["periodo"]),
        "atrasadas": sum(1 for d in declaraciones if d["dias_atraso"]),
        "meses_sin_declaracion": faltantes,
    }
