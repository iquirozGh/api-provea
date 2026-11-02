"""Extractores del SII. No guardan datos tributarios: consultan y devuelven.

La clave llega en el cuerpo (desde el portal, que la guarda cifrada), se usa en
memoria para el login y se descarta. Nunca se registra. La sesión del SII la
administra el gestor (reutilización por unos minutos y frenos de seguridad).
"""
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.security import requiere_cliente
from services.sii import bte, f29, giros, honorarios, perfil, rcv, situacion, ventas_diarias
from services.sii.rut import separar_rut
from services.sii.gestor import gestor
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


class PedidoDetalle(PedidoPeriodo):
    operacion: Literal["compras", "ventas"] = Field(description="Qué libro traer documento por documento")


class PedidoAnio(Credencial):
    anio: int = Field(ge=2000, le=2100, description="Año calendario, ej. 2026")


class PedidoAccesos(Credencial):
    pagina: int = Field(1, ge=1, description="Página, desde 1 (más recientes primero)")
    por_pagina: int = Field(50, ge=1, le=500)


def _extraer(request: Request, p: Credencial, fn: Callable[[SesionSII, str, str], dict]) -> dict:
    rut, dv = separar_rut(p.rut or p.rut_login)
    resultado, reusada = gestor.ejecutar(p.rut_login, p.clave.get_secret_value(),
                                         lambda s: fn(s, rut, dv))
    request.state.sesion_reusada = reusada
    return resultado


@router.post("/rcv/resumen")
def rcv_resumen(p: PedidoPeriodo, request: Request):
    """Resumen del RCV del período: ventas y compras por tipo de documento, con totales."""
    return _extraer(request, p, lambda s, rut, dv: rcv.resumen(s, rut, dv, p.periodo))


@router.post("/f29/estado")
def f29_estado(p: PedidoPeriodo, request: Request):
    """Estado del F29 del período: si se declaró, la declaración vigente y el historial."""
    return _extraer(request, p, lambda s, rut, dv: f29.estado(s, rut, dv, p.periodo))


@router.post("/honorarios/emitidas")
def honorarios_emitidas(p: PedidoPeriodo, request: Request):
    """Boletas de honorarios EMITIDAS en el período (ingreso del profesional)."""
    return _extraer(request, p, lambda s, rut, dv: honorarios.informe(s, "emitidas", rut, dv, p.periodo))


@router.post("/honorarios/recibidas")
def honorarios_recibidas(p: PedidoPeriodo, request: Request):
    """Boletas de honorarios RECIBIDAS en el período (gasto, con retención a pagar)."""
    return _extraer(request, p, lambda s, rut, dv: honorarios.informe(s, "recibidas", rut, dv, p.periodo))


@router.post("/honorarios/terceros")
def honorarios_terceros(p: PedidoPeriodo, request: Request):
    """BTE de terceros que EMITIÓ el contribuyente en el período (gasto, con retención a pagar).
    El SII solo las entrega para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: bte.emitidas(s, rut, dv, p.periodo))


@router.post("/f29/propuesta")
def f29_propuesta(p: PedidoPeriodo, request: Request):
    """Códigos que el SII propone para el F29 del período, con su valor."""
    return _extraer(request, p, lambda s, rut, dv: f29.propuesta(s, rut, dv, p.periodo))


@router.post("/rcv/detalle")
def rcv_detalle(p: PedidoDetalle, request: Request):
    """Compras o ventas del período documento por documento, con el desglose de otros impuestos.
    Las boletas no tienen detalle (ver /ventas-diarias). Si hay demasiados documentos el SII
    exige descarga diferida (error sii_consulta_diferida)."""
    operacion = "COMPRA" if p.operacion == "compras" else "VENTA"
    return _extraer(request, p, lambda s, rut, dv: rcv.detalle(s, rut, dv, p.periodo, operacion))


@router.post("/ventas-diarias")
def ventas_diarias_(p: PedidoPeriodo, request: Request):
    """Boletas y comprobantes de pago electrónico del período, día por día."""
    return _extraer(request, p, lambda s, rut, dv: ventas_diarias.boletas(s, rut, dv, p.periodo))


@router.post("/giros/multas")
def giros_multas(p: Credencial, request: Request):
    """Giros de multas vigentes (cuenta corriente). Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: giros.multas(s, rut, dv))


@router.post("/f29/anual")
def f29_anual(p: PedidoAnio, request: Request):
    """Los F29 del año (folio, fecha de presentación, estado) con días de atraso respecto del
    día 20 y meses vencidos sin declaración. Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: f29.anual(s, rut, dv, p.anio))


@router.post("/contribuyente/situacion")
def contribuyente_situacion(p: Credencial, request: Request):
    """Semáforo tributario: cumplimiento, anotaciones vigentes, situaciones registradas y
    contribuciones de bienes raíces. Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: situacion.situacion(s, rut, dv))


@router.post("/contribuyente/accesos")
def contribuyente_accesos(p: PedidoAccesos, request: Request):
    """Registro de ingresos con la clave tributaria (fecha, origen, IP). Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: situacion.accesos(s, rut, dv, p.pagina, p.por_pagina))


@router.post("/contribuyente/perfil")
def contribuyente_perfil(p: Credencial, request: Request):
    """Ficha del contribuyente según Mi SII: datos, domicilios, actividades, régimen y atributos,
    representantes, socios, documentos autorizados, participaciones en otras sociedades,
    historial (actividades terminadas, domicilios eliminados) y trámites. Solo RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: perfil.perfil(s, rut, dv))
