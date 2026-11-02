"""API v1. Todo lo de aquí exige token y, fuera de dev, conexión desde el VPS."""
import sqlite3

from fastapi import APIRouter, Depends

from app.security import requiere_cliente

router = APIRouter(prefix="/v1", tags=["v1"])


@router.get("/yo")
def yo(cliente: sqlite3.Row = Depends(requiere_cliente)):
    """Quién soy según mi token. Sirve para probar la conexión y la llave."""
    return {"cliente": cliente["nombre"]}
