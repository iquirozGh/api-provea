"""Declaraciones Juradas de Renta (app `djconsultarentaui`: Angular con API JSON, mismo sobre que el RCV).

Solo lectura. Tres consultas, todas para el RUT de login:
  · presentadas: las DJ que presentó el contribuyente y su estado por año tributario (3 AT por consulta).
  · detalle:     el contenido de las DJ presentadas en un año tributario (la Sección B: un registro por informado), p. ej.
                 la 1947 con la base imponible, retiros y PPM de cada propietario.
  · terceros:    lo que OTROS informaron sobre él para el año tributario («agente retenedor»): DJ 1879 honorarios,
                 1887 sueldos, 1890 intereses, 1948 dividendos, PPM anual actualizado según F29, ingresos F29 vs RCV,
                 préstamo solidario… Es la base de la propuesta del F22. El SII lo entrega como tablas para pintar
                 (celdas con colspan); aquí se aplanan a columnas (cabeceras unidas) y filas de valores.
La app tiene acciones de escritura (anularDJ, createMessage, updateMessage): NUNCA se llaman (`_PERMITIDOS`).
"""
import json
import re
import uuid

import httpx

from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion, sesion_rechazada

_APP = "https://www4.sii.cl/djconsultarentaui/internet/"
_BASE = "https://www4.sii.cl/djconsultarentaui/services/data/facadeService"
_NS = "cl.sii.sdi.lob.renta.djconsultarenta.data.api.interfaces.FacadeService"
_PERMITIDOS = {"obtenerPeriodo", "getDjIntegralAnual", "getAgenteRetenedor", "getDjIntegralAnualDetalle", "getDjDetalle"}
HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/plain, */*",
           "Origin": "https://www4.sii.cl", "Referer": _APP}


def _texto(v):
    """Arregla el mojibake (UTF-8 leído como latin-1: «vehÃ­culo») y limpia espacios."""
    if not isinstance(v, str):
        return v

    def par(m):                                                       # «Ã­» → «í», sin tocar el resto del texto
        try:
            return m.group().encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return m.group()
    v = re.sub(r"[ÂÃ][\x80-\xbf]", par, v)
    return " ".join(v.replace("­", "").split())                # el SII deja guiones invisibles («Categorí­a»)


def _json(r: httpx.Response):
    try:
        texto = r.content.decode("utf-8")
    except UnicodeDecodeError:
        texto = r.content.decode("latin-1")
    return json.loads(texto)


def _llamar(s: SesionSII, metodo: str, data: dict | None):
    assert metodo in _PERMITIDOS, metodo
    try:
        if not getattr(s, "_dj_lista", False):           # la app pide su página antes (cookies propias)
            s.client.get(_APP)
            s._dj_lista = True
        if data is None:                                   # obtenerPeriodo: POST sin cuerpo
            r = s.client.post(f"{_BASE}/{metodo}", headers=HEADERS, content=b"")
        else:
            r = s.client.post(f"{_BASE}/{metodo}", headers=HEADERS, json={
                "metaData": {"namespace": f"{_NS}/{metodo}", "conversationId": s.conversation_id,
                             "transactionId": str(uuid.uuid4()), "page": None},
                "data": data})
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        js = _json(r)
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"La consulta de DJ del SII no respondió ({type(exc).__name__}).") from None
    if data is None:
        return js
    errores = (js.get("metaData") or {}).get("errors") if isinstance(js, dict) else None
    if errores:
        desc = "; ".join(_texto(e.get("descripcion") or "") for e in errores if isinstance(e, dict)) or "sin detalle"
        raise ErrorSII(f"La consulta de DJ respondió con error: {desc}")
    return (js or {}).get("data")


def anio_tributario(s: SesionSII) -> int:
    v = _llamar(s, "obtenerPeriodo", None)
    try:
        return int(v)
    except (TypeError, ValueError):
        raise SIINoDisponible("La consulta de DJ no informó el año tributario.") from None


def _solo_login(s: SesionSII, rut: str):
    if rut != s.rut:
        raise SinAutorizacion("La consulta de DJ solo entrega los datos del RUT con que se inicia sesión.")


# ── DJ presentadas ───────────────────────────────────────────────────
def presentadas(s: SesionSII, rut: str, dv: str, anio: int | None = None) -> dict:
    """DJ presentadas y su estado en el año tributario `anio` y los dos anteriores."""
    _solo_login(s, rut)
    anio = anio or anio_tributario(s)
    filas = _llamar(s, "getDjIntegralAnual", {"periodo": str(anio), "rut": rut, "dv": dv}) or []
    salida = []
    for f in filas:
        if not isinstance(f, dict) or f.get("dj") is None:
            continue
        salida.append({"dj": int(f["dj"]), "titulo": _texto(f.get("titulo")),
                       "estados": {str(k): _texto(v) for k, v in sorted((f.get("estados") or {}).items(), reverse=True)}})
    salida.sort(key=lambda x: x["dj"])
    return {"rut": f"{rut}-{dv}", "anio_tributario": anio, "anios": [anio, anio - 1, anio - 2], "declaraciones": salida}


# ── Información de terceros (agente retenedor) ───────────────────────
def _numero(v):
    """«3.008.985» → 3008985; «-1.234» → -1234; «0,7» → 0.7; otro texto queda igual."""
    if v is None:
        return None
    t = str(v).strip()
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+", t) or re.fullmatch(r"-?\d+", t):
        return int(t.replace(".", ""))
    if re.fullmatch(r"-?\d+(\.\d{3})*,\d+", t):
        return float(t.replace(".", "").replace(",", "."))
    return _texto(t) or None


def _aplanar(tabla: dict) -> dict:
    """Tabla del SII (filas de celdas con colspan) → {columnas: [...], filas: [[...]]}. Las cabeceras de varios
    niveles se unen con « · » por columna."""
    cabeceras, datos = [], []
    for k in sorted(tabla, key=lambda x: int(x) if str(x).isdigit() else 0):
        fila = tabla[k] or {}
        celdas, col = [], 0
        for ck in sorted(fila.get("fila") or {}, key=lambda x: int(x) if str(x).isdigit() else 0):
            c = fila["fila"][ck] or {}
            if c.get("esParteDeSpan"):
                continue
            ancho = max(int(c.get("colspan") or 1), 1)
            celdas.append((col, ancho, c.get("value")))
            col += ancho
        (cabeceras if fila.get("tipoCelda") == "cabecera" else datos).append(celdas)
    ncol = max([sum(a for _, a, _ in f) for f in cabeceras + datos] or [0])
    columnas = []
    for j in range(ncol):
        partes = []
        for f in cabeceras:
            for ini, ancho, v in f:
                if ini <= j < ini + ancho and v not in (None, "") and _texto(v) not in partes:
                    partes.append(_texto(v))
        columnas.append(" · ".join(partes) or None)
    filas = []
    for f in datos:
        fila = [None] * ncol
        for ini, _, v in f:
            fila[ini] = _numero(v)
        filas.append(fila)
    return {"columnas": columnas, "filas": filas}


def terceros(s: SesionSII, rut: str, dv: str, anio: int | None = None) -> dict:
    """Información que terceros informaron al SII sobre el contribuyente para el año tributario `anio`."""
    _solo_login(s, rut)
    anio = anio or anio_tributario(s)
    bloques = _llamar(s, "getAgenteRetenedor", {"periodo": f"{anio}00"}) or []
    secciones = []
    for b in bloques:
        if not isinstance(b, dict):
            continue
        for codigo, sec in (b.get("listAgenteRetenedor") or {}).items():
            tabla = ((sec or {}).get("resumen") or {}).get("tabla") or {}
            plano = _aplanar(tabla)
            fila = plano["filas"][0] if len(plano["filas"]) == 1 else None
            secciones.append({
                "codigo": str(codigo),
                "titulo": _texto(b.get("title")),
                "columnas": plano["columnas"],
                "filas": plano["filas"],
                # con una sola fila de datos (lo normal): {columna: valor}, cómodo para leer montos
                "valores": {c: v for c, v in zip(plano["columnas"], fila) if c} if fila else None,
            })
    return {"rut": f"{rut}-{dv}", "anio_tributario": anio, "secciones": secciones}


# ── Contenido de las DJ presentadas ──────────────────────────────────
def _registros(plano: dict, seccion: str) -> tuple[list[str], list[dict]]:
    """Columnas sin el título de la sección; las columnas vecinas con el mismo nombre (el RUT viene en 3 celdas: cuerpo,
    «-», dígito) se unen en un solo texto."""
    columnas = []
    for c in plano["columnas"]:
        partes = [x for x in (c or "").split(" · ") if x and not x.lower().startswith(("seccion ", "sección "))]
        columnas.append(" · ".join(partes) or None)
    nombres, filas = [], []
    for c in columnas:
        if c and c not in nombres:
            nombres.append(c)
    for fila in plano["filas"]:
        reg: dict = {}
        for c, v in zip(columnas, fila):
            if not c:
                continue
            if c in reg:
                if "rut" in c.lower() and v not in (None, ""):
                    reg[c] = f"{'' if reg[c] is None else reg[c]}{v}"
            else:
                reg[c] = v
        for c in nombres:                                  # «13638686» + «-» + «7» → «13638686-7»
            if isinstance(reg.get(c), str) and "rut" in c.lower():
                reg[c] = reg[c].replace(" ", "")
        filas.append(reg)
    return nombres, filas


def detalle(s: SesionSII, rut: str, dv: str, anio: int | None = None, formularios: list[int] | None = None) -> dict:
    """Las DJ presentadas en el año tributario `anio` (o solo las de `formularios`) con su contenido. De cada DJ se toma
    la presentación vigente (la última aceptada; si no hay, la última)."""
    _solo_login(s, rut)
    anio = anio or anio_tributario(s)
    lista = _llamar(s, "getDjIntegralAnualDetalle", {"periodo": str(anio), "rut": rut, "dv": dv}) or []
    salida = []
    for d in lista:
        if not isinstance(d, dict) or d.get("dj") is None or (formularios and int(d["dj"]) not in formularios):
            continue
        resultados = [r for r in d.get("result") or [] if isinstance(r, dict) and r.get("key") is not None]
        if not resultados:
            continue
        resultados.sort(key=lambda r: str(r.get("fecha") or ""))
        aceptadas = [r for r in resultados if (_texto(r.get("estado")) or "").lower().startswith("aceptada")]
        r = (aceptadas or resultados)[-1]
        mes = str(r.get("mes") or "00").zfill(2)
        datos = _llamar(s, "getDjDetalle", {"periodo": f"{anio}{mes}", "rut": rut, "dv": dv, "dj": int(d["dj"]),
                                            "key": r["key"], "page": 1, "seccion": "", "tipoConsulta": 1}) or {}
        secciones = []
        for nombre, sec in ((datos.get("listDetalle") if isinstance(datos, dict) else None) or {}).items():
            tabla = ((sec or {}).get("detalle") or {}).get("tabla") or {}
            columnas, filas = _registros(_aplanar(tabla), nombre)
            secciones.append({"nombre": _texto(nombre), "columnas": columnas, "registros": filas})
        salida.append({"dj": int(d["dj"]), "titulo": _texto(d.get("titulo")), "folio": r.get("folio"), "estado": _texto(r.get("estado")),
                       "fecha": r.get("fecha"), "tipo_declaracion": _texto(r.get("tipoDeclaracion")), "casos": r.get("casos"),
                       "presentaciones": len(resultados), "secciones": secciones})
    salida.sort(key=lambda x: x["dj"])
    return {"rut": f"{rut}-{dv}", "anio_tributario": anio, "declaraciones": salida}
