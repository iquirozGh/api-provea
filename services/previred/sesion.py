"""Sesión en Previred por HTTP puro (sin navegador). Explorado el 11-dic-2026 (ver lab/explorar_previred*.py).

    with SesionPrevired.iniciar(rut, clave, "empresas") as s:
        s.paso("prgseleccionmodalidad", web_rut_pagador=..., web_cod_division="00")

  · Login: GET /wPortal/login/login.jsp (cookies + `token` oculto) → POST /wPortal/CtrlFce
    (reqName=prgloginvalidaexpiracion, destino prgroles). Éxito = página con `web_id_context`.
  · Cada módulo (roles_new.js): prglogoff al portal y prglogin con web_id_context al CtrlFce del módulo
    (/wEmpresas o /wDeudas). Una sesión = un módulo.
  · Toda la navegación es POST a CtrlFce con `reqName` = la pantalla y los campos de la página actual. El navegador
    manda TODOS los <input> de la página (por id): aquí se hace lo mismo.
  · Al cerrar: prglogoff al módulo.

Solo lectura: este módulo no conoce (ni debe usar) pantallas que paguen, declaren, modifiquen datos o envíen correos.
Freno de clave (Previred bloquea tras intentos fallidos): una clave rechazada no se reintenta en 24 h; un login sin
sesión ni causa clara espera 50 min; 2 fallos en una hora pausan el RUT; máximo 4 logins por minuto.
"""
import hashlib
import hmac
import html
import re
import threading
import time
from collections import deque

import httpx

from app import config
from app.database import conectar
from services.sii.rut import separar_rut
from services.sii.sesion import (ErrorSII, FrenoLogin, LimiteSII, LoginBloqueado, LoginIncierto, LoginRechazado,
                                 SIINoDisponible, resumen_pagina)

BASE = "https://www.previred.com"
LOGIN_PAGE = f"{BASE}/wPortal/login/login.jsp"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/148.0.0.0 Safari/537.36")
MODULOS = {
    "empresas": ("/wEmpresas/CtrlFce", {"web_rol": "TE", "web_prg_destino": "prgloginempresas", "reqName": "prglogin"}),
    "deudas": ("/wDeudas/CtrlFce", {"web_prg_destino": "prglistadopagadores", "reqName": "prglogin"}),
}
TRANSPORTE: httpx.BaseTransport | None = None        # las pruebas lo reemplazan (nunca se llama a Previred real)
PAUSA_MIN = 0.3
HORAS_CLAVE_RECHAZADA = 24
MIN_LOGIN_INCIERTO = 50
FALLOS_POR_RUT = 2
VENTANA_RUT_MIN = 60
LOGINS_POR_MINUTO = 4
PREFIJO = "previred:"                                 # tb_login_fallido es compartida con el SII (mismo RUT, otra clave)


class ErrorPrevired(ErrorSII):
    codigo = "previred_error"


class PreviredLoginRechazado(LoginRechazado):
    codigo = "previred_login_rechazado"


class PreviredLoginBloqueado(LoginBloqueado):
    codigo = "previred_login_bloqueado"


class PreviredLoginIncierto(LoginIncierto):
    codigo = "previred_login_incierto"


class PreviredNoDisponible(SIINoDisponible):
    codigo = "previred_no_disponible"


class PreviredSesionPerdida(ErrorPrevired):
    """Previred devolvió el formulario de ingreso a mitad de la consulta."""
    codigo = "previred_sesion_perdida"


class PreviredNoAtiende(PreviredSesionPerdida):
    """«En estos momentos no lo podemos atender»: la sesión queda trabada (todo lo que sigue falla) → reingresar."""
    codigo = "previred_no_atiende"


class PreviredSinEmpresa(ErrorPrevired):
    codigo = "previred_sin_empresa"


class PreviredSinPlanillas(ErrorPrevired):
    codigo = "previred_sin_planillas"


class PreviredDatosEmpresa(ErrorPrevired):
    """Previred exige confirmar los datos de la empresa («Actualización Datos de Empresa») antes de mostrar sus nóminas.
    Es una pantalla de escritura: la API no la toca; lo hace el usuario en el sitio."""
    codigo = "previred_datos_empresa"


