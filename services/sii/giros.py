"""Cuenta corriente de giros del SII («Consulta y Pago de Giros»): multas de DJ, giros de renta (F22) y otros que la
consulta GWT de giros de impuestos (integral.giros, F29/F50) no trae.

Fuente: API JSON de www2.sii.cl/pagogiro-ms (app pagogiro-ui). NO recibe RUT: entrega la cuenta del RUT con que se
inició sesión. Solo lectura: `listar-ctacte` (la cuenta) y `pagobanco-pdf` («Imprimir giro»: el giro reliquidado a hoy,
con la condonación vigente). NUNCA se llama a `pagar-giros` ni `valida-pago-trx`.

Forma real (vista el 14-nov-2026 en 5 empresas): el monto adeudado está en `montoDeudaActual`/`deudaNeta`;
`totalPagar` y `totalGiro` vienen "0" hasta reliquidar; `fecEmision` "dd-mm-aaaa"; `emisor` es el negocio
("DDJJ Renta", "Operación Renta"…). La NATURALEZA del giro (p. ej. «Por Declaracion Jurada F1947 Folio DJ = 3264946
presentada Fuera de Plazo - AT 2026») y la condonación solo están en el giro impreso: se lee el PDF en memoria y se
descarta (no se guarda).
"""
import base64
import io
import re

import httpx

from services.sii.sesion import SesionExpirada, SesionSII, SIINoDisponible, SinAutorizacion, sesion_rechazada

URL = "https://www2.sii.cl/pagogiro-ms/api/listar-ctacte"
URL_IMPRIMIR = "https://www2.sii.cl/pagogiro-ms/api/pagobanco-pdf"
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


def _fecha(v) -> str | None:
    """'11-04-2026' o '11/04/2026' → '2026-04-11'; '2026-04-11…' tal cual; 00/00/0000 → None."""
    t = str(v or "").strip()
    m = re.fullmatch(r"(\d{2})[-/](\d{2})[-/](\d{4})", t)
    if m:
        return None if m.group(3) == "0000" else f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return t[:10] if re.match(r"\d{4}-\d{2}-\d{2}", t) else None


def _giro(g: dict) -> dict:
    deuda = _monto(_primero(g, "montoDeudaActual", "deudaNeta"))
    total = _monto(_primero(g, "totalPagar"))
    return {
        "folio": str(_primero(g, "folio", "folioGiro", "nroGiro") or ""),
        "formulario": _primero(g, "tipo", "formulario", "form"),
        "negocio": _primero(g, "emisor"),
        "negocio_codigo": _primero(g, "negCodigo"),
        "periodo": str(_primero(g, "periodoTributario") or "") or None,
        "codigo": _primero(g, "codigoParcial"),
        "fecha_emision": _fecha(_primero(g, "fecEmision", "fechaEmision")),
        "fecha_vencimiento": _fecha(_primero(g, "fecVencimiento", "fechaVencimiento")),
        "estado": _primero(g, "estado", "estadoGiro"),
        "en_proceso": (g.get("enProceso") or "").upper() == "SI",
        "moneda": _primero(g, "moneda", "codMoneda") or "CLP",
        "saldo": deuda or total,
        "detalle": None,
        "sii": g,
    }


# ── Giro impreso (PDF): naturaleza, recargos y condonación ───────────
def _n(t: str | None) -> int:
    return _monto(t) if t else 0


