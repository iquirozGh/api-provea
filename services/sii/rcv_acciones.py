"""RCV · acciones que ESCRIBEN en el SII (excepción a la regla de solo lectura, como la emisión de BHE).

Lista cerrada de métodos (`_ESCRITURA`): nada más se llama en modo escritura. Cada acción relee el documento antes de
actuar, así un reintento (p. ej. tras renovar la sesión) no repite un cambio ya hecho.

  · Cambio de tipo de compra (app `complementoscvui`, «Modificar tipo compra» del RCV): Del Giro, Supermercados,
    Bienes Raíces, Activo Fijo, IVA Uso Común, IVA no Recuperable o No Corresponde Incluir. Se puede volver a cambiar.
"""
import httpx

from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, sesion_rechazada

_APP = "https://www4.sii.cl/complementoscvui/"
_BASE = f"{_APP}services/data/facadeServiceCompCompraService"
_NS = "cl.sii.sdi.lob.diii.dcv.data.api.interfaces.compcompra.FacadeServiceCompCompra"
_LECTURA = {"obtieneTiposTransaccionCompra", "obtieneDetalleDocumento"}
_ESCRITURA = {"cambiaTipoCompra"}
HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Referer": _APP,
    "Origin": "https://www4.sii.cl",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}
TIPOS_COMPRA = {1: "Del Giro", 2: "Supermercados", 3: "Bienes Raíces", 4: "Activo Fijo", 5: "IVA Uso Común",
                6: "IVA no Recuperable", 7: "No Corresp. Incluir"}


class DocumentoInvalido(ErrorSII):
    codigo = "rcv_documento_invalido"


def _token(s: SesionSII) -> str:
    for c in s.client.cookies.jar:
        if c.name == "TOKEN":
            return c.value
    return s.conversation_id


def _abrir_app(s: SesionSII) -> None:
    """La app se abre una vez por sesión (como el navegador), antes de llamar a sus servicios."""
    if getattr(s, "_complementos_abierta", False):
        return
    try:
        r = s.client.get(_APP)
    except httpx.HTTPError as exc:
        raise SIINoDisponible(f"La app de complementos del RCV no respondió ({type(exc).__name__}).") from None
    if sesion_rechazada(r):
        raise SesionExpirada("La sesión del SII venció.")
    s._complementos_abierta = True


def _llamar(s: SesionSII, metodo: str, data: dict | None) -> dict:
    if metodo not in _LECTURA | _ESCRITURA:
        raise ValueError(f"Método no permitido: {metodo}")
    _abrir_app(s)
    cuerpo = {"metaData": {"namespace": f"{_NS}/{metodo}", "conversationId": _token(s), "transactionId": "1",
                           "page": {"pageSize": 1, "pageIndex": 1}}, "data": data}
    try:
        r = s.client.post(f"{_BASE}/{metodo}", json=cuerpo, headers=HEADERS)
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"La app de complementos del RCV no respondió ({type(exc).__name__}).") from None


def _errores(js: dict) -> str | None:
    errs = (js.get("metaData") or {}).get("errors") or []
    textos = [str(e.get("descripcion") or "").strip() for e in errs if isinstance(e, dict)]
    return " · ".join(t for t in textos if t) or None


def _clave(rut: str, dv: str, periodo: str, d: dict) -> dict:
    cuerpo, dvc = str(d["rut_contraparte"]).upper().replace(".", "").split("-")
    return {"rut": rut, "dv": dv, "operacion": "COMPRA", "tipoDocumento": str(d["tipo_doc"]), "numeroDocumento": str(d["folio"]),
            "periodoTributario": periodo, "rutContraparte": cuerpo, "dvContraparte": dvc}


def _tipo(doc: dict | None) -> int | None:
    try:
        return int((doc or {}).get("det_tipo_transaccion"))
    except (TypeError, ValueError):
        return None


def tipos_compra(s: SesionSII) -> list[dict]:
    js = _llamar(s, "obtieneTiposTransaccionCompra", None)
    return [{"id": int(t["id"]), "descripcion": t.get("descripcion")} for t in js.get("data") or []]


def cambiar_tipo_compra(s: SesionSII, rut: str, dv: str, periodo: str, documentos: list[dict], tipo: int) -> dict:
    """documentos = [{tipo_doc, folio, rut_contraparte}]. Uno por uno: lee el documento, lo cambia si hace falta y
    confirma con lo que devuelve el SII. resultado por documento: cambiado | sin_cambio | rechazado | no_encontrado |
    incierto (se envió y no hubo confirmación: revisar en el SII)."""
    if tipo not in TIPOS_COMPRA:
        raise DocumentoInvalido("Tipo de compra desconocido.")
    salida = []
    for d in documentos:
        fila = {"tipo_doc": d["tipo_doc"], "folio": d["folio"], "rut_contraparte": d["rut_contraparte"], "antes": None, "despues": None,
                "resultado": None, "mensaje": None}
        salida.append(fila)
        try:
            clave = _clave(rut, dv, periodo, d)
        except (KeyError, ValueError):
            fila |= {"resultado": "no_encontrado", "mensaje": "RUT del proveedor inválido."}
            continue
        leido = _llamar(s, "obtieneDetalleDocumento", clave)
        actual = _tipo(leido.get("data"))
        fila["antes"] = actual
        if actual is None:
            fila |= {"resultado": "no_encontrado", "mensaje": _errores(leido) or "El SII no encontró el documento en el período."}
            continue
        if actual == tipo:
            fila |= {"resultado": "sin_cambio", "despues": actual}
            continue
        try:
            js = _llamar(s, "cambiaTipoCompra", clave | {"tipoCompra": str(tipo)})
        except SesionExpirada:
            raise                                       # el gestor renueva y reintenta: la relectura evita repetir
        except ErrorSII as exc:
            fila |= {"resultado": "incierto", "mensaje": str(exc)}
            continue
        nuevo, aviso = _tipo(js.get("data")), _errores(js)
        if nuevo == tipo:
            fila |= {"resultado": "cambiado", "despues": nuevo, "mensaje": aviso}
        elif js.get("data") is None and aviso:
            fila |= {"resultado": "rechazado", "mensaje": aviso}
        else:
            fila |= {"resultado": "incierto", "mensaje": aviso or "El SII no confirmó el cambio."}
    return {"rut": f"{rut}-{dv}", "periodo": periodo, "tipo_compra": tipo, "descripcion": TIPOS_COMPRA[tipo], "documentos": salida,
            "cambiados": sum(f["resultado"] == "cambiado" for f in salida)}
