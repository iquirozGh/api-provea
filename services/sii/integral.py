"""Consulta Integral del F29 (7 años) y Giros de impuestos (F29/F50), por GWT-RPC y sin navegador.

Las dos páginas del SII son aplicaciones GWT (ver services/sii/gwt.py: políticas, estructura y nombres de los campos
se leen del JavaScript público de cada aplicación). Solo para el RUT de login.

Consulta Integral (`sifmConsultaInternet`, SvcConsulta.getInfoIntegral): por cada mes y año, la declaración vigente
(folio, fecha, con/sin pago) y su estado de fiscalización. El estado es la PRIMERA LETRA (o prefijo) del código de la
declaración (p. ej. «OPVPHHA» → «O» = sin observaciones); los textos son los mismos que muestra el SII (tabla del
fragmento diferido de la aplicación). Un mes sin declaración hasta el período vigente = «-».

Giros (`rfiInternet`, FormularioFacade.findGiros): por año, los giros emitidos con saldo, vencimiento, montos
(giro, reajustes, intereses y multas, total con recargo), conceptos y eventos (emisión, aprobación, pago).
"""
from __future__ import annotations

import re
from datetime import date, datetime

import httpx

from services.sii import gwt
from services.sii.sesion import SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion, sesion_rechazada

BASE_INTEGRAL = "https://www4.sii.cl/sifmConsultaInternet/"
BASE_GIROS = "https://www4.sii.cl/rfiInternet/"
SVC_CONSULTA = "cl.sii.sdi.diii.sifmConsulta.web.client.consulta.service.SvcConsulta"
FACADE = "cl.sii.sdi.dim.rfi.web.client.service.FormularioFacade"
_DTO_RUT = "cl.sii.sdi.diii.sifmConsulta.web.client.consulta.dto.RutDto/"
_DTO_LOG = "cl.sii.sdi.sifm.commons.to.parser.LogAuditoriaDTO/"
ANIOS = 7

# Estados de la celda (tabla fija de la aplicación del SII; se compara por prefijo, el más largo primero).
ESTADOS = {
    "O": "Declaración sin observaciones.",
    "S": "Declaración sin observaciones.",
    "J": "Declaración con observaciones justificadas en la Unidad del SII.",
    "NFPG": "Existen datos guardados por el fiscalizador con giro emitido.",
    "NFP": "Existen datos guardados por el fiscalizador, para declarar puedes retomar los datos desde Internet. "
           "Si no, se generará un giro a las 20:00 hrs.",
    "ND": "De acuerdo a la información en las bases del SII, debes presentar tu declaración de IVA (F29).",
    "Y": "Producto de nueva información en las bases del SII, se ha detectado que tu declaración presenta observaciones.",
    "I": "Declaración con observaciones, respecto a la información en las bases del SII y la proporcionada por ti "
         "y/o terceros.",
    "N": "Declaración sin procesar por el SII.",
    "PECE": "Formulario con pago PEC que está siendo procesado por la Institución Financiera.",
    "PEC": "Formulario con pago PEC pendiente de envío, puede ser anulado desde internet.",
    "P": "Declaración procesada por el SII.",
    "U": "Declaración recibida a través de Upload.",
    "-": "Periodo sin declaración, haz clic para ingresar al formulario.",
}
# Qué estados son «con observaciones» (lo que el estudio debe revisar) y cuáles piden declarar.
CON_OBSERVACIONES = {"J", "NFPG", "NFP", "Y", "I"}
PIDE_DECLARAR = {"ND", "-"}


def _estado(codigo: str | None) -> str:
    if not codigo:
        return "-"
    for k in sorted(ESTADOS, key=len, reverse=True):
        if k != "-" and codigo.startswith(k):
            return k
    return codigo[:1]


def _llamar(s: SesionSII, base: str, nombre: str, servicio: str, interfaz: str, metodo: str, args: list):
    """Llamada GWT con el cliente de la sesión. Si el módulo cambió (versión nueva del SII), se recarga una vez."""
    for intento in (0, 1):
        try:
            m = gwt.modulo(s.client, base, nombre, renovar=bool(intento))
            return m.llamar(s.client, servicio, interfaz, metodo, args)
        except gwt.ErrorGWT as exc:
            r = getattr(exc, "respuesta", None)
            if r is not None and (sesion_rechazada(r) or "AUT2000" in r.text[:3000]):
                raise SesionExpirada("La sesión del SII venció.") from None
            if r is not None and r.text.startswith("//EX"):
                raise SIINoDisponible("El SII respondió con un error en la consulta.") from None
            if intento:
                raise SIINoDisponible(f"La aplicación del SII cambió o respondió con error ({exc}).") from None
        except httpx.HTTPError as exc:
            raise SIINoDisponible(f"El SII no respondió ({type(exc).__name__}).") from None
    raise AssertionError("inalcanzable")