def detalle_impreso(texto: str) -> dict:
    """Lee el texto del giro impreso (pypdf). Función pura: cada dato va junto a su código del formulario 21/45."""
    t = texto.replace("\r", "")
    d: dict = {}
    m = re.search(r"Glosa\n(.*?)\nC.digo de Unidad", t, re.S)
    d["glosa"] = " ".join(m.group(1).split()) if m else None
    m = re.search(r"\n015\n(\d{2}/\d{2}/\d{4})\n", t)
    d["vencimiento_legal"] = _fecha(m.group(1)) if m else None
    m = re.search(r"\n(?:115|415)\n(\d{2})/(\d{4})\n", t)
    d["periodo"] = f"{m.group(2)}{m.group(1)}" if m else None
    m = re.search(r"\n815\n(\d{2}/\d{2}/\d{4})", t)
    d["reliquidado"] = _fecha(m.group(1)) if m else None
    m = re.search(r"\n020\n017\n215\n500\n\s*(\d+)\n\s*(\d+)\n\s*(\d{2}/\d{2}/\d{4})", t)
    d["formulario_origen"], d["folio_origen"] = (int(m.group(1)), m.group(2)) if m else (None, None)
    m = re.search(r"\n060\n922\n915\n\s*(\d+)\n\s*(\d*)\n\s*(\d{2}/\d{2}/\d{4})?", t)
    d["condonacion_pct"] = int(m.group(1)) if m else None
    d["condonacion_hasta"] = _fecha(m.group(3)) if m and m.group(3) else None
    m = re.search(r"Detalle de Impuesto o Multa a Pagar\n(.*?)\nTotal Giro", t, re.S)
    d["conceptos"] = [{"concepto": " ".join(c.split()), "codigo": int(cod), "monto": _n(monto)}
                      for c, cod, monto in re.findall(r"(.+?)\s(\d{2,4})\s([\d.]+)\s\(\+\)\n?", m.group(1), re.S)] if m else []
    m = re.search(r"\n091\n092\n093\n795\n\s*([\d.]+)\n\s*([\d.]+)\n\s*([\d.]+)\n\s*([\d.]+)", t)
    d["giro"], d["reajuste"], d["interes_multa"], d["condonacion"] = (_n(m.group(i)) for i in range(1, 5)) if m else (None,) * 4
    m = re.search(r"Total a Pagar 094\s+([\d.]+)", t)
    d["total_pagar"] = _n(m.group(1)) if m else None
    d["naturaleza"] = naturaleza(d["glosa"], d["conceptos"])
    return d


def naturaleza(glosa: str | None, conceptos: list[dict]) -> dict | None:
    """Clasificación legible del giro a partir de la glosa (o del concepto si la glosa no la trae)."""
    g = glosa or ""
    m = re.search(r"Declaraci.n Jurada F(\d+) Folio DJ = (\d+) presentada Fuera de Plazo - AT (\d{4})", g, re.I)
    if m:
        return {"tipo": "dj_fuera_de_plazo", "texto": f"Multa DJ {m.group(1)} fuera de plazo · AT {m.group(3)}",
                "dj": int(m.group(1)), "folio_dj": m.group(2), "anio_tributario": int(m.group(3))}
    if conceptos:
        return {"tipo": "otro", "texto": conceptos[0]["concepto"]}
    return {"tipo": "otro", "texto": g} if g else None


def _texto_pdf(contenido: bytes) -> str:
    from pypdf import PdfReader
    return PdfReader(io.BytesIO(contenido)).pages[0].extract_text() or ""


def _imprimir(s: SesionSII, g: dict) -> dict | None:
    """«Imprimir giro» (reliquida a hoy) y lee el PDF en memoria. Un fallo deja el giro sin detalle, no corta la lista."""
    try:
        r = s.client.post(URL_IMPRIMIR, json=g, headers=HEADERS, follow_redirects=False)
        if sesion_rechazada(r):
            raise SesionExpirada("La sesión del SII venció.")
        r.raise_for_status()
        contenido = base64.b64decode((r.json() or {}).get("filecontent") or "")
        return detalle_impreso(_texto_pdf(contenido)) if contenido else None
    except SesionExpirada:
        raise
    except Exception:  # noqa: BLE001 — PDF ilegible o el SII no lo generó: se entrega el giro sin detalle
        return None


def multas(s: SesionSII, rut: str, dv: str, detalle: bool = True) -> dict:
    """Solo para el RUT de login. Con `detalle`, imprime cada giro (en memoria) para su naturaleza y condonación."""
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
    crudos = [g for g in (js.get("listCuentaCorriente") or []) if isinstance(g, dict)]
    giros = []
    for g in crudos:
        giro = _giro(g)
        if detalle and g.get("isPrintGiro") is not False and (giro["estado"] or "").upper() != "PAGADO":
            giro["detalle"] = _imprimir(s, g)
        giros.append(giro)
    return {
        "rut": f"{rut}-{dv}",
        "giros": giros,
        "total_saldo": sum(g["saldo"] for g in giros),
        "total_pagar_sii": sum((g["detalle"] or {}).get("total_pagar") or g["saldo"] for g in giros),
    }
