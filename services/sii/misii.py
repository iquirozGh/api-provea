"""Acceso común a "Mi SII" (misiir.sii.cl): las secciones que la página carga por AJAX.

Dos puertas, ambas por POST con formulario (por GET responden un PDF de error):
- `CViewCarta.cgi` con `opc=N` → JSON. Sin sesión: 200 `{"codigoResp": -2, ...}`.
- `client001.cgi` con `OPT=N` → fragmento HTML (UTF-8) con una tabla. Sin sesión: una
  página que carga los scripts de login de /AUT2000/.
"""
import html as html_lib
import json
import re
from datetime import datetime

import httpx

from services.sii.sesion import ErrorSII, SesionExpirada, SesionSII, SIINoDisponible

BASE = "https://misiir.sii.cl/cgi_misii"
URL_HOME = f"{BASE}/siihome.cgi"
HEADERS = {
    "Accept": "application/json, text/javascript, text/html, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Referer": URL_HOME,
}
_ERROR_SII = re.compile(r"C(?:ó|&oacute;)digo de error:\s*([-\d.]+)")


def _post(s: SesionSII, cgi: str, params: str) -> httpx.Response:
    try:
        r = s.client.post(f"{BASE}/{cgi}", content=params, headers=HEADERS)
        r.raise_for_status()
        return r
    except httpx.HTTPError as exc:
        raise SIINoDisponible(f"Mi SII no respondió ({type(exc).__name__}).") from None


def portada(s: SesionSII) -> dict:
    """`DatosCntrNow` de la portada: contribuyente, direcciones y atributos. La página se
    declara ISO-8859-1 pero este JSON viene en UTF-8. Sin sesión, la portada no lo trae."""
    try:
        r = s.client.get(URL_HOME, headers={"Accept": "text/html"})
        r.raise_for_status()
    except httpx.HTTPError as exc:
        raise SIINoDisponible(f"Mi SII no respondió ({type(exc).__name__}).") from None
    m = re.search(rb"DatosCntrNow\s*=\s*(\{.*?\});\s*\n", r.content, re.S)
    if not m:
        raise SesionExpirada("Mi SII no entregó los datos del contribuyente (¿sesión vencida?).")
    try:
        return json.loads(m.group(1).decode("utf-8", "replace"))
    except ValueError:
        raise ErrorSII("Mi SII cambió el formato de los datos del contribuyente.") from None


def actividades(ficha: dict) -> list[dict]:
    """Actividades vigentes de la ficha opc=112 (sin la fila de relleno 'no posee')."""
    return [a for a in ficha.get("actEcos") or [] if isinstance(a, dict) and str(a.get("codigoError", "0")) == "0"]


def carta(s: SesionSII, params: str) -> dict:
    """JSON de `CViewCarta.cgi` (p. ej. 'opc=118')."""
    r = _post(s, "CViewCarta.cgi", params)
    try:
        js = json.loads(r.content.decode("utf-8", "replace"))
    except ValueError:
        raise ErrorSII("Mi SII cambió el formato de una sección (no es JSON).") from None
    if isinstance(js, dict) and js.get("codigoResp") == -2:
        raise SesionExpirada("Mi SII dio por vencida la sesión.")
    return js


def client(s: SesionSII, params: str) -> str:
    """Fragmento HTML de `client001.cgi` (p. ej. 'OPT=8&VIEW=1')."""
    texto = _post(s, "client001.cgi", params).content.decode("utf-8", "replace")
    if "manejaAutenticacion.js" in texto and "<table" not in texto:
        raise SesionExpirada("Mi SII dio por vencida la sesión.")
    error = _ERROR_SII.search(texto)
    if error:
        raise ErrorSII(f"Mi SII no pudo atender la consulta (código {error.group(1)}).")
    return texto


def texto(fragmento: str | None) -> str | None:
    """HTML -> texto plano de una línea ('' -> None)."""
    if fragmento is None:
        return None
    limpio = html_lib.unescape(re.sub(r"<[^>]+>", " ", str(fragmento)))
    return re.sub(r"\s+", " ", limpio).strip() or None


def tabla(fragmento: str) -> list[list[str]]:
    """Filas de datos (celdas <td>) de las tablas del fragmento; sin encabezados."""
    fragmento = re.sub(r"(?is)<(script|style).*?</\1>", "", fragmento)
    filas = []
    for tr in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", fragmento):
        celdas = [texto(c) or "" for c in re.findall(r"(?is)<td[^>]*>(.*?)</td>", tr)]
        if any(celdas):
            filas.append(celdas)
    return filas


def fecha(valor) -> str | None:
    """'2013-09-23 00:00:00.0' / '23-09-2013  00:00:00' / '23/09/2013' -> '2013-09-23'."""
    if not valor:
        return None
    valor = str(valor).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(valor[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return valor
