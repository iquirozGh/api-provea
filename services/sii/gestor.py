"""Gestor de sesiones del SII: reutiliza el login y frena lo que pueda bloquear una clave.

- Caché en memoria por (RUT, clave) durante TTL segundos: varias consultas, un login.
  La llave del caché es un HMAC: la clave no queda guardada, y una clave distinta
  (o equivocada) nunca reutiliza la sesión de otra.
- Si el SII da la sesión por vencida, se hace login de nuevo y se reintenta una vez.
- Freno de clave: si el SII ya rechazó esa clave, no se reintenta (24 h) hasta que
  llegue una distinta; y con FALLOS_POR_RUT rechazos en una hora se pausa ese RUT.
  El SII bloquea la clave tras varios intentos fallidos: esto lo evita.
- Cupo global de logins por minuto: no parecer un ataque ante el SII.
"""
import hashlib
import hmac
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from app import config
from app.database import conectar
from services.sii.rut import separar_rut
from services.sii.sesion import FrenoLogin, LimiteSII, LoginIncierto, LoginRechazado, SesionExpirada, SesionSII

TTL = 600                     # segundos que se reutiliza una sesión
HORAS_CLAVE_RECHAZADA = 24
MIN_LOGIN_INCIERTO = 50     # tras una falla dudosa, esa clave espera 50 min (los reintentos van a +1 h, +3 h, +6 h)
FALLOS_POR_RUT = 2            # rechazos en VENTANA_RUT_MIN que pausan el RUT
VENTANA_RUT_MIN = 60
LOGINS_POR_MINUTO = 10


class _Entrada:
    def __init__(self):
        self.lock = threading.Lock()
        self.sesion: SesionSII | None = None
        self.creada = 0.0

    def vigente(self) -> bool:
        return self.sesion is not None and time.monotonic() - self.creada < TTL

    def descartar(self) -> None:
        if self.sesion:
            self.sesion.cerrar()
        self.sesion = None


class Gestor:
    def __init__(self):
        self._lock = threading.Lock()
        self._entradas: dict[str, _Entrada] = {}
        self._logins: deque[float] = deque()

    @staticmethod
    def _llave(rut: str, clave: str) -> str:
        return hmac.new(config.SECRET_KEY.encode(), f"{rut}\0{clave}".encode(), hashlib.sha256).hexdigest()

    def ejecutar(self, rut_login: str, clave: str, fn: Callable[[SesionSII], Any], forzar: bool = False) -> tuple[Any, bool]:
        """Corre fn(sesion) con una sesión válida. Devuelve (resultado, sesión_reutilizada)."""
        cuerpo, dv = separar_rut(rut_login)
        rut = f"{cuerpo}-{dv}"
        llave = self._llave(rut, clave)
        self._limpiar()
        with self._lock:
            entrada = self._entradas.setdefault(llave, _Entrada())
        # Una credencial a la vez: dos pedidos simultáneos del mismo cliente no hacen
        # dos logins; el segundo espera y reutiliza la sesión del primero.
        with entrada.lock:
            reusada = entrada.vigente()
            if not reusada:
                self._login(entrada, rut, clave, llave, forzar)
            try:
                return fn(entrada.sesion), reusada
            except SesionExpirada:
                if not reusada:
                    raise
                self._login(entrada, rut, clave, llave)
                return fn(entrada.sesion), False

    def _login(self, entrada: _Entrada, rut: str, clave: str, llave: str, forzar: bool = False) -> None:
        """`forzar`: un intento manual pedido por el usuario; se salta el freno de la clave (no el del RUT)."""
        entrada.descartar()
        self._revisar_frenos(rut, llave, forzar)
        self._tomar_cupo()
        try:
            entrada.sesion = SesionSII.iniciar(rut, clave)
        except LoginRechazado as exc:
            self._registrar_fallo(rut, llave, "bloqueada" if exc.codigo == "sii_login_bloqueado" else "rechazada")
            raise
        except LoginIncierto:
            self._registrar_fallo(rut, llave, "incierta")
            raise
        entrada.creada = time.monotonic()
        con = conectar()
        try:
            con.execute("DELETE FROM tb_login_fallido WHERE rut = ?", (rut,))
            con.commit()
        finally:
            con.close()

    def _revisar_frenos(self, rut: str, llave: str, forzar: bool = False) -> None:
        con = conectar()
        try:
            ya = None if forzar else con.execute(
                "SELECT tipo FROM tb_login_fallido WHERE llave = ? AND ((tipo IN ('rechazada', 'bloqueada') "
                "AND at > datetime('now','localtime', ?)) OR (tipo = 'incierta' AND at > datetime('now','localtime', ?))) "
                "ORDER BY at DESC LIMIT 1", (llave, f"-{HORAS_CLAVE_RECHAZADA} hours", f"-{MIN_LOGIN_INCIERTO} minutes")).fetchone()
            if ya and ya[0] == "incierta":
                raise FrenoLogin(f"El último login de esta clave falló sin causa clara: se espera {MIN_LOGIN_INCIERTO} minutos "
                                 "antes de reintentar.")
            if ya:
                raise FrenoLogin("El SII ya rechazó esta clave. Actualízala antes de reintentar "
                                 "(no se reintenta para que el SII no la bloquee).")
            n = con.execute(
                "SELECT COUNT(*) FROM tb_login_fallido WHERE rut = ? "
                "AND at > datetime('now','localtime', ?)", (rut, f"-{VENTANA_RUT_MIN} minutes")).fetchone()[0]
            if n >= FALLOS_POR_RUT:
                raise FrenoLogin(f"{n} logins rechazados en la última hora para {rut}: se pausa ese RUT "
                                 f"{VENTANA_RUT_MIN} minutos para que el SII no bloquee la clave.")
        finally:
            con.close()

    def _registrar_fallo(self, rut: str, llave: str, tipo: str = "rechazada") -> None:
        con = conectar()
        try:
            con.execute("INSERT INTO tb_login_fallido (rut, llave, tipo) VALUES (?, ?, ?)", (rut, llave, tipo))
            con.commit()
        finally:
            con.close()

    def _tomar_cupo(self) -> None:
        with self._lock:
            ahora = time.monotonic()
            while self._logins and ahora - self._logins[0] > 60:
                self._logins.popleft()
            if len(self._logins) >= LOGINS_POR_MINUTO:
                espera = int(60 - (ahora - self._logins[0])) + 1
                raise LimiteSII(f"Se alcanzó el máximo de {LOGINS_POR_MINUTO} logins por minuto.", espera)
            self._logins.append(ahora)

    def _limpiar(self) -> None:
        """Cierra las sesiones vencidas que nadie está usando."""
        with self._lock:
            for llave, e in list(self._entradas.items()):
                if not e.vigente() and e.lock.acquire(blocking=False):
                    try:
                        e.descartar()
                        del self._entradas[llave]
                    finally:
                        e.lock.release()

    def estado(self) -> dict:
        with self._lock:
            ahora = time.monotonic()
            return {"sesiones_activas": sum(1 for e in self._entradas.values() if e.vigente()),
                    "logins_ultimo_minuto": sum(1 for t in self._logins if ahora - t <= 60)}

    def reiniciar(self) -> None:
        """Solo para pruebas: olvida sesiones y cupos."""
        with self._lock:
            for e in self._entradas.values():
                e.descartar()
            self._entradas.clear()
            self._logins.clear()


gestor = Gestor()
