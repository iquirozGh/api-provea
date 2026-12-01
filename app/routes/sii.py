"""Extractores del SII. No guardan datos tributarios: consultan y devuelven.

La clave llega en el cuerpo (desde el portal, que la guarda cifrada), se usa en
memoria para el login y se descarta. Nunca se registra. La sesión del SII la
administra el gestor (reutilización por unos minutos y frenos de seguridad).
"""
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.security import requiere_cliente
from services.sii import (bhe_emision, bte, declaracion, dj, f29, giros, honorarios, integral, perfil, peticiones, rcv, rcv_acciones, situacion, termino_giro,
                          ventas_diarias)
from services.sii.rut import separar_rut
from services.sii.gestor import gestor
from services.sii.sesion import SesionSII

router = APIRouter(prefix="/v1/sii", tags=["sii"], dependencies=[Depends(requiere_cliente)])


class Credencial(BaseModel):
    rut_login: str = Field(description="RUT con el que se entra al SII (ej. 16.458.204-3)")
    clave: SecretStr = Field(description="Clave tributaria. No se guarda ni se registra.")
    rut: str | None = Field(None, description="RUT a consultar, si es distinto del de login")
    forzar_login: bool = Field(False, description="Intento manual: se salta el freno de 24 h de la clave (no el del RUT)")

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
    tipos: list[int] | None = Field(None, max_length=30, description="Solo estos tipos de documento (p. ej. [56, 61]); sin esto, todos")
    estados: list[Literal["REGISTRO", "PENDIENTE", "NO_INCLUIR", "RECLAMADO"]] | None = Field(
        None, max_length=4, description="Solo compras: estados del RCV a traer (por defecto REGISTRO); cada documento lleva su estado")
    desglose: bool = Field(True, description="Detalle de otros impuestos por documento (una consulta más por documento)")


class PedidoAnio(Credencial):
    anio: int = Field(ge=2000, le=2100, description="Año calendario, ej. 2026")


class PedidoIntegral(Credencial):
    hasta: int | None = Field(None, ge=2000, le=2100, description="Último año de la ventana (por defecto, el actual)")
    anios: int = Field(7, ge=1, le=7, description="Cuántos años hacia atrás (el SII muestra hasta 7)")


class PedidoGiros(Credencial):
    anio: int | None = Field(None, ge=2000, le=2100, description="Solo este año; sin él, los últimos `anios`")
    anios: int = Field(7, ge=1, le=7, description="Cuántos años, contando el actual (una consulta por año)")


class PedidoMultas(Credencial):
    detalle: bool = Field(True, description="Imprimir cada giro (en memoria) para leer su naturaleza y la condonación")


class PedidoDeclaracion(PedidoPeriodo):
    folio: int | None = Field(None, description="Una declaración en particular (rectificada, anulada…); sin él, la vigente")


class PedidoDeclaracionCompleta(PedidoDeclaracion):
    con_html: bool = Field(False, description="Incluir el HTML del «Formulario Completo» del SII (~80 KB)")


class PedidoAnioTributario(Credencial):
    anio: int | None = Field(None, ge=2000, le=2100, description="Año tributario (ej. 2026 = renta 2025); por defecto, el vigente en el SII")


class PedidoAccesos(Credencial):
    pagina: int = Field(1, ge=1, description="Página, desde 1 (más recientes primero)")
    por_pagina: int = Field(50, ge=1, le=500)


def _extraer(request: Request, p: Credencial, fn: Callable[[SesionSII, str, str], dict]) -> dict:
    rut, dv = separar_rut(p.rut or p.rut_login)
    resultado, reusada = gestor.ejecutar(p.rut_login, p.clave.get_secret_value(),
                                         lambda s: fn(s, rut, dv), forzar=p.forzar_login)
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
    return _extraer(request, p, lambda s, rut, dv: rcv.detalle(s, rut, dv, p.periodo, operacion, p.tipos, p.estados, p.desglose))


@router.post("/ventas-diarias")
def ventas_diarias_(p: PedidoPeriodo, request: Request):
    """Boletas y comprobantes de pago electrónico del período, día por día."""
    return _extraer(request, p, lambda s, rut, dv: ventas_diarias.boletas(s, rut, dv, p.periodo))


@router.post("/giros/multas")
def giros_multas(p: PedidoMultas, request: Request):
    """Cuenta corriente de «Consulta y Pago de Giros»: multas de DJ, giros de renta (F22) y otros que no son F29.
    Con `detalle`, cada giro trae su naturaleza (glosa del giro impreso), recargos, condonación vigente y el total a
    pagar en el SII. Solo para el RUT de login. No paga ni guarda nada."""
    return _extraer(request, p, lambda s, rut, dv: giros.multas(s, rut, dv, p.detalle))


