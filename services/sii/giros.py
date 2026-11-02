"""Giros de multas / infracciones vigentes (cuenta corriente de "Pago de Giros").

Fuente: API JSON de www2.sii.cl/pagogiro-ms. NO recibe RUT: entrega la cuenta del RUT
con que se inició sesión. Sin período (es la cuenta corriente vigente).

Ojo: aún no hay una empresa con multas para ver la forma exacta de cada giro. Se mapean
los nombres probables (los mismos que tolera ContaBach) y se devuelve además el giro
tal cual (`sii`) para no perder nada hasta confirmarlo con un caso real.
"""
import httpx

from services.sii.sesion import SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion, sesion_rechazada

URL = "https://www2.sii.cl/pagogiro-ms/api/listar-ctacte"
HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www2.sii.cl/pagogiro-ui/",
    "Origin": "https://www2.sii.cl",
}


def _primero(d: dict, *claves):
    for k in claves:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _monto(v) -> int:
    if v in (None, ""):
        return 0
    try:
        return int(round(float(str(v).replace("$", "").replace(".", "").replace(",", ".").strip())))
    except ValueError:
        return 0


def _giro(g: dict) -> dict:
    emision = _primero(g, "fechaEmision", "fecEmision", "fechaEmis")
    vence = _primero(g, "fechaVencimiento", "fecVencimiento", "fechaVcto")
    return {
        "folio": str(_primero(g, "folioGiro", "folio", "nroGiro") or ""),
        "formulario": _primero(g, "formulario", "form"),
        "fecha_emision": str(emision)[:10] if emision else None,
        "fecha_vencimiento": str(vence)[:10] if vence else None,
        "estado": _primero(g, "estado", "estadoGiro"),
        "moneda": _primero(g, "moneda", "codMoneda") or "CLP",
        "saldo": _monto(_primero(g, "totalPagar", "saldo", "monto", "montoTotal")),
        "sii": g,
    }


def multas(s: SesionSII, rut: str, dv: str) -> dict:
    """Solo para el RUT de login."""
    if rut != s.rut:
        raise SinAutorizacion("La cuenta de giros del SII solo entrega la del RUT con que se inicia sesión.")
    try:
        r = s.client.get(URL, headers=HEADERS, follow_redirects=False)
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        js = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SIINoDisponible(f"Pago de giros no respondió ({type(exc).__name__}).") from None
    contribuyente = js.get("contribuyente") or {}
    if str(contribuyente.get("rut") or rut) != rut:
        raise SinAutorizacion(f"El SII entregó la cuenta de otro RUT, no del {rut}-{dv}.")
    giros = [_giro(g) for g in (js.get("listCuentaCorriente") or []) if isinstance(g, dict)]
    return {
        "rut": f"{rut}-{dv}",
        "giros": giros,
        "total_saldo": sum(g["saldo"] for g in giros),
    }
