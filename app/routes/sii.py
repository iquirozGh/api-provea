"""Extractores del SII. Cada llamada: login -> consulta -> cierre (sin guardar nada).

La clave llega en el cuerpo (desde el portal, que la guarda cifrada), se usa en
memoria para el login y se descarta. Nunca se registra.
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.security import requiere_cliente
from services.sii import f29, honorarios, rcv
from services.sii.rut import separar_rut
from services.sii.sesion import SesionSII

router = APIRouter(prefix="/v1/sii", tags=["sii"], dependencies=[Depends(requiere_cliente)])


class Credencial(BaseModel):
    rut_login: str = Field(description="RUT con el que se entra al SII (ej. 16.458.204-3)")
    clave: SecretStr = Field(description="Clave tributaria. No se guarda ni se registra.")
    rut: str | None = Field(None, description="RUT a consultar, si es distinto del de login")

    @field_validator("rut_login", "rut")
    @classmethod
    def _rut_valido(cls, v: str | None) -> str | None:
        if v is None:
            return v
        cuerpo, dv = separar_rut(v)
        return f"{cuerpo}-{dv}"


class PedidoPeriodo(Credencial):
    periodo: str = Field(pattern=r"^20\d{2}(0[1-9]|1[0-2])$", description="AAAAMM, ej. 202610")


@router.post("/rcv/resumen")
def rcv_resumen(p: PedidoPeriodo):
    """Resumen del RCV del período: ventas y compras por tipo de documento, con totales."""
    rut, dv = separar_rut(p.rut or p.rut_login)
    with SesionSII.iniciar(p.rut_login, p.clave.get_secret_value()) as s:
        return rcv.resumen(s, rut, dv, p.periodo)


@router.post("/f29/estado")
def f29_estado(p: PedidoPeriodo):
    """Estado del F29 del período: si se declaró, la declaración vigente y el historial."""
    rut, dv = separar_rut(p.rut or p.rut_login)
    with SesionSII.iniciar(p.rut_login, p.clave.get_secret_value()) as s:
        return f29.estado(s, rut, dv, p.periodo)


@router.post("/honorarios/emitidas")
def honorarios_emitidas(p: PedidoPeriodo):
    """Boletas de honorarios EMITIDAS en el período (ingreso del profesional)."""
    rut, dv = separar_rut(p.rut or p.rut_login)
    with SesionSII.iniciar(p.rut_login, p.clave.get_secret_value()) as s:
        return honorarios.informe(s, "emitidas", rut, dv, p.periodo)


@router.post("/honorarios/recibidas")
def honorarios_recibidas(p: PedidoPeriodo):
    """Boletas de honorarios RECIBIDAS en el período (gasto, con retención a pagar)."""
    rut, dv = separar_rut(p.rut or p.rut_login)
    with SesionSII.iniciar(p.rut_login, p.clave.get_secret_value()) as s:
        return honorarios.informe(s, "recibidas", rut, dv, p.periodo)