@router.post("/f29/integral")
def f29_integral(p: PedidoIntegral, request: Request):
    """Consulta Integral del F29: por cada mes de los últimos años, la declaración vigente (folio, fecha,
    con/sin pago) y su estado de fiscalización (sin observaciones, con observaciones, debe declarar…).
    Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: integral.integral(s, rut, dv, p.hasta, p.anios))


@router.post("/giros/impuestos")
def giros_impuestos(p: PedidoGiros, request: Request):
    """Giros de impuestos (F29/F50) emitidos por el SII: período, folio, emisión, vencimiento, estado,
    saldo, montos (giro, reajustes, intereses y multas), conceptos y eventos. Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: integral.giros(s, rut, dv, p.anio, p.anios))


@router.post("/peticiones")
def peticiones_administrativas(p: Credencial, request: Request):
    """Peticiones Administrativas del contribuyente (Sistema de Peticiones Administrativas del SII): folio, materia,
    texto de la solicitud, estado actual, funcionario asignado e historial de estados, más el catálogo de estados.
    Solo para el RUT de login. Solo lectura: no crea, retira ni modifica peticiones."""
    return _extraer(request, p, lambda s, rut, dv: peticiones.peticiones(s, rut, dv))


@router.post("/termino-giro/estado")
def termino_giro_estado(p: Credencial, request: Request):
    """Estado del término de giro en el SII («Consulta de Término de Giro»): la declaración presentada (fechas, código de
    estado), el texto oficial de su situación, la etapa (guardada, enviada_sin_pago, impuesto_por_pagar, asignada,
    actuaciones_pendientes, en_aprobacion, finalizada, anulada), el funcionario o la unidad asignada y las observaciones.
    `declaracion` = null si el RUT no tiene término de giro. Solo para el RUT de login. Solo lectura."""
    return _extraer(request, p, lambda s, rut, dv: termino_giro.estado(s, rut, dv))


@router.post("/f29/declaracion")
def f29_declaracion(p: PedidoDeclaracionCompleta, request: Request):
    """F29 declarado del período: folio, código interno, estado, fechas de presentación y envío a Tesorería, y TODOS
    los códigos declarados (también los internos); con `con_html`, el formulario completo del SII. 404 si no hay
    declaración. Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: declaracion.declaracion(s, rut, dv, p.periodo, p.folio, p.con_html))


@router.post("/f29/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def f29_pdf(p: PedidoDeclaracion, request: Request):
    """PDF oficial del F29 declarado («Formulario Compacto», con el timbre «Recibida y pagada por internet»).
    No se guarda: se entrega tal cual. 404 si no hay declaración. Solo para el RUT de login."""
    contenido = _extraer(request, p, lambda s, rut, dv: declaracion.pdf(s, rut, dv, p.periodo, p.folio))
    return Response(contenido, media_type="application/pdf", headers={"Cache-Control": "no-store"})


@router.post("/dj/presentadas")
def dj_presentadas(p: PedidoAnioTributario, request: Request):
    """Declaraciones juradas de renta presentadas y su estado (Aceptada, …) en el año tributario y los dos
    anteriores. Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: dj.presentadas(s, rut, dv, p.anio))


class PedidoDjDetalle(PedidoAnioTributario):
    formularios: list[int] | None = Field(None, max_length=20, description="Solo estas DJ (ej. [1947, 1948]); por defecto, todas")


@router.post("/dj/detalle")
def dj_detalle(p: PedidoDjDetalle, request: Request):
    """Contenido de las DJ de renta presentadas en el año tributario: por DJ, folio, estado y sus secciones con un registro
    por informado (Sección B), p. ej. la 1947 con base imponible, retiros y PPM de cada propietario. Solo para el RUT de
    login. Toma la presentación vigente de cada DJ (la última aceptada)."""
    return _extraer(request, p, lambda s, rut, dv: dj.detalle(s, rut, dv, p.anio, p.formularios))


@router.post("/dj/terceros")
def dj_terceros(p: PedidoAnioTributario, request: Request):
    """Información que terceros informaron al SII sobre el contribuyente para el año tributario (base de la
    propuesta del F22): DJ 1879, 1887, 1890, 1948…, PPM anual actualizado, ingresos F29 vs RCV, préstamos.
    Cada sección: código, título, columnas, filas y `valores` {columna: monto}. Solo para el RUT de login."""
    return _extraer(request, p, lambda s, rut, dv: dj.terceros(s, rut, dv, p.anio))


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



# ── Emisión de boletas de honorarios (usuario autorizado o boleta normal a nombre propio) ────────────
class ItemBHE(BaseModel):
    descripcion: str = Field(min_length=1, max_length=100)
    valor: int = Field(gt=0, le=99_999_999, description="Valor bruto del ítem")


class PedidoBHE(BaseModel):
    rut_login: str = Field(description="Quien entra al SII: usuario autorizado (autorizado) o el propio emisor (normal)")
    clave: SecretStr
    modalidad: Literal["autorizado", "normal"] = Field("autorizado", description="autorizado = a nombre del autorizador · normal = a nombre propio")
    rut_receptor: str
    nombre_receptor: str = Field(max_length=100)
    domicilio: str = Field(min_length=1, max_length=200)
    comuna: str = Field(min_length=2, max_length=60)
    tipo_retencion: Literal[1, 2] = Field(1, description="1 = retiene el receptor · 2 = retiene el emisor")
    items: list[ItemBHE] = Field(min_length=1, max_length=14)

    @field_validator("rut_login", "rut_receptor")
    @classmethod
    def _rut(cls, v: str) -> str:
        cuerpo, dv = separar_rut(v)
        return f"{cuerpo}-{dv}"


