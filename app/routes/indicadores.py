"""Indicadores económicos (UF, dólar, UTM, IPC). Exigen token como el resto de /v1."""
import sqlite3
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from app.database import get_db
from app.security import requiere_cliente
from services import indicadores

router = APIRouter(prefix="/v1/indicadores", tags=["indicadores"], dependencies=[Depends(requiere_cliente)])

Codigo = Literal["uf", "dolar", "utm", "ipc"]


@router.get("/{codigo}")
def uno(codigo: Codigo, fecha: date | None = Query(None, description="AAAA-MM-DD; por defecto, hoy"),
        con: sqlite3.Connection = Depends(get_db)):
    """Valor del indicador para la fecha. `exacto=false` = fecha futura aún no publicada: es el último valor publicado."""
    try:
        return indicadores.valor(con, codigo, fecha or date.today())
    except indicadores.IndicadorNoDisponible as exc:
        return JSONResponse({"error": "indicador_no_disponible", "mensaje": str(exc)}, status_code=404)


@router.get("")
def todos(fecha: date | None = Query(None), con: sqlite3.Connection = Depends(get_db)):
    """Los cuatro indicadores para la fecha (los que no estén disponibles vienen en null)."""
    salida = {}
    for codigo in indicadores.SERIES:
        try:
            salida[codigo] = indicadores.valor(con, codigo, fecha or date.today())
        except indicadores.IndicadorNoDisponible:
            salida[codigo] = None
    return salida
