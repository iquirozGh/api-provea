"""Sesión autenticada en el SII por HTTP puro (sin navegador).

Uso:
    with SesionSII.iniciar(rut, clave) as s:
        s.client.post(...)          # httpx.Client con las cookies de la sesión

La clave se usa solo para el POST de login y no se guarda en el objeto.
"""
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
    codigo = "sii_login_rechazado"


class SinAutorizacion(ErrorSII):
    codigo = "sii_sin_autorizacion"


class SIINoDisponible(ErrorSII):
    codigo = "sii_no_disponible"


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
                              headers={"User-Agent": UA, **HEADERS_CHROME})
        try:
            client.get(LOGIN_PAGE)
            client.post(LOGIN_POST,
                        data={"rut": cuerpo, "dv": dv, "referencia": REFERENCIA, "411": "",
                              "rutcntr": f"{cuerpo}-{dv}", "clave": clave},
                        headers={"Referer": LOGIN_PAGE, "Origin": "https://zeusr.sii.cl"})
        except httpx.HTTPError as exc:
            client.close()
            raise SIINoDisponible(f"El SII no respondió al login ({type(exc).__name__}).") from None
        sesion = cls(client, cuerpo, dv)
        if not sesion.conversation_id:
            client.close()
            raise LoginRechazado("El SII no aceptó el RUT y clave.")
        return sesion

    def cerrar(self) -> None:
        self.client.close()

    def __enter__(self) -> "SesionSII":
        return self

    def __exit__(self, *_exc) -> None:
        self.cerrar()
