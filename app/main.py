"""api.provea.cl — APIs privadas de Provea (primera meta: extracción de datos del SII)."""
import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import config
from app.database import conectar
from app.routes import indicadores, previred, sii, v1
from app.security import TokenInvalido
from services.sii.bhe_emision import BorradorDistinto, DatosInvalidos, ResultadoIncierto
from services.sii.rcv_acciones import DocumentoInvalido
from services.previred.sesion import PreviredDatosEmpresa, PreviredSesionPerdida, PreviredSinEmpresa, PreviredSinPlanillas
from services.sii.declaracion import SinDeclaracion
from services.sii.sesion import (ConsultaDiferida, ErrorSII, FrenoLogin, LimiteSII, LoginBloqueado, LoginIncierto, LoginRechazado,
                                 SIINoDisponible, SinAutorizacion)

# Swagger (/docs) queda disponible, pero fuera de dev solo se alcanza desde el VPS
# (túnel SSH): el filtro de abajo lo esconde de internet.
app = FastAPI(title="api.provea.cl", version=config.VERSION, redoc_url=None)
app.include_router(v1.router)
app.include_router(sii.router)
app.include_router(previred.router)
app.include_router(indicadores.router)


@app.exception_handler(TokenInvalido)
async def _token_invalido(request: Request, _exc):
    request.state.error = "token_invalido"
    return JSONResponse({"error": "token_invalido"}, status_code=401,
                        headers={"WWW-Authenticate": "Bearer"})


@app.exception_handler(RequestValidationError)
async def _validacion(request: Request, exc: RequestValidationError):
    request.state.error = "pedido_invalido"
    # La respuesta por defecto de FastAPI repite lo recibido ("input"), y ahí
    # puede venir la clave del SII: se devuelve solo qué campo falló y por qué.
    errores = [{"campo": ".".join(str(x) for x in e.get("loc", ())[1:]), "error": e.get("msg", "")}
               for e in exc.errors()]
    return JSONResponse({"error": "pedido_invalido", "detalle": errores}, status_code=422)


_HTTP_POR_ERROR_SII = {SinDeclaracion: 404, DocumentoInvalido: 422, DatosInvalidos: 422, BorradorDistinto: 409, ResultadoIncierto: 504, LoginRechazado: 422, LoginBloqueado: 422, LoginIncierto: 502, SinAutorizacion: 403, SIINoDisponible: 502,
                       FrenoLogin: 423, LimiteSII: 429, ConsultaDiferida: 422,
                       PreviredSinEmpresa: 404, PreviredSinPlanillas: 404, PreviredSesionPerdida: 502,
                       PreviredDatosEmpresa: 409}


@app.exception_handler(ErrorSII)
async def _error_sii(request: Request, exc: ErrorSII):
    request.state.error = exc.codigo
    headers = {"Retry-After": str(exc.reintentar_en)} if isinstance(exc, LimiteSII) else None
    return JSONResponse({"error": exc.codigo, "mensaje": str(exc)}, headers=headers,
                        status_code=next((_HTTP_POR_ERROR_SII[t] for t in type(exc).__mro__ if t in _HTTP_POR_ERROR_SII), 502))


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


@app.middleware("http")
async def filtro_y_bitacora(request: Request, call_next):
    ruta = request.url.path
    # Defensa en profundidad: aunque nginx ya bloquea, la app tampoco atiende a
    # nadie de afuera. Detrás de nginx la IP es la del visitante (proxy-headers),
    # así que solo pasa lo que nace dentro del VPS.
    if config.SOLO_LOCAL and ruta not in config.RUTAS_PUBLICAS and _ip(request) not in config.IPS_LOCALES:
        return JSONResponse({"detail": "Not Found"}, status_code=404)

    inicio = time.perf_counter()
    resp = await call_next(request)
    ms = int((time.perf_counter() - inicio) * 1000)

    if ruta.startswith("/v1/"):
        con = conectar()
        try:
            reusada = getattr(request.state, "sesion_reusada", None)
            con.execute("INSERT INTO tb_auditoria (cliente_id, metodo, ruta, codigo, ms, ip, error, "
                        "sesion_reusada) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (getattr(request.state, "cliente_id", None), request.method, ruta,
                         resp.status_code, ms, _ip(request), getattr(request.state, "error", None),
                         None if reusada is None else int(reusada)))
            con.commit()
        finally:
            con.close()

    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/salud", include_in_schema=False)
def salud():
    """Lo usan el deploy y el monitoreo: confirma que el servicio y su BD responden."""
    con = conectar()
    try:
        con.execute("SELECT 1 FROM tb_cliente_api LIMIT 1")
    finally:
        con.close()
    return {"ok": True, "env": config.ENV, "version": config.VERSION}
