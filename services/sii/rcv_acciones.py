"""RCV · acciones que ESCRIBEN en el SII (excepción a la regla de solo lectura, como la emisión de BHE).

Lista cerrada de métodos (`_ESCRITURA`): nada más se llama en modo escritura. Cada acción relee el documento antes de
actuar, así un reintento (p. ej. tras renovar la sesión) no repite un cambio ya hecho.

  · Cambio de tipo de compra (app `complementoscvui`, «Modificar tipo compra» del RCV): Del Giro, Supermercados,
    Bienes Raíces, Activo Fijo, IVA Uso Común, IVA no Recuperable o No Corresponde Incluir. Se puede volver a cambiar.
  · Aceptar compras pendientes (pestaña «Pendientes» del RCV, `ingresarAceptacionReclamoDocs`): acuse de recibo de
    mercaderías o servicios, Ley 19.983 (ERM). IRREVERSIBLE: deja la factura cedible y con mérito ejecutivo, y ya no se
    puede reclamar. Máximo 25 por envío (como el SII). Se confirma releyendo «Pendientes»: lo que ya no está, se aceptó.
"""
import uuid

import httpx

from services.sii import rcv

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


def _tipo(doc) -> int | None:
    """Tipo de compra de un documento leído. Tolera respuestas sin objeto (cambiaTipoCompra devuelve `data` como texto)."""
    if not isinstance(doc, dict):
        return None
    try:
        return int(doc.get("det_tipo_transaccion"))
    except (TypeError, ValueError):
        return None


def _texto(data) -> str | None:
    """Lo que el SII responde como texto en `data` (p. ej. al cambiar el tipo), para mostrarlo tal cual."""
    if not isinstance(data, str):
        return None
    return " ".join(data.split())[:300] or None


def tipos_compra(s: SesionSII) -> list[dict]:
    js = _llamar(s, "obtieneTiposTransaccionCompra", None)
    return [{"id": int(t["id"]), "descripcion": t.get("descripcion")} for t in js.get("data") or []]


def cambiar_tipo_compra(s: SesionSII, rut: str, dv: str, periodo: str, documentos: list[dict], tipo: int) -> dict:
    """documentos = [{tipo_doc, folio, rut_contraparte}]. Uno por uno: lee el documento, lo cambia si hace falta y
    CONFIRMA VOLVIENDO A LEERLO (la respuesta de cambiaTipoCompra no trae el documento: `data` viene como texto).
    resultado por documento: cambiado | sin_cambio | rechazado | no_encontrado | incierto (se envió y no se pudo
    confirmar: revisar en el SII). Un documento que falla no corta los demás."""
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
            js = {"_error": str(exc)}
        aviso = js.get("_error") or _errores(js) or _texto(js.get("data"))
        try:
            nuevo = _tipo(_llamar(s, "obtieneDetalleDocumento", clave).get("data"))
        except SesionExpirada:
            raise
        except ErrorSII:
            nuevo = None
        fila["despues"] = nuevo
        if nuevo == tipo:
            fila |= {"resultado": "cambiado", "mensaje": None if js.get("_error") else aviso}
        elif nuevo == actual and js.get("data") is None and _errores(js):
            fila |= {"resultado": "rechazado", "mensaje": _errores(js)}
        else:
            fila |= {"resultado": "incierto", "mensaje": aviso or "El SII no confirmó el cambio."}
    return {"rut": f"{rut}-{dv}", "periodo": periodo, "tipo_compra": tipo, "descripcion": TIPOS_COMPRA[tipo], "documentos": salida,
            "cambiados": sum(f["resultado"] == "cambiado" for f in salida)}


# ── Aceptar compras pendientes ───────────────────────────────────────
_ESCRITURA_RCV = {"ingresarAceptacionReclamoDocs"}
EVENTOS = {"ERM": "Acuse de recibo de mercaderías y servicios (Ley 19.983)"}
MAX_ACEPTAR = 25


def _llave(tipo_doc, folio, rut_contraparte) -> tuple[int, str, str]:
    cuerpo, dv = str(rut_contraparte).upper().replace(".", "").split("-")
    return int(tipo_doc), str(folio).lstrip("0"), f"{cuerpo.lstrip('0')}-{dv}"


def _pendientes(s: SesionSII, rut: str, dv: str, periodo: str, tipos: list[int]) -> set[tuple[int, str, str]]:
    """Llaves de los documentos en «Pendientes». Si el SII no la entrega, lanza: no se actúa a ciegas."""
    d = rcv.detalle(s, rut, dv, periodo, "COMPRA", tipos=tipos, estados=["PENDIENTE"], desglose=False)
    if d["errores"].get("PENDIENTE"):
        raise SIINoDisponible(f"No se pudo leer «Pendientes»: {d['errores']['PENDIENTE']}")
    return {_llave(x["tipo_doc"], x["folio"], x["contraparte_rut"]) for x in d["documentos"] if x.get("contraparte_rut")}


