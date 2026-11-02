"""Conexión SQLite (una por request) y aplicación de migraciones."""
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from app import config


def conectar(ruta: Path | None = None) -> sqlite3.Connection:
    ruta = Path(ruta or config.DB_PATH)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(ruta, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    return con


def get_db() -> Iterator[sqlite3.Connection]:
    con = conectar()
    try:
        yield con
    finally:
        con.close()


def aplicar_migraciones(ruta: Path | None = None) -> list[str]:
    """Aplica en orden los .sql de migrations/ que aún no estén registrados."""
    con = conectar(ruta)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS tb_migracion ("
                    "nombre TEXT PRIMARY KEY, aplicada_at TEXT DEFAULT (datetime('now','localtime')))")
        hechas = {r[0] for r in con.execute("SELECT nombre FROM tb_migracion")}
        nuevas = []
        for sql in sorted(config.MIGRATIONS_DIR.glob("*.sql")):
            if sql.name in hechas:
                continue
            con.executescript("BEGIN;" + sql.read_text(encoding="utf-8") + "\nCOMMIT;")
            con.execute("INSERT INTO tb_migracion (nombre) VALUES (?)", (sql.name,))
            con.commit()
            nuevas.append(sql.name)
        return nuevas
    finally:
        con.close()