_PATRON_BLOQUEO = re.compile(r"bloquead", re.I)
_PATRON_NO_ATIENDE = re.compile(r"no lo podemos\s+atender", re.I)
_PATRON_CLAVE_MALA = re.compile(
    r"(clave|contrase.a)[^<]{0,60}(incorrect|inv.lid|err.ne|no (es|son) (v.lid|correct))"
    r"|(incorrect|inv.lid|err.ne)[^<]{0,40}(clave|contrase.a)|(rut|clave)[^<]{0,40}no coincide", re.I)

_ritmo = threading.Lock()
_ultima = 0.0
_logins: deque[float] = deque()


def _respetar_ritmo(_request: httpx.Request) -> None:
    global _ultima
    with _ritmo:
        espera = _ultima + PAUSA_MIN - time.monotonic()
        if espera > 0:
            time.sleep(espera)
        _ultima = time.monotonic()


def texto(r: httpx.Response) -> str:
    """Previred mezcla páginas en latin-1 sin declararlo: si UTF-8 deja reemplazos, se lee como cp1252."""
    t = r.text
    return r.content.decode("cp1252", errors="replace") if "�" in t else t


def campos(pagina: str) -> dict[str, str]:
    """Lo que manda el navegador: los <input> de la página (armaParam usa el id; el submit, el name)."""
    datos: dict[str, str] = {}
    for i in re.findall(r"<input[^>]*>", pagina or "", re.I):
        if re.search(r'type="(checkbox|radio)"', i, re.I) and not re.search(r"\bchecked\b", i, re.I):
            continue
        valor = re.search(r'value="([^"]*)"', i)
        for atributo in ("id", "name"):
            n = re.search(rf'\b{atributo}="([^"]+)"', i)
            if n:
                datos[n.group(1)] = html.unescape(valor.group(1)) if valor else ""
    return datos


def es_login(pagina: str) -> bool:
    return 'id="web_password"' in (pagina or "")


# ── Frenos de clave ──────────────────────────────────────────────────
def _llave(rut: str, clave: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), f"previred\0{rut}\0{clave}".encode(), hashlib.sha256).hexdigest()


def _revisar_frenos(rut: str, llave: str, forzar: bool) -> None:
    con = conectar()
    try:
        ya = None if forzar else con.execute(
            "SELECT tipo FROM tb_login_fallido WHERE llave = ? AND ((tipo IN ('rechazada', 'bloqueada') "
            "AND at > datetime('now','localtime', ?)) OR (tipo = 'incierta' AND at > datetime('now','localtime', ?))) "
            "ORDER BY at DESC LIMIT 1", (llave, f"-{HORAS_CLAVE_RECHAZADA} hours", f"-{MIN_LOGIN_INCIERTO} minutes")).fetchone()
        if ya and ya[0] == "incierta":
            raise FrenoLogin(f"El último ingreso a Previred con esta clave falló sin causa clara: se espera "
                             f"{MIN_LOGIN_INCIERTO} minutos antes de reintentar.")
        if ya:
            raise FrenoLogin("Previred ya rechazó esta clave. Actualízala antes de reintentar (no se reintenta para que "
                             "Previred no la bloquee).")
        n = con.execute("SELECT COUNT(*) FROM tb_login_fallido WHERE rut = ? AND at > datetime('now','localtime', ?)",
                        (PREFIJO + rut, f"-{VENTANA_RUT_MIN} minutes")).fetchone()[0]
        if n >= FALLOS_POR_RUT:
            raise FrenoLogin(f"{n} ingresos fallidos a Previred en la última hora: se pausa {VENTANA_RUT_MIN} minutos.")
    finally:
        con.close()


def _registrar(rut: str, llave: str, tipo: str | None) -> None:
    con = conectar()
    try:
        if tipo:
            con.execute("INSERT INTO tb_login_fallido (rut, llave, tipo) VALUES (?, ?, ?)", (PREFIJO + rut, llave, tipo))
        else:
            con.execute("DELETE FROM tb_login_fallido WHERE rut = ?", (PREFIJO + rut,))
        con.commit()
    finally:
        con.close()