def _ingresar(s: SesionSII, metodo: str, data: dict) -> dict:
    if metodo not in _ESCRITURA_RCV:
        raise ValueError(f"Método no permitido: {metodo}")
    cuerpo = {"metaData": {"namespace": f"{rcv._NS}/{metodo}", "conversationId": s.conversation_id,
                           "transactionId": str(uuid.uuid4()), "page": None}, "data": data}
    r = s.client.post(f"{rcv._BASE}/{metodo}", json=cuerpo, headers=rcv.HEADERS_RCV)
    if sesion_rechazada(r):
        raise SesionExpirada("La sesión del SII venció.")
    r.raise_for_status()
    return r.json()


def aceptar_pendientes(s: SesionSII, rut: str, dv: str, periodo: str, documentos: list[dict], evento: str = "ERM") -> dict:
    """documentos = [{tipo_doc, folio, rut_contraparte}] (≤25) del período. Lee «Pendientes», envía solo los que están
    ahí y vuelve a leer para confirmar. resultado: aceptado | no_pendiente (ya no estaba: aceptado antes o no existe) |
    rechazado (el SII respondió con error) | incierto (se envió y sigue pendiente o no se pudo releer)."""
    if evento not in EVENTOS:
        raise DocumentoInvalido("Evento desconocido.")
    if not documentos or len(documentos) > MAX_ACEPTAR:
        raise DocumentoInvalido(f"Entre 1 y {MAX_ACEPTAR} documentos por envío.")
    filas, llaves = [], []
    for d in documentos:
        try:
            llaves.append(_llave(d["tipo_doc"], d["folio"], d["rut_contraparte"]))
        except (KeyError, ValueError):
            raise DocumentoInvalido("Documento con datos inválidos.") from None
        filas.append({"tipo_doc": d["tipo_doc"], "folio": d["folio"], "rut_contraparte": d["rut_contraparte"], "resultado": None,
                      "mensaje": None})
    tipos = sorted({ll[0] for ll in llaves})
    antes = _pendientes(s, rut, dv, periodo, tipos)
    enviar = [i for i, ll in enumerate(llaves) if ll in antes]
    for i, f in enumerate(filas):
        if i not in enviar:
            f |= {"resultado": "no_pendiente", "mensaje": "No está en «Pendientes» del período."}
    respuesta: dict = {}
    if enviar:
        dte = [{"detRutDoc": llaves[i][2].split("-")[0], "detDvDoc": llaves[i][2].split("-")[1], "detTipoDoc": llaves[i][0],
                "detNroDoc": llaves[i][1], "dedCodEvento": evento} for i in enviar]
        try:
            js = _ingresar(s, "ingresarAceptacionReclamoDocs", {"dteAcuRe": dte, "rutAutenticado": s.rut, "dvAutenticado": s.dv})
            respuesta = js if isinstance(js, dict) else {"_error": "El SII respondió en un formato inesperado."}
        except SesionExpirada:
            raise                                       # el gestor renueva y reintenta: la relectura evita repetir
        except (httpx.HTTPError, ValueError) as exc:
            respuesta = {"_error": f"El SII no respondió ({type(exc).__name__})."}
        est = respuesta.get("respEstado") if isinstance(respuesta.get("respEstado"), dict) else {}
        codigo = str(est.get("codRespuesta")) if est.get("codRespuesta") is not None else None
        aviso = respuesta.get("_error") or ((est.get("msgeRespuesta") or f"El SII respondió código {codigo}.")
                                            if codigo not in (None, "0") else None)
        # Lo que manda es «Pendientes» releído, no la respuesta (su forma puede cambiar o perderse): lo que ya no está,
        # se aceptó; lo que sigue, se rechazó (si el SII dio error) o queda incierto.
        try:
            despues = _pendientes(s, rut, dv, periodo, tipos)
        except SesionExpirada:
            raise
        except ErrorSII as exc:
            despues = None
            for i in enviar:
                filas[i] |= {"resultado": "incierto", "mensaje": f"Se envió pero no se pudo confirmar ({exc})."}
        if despues is not None:
            for i in enviar:
                if llaves[i] not in despues:
                    filas[i] |= {"resultado": "aceptado"}
                elif codigo not in (None, "0") and "_error" not in respuesta:
                    filas[i] |= {"resultado": "rechazado", "mensaje": aviso}
                else:
                    filas[i] |= {"resultado": "incierto", "mensaje": aviso or "Se envió y sigue en «Pendientes»."}
    return {"rut": f"{rut}-{dv}", "periodo": periodo, "evento": evento, "descripcion": EVENTOS[evento], "documentos": filas,
            "aceptados": sum(f["resultado"] == "aceptado" for f in filas),
            "eventos_ok": respuesta.get("eventosOk")}