def _firma(m: gwt.Modulo, prefijo: str) -> str:
    """Firma completa de una clase que el cliente envía (el número de serialización cambia con la versión)."""
    f = re.search(re.escape(prefijo) + r"\d+", m.js)
    if not f:
        raise SIINoDisponible("La aplicación del SII cambió: no se encontró la clase del pedido.")
    return f.group(0)


# ── Consulta Integral F29 ────────────────────────────────────────────
def _validar_estado(e: dict) -> list:
    c = e.get("_campos") or []
    if len(c) != 21 or not (isinstance(c[16], int) and 190001 <= c[16] <= 299912) or not isinstance(c[15], int):
        raise SIINoDisponible("La Consulta Integral del SII cambió de forma (EstadoFormulariosDTO).")
    return c


def integral(s: SesionSII, rut: str, dv: str, hasta: int | None = None, anios: int = ANIOS) -> dict:
    """Estado de fiscalización de cada F29 en los últimos `anios` años (hasta el año `hasta`). Solo RUT de login."""
    if rut != s.rut:
        raise SinAutorizacion("La Consulta Integral solo entrega los datos del RUT con que se inicia sesión.")
    hasta = hasta or date.today().year
    m = gwt.modulo(s.client, BASE_INTEGRAL, "sifmConsulta")
    log = [("string", "106"), ("string", "DIFM2008_SIFM"), ("string", "203"), ("string", dv), ("string", dv),
           ("string", ""), ("string", "3600"), ("int", int(rut)), ("int", int(rut)), ("string", "C"), ("string", ""),
           ("mapa", None)]
    args = [("string", "IVAEXP"), ("I", hasta), ("I", anios), (_firma(m, _DTO_RUT), [("C", dv), ("J", int(rut))]),
            ("string", "DPS"), ("string", None), (_firma(m, _DTO_LOG), log), ("string", "")]
    r = _llamar(s, BASE_INTEGRAL, "sifmConsulta", "svcConsulta", SVC_CONSULTA, "getInfoIntegral", args)
    if not isinstance(r, dict) or len(r.get("_campos") or []) != 2:
        raise SIINoDisponible("La Consulta Integral del SII cambió de forma (ResumenDeclaracionesTo).")
    formularios, periodo_vigente = r["_campos"]
    periodo_vigente = int(periodo_vigente or 0)
    periodos = []
    for f in formularios or []:
        c = f.get("_campos") if isinstance(f, dict) else None
        if not c or len(c) < 4 or str(c[0]) != "29" or not isinstance(c[3], dict):
            continue
        for mes, dto_mes in c[3].items():
            # El SII puede traer un «mes 13» vacío (contribuyentes sin F29 en el período consultado, nov-2026) o meses
            # sin datos: se ignoran (antes la API caía con 500 y el portal perdía toda la revisión semanal).
            campos = dto_mes.get("_campos") if isinstance(dto_mes, dict) else None
            if not str(mes).isdigit() or not 1 <= int(mes) <= 12 or not campos or len(campos) < 5:
                continue
            celdas = campos[4] or []
            for i, e in enumerate(celdas):
                anio = hasta - i
                periodo = anio * 100 + int(mes)
                if e is None:
                    if periodo > periodo_vigente:
                        continue
                    periodos.append({"periodo": str(periodo), "estado": "-", "texto": ESTADOS["-"], "declarada": False,
                                     "con_observaciones": False, "pide_declarar": True, "folio": None,
                                     "fecha_presentacion": None, "con_pago": None, "estado_sii": None, "codigo": None})
                    continue
                v = _validar_estado(e)
                est = _estado(v[19])
                periodos.append({
                    "periodo": str(v[16]),
                    "estado": est,
                    "texto": ESTADOS.get(est),
                    "declarada": True,
                    "con_observaciones": est in CON_OBSERVACIONES,
                    "pide_declarar": est in PIDE_DECLARAR,
                    "folio": v[15],
                    "fecha_presentacion": str(v[14])[:19] if v[14] else None,
                    "con_pago": {"DRCP": True, "DRSP": False}.get(v[4]),
                    "estado_sii": v[2],
                    "codigo": v[19],
                })
    periodos.sort(key=lambda p: p["periodo"])
    return {
        "rut": f"{rut}-{dv}",
        "periodo_vigente": str(periodo_vigente) if periodo_vigente else None,
        "anios": anios,
        "periodos": periodos,
        "con_observaciones": [p["periodo"] for p in periodos if p["con_observaciones"]],
        "sin_declaracion": [p["periodo"] for p in periodos if p["pide_declarar"]],
    }


