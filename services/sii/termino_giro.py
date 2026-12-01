"""Estado del Término de Giro en el SII («Consulta de Término de Giro», www4.sii.cl/sistgiInternet/?opc=con), sin navegador.

Es una aplicación GWT 2.5.1 (protocolo versión 7, ver services/sii/gwt.py). Entrega la declaración de término de giro
del RUT (si la hay), el texto oficial de su estado, el funcionario o la unidad asignada y las observaciones.
Una empresa sin término de giro responde null: `declaracion` = None.

SOLO LECTURA: la aplicación también guarda, envía, finaliza y anula trámites (guardarEnviarTramite,
guardarFinalizarTramite, finalizarTramite, insertarDeclaracionTgi, actualizaDeclaracionTgi, insertTgiEvento,
deleteEventos, insertAlertaTgi, anularAlerta, guardarFormulario…). Esos métodos NO se llaman nunca: `_llamar` solo
acepta los de `LECTURA`. Explorado el 1-dic-2026 con un término de giro real (estado E09).

Los nombres de los campos no vienen en el JavaScript (las clases no tienen toString): se leen por posición (orden
alfabético del nombre del campo en Java) y se validan por tipo; si el SII cambia la forma, se informa como no disponible.
"""
from __future__ import annotations

import re

import httpx

from services.sii import gwt
from services.sii.sesion import SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion, sesion_rechazada

BASE = "https://www4.sii.cl/sistgiInternet/"
PAGINA = BASE + "?opc=con"
NOMBRE = "sistgi"
_PKG = "cl.sii.sdi.dicpt.sistgi.web.client.service."
INTERFAZ = {"tgiDeclarFacade": _PKG + "TgiDeclarFacade", "declaracionTgiFacade": _PKG + "DeclaracionTgiFacade",
            "tgiFormulario2121Facade": _PKG + "TgiFormulario2121Facade"}
LECTURA = {("tgiDeclarFacade", "getDeclaracionByRut"), ("tgiDeclarFacade", "getMensajeSituacion"),
           ("declaracionTgiFacade", "obtieneFuncionarioAsignado"),
           ("tgiFormulario2121Facade", "getObservacionesPostValidacion")}

# Estado de la declaración → mensaje oficial (tabla de la propia aplicación) y etapa resumida.
MENSAJES = {"E01": "MTG1211", "E02": "MTG1213", "E03": "MTG1215", "R02": "MTG1215", "E06": "MTG1202", "R05": "MTG1202",
            "E08": "MTG1204", "E09": "MTG1202", "E10": "MTG1203", "E11": "MTG1217", "E12": "MTG1210", "E13": "MTG1211",
            "E14": "MTG1211", "E15": "MTG1211"}
ETAPAS = {"MTG1211": "guardada", "MTG1213": "enviada_sin_pago", "MTG1215": "impuesto_por_pagar",
          "MTG1202": "asignada", "MTG1204": "finalizada", "MTG1203": "actuaciones_pendientes",
          "MTG1217": "en_aprobacion", "MTG1210": "anulada"}
SIN_ASIGNAR = "SERVICIO DE IMPUESTOS INTERNOS"


def _llamar(s: SesionSII, servicio: str, metodo: str, args: list):
    if (servicio, metodo) not in LECTURA:
        raise AssertionError(f"Método no permitido (solo lectura): {servicio}.{metodo}")
    for intento in (0, 1):
        try:
            if intento == 0:
                s.client.get(PAGINA)                                  # abre la aplicación con la sesión
            m = gwt.modulo(s.client, BASE, NOMBRE, renovar=bool(intento))
            return m.llamar(s.client, servicio, INTERFAZ[servicio], metodo, args)
        except gwt.ErrorGWT as exc:
            r = getattr(exc, "respuesta", None)
            if r is not None and (sesion_rechazada(r) or "AUT2000" in r.text[:3000]):
                raise SesionExpirada("La sesión del SII venció.") from None
            if r is not None and r.text.startswith("//EX"):
                raise SIINoDisponible("El SII respondió con un error en la consulta de término de giro.") from None
            if intento:
                raise SIINoDisponible(f"La consulta de término de giro del SII cambió o respondió con error ({exc}).") from None
        except httpx.HTTPError as exc:
            raise SIINoDisponible(f"El SII no respondió ({type(exc).__name__}).") from None
    raise AssertionError("inalcanzable")