class PedidoEmitirBHE(PedidoBHE):
    bruto_esperado: int = Field(gt=0, description="Monto bruto que debe mostrar el borrador del SII; si no coincide, no se emite")
    confirmo_emision: Literal[True] = Field(description="Debe ser true: la emisión es irreversible")


def _datos_bhe(p: PedidoBHE) -> dict:
    return {"modalidad": p.modalidad, "rut_receptor": p.rut_receptor, "nombre_receptor": p.nombre_receptor, "domicilio": p.domicilio, "comuna": p.comuna,
            "tipo_retencion": p.tipo_retencion, "items": [i.model_dump() for i in p.items]}


@router.post("/bhe/borrador")
def bhe_borrador(p: PedidoBHE, request: Request):
    """Borrador de la boleta tal como lo arma el SII (montos, receptor, emisor). NO emite."""
    resultado, reusada = gestor.ejecutar(p.rut_login, p.clave.get_secret_value(), lambda s: bhe_emision.borrador(s, _datos_bhe(p)))
    request.state.sesion_reusada = reusada
    return resultado


@router.post("/bhe/emitir")
def bhe_emitir(p: PedidoEmitirBHE, request: Request):
    """EMITE la boleta (irreversible; solo se corrige anulándola en el SII). Antes del envío final verifica que el
    borrador del SII tenga el receptor y el bruto esperados. Si falla después del envío: error bhe_resultado_incierto."""
    resultado, reusada = gestor.ejecutar(p.rut_login, p.clave.get_secret_value(),
                                         lambda s: bhe_emision.emitir(s, _datos_bhe(p), p.bruto_esperado))
    request.state.sesion_reusada = reusada
    return resultado



class PedidoPdfBHE(Credencial):
    codigo_barras: str = Field(min_length=10, max_length=40)


@router.post("/bhe/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def bhe_pdf(p: PedidoPdfBHE, request: Request):
    """PDF de una boleta de honorarios emitida (con la clave del EMISOR). No se guarda: se entrega tal cual."""
    contenido, reusada = gestor.ejecutar(p.rut_login, p.clave.get_secret_value(), lambda s: bhe_emision.pdf(s, p.codigo_barras))
    request.state.sesion_reusada = reusada
    return Response(contenido, media_type="application/pdf", headers={"Cache-Control": "no-store"})


# ── RCV: acciones que escriben en el SII (excepción a la regla de solo lectura) ──
class DocumentoCompra(BaseModel):
    tipo_doc: int = Field(ge=1, le=999)
    folio: int = Field(ge=1)
    rut_contraparte: str = Field(max_length=20, description="RUT del proveedor (emisor del documento)")

    @field_validator("rut_contraparte")
    @classmethod
    def _rut(cls, v: str) -> str:
        cuerpo, dv = separar_rut(v)
        return f"{cuerpo}-{dv}"


class PedidoTipoCompra(PedidoPeriodo):
    documentos: list[DocumentoCompra] = Field(min_length=1, max_length=50)
    tipo_compra: int = Field(ge=1, le=7, description="1 Del Giro · 2 Supermercados · 3 Bienes Raíces · 4 Activo Fijo · "
                                                    "5 IVA Uso Común · 6 IVA no Recuperable · 7 No Corresp. Incluir")
    confirmo_cambio: Literal[True] = Field(description="Debe ser true: modifica el RCV (y la propuesta del F29)")


@router.post("/rcv/tipo-compra")
def rcv_tipo_compra(p: PedidoTipoCompra, request: Request):
    """CAMBIA el tipo de compra de documentos del registro de compras (uno por uno; relee antes de cambiar).
    Resultado por documento: cambiado | sin_cambio | rechazado | no_encontrado | incierto."""
    docs = [d.model_dump() for d in p.documentos]
    return _extraer(request, p, lambda s, rut, dv: rcv_acciones.cambiar_tipo_compra(s, rut, dv, p.periodo, docs, p.tipo_compra))


class PedidoAceptar(PedidoPeriodo):
    documentos: list[DocumentoCompra] = Field(min_length=1, max_length=25)
    evento: Literal["ERM"] = Field("ERM", description="ERM = acuse de recibo de mercaderías y servicios (Ley 19.983)")
    confirmo_aceptacion: Literal[True] = Field(description="Debe ser true: la aceptación es IRREVERSIBLE")


@router.post("/rcv/aceptar")
def rcv_aceptar(p: PedidoAceptar, request: Request):
    """ACEPTA compras pendientes (acuse de recibo, irreversible; ≤25). Lee «Pendientes» antes y después para confirmar.
    Resultado por documento: aceptado | no_pendiente | rechazado | incierto."""
    docs = [d.model_dump() for d in p.documentos]
    return _extraer(request, p, lambda s, rut, dv: rcv_acciones.aceptar_pendientes(s, rut, dv, p.periodo, docs, p.evento))
