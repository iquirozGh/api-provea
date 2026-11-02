"""API v1. Todo lo de aquí exige token y, fuera de dev, conexión desde el VPS."""
import sqlite3

from fastapi import APIRouter, Depends

from app.database import get_db
from app.security import requiere_cliente
from services.sii.gestor import gestor

router = APIRouter(prefix="/v1", tags=["v1"])


@router.get("/yo")
def yo(cliente: sqlite3.Row = Depends(requiere_cliente)):
    """Quién soy según mi token. Sirve para probar la conexión y la llave."""
    return {"cliente": cliente["nombre"]}


@router.get("/estado")
def estado(_cliente: sqlite3.Row = Depends(requiere_cliente), con: sqlite3.Connection = Depends(get_db)):
    """Tablero de operación: sesiones en uso, vigía y uso de las últimas 24 h (sin RUT)."""
    vigia = [dict(r) for r in con.execute(
        "SELECT chequeo, estado, detalle, desde, revisado_at FROM tb_vigia ORDER BY estado DESC, chequeo")]
    uso = [dict(r) for r in con.execute(
        "SELECT ruta, COUNT(*) AS llamadas, "
        "SUM(CASE WHEN codigo < 400 THEN 1 ELSE 0 END) AS ok, "
        "SUM(CASE WHEN sesion_reusada = 1 THEN 1 ELSE 0 END) AS sesion_reusada, "
        "CAST(AVG(ms) AS INTEGER) AS ms_promedio, "
        "GROUP_CONCAT(DISTINCT error) AS errores "
        "FROM tb_auditoria WHERE at > datetime('now','localtime','-24 hours') "
        "GROUP BY ruta ORDER BY llamadas DESC")]
    frenos = con.execute("SELECT COUNT(DISTINCT rut) FROM tb_login_fallido "
                         "WHERE at > datetime('now','localtime','-24 hours')").fetchone()[0]
    return {"sesiones": gestor.estado(), "ruts_con_login_fallido_24h": frenos,
            "vigia": vigia, "uso_24h": uso}
