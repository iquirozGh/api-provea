"""Situación tributaria del contribuyente según Mi SII, y su registro de accesos.

Situación junta cuatro secciones:
- `opc=118` cumplimiento: "Cumple sus obligaciones tributarias" + requisitos evaluados.
- `opc=28` observaciones/anotaciones vigentes (p. ej. 4310 "no ha presentado su F29"). Ojo:
  puede haber una anotación aunque el cumplimiento diga "Cumple" (visto en la práctica).
- `client001 OPT=8` situaciones registradas (autorizaciones, obligaciones; tabla HTML).
- `opc=34` propiedades con sus cuotas de contribuciones (VENCIDA / PORVENCER).

Todo es del RUT de login (Mi SII no consulta otro RUT).
"""
from services.sii import misii
from services.sii.sesion import SesionSII, SinAutorizacion

SIN_OBSERVACIONES = 97          # codigo de opc=28 cuando no hay anotaciones


def _solo_login(s: SesionSII, rut: str) -> None:
    if rut != s.rut:
        raise SinAutorizacion("Mi SII solo entrega datos del RUT con que se inicia sesión.")


def _cumplimiento(s: SesionSII) -> dict:
    js = misii.carta(s, "opc=118")
    requisitos = [{
        "codigo": a.get("atrCodigo"),
        "titulo": a.get("titulo"),
        "cumple": str(a.get("cumple") or "").upper() == "SI",
    } for a in js.get("atributos") or []]
    estado = js.get("estado")
    return {
        "estado": estado,
        "cumple": all(r["cumple"] for r in requisitos) and not (estado or "").lower().startswith("no "),
        "requisitos": requisitos,
    }


def _observaciones(s: SesionSII) -> list[dict]:
    js = misii.carta(s, "opc=28")
    if js.get("codigo") == SIN_OBSERVACIONES:
        return []
    return [{
        "codigo": o.get("taltCodigo"),
        "desde": misii.fecha(o.get("fechaActivacion")),
        "cantidad": o.get("cantTaltCodigo"),
        "descripcion": misii.texto(o.get("glosaSubstr")),
        "accion": misii.texto(o.get("accionStr")),
    } for o in js.get("objSalida") or []]


def _situaciones(s: SesionSII) -> list[dict]:
    return [{"fecha": misii.fecha(f[0]), "situacion": f[1], "descripcion": f[2], "accion_sugerida": f[3]}
            for f in misii.tabla(misii.client(s, "OPT=8&VIEW=1")) if len(f) >= 4]


def _contribuciones(s: SesionSII) -> list[dict] | None:
    js = misii.carta(s, "opc=34&VIEW=1")
    if (js.get("metaData") or {}).get("errors"):
        return None                       # el servicio de bienes raíces no respondió bien
    salida = []
    for p in (js.get("data") or {}).values():
        cuotas = sorted(({
            "anio": c.get("agno"),
            "cuota": c.get("cuota"),
            "vencimiento": misii.fecha(c.get("fechaVencimiento")),
            "condicion": c.get("condicion"),
            "monto": c.get("totalPago") or 0,
        } for c in (p.get("cuotas") or {}).values()), key=lambda c: (c["anio"] or 0, c["cuota"] or 0))
        salida.append({
            "rol": p.get("rol"),
            "comuna": p.get("descripcionComuna"),
            "direccion": misii.texto(p.get("direccion")),
            "destino": p.get("destino"),
            "propietario": p.get("propietario"),
            "cuotas": cuotas,
            "vencido": sum(c["monto"] for c in cuotas if c["condicion"] == "VENCIDA"),
        })
    return salida


def situacion(s: SesionSII, rut: str, dv: str) -> dict:
    """Semáforo: rojo = no cumple o tiene anotaciones; amarillo = contribuciones vencidas."""
    _solo_login(s, rut)
    cumplimiento = _cumplimiento(s)
    observaciones = _observaciones(s)
    contribuciones = _contribuciones(s)
    vencido = sum(p["vencido"] for p in contribuciones or [])
    motivos = []
    if not cumplimiento["cumple"]:
        motivos.append(cumplimiento["estado"] or "No cumple sus obligaciones tributarias")
    motivos += [f"Anotación {o['codigo']}: {o['descripcion']}" for o in observaciones]
    if vencido:
        motivos.append(f"Contribuciones vencidas por ${vencido:,}".replace(",", "."))
    semaforo = ("rojo" if (not cumplimiento["cumple"] or observaciones) else "amarillo" if vencido else "verde")
    return {
        "rut": f"{rut}-{dv}",
        "semaforo": semaforo,
        "motivos": motivos,
        "cumplimiento": cumplimiento,
        "observaciones": observaciones,
        "situaciones": _situaciones(s),
        "contribuciones": contribuciones,
    }


def accesos(s: SesionSII, rut: str, dv: str, pagina: int, por_pagina: int) -> dict:
    """Registro de ingresos con la clave (más recientes primero). pagina desde 1."""
    _solo_login(s, rut)
    js = misii.carta(s, f"opc=117&VIEW=1&page={pagina - 1}&size={por_pagina}")
    h = js.get("historyDtos") or {}
    return {
        "rut": f"{rut}-{dv}",
        "total": h.get("totalElements") or 0,
        "pagina": pagina,
        "paginas": h.get("totalPages") or 0,
        "accesos": [{
            "fecha_hora": a.get("fechaHora"),
            "origen": a.get("origen"),
            "ip": a.get("ipOrigen"),
            "evento": a.get("evento"),
            "codigo": a.get("codigo"),
            "detalle": a.get("descripcion"),
        } for a in h.get("content") or []],
    }