def _tomar_cupo() -> None:
    with _ritmo:
        ahora = time.monotonic()
        while _logins and ahora - _logins[0] > 60:
            _logins.popleft()
        if len(_logins) >= LOGINS_POR_MINUTO:
            raise LimiteSII(f"Máximo {LOGINS_POR_MINUTO} ingresos a Previred por minuto.", int(60 - (ahora - _logins[0])) + 1)
        _logins.append(ahora)


def reiniciar() -> None:
    """Solo para pruebas."""
    _logins.clear()


def clasificar(pagina: str, status: int) -> ErrorSII:
    resumen = resumen_pagina(pagina)
    if _PATRON_BLOQUEO.search(pagina or ""):
        return PreviredLoginBloqueado(f"Previred informa la clave bloqueada: «{resumen}»")
    if _PATRON_CLAVE_MALA.search(pagina or ""):
        return PreviredLoginRechazado(f"Previred no aceptó el RUT y clave: «{resumen}»")
    return PreviredLoginIncierto(f"Previred no entregó la sesión ni dijo que la clave fuera incorrecta (HTTP {status}): "
                                 f"«{resumen or 'vacía'}»")


# ── Sesión ───────────────────────────────────────────────────────────
class SesionPrevired:
    def __init__(self, client: httpx.Client, accion: str, pagina: str):
        self.client, self.accion, self.pagina = client, accion, pagina

    @classmethod
    def iniciar(cls, rut: str, clave: str, modulo: str, forzar: bool = False) -> "SesionPrevired":
        cuerpo, dv = separar_rut(rut)
        rut = f"{cuerpo}-{dv}"
        llave = _llave(rut, clave)
        _revisar_frenos(rut, llave, forzar)
        _tomar_cupo()
        client = httpx.Client(timeout=40, follow_redirects=True, transport=TRANSPORTE,
                              headers={"User-Agent": UA, "Accept-Language": "es-CL,es;q=0.9"},
                              event_hooks={"request": [_respetar_ritmo]})
        try:
            r = client.get(LOGIN_PAGE)
            token = re.search(r'name="token"[^>]*value="([^"]*)"', r.text)
            r = client.post(f"{BASE}/wPortal/CtrlFce", headers={"Referer": LOGIN_PAGE, "Origin": BASE}, data={
                "reqName": "prgloginvalidaexpiracion", "web_rut": cuerpo, "web_dv": dv, "web_prg_destino": "prgroles",
                "token": token.group(1) if token else "", "plog": "", "web_rut2": rut, "web_password": clave})
            roles = texto(r)
            if "web_id_context" not in roles:
                error = clasificar(roles, r.status_code)
                _registrar(rut, llave, "bloqueada" if isinstance(error, LoginBloqueado)
                           else "rechazada" if isinstance(error, LoginRechazado) else "incierta")
                raise error
            _registrar(rut, llave, None)
            accion, extra = MODULOS[modulo]
            datos = campos(roles)
            client.post(f"{BASE}/wPortal/CtrlFce", data=datos | {"reqName": "prglogoff"})     # como el botón «Ingresar»
            r = client.post(f"{BASE}{accion}", data=datos | extra, headers={"Referer": f"{BASE}/wPortal/CtrlFce", "Origin": BASE})
        except httpx.HTTPError as exc:
            client.close()
            raise PreviredNoDisponible(f"Previred no respondió ({type(exc).__name__}).") from None
        except ErrorSII:
            client.close()
            raise
        pagina = texto(r)
        if es_login(pagina):
            client.close()
            raise PreviredSesionPerdida("Previred no abrió el módulo tras el ingreso.")
        s = cls(client, accion, pagina)
        s._reingreso = (rut, clave, modulo)                     # solo en memoria, para `reabrir`
        return s

    def reabrir(self) -> None:
        """Cierra esta sesión y entra de nuevo (mismo módulo): para seguir tras una sesión trabada o cortada."""
        rut, clave, modulo = self._reingreso
        self.cerrar()
        nueva = SesionPrevired.iniciar(rut, clave, modulo)
        self.client, self.accion, self.pagina = nueva.client, nueva.accion, nueva.pagina

    @property
    def url(self) -> str:
        return BASE + self.accion

    def _post(self, url: str, datos: dict, ajax: bool = False) -> str:
        headers = {"Referer": self.url, "Origin": BASE} | ({"X-Requested-With": "XMLHttpRequest"} if ajax else {})
        try:
            r = self.client.post(url, data=datos, headers=headers)
        except httpx.HTTPError as exc:
            raise PreviredNoDisponible(f"Previred no respondió ({type(exc).__name__}).") from None
        t = texto(r)
        if es_login(t):
            raise PreviredSesionPerdida("Previred cerró la sesión a mitad de la consulta.")
        if _PATRON_NO_ATIENDE.search(t):
            raise PreviredNoAtiende("Previred respondió «En estos momentos no lo podemos atender».")
        return t

    def paso(self, req: str, base: str | dict | None = None, **extra) -> str:
        """Navega a la pantalla `req` (como un submit del formulario) y la deja como página actual."""
        datos = (base if isinstance(base, dict) else campos(base if base is not None else self.pagina)) | {"reqName": req} | extra
        self.pagina = self._post(self.url, datos)
        return self.pagina

    def ajax(self, req: str, base: dict, **extra) -> str:
        """Fragmento por AJAX (no cambia la página actual)."""
        return self._post(self.url, base | {"reqName": req} | extra, ajax=True)

    def fragmento(self, ruta: str, base: dict) -> str:
        return self._post(BASE + ruta, base, ajax=True)

    def get_json(self, ruta: str) -> dict:
        try:
            r = self.client.get(BASE + ruta, headers={"Referer": self.url, "X-Requested-With": "XMLHttpRequest",
                                                      "Accept": "application/json, text/javascript, */*; q=0.01"})
            return r.json()
        except httpx.HTTPError as exc:
            raise PreviredNoDisponible(f"Previred no respondió ({type(exc).__name__}).") from None
        except ValueError:
            raise PreviredSesionPerdida("Previred no devolvió JSON (¿sesión vencida?).") from None

    def post_json(self, ruta: str, datos: dict) -> dict:
        try:
            r = self.client.post(BASE + ruta, data=datos, headers={"Referer": self.url, "X-Requested-With": "XMLHttpRequest",
                                                                   "Accept": "application/json, text/javascript, */*; q=0.01"})
            return r.json()
        except httpx.HTTPError as exc:
            raise PreviredNoDisponible(f"Previred no respondió ({type(exc).__name__}).") from None
        except ValueError:
            raise PreviredSesionPerdida("Previred no devolvió JSON (¿sesión vencida?).") from None

    def pdf(self, parametros: str, base: dict) -> bytes | None:
        """PDF en dos pasos (envia_peticion.js): POST a CtrlPdf con los parámetros y luego GET de CtrlPdf."""
        try:
            self.client.post(f"{BASE}/wEmpresas/CtrlPdf?pdf_redireccionar=si{parametros}", data=base,
                             headers={"Referer": self.url, "X-Requested-With": "XMLHttpRequest"})
            r = self.client.get(f"{BASE}/wEmpresas/CtrlPdf", headers={"Referer": self.url})
        except httpx.HTTPError as exc:
            raise PreviredNoDisponible(f"Previred no respondió ({type(exc).__name__}).") from None
        return r.content if r.content[:4] == b"%PDF" else None

    def cerrar(self) -> None:
        if self.client.is_closed:                               # p. ej. un `reabrir` cuyo nuevo ingreso falló
            return
        try:
            self.client.post(self.url, data=campos(self.pagina) | {"reqName": "prglogoff"})
        except httpx.HTTPError:
            pass
        finally:
            self.client.close()

    def __enter__(self) -> "SesionPrevired":
        return self

    def __exit__(self, *_exc) -> None:
        self.cerrar()
