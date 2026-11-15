"""Peticiones Administrativas del SII («Sistema de Peticiones Administrativas», www3.sii.cl/sispadinternet), sin navegador.

Es una aplicación GWT antigua (protocolo versión 5, ver services/sii/gwt5.py). Entrega las peticiones del RUT con que
se inicia sesión: folio, materia, texto de la solicitud, estado actual, funcionario asignado e historial de estados.

SOLO LECTURA: la aplicación también crea, retira y modifica peticiones (agregarPeticion, retirarPeticion,
generaPeticionAtravesBorrador, borrarBorrador, borrarArchivosServidor, updateBorradorInternet,
updateCompletarAntecedentesInternet). Esos métodos NO se llaman nunca: `_llamar` solo acepta los de `LECTURA`.
Validado el 14-nov-2026 con una petición real (Condonaciones, recepcionada).
"""
from __future__ import annotations

from datetime import datetime

import httpx

from services.sii import gwt5
from services.sii.sesion import SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion, sesion_rechazada

BASE = "https://www3.sii.cl/sispadinternet/"
NOMBRE = "sispadinternet"
_PKG = "cl.sii.sdi.difsj.sispadinternet.web.client.service.aplicacion."
INTERFAZ = {"peticion": _PKG + "peticion.ServicePeticion", "mantenedor": _PKG + "mantenedor.ServiceMantenedor"}
LECTURA = {("peticion", "peticionesUsuario"), ("mantenedor", "allEstados")}
ENTERO, TEXTO = "java.lang.Integer/3438268394", "java.lang.String/2004016611"
MEDIOS = {"E": "Internet", "P": "Presencial"}


def _llamar(s: SesionSII, servicio: str, metodo: str, args: list):
    if (servicio, metodo) not in LECTURA:
        raise AssertionError(f"Método no permitido (solo lectura): {servicio}.{metodo}")
    for intento in (0, 1):
        try:
            if intento == 0:
                s.client.get(BASE + "index.html?item=itemTareas")        # abre la aplicación con la sesión
            m = gwt5.modulo(s.client, BASE, NOMBRE, renovar=bool(intento))
            return m.llamar(s.client, servicio, INTERFAZ[servicio], metodo, args)
        except gwt5.ErrorGWT5 as exc:
            r = getattr(exc, "respuesta", None)
            if r is not None and (sesion_rechazada(r) or "AUT2000" in r.text[:3000]):
                raise SesionExpirada("La sesión del SII venció.") from None
            if "permutaciones" in str(exc).lower() and intento:
                raise SesionExpirada("La sesión del SII no abre la aplicación de peticiones.") from None
            if intento:
                raise SIINoDisponible(f"La aplicación de peticiones del SII cambió o respondió con error ({exc}).") from None
        except httpx.HTTPError as exc:
            raise SIINoDisponible(f"El SII no respondió ({type(exc).__name__}).") from None
    raise AssertionError("inalcanzable")


def _fecha(ms) -> str | None:
    """Milisegundos → AAAA-MM-DDTHH:MM:SS en hora local (el servicio corre con TZ=America/Santiago, como integral)."""
    if not ms:
        return None
    return datetime.fromtimestamp(int(ms) / 1000).isoformat(timespec="seconds")


def _funcionario(f: dict | None) -> dict | None:
    """FuncionarioTo (clases del SII sin toString: posiciones vistas en la respuesta real)."""
    if not isinstance(f, dict):
        return None
    info = f.get("_a") if isinstance(f.get("_a"), dict) else {}
    ubic = f.get("_i") if isinstance(f.get("_i"), dict) else {}
    depto = ubic.get("_b") if isinstance(ubic.get("_b"), dict) else {}
    regional = ubic.get("_d") if isinstance(ubic.get("_d"), dict) else {}
    nombre = " ".join(x for x in (info.get("_g"), info.get("_b"), info.get("_c")) if x)
    return {"nombre": nombre.title() or None, "correo": info.get("_e"), "departamento": depto.get("_b"),
            "regional": regional.get("_b")}


def estados(s: SesionSII) -> dict[int, str]:
    """Catálogo de estados de las peticiones: {id: nombre}."""
    lista = _llamar(s, "mantenedor", "allEstados", []) or []
    return {e["estdId"]: e.get("estdEstado") for e in lista if isinstance(e, dict) and e.get("estdId") is not None}


def _peticion(p: dict, nombres: dict[int, str]) -> dict:
    if not isinstance(p, dict) or p.get("_clase") != "PeticionTo" or not p.get("petcId"):
        raise SIINoDisponible("La aplicación de peticiones del SII cambió de forma (PeticionTo).")
    historial = []
    for e in sorted((x for x in p.get("historial") or [] if isinstance(x, dict)),
                    key=lambda x: (x.get("etptInicioVigencia") or 0, x.get("etptId") or 0), reverse=True):
        historial.append({"id": e.get("etptId"), "fecha": _fecha(e.get("etptInicioVigencia")),
                          "estado_id": e.get("estdId"), "estado": nombres.get(e.get("estdId")),
                          "mensaje": e.get("etptMensajeEvento"), "funcionario": _funcionario(e.get("funcionario"))})
    actual = historial[0] if historial else {}
    materia = p.get("materia") if isinstance(p.get("materia"), dict) else {}
    asignado = next((h["funcionario"] for h in historial if h["funcionario"]), None)
    return {
        "id": p["petcId"], "folio": p.get("petcFolio"), "materia": materia.get("matrMateria"), "materia_id": p.get("matrId"),
        "texto": p.get("petcObservaciones"), "fecha_ingreso": _fecha(p.get("petcFechaRecepcion")),
        "ultima_modificacion": _fecha(p.get("petcUltimaModif")),
        "medio": MEDIOS.get(p.get("petcMedioIngreso"), p.get("petcMedioIngreso")),
        "estado_id": actual.get("estado_id"), "estado": actual.get("estado"), "estado_fecha": actual.get("fecha"),
        "funcionario": asignado, "rut_mandatario": p.get("petcRutMandatario"),
        "historial": historial,
    }


def peticiones(s: SesionSII, rut: str, dv: str) -> dict:
    """Las peticiones administrativas del RUT de login, cada una con su historial (más reciente primero)."""
    if rut != s.rut:
        raise SinAutorizacion("Las peticiones administrativas solo se leen con el RUT con que se inicia sesión.")
    nombres = estados(s)
    lista = _llamar(s, "peticion", "peticionesUsuario", [(ENTERO, int(rut)), (TEXTO, dv)]) or []
    salida = [_peticion(p, nombres) for p in lista]
    salida.sort(key=lambda p: p["fecha_ingreso"] or "", reverse=True)
    return {"rut": f"{rut}-{dv}", "peticiones": salida, "estados": [{"id": k, "nombre": v} for k, v in sorted(nombres.items())]}