# ── Giros de impuestos ───────────────────────────────────────────────
def _fecha_ddmmaaaa(t: str | None) -> str | None:
    t = (t or "").strip().replace("/", "")
    try:
        return datetime.strptime(t[:8], "%d%m%Y").date().isoformat()
    except ValueError:
        return None


def _monto(v) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def _ms_a_fecha(ms) -> str | None:
    """Milisegundos → AAAA-MM-DD en hora local (el servicio corre con TZ=America/Santiago)."""
    if not isinstance(ms, int) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000).date().isoformat()


def _giro(g: dict) -> dict:
    if "efrmFolio" not in g or "efrmPeriodo" not in g:
        raise SIINoDisponible("Los giros del SII cambiaron de forma (FormularioInterno sin nombres de campos).")
    detalle = {}
    for k, d in (g.get("mapaCodigosDetalle") or {}).items():
        if isinstance(d, dict) and d.get("glosa"):
            detalle[int(k)] = {"glosa": d["glosa"].strip(), "valor": d.get("dfrmValor"), "tipo": d.get("tipoDato")}
    monto = lambda c: _monto(detalle[c]["valor"]) if c in detalle else None      # noqa: E731
    periodo = str(g["efrmPeriodo"])
    return {
        "periodo": periodo,
        "folio": g["efrmFolio"],
        "formulario": g.get("tfrmCodigoOrigen"),
        "formulario_asociado": g.get("tfrmCodigoAsociado"),
        "fecha_emision": _fecha_ddmmaaaa(g.get("efrmFechaStr")),
        "fecha_vencimiento": _fecha_ddmmaaaa((detalle.get(15) or {}).get("valor")),
        "estado": (g.get("etfrDescWebFisc") or "").strip() or None,
        "moneda": g.get("moneda"),
        "saldo": g.get("efrmSaldoDeudor"),
        "montos": {"giro": monto(91), "reajustes": monto(92), "intereses_multas": monto(93),
                   "total_con_recargo": monto(94), "condonacion_pct": (detalle.get(89) or {}).get("valor")},
        "conceptos": [{"concepto": (c.get("cfrmNombre") or "").strip(), "codigo": c.get("dfrmCodigo"),
                       "monto": _monto(c.get("dfrmValor"))} for c in g.get("conceptosGiros") or [] if isinstance(c, dict)],
        "eventos": sorted(({"fecha": _ms_a_fecha(e.get("evfrFecha")), "evento": (e.get("accfDescWebCont") or "").strip(),
                            "codigo": e.get("accdCodigo")} for e in g.get("eventosFormulario") or [] if isinstance(e, dict)),
                          key=lambda e: e["fecha"] or ""),
        "detalle": [{"codigo": k, **v} for k, v in sorted(detalle.items())],
    }


def giros_anio(s: SesionSII, rut: str, dv: str, anio: int) -> list[dict]:
    args = [("int", anio), ("int", None), ("long", None), ("int", int(rut)), ("string", dv), ("bool", False)]
    r = _llamar(s, BASE_GIROS, "rfi", "formularioFacade", FACADE, "findGiros", args)
    return [_giro(g) for g in (r or []) if isinstance(g, dict)]


def giros(s: SesionSII, rut: str, dv: str, anio: int | None = None, anios: int = ANIOS) -> dict:
    """Giros de impuestos de un año, o de los últimos `anios` (año en curso incluido). Solo RUT de login."""
    if rut != s.rut:
        raise SinAutorizacion("La consulta de giros solo entrega los del RUT con que se inicia sesión.")
    lista = [anio] if anio else [date.today().year - i for i in range(anios)]
    salida = []
    for a in lista:
        salida += giros_anio(s, rut, dv, a)
    salida.sort(key=lambda g: (g["periodo"], str(g["folio"])))
    return {
        "rut": f"{rut}-{dv}",
        "anios": sorted(lista),
        "giros": salida,
        "con_saldo": [g["folio"] for g in salida if g["saldo"]],
        "total_saldo": sum(g["saldo"] or 0 for g in salida),
    }
