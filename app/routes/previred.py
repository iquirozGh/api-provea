"""Previred (sin API oficial): consultas por HTTP con la clave del usuario Previred del estudio. Solo lectura.

La clave llega en el cuerpo (el portal la guarda cifrada en su bóveda), se usa en memoria para el ingreso y se
descarta. Cada llamada es un ingreso (Previred trabaja con una pantalla «actual» por sesión: no se reutiliza entre
llamadas); por eso /remuneraciones recorre todas las empresas en una sola sesión.
"""
from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.security import requiere_cliente
from services.previred import consultas
from services.previred.sesion import SesionPrevired
from services.sii.rut import separar_rut

router = APIRouter(prefix="/v1/previred", tags=["previred"], dependencies=[Depends(requiere_cliente)])


class Credencial(BaseModel):
    rut_login: str = Field(description="RUT del usuario de Previred (ej. 16.758.048-3)")
    clave: SecretStr = Field(description="Clave de Previred. No se guarda ni se registra.")
    forzar_login: bool = Field(False, description="Intento manual: se salta el freno de 24 h de la clave (no el del RUT)")

    @field_validator("rut_login")
    @classmethod
    def _rut(cls, v: str) -> str:
        cuerpo, dv = separar_rut(v)
        return f"{cuerpo}-{dv}"


class PedidoRemuneraciones(Credencial):
    periodo: str = Field(pattern=r"^20\d{2}(0[1-9]|1[0-2])$", description="Período de remuneraciones AAAAMM de las planillas pagadas")
    empresas: list[str] | None = Field(None, max_length=200, description="RUT de los empleadores; sin esto, todos")


class PedidoHistorial(Credencial):
    empresa: str = Field(description="RUT del empleador")
    periodos: list[str] = Field(min_length=1, max_length=36, description="Períodos AAAAMM de planillas pagadas (hasta 36)")
    con_deudas: bool = Field(True, description="Además, el módulo Deudas (otro ingreso), solo de esta empresa")

    @field_validator("periodos")
    @classmethod
    def _periodos(cls, v: list[str]) -> list[str]:
        import re
        if any(not re.fullmatch(r"20\d{2}(0[1-9]|1[0-2])", p) for p in v):
            raise ValueError("Períodos AAAAMM")
        return v


class PedidoPdf(Credencial):
    empresa: str = Field(description="RUT del empleador")
    division: str = Field("00", max_length=4)
    periodo: str = Field(pattern=r"^20\d{2}(0[1-9]|1[0-2])$")
    folios: list[str] | None = Field(None, max_length=40, description="Solo estas planillas; sin esto, todas las pagadas del período")


def _sesion(p: Credencial, modulo: str) -> SesionPrevired:
    return SesionPrevired.iniciar(p.rut_login, p.clave.get_secret_value(), modulo, p.forzar_login)


@router.post("/empresas")
def empresas(p: Credencial):
    """Empleadores a cargo del usuario de Previred (RUT, división, razón social, marca DNP)."""
    with _sesion(p, "empresas") as s:
        return {"empresas": consultas.empresas(s)}


@router.post("/deudas")
def deudas(p: Credencial):
    """Módulo «Pago de Deudas y Regularizaciones»: empleadores con deudas, con pagos de deudas y con DNPA."""
    with _sesion(p, "deudas") as s:
        return consultas.deudas(s)


@router.post("/remuneraciones")
def remuneraciones(p: PedidoRemuneraciones):
    """Por empleador (todos o los pedidos), en un solo ingreso: nóminas por pagar del período vigente en Previred
    (`por_pagar`, con su total) y planillas pagadas de `periodo` (institución, folio, total pagado)."""
    with _sesion(p, "empresas") as s:
        return consultas.remuneraciones(s, p.periodo, p.empresas)


@router.post("/historial")
def historial(p: PedidoHistorial):
    """Diagnóstico de UNA empresa: nóminas por pagar del período vigente y lo pagado en cada período pedido (hasta 36,
    en un solo ingreso) + (con_deudas) si aparece con deudas, pagos de deudas o DNPA; con DNPA, `dnpa_detalle`
    agregado (trabajadores por institución y período, sin nombres ni montos: Previred no los informa). Nunca entrega otras empresas
    del usuario de Previred. 404 previred_sin_empresa si el usuario no maneja esa empresa."""
    with _sesion(p, "empresas") as s:
        salida = consultas.historial(s, p.empresa, p.periodos)
    if p.con_deudas:
        cuerpo = separar_rut(p.empresa)[0]
        try:
            with _sesion(p, "deudas") as s:
                d = consultas.deudas(s)
                salida["deudas"] = {k: [x for x in v if x["rut"].split("-")[0] == cuerpo] for k, v in d.items()}
                if salida["deudas"]["dnpa"]:
                    try:
                        salida["dnpa_detalle"] = consultas.dnpa_detalle(s, p.empresa, salida["deudas"]["dnpa"][0].get("division"))
                    except Exception as exc:  # noqa: BLE001  (sin el detalle, la marca DNPA igual queda)
                        salida["dnpa_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        except Exception as exc:  # noqa: BLE001  (lo pagado ya se leyó: el módulo Deudas queda como aviso)
            salida["deudas_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    return salida


@router.post("/planillas/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def planillas_pdf(p: PedidoPdf):
    """PDF oficial de las planillas pagadas del período (comprobantes de pago de cotizaciones), unidas en un solo
    archivo. Encabezado `X-Planillas` = cuántas. 404 previred_sin_planillas si no hay. No se guarda."""
    with _sesion(p, "empresas") as s:
        contenido, incluidas = consultas.planillas_pdf(s, p.empresa, p.division, p.periodo, p.folios)
    return Response(contenido, media_type="application/pdf", headers={"Cache-Control": "no-store", "X-Planillas": str(len(incluidas))})
