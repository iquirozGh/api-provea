"""Tokens de acceso de los clientes de la API (Authorization: Bearer <token>)."""
import hashlib
import hmac
import secrets
import sqlite3

from fastapi import Depends, Request

from app import config
from app.database import get_db


class TokenInvalido(Exception):
    pass


def nuevo_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """HMAC con SECRET_KEY: una BD filtrada no sirve para forjar accesos."""
    return hmac.new(config.SECRET_KEY.encode(), token.encode(), hashlib.sha256).hexdigest()


def requiere_cliente(request: Request, con: sqlite3.Connection = Depends(get_db)) -> sqlite3.Row:
    """Fila del cliente dueño del token, o TokenInvalido (401)."""
    auth = request.headers.get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        raise TokenInvalido()
    h = hash_token(auth[7:].strip())
    fila = con.execute("SELECT id, nombre FROM tb_cliente_api WHERE token_hash = ? AND activo = 1",
                       (h,)).fetchone()
    if not fila:
        raise TokenInvalido()
    con.execute("UPDATE tb_cliente_api SET ultimo_uso = datetime('now','localtime') WHERE id = ?",
                (fila["id"],))
    con.commit()
    request.state.cliente_id = fila["id"]     # para la bitácora
    return fila


def crear_cliente(con: sqlite3.Connection, nombre: str) -> str:
    """Crea (o renueva) el token de un cliente. Devuelve el token en claro, solo esta vez."""
    token = nuevo_token()
    con.execute("INSERT INTO tb_cliente_api (nombre, token_hash) VALUES (?, ?) "
                "ON CONFLICT(nombre) DO UPDATE SET token_hash = excluded.token_hash, activo = 1",
                (nombre, hash_token(token)))
    con.commit()
    return token
