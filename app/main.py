"""api.provea.cl — APIs privadas de Provea (primera meta: extracción de datos del SII)."""
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app import config
from app.database import conectar
from app.routes import v1
from app.security import TokenInvalido

# Swagger (/docs) queda disponible, pero fuera de dev solo se alcanza desde el VPS
# (túnel SSH): el filtro de abajo lo esconde de internet.
app = FastAPI(title="api.provea.cl", version=config.VERSION, redoc_url=None)
app.include_router(v1.router)


@app.exception_handler(TokenInvalido)
async def _token_invalido(_request: Request, _exc):
    return JSONResponse({"error": "token_invalido"}, status_code=401,
                        headers={"WWW-Authenticate": "Bearer"})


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
            con.execute("INSERT INTO tb_auditoria (cliente_id, metodo, ruta, codigo, ms, ip) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (getattr(request.state, "cliente_id", None), request.method, ruta,
                         resp.status_code, ms, _ip(request)))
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
