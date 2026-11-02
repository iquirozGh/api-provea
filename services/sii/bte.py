"""Boletas de prestación de servicios de terceros (BTE) que EMITIÓ el contribuyente.

La BTE la emite la empresa a nombre de quien le prestó el servicio y no tiene
inicio de actividades; la empresa retiene el impuesto. Es gasto, como una BHE recibida.

Fuente: informe mensual de zeus.sii.cl (tabla HTML hecha en el servidor), paginado
("Página X de Y"). El informe NO recibe RUT: entrega las BTE del RUT con que se
inició sesión, y lo muestra en el encabezado ("RUT: 18459041-7").

Rarezas del SII observadas:
- Sin sesión no redirige: responde 200 con "Usted no se encuentra autenticado".
- zeus.sii.cl corta conexiones seguido (~1 de cada 5 desde el VPS) → reintentos.
"""
import html as html_lib
import re
import time

import httpx

from services.sii.honorarios import HEADERS_HTML, MAX_PAGINAS, _entero, _fecha_iso
from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion

URL = "https://zeus.sii.cl/cvc_cgi/bte/bte_indiv_cons2"
INTENTOS = 4          # desde el VPS zeus corta ~1 de cada 5 conexiones
PAUSA_REINTENTO = 1.5
SIN_SESION = "no se encuentra autenticado"


def _texto(celda: str) -> str:
    return html_lib.unescape(re.sub(r"<[^>]+>", "", celda)).strip()


def _boletas(html: str) -> list[dict]:
    """Filas de 12 celdas cuyo N° es numérico (descarta encabezados y totales)."""
    salida = []
    for fila in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I):
        c = [_texto(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", fila, re.S | re.I)]
        if len(c) != 12 or not c[1].isdigit():
            continue
        estado = c[2].upper()
        salida.append({
            "folio": int(c[1]),
            "estado": estado,
            "anulada": not estado.startswith("VIG"),
            "fecha": _fecha_iso(c[3]),
            "fecha_emision": _fecha_iso(c[6]),
            # "Receptor" en el informe del SII = quien prestó el servicio.
            "prestador_rut": c[7] or None,
            "prestador_nombre": c[8] or None,
            "bruto": _entero(c[9]),
            "retencion": _entero(c[10]),
            "liquido": _entero(c[11]),
        })
    return salida


def _pagina(s: SesionSII, periodo: str, pagina: int) -> httpx.Response:
    params = {"DIA": 1, "MESM": periodo[4:], "ANOM": periodo[:4], "TIPO": "mensual",
              "AUTEN": "RUTCLAVE", "CNTR": 1, "PAGINA": pagina}
    for intento in range(INTENTOS):
        try:
            return s.client.get(URL, params=params, headers=HEADERS_HTML, follow_redirects=False)
        except httpx.HTTPError as exc:
            if intento == INTENTOS - 1:
                raise SIINoDisponible(f"El informe de BTE no respondió ({type(exc).__name__}).") from None
            time.sleep(PAUSA_REINTENTO)


def emitidas(s: SesionSII, rut: str, dv: str, periodo: str) -> dict:
    """periodo = 'AAAAMM'. Solo para el RUT de login. Totales sin anuladas."""
    if rut != s.rut:
        raise SinAutorizacion("El informe de BTE del SII solo entrega las del RUT con que se inicia sesión.")
    boletas: dict[int, dict] = {}
    pagina, total_paginas = 1, 1
    while pagina <= min(total_paginas, MAX_PAGINAS):
        r = _pagina(s, periodo, pagina)
        if r.status_code in (301, 302, 303):
            raise SesionExpirada("El SII pidió volver a iniciar sesión en BTE.")
        if r.status_code != 200:
            raise SIINoDisponible(f"El informe de BTE respondió HTTP {r.status_code}.")
        r.encoding = "iso-8859-1"
        html = r.text
        if SIN_SESION in html:
            raise SesionExpirada("El SII dio por vencida la sesión en BTE.")
        rut_informe = re.search(r"RUT:.*?<b>\s*(\d+)-[\dkK]\s*</b>", html, re.S)
        if not rut_informe or "Total Boletas" not in html:
            raise ErrorSII("El SII no entregó el informe de BTE.")
        if rut_informe.group(1) != rut:
            raise SinAutorizacion(f"El SII entregó el informe de otro RUT, no del {rut}-{dv}.")
        m = re.search(r"P(?:á|&aacute;)gina\s+\d+\s+de\s+(\d+)", html)
        total_paginas = int(m.group(1)) if m else 1
        for b in _boletas(html):
            boletas.setdefault(b["folio"], b)
        pagina += 1
    lista = sorted(boletas.values(), key=lambda b: b["folio"])
    vigentes = [b for b in lista if not b["anulada"]]
    return {
        "rut": f"{rut}-{dv}",
        "periodo": periodo,
        "boletas": lista,
        "totales": {
            "vigentes": len(vigentes),
            "anuladas": len(lista) - len(vigentes),
            "bruto": sum(b["bruto"] for b in vigentes),
            "retencion": sum(b["retencion"] for b in vigentes),
            "liquido": sum(b["liquido"] for b in vigentes),
        },
    }
