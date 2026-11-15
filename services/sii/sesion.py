"""Sesión autenticada en el SII por HTTP puro (sin navegador).

Uso:
    with SesionSII.iniciar(rut, clave) as s:
        s.client.post(...)          # httpx.Client con las cookies de la sesión

La clave se usa solo para el POST de login y no se guarda en el objeto.
"""
import re
import threading
import time

import httpx

from services.sii.rut import separar_rut

LOGIN_PAGE = ("https://zeusr.sii.cl//AUT2000/InicioAutenticacion/IngresoRutClave.html"
              "?https://misiir.sii.cl/cgi_misii/siihome.cgi")
LOGIN_POST = "https://zeusr.sii.cl/cgi_AUT2000/CAutInicio.cgi"
REFERENCIA = "https://misiir.sii.cl/cgi_misii/siihome.cgi"

# El SII rechaza lo que no "parece" un navegador.
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36")
HEADERS_CHROME = {
    "Accept-Language": "es-419,es;q=0.9",
    "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}


# Las pruebas lo reemplazan por un httpx.MockTransport (nunca se llama al SII real).
TRANSPORTE: httpx.BaseTransport | None = None


class ErrorSII(Exception):
    """Base de los errores del SII. `codigo` viaja tal cual en la respuesta de la API."""
    codigo = "sii_error"


class LoginRechazado(ErrorSII):
    """El SII dijo explícitamente que el RUT o la clave no son correctos: no reintentar (lo bloquearía)."""
    codigo = "sii_login_rechazado"


class LoginBloqueado(LoginRechazado):
    """El SII dijo que la clave está bloqueada: no reintentar; el contribuyente debe desbloquearla."""
    codigo = "sii_login_bloqueado"


class LoginIncierto(ErrorSII):
    """El SII no entregó la sesión, pero tampoco dijo que la clave fuera incorrecta (falla pasajera, página de error,
    control anti-robot…). Se puede reintentar más tarde, con moderación."""
    codigo = "sii_login_incierto"


_PATRON_BLOQUEO = re.compile(r"bloquead", re.I)
_PATRON_CLAVE_MALA = re.compile(
    r"(clave|contrase.a)[^<]{0,60}(incorrect|inv.lid|err.ne|no (es|son) (v.lid|correct))"
    r"|(incorrect|inv.lid|err.ne)[^<]{0,40}(clave|contrase.a)"
    r"|(rut|clave)[^<]{0,40}no coincide", re.I)


def resumen_pagina(html: str, largo: int = 180) -> str:
    """Título + texto visible de una página, corto (para diagnosticar; nunca trae la clave)."""
    titulo = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
    cuerpo = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html or "", flags=re.I | re.S)
    texto = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", cuerpo)).strip()
    partes = [titulo.group(1).strip() if titulo else "", texto]
    return " · ".join(p for p in partes if p)[:largo]


def clasificar_rechazo(r: httpx.Response) -> ErrorSII:
    """Sin sesión tras el login: ¿clave incorrecta, bloqueada o falla dudosa? Solo es «incorrecta» si el SII lo dice."""
    try:
        html = r.text
    except Exception:  # noqa: BLE001  (cuerpo ilegible)
        html = ""
    resumen = resumen_pagina(html)
    if _PATRON_BLOQUEO.search(html):
        return LoginBloqueado(f"El SII informa la clave bloqueada. El SII dijo: «{resumen}»")
    if _PATRON_CLAVE_MALA.search(html):
        return LoginRechazado(f"El SII no aceptó el RUT y clave. El SII dijo: «{resumen}»")
    return LoginIncierto(f"El SII no entregó la sesión ni dijo que la clave fuera incorrecta (HTTP {r.status_code}). "
                         f"Respuesta: «{resumen or 'vacía'}»")


class SinAutorizacion(ErrorSII):
    codigo = "sii_sin_autorizacion"


class SIINoDisponible(ErrorSII):
    codigo = "sii_no_disponible"


class SesionExpirada(ErrorSII):
    """El SII ya no reconoce la sesión (la mandó al login). El gestor reintenta una vez."""
    codigo = "sii_sesion_expirada"


class ConsultaDiferida(ErrorSII):
    """El SII no entrega la consulta en línea (demasiados documentos): exige descarga diferida."""
    codigo = "sii_consulta_diferida"


class FrenoLogin(ErrorSII):
    """No se intenta el login para no gatillar el bloqueo de la clave en el SII."""
    codigo = "sii_freno_login"


class LimiteSII(ErrorSII):
    """Demasiados logins en poco tiempo: se pide reintentar más tarde."""
    codigo = "limite_sii"

    def __init__(self, mensaje: str, reintentar_en: int):
        super().__init__(mensaje)
        self.reintentar_en = reintentar_en


# Ritmo global: un respiro mínimo entre peticiones al SII, para todas las sesiones
# juntas. Con un solo proceso (workers=1) basta un candado en memoria.
PAUSA_MIN = 0.25
_ritmo_lock = threading.Lock()
_ultima_peticion = 0.0


def _respetar_ritmo(_request: httpx.Request) -> None:
    global _ultima_peticion
    with _ritmo_lock:
        espera = _ultima_peticion + PAUSA_MIN - time.monotonic()
        if espera > 0:
            time.sleep(espera)
        _ultima_peticion = time.monotonic()


def sesion_rechazada(r: httpx.Response) -> bool:
    """¿El SII desconoce la sesión? Las APIs JSON responden 401; las páginas
    redirigen al login (zeusr.sii.cl o /AUT2000/ del mismo sitio)."""
    return r.status_code == 401 or r.url.host == "zeusr.sii.cl" or "/AUT2000/" in r.url.path


class SesionSII:
    def __init__(self, client: httpx.Client, rut: str, dv: str):
        self.client = client
        self.rut = rut
        self.dv = dv

    @property
    def conversation_id(self) -> str:
        """Las APIs internas del SII piden la sesión también dentro del cuerpo."""
        for c in self.client.cookies.jar:
            if c.name == "CSESSIONID":
                return c.value
        return ""

    @classmethod
    def iniciar(cls, rut: str, clave: str, transport: httpx.BaseTransport | None = None) -> "SesionSII":
        cuerpo, dv = separar_rut(rut)
        client = httpx.Client(timeout=30, follow_redirects=True, transport=transport or TRANSPORTE,
                              headers={"User-Agent": UA, **HEADERS_CHROME},
                              event_hooks={"request": [_respetar_ritmo]})
        try:
            client.get(LOGIN_PAGE)
            respuesta = client.post(LOGIN_POST,
                        data={"rut": cuerpo, "dv": dv, "referencia": REFERENCIA, "411": "",
                              "rutcntr": f"{cuerpo}-{dv}", "clave": clave},
                        headers={"Referer": LOGIN_PAGE, "Origin": "https://zeusr.sii.cl"})
        except httpx.HTTPError as exc:
            client.close()
            raise SIINoDisponible(f"El SII no respondió al login ({type(exc).__name__}).") from None
        sesion = cls(client, cuerpo, dv)
        if not sesion.conversation_id:
            client.close()
            raise clasificar_rechazo(respuesta)
        return sesion

    def cerrar(self) -> None:
        self.client.close()

    def __enter__(self) -> "SesionSII":
        return self

    def __exit__(self, *_exc) -> None:
        self.cerrar()