def _fecha(v) -> str | None:
    """«2026-12-01 07:11:56.0» → «2026-12-01T07:11:56» (o solo la fecha si es medianoche)."""
    if not isinstance(v, str) or not re.match(r"\d{4}-\d{2}-\d{2}", v):
        return None
    f, _, h = v.partition(" ")
    h = h.split(".")[0]
    return f if not h or h == "00:00:00" else f"{f}T{h}"


def declaracion(d: dict) -> dict:
    """TgiDeclarTo por posición (orden alfabético de los campos Java), validada por tipo."""
    c = (d or {}).get("_campos") or []
    if d.get("_clase") != "TgiDeclarTo" or len(c) < 20 or not isinstance(c[9], int) or not isinstance(c[12], int) \
            or not (isinstance(c[19], str) and re.fullmatch(r"[A-Z]\d{2}", c[19])):
        raise SIINoDisponible("La consulta de término de giro del SII cambió de forma (TgiDeclarTo).")
    return {"id": c[9], "rut": c[12], "dv": c[2], "estado": c[19], "fecha_termino": _fecha(c[5]),
            "inicio_ejercicio": _fecha(c[6]), "fecha_presentacion": _fecha(c[7]), "creada": _fecha(c[4])}


def _mensaje(s: SesionSII, id_: int, codigo: str | None) -> str | None:
    if not codigo:
        return None
    lineas = _llamar(s, "tgiDeclarFacade", "getMensajeSituacion", [("string", str(id_)), ("string", codigo)]) or []
    partes = sorted(((x["_campos"][3] or "", x["_campos"][4] or "") for x in lineas
                     if isinstance(x, dict) and len(x.get("_campos") or []) >= 5), key=lambda p: p[0])
    texto = " ".join(t.strip() for _, t in partes if t and t.strip() not in ("", "."))
    texto = re.sub(r"\s+", " ", texto).replace(" .", ".").strip()
    return texto.removeprefix("Señor Contribuyente").strip() or None


def _funcionario(s: SesionSII, id_: int, rut: int) -> dict | None:
    token = next((c.value for c in s.client.cookies.jar if c.name == "TOKEN"), None)
    if not token:
        return None
    r = _llamar(s, "declaracionTgiFacade", "obtieneFuncionarioAsignado", [("string", token), ("int", id_), ("int", rut)])
    c = (r or {}).get("_campos") or []
    if len(c) < 3:
        return None
    nombre, unidad, codigo = c[0], c[1], c[2]
    return {"asignado": bool(nombre) and nombre != SIN_ASIGNAR, "nombre": nombre if nombre != SIN_ASIGNAR else None,
            "unidad": unidad, "codigo_unidad": codigo}


def _observaciones(s: SesionSII, id_: int) -> list[str]:
    r = _llamar(s, "tgiFormulario2121Facade", "getObservacionesPostValidacion", [("string", str(id_))])
    lista = ((r or {}).get("_campos") or [None, None, []])[-1] or []
    salida = []
    for o in lista:
        textos = [v for v in (o.get("_campos") or []) if isinstance(v, str) and len(v) > 3] if isinstance(o, dict) else []
        if textos:
            salida.append(" · ".join(textos))
    return salida


def estado(s: SesionSII, rut: str, dv: str) -> dict:
    """Declaración de término de giro del RUT de login (None si no hay) con el texto oficial de su estado, la etapa,
    el funcionario o la unidad asignada y las observaciones."""
    if rut != s.rut:
        raise SinAutorizacion("El término de giro solo se consulta con el RUT con que se inicia sesión.")
    lista = _llamar(s, "tgiDeclarFacade", "getDeclaracionByRut", [("int", int(rut)), ("string", dv)]) or []
    if isinstance(lista, dict):
        lista = [lista]
    declaraciones = [declaracion(d) for d in lista if isinstance(d, dict)]
    if not declaraciones:
        return {"rut": f"{rut}-{dv}", "declaracion": None}
    d = max(declaraciones, key=lambda x: (x["fecha_presentacion"] or x["creada"] or "", x["id"]))
    codigo = MENSAJES.get(d["estado"])
    d |= {"etapa": ETAPAS.get(codigo or "", "desconocida"), "mensaje": _mensaje(s, d["id"], codigo),
          "funcionario": _funcionario(s, d["id"], int(rut)), "observaciones": _observaciones(s, d["id"])}
    return {"rut": f"{rut}-{dv}", "declaracion": d, "anteriores": [x for x in declaraciones if x is not d]}
