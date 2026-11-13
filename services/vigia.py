"""Vigía: detecta si el SII cambió algo que rompe los extractores, sin usar claves.

Dos tipos de chequeo:
- Sondas al SII sin sesión: el formulario de login sigue igual y las páginas que
  usamos siguen existiendo (responden "no autorizado", no "no existe").
- Tráfico real: si en las últimas 24 h un extractor falla seguido por causas que no
  son del cliente (clave, permisos), probablemente el SII cambió su respuesta.

Avisa al fallar y al recuperarse; mientras dure una falla, repite cada REPETIR_HORAS.
"""
import re
import sqlite3
import time
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx

from services.sii import sesion

REPETIR_HORAS = 6
ERRORES_DEL_SII = ("sii_no_disponible", "sii_error", "sii_sesion_expirada")
MIN_FALLAS, MIN_PROPORCION = 3, 0.5

CAMPOS_LOGIN = {"rut", "dv", "referencia", "411", "rutcntr", "clave"}
SONDAS_401 = {   # APIs JSON: sin sesión responden 401 (señal de que siguen ahí)
    "api_rcv": ("API del RCV", "POST", "https://www4.sii.cl/consdcvinternetui/services/data/facadeService/getResumen"),
    "api_f29": ("API del F29", "POST", "https://www4.sii.cl/propuestaf29ui/services/data/"
                                       "facadeAdapterService/getDeclaracionConEstados"),
    "api_f29_propuesta": ("API propuesta F29", "POST", "https://www4.sii.cl/propuestaf29ui/services/data/"
                          "facadeAdapterService/getDeclaracionConCondicionesYTipoPropuesta"),
    "api_ventas_diarias": ("API ventas diarias", "POST", "https://www4.sii.cl/complementoscvui/services/data/"
                           "facadeServiceBoletasDiarias/obtieneListaBoletasMes"),
    "api_giros": ("API pago de giros", "GET", "https://www2.sii.cl/pagogiro-ms/api/listar-ctacte"),
    "api_dj_renta": ("API DJ de renta", "POST", "https://www4.sii.cl/djconsultarentaui/services/data/facadeService/getDjIntegralAnual"),
}
# Ficha de Mi SII: sin sesión responde 200 con codigoResp -2.
SONDA_MISII = ("misii_ficha", "Ficha Mi SII", "https://misiir.sii.cl/cgi_misii/CViewCarta.cgi")
# Tablas de Mi SII (situación, F29 del año): sin sesión, una página que carga el login.
SONDA_MISII_TABLAS = ("misii_tablas", "Tablas Mi SII", "https://misiir.sii.cl/cgi_misii/client001.cgi",
                      "manejaAutenticacion.js")
SONDAS_LOGIN = {  # páginas de loa: sin sesión redirigen a /AUT2000/; si no existen, "Request Rejected"
    "bhe_emitidas": ("Informe BHE emitidas", "https://loa.sii.cl/cgi_IMT/TMBCOC_InformeMensualBhe.cgi"),
    "bhe_recibidas": ("Informe BHE recibidas", "https://loa.sii.cl/cgi_IMT/TMBCOC_InformeMensualBheRec.cgi"),
}
# zeus no redirige sin sesión: responde 200 con este aviso (señal de que la página sigue ahí).
# Sin los parámetros del informe responde 500; y corta ~1 de cada 5 conexiones → reintentos.
SONDA_BTE = ("bte_terceros", "Informe BTE de terceros",
             "https://zeus.sii.cl/cvc_cgi/bte/bte_indiv_cons2?DIA=1&MESM=01&ANOM=2026&TIPO=mensual"
             "&AUTEN=RUTCLAVE&CNTR=1&PAGINA=1", "no se encuentra autenticado")
INTENTOS_ZEUS = 3
# Aplicaciones GWT (Consulta Integral F29, Giros): el cargador público responde, la permutación existe y el servicio,
# sin sesión, contesta //EX con el aviso de login (302 a /AUT2000/). Liviano: no baja los ~2 MB de JavaScript.
SONDAS_GWT = {
    "gwt_integral": ("Consulta Integral F29", "https://www4.sii.cl/sifmConsultaInternet/", "sifmConsulta", "svcConsulta"),
    "gwt_giros": ("Giros de impuestos", "https://www4.sii.cl/rfiInternet/", "rfi", "formularioFacade"),
}


def _chequeo(id_: str, nombre: str, ok: bool, detalle: str) -> dict:
    return {"id": id_, "nombre": nombre, "estado": "ok" if ok else "falla", "detalle": detalle}


def sondas_sii(transport: httpx.BaseTransport | None = None) -> list[dict]:
    salida = []
    with httpx.Client(timeout=20, follow_redirects=False, transport=transport,
                      headers={"User-Agent": sesion.UA}) as c:
        try:
            html = c.get(sesion.LOGIN_PAGE).text
            accion = re.search(r'<form[^>]*id="myform"[^>]*>', html)
            nombres = set(re.findall(r'<input[^>]*name="([^"]+)"', html))
            faltan = CAMPOS_LOGIN - nombres
            ok = bool(accion) and "CAutInicio.cgi" in accion.group(0) and not faltan
            detalle = "igual que siempre" if ok else (
                f"faltan campos: {', '.join(sorted(faltan))}" if faltan else "cambió el destino del formulario")
            salida.append(_chequeo("login_formulario", "Formulario de login del SII", ok, detalle))
        except httpx.HTTPError as exc:
            salida.append(_chequeo("login_formulario", "Formulario de login del SII", False,
                                   f"no responde ({type(exc).__name__})"))

        for id_, (nombre, metodo, url) in SONDAS_401.items():
            try:
                r = c.request(metodo, url, json={"metaData": {}, "data": {}} if metodo == "POST" else None,
                              headers={"Accept": "application/json, text/plain, */*"})
                salida.append(_chequeo(id_, nombre, r.status_code == 401,
                                       "responde" if r.status_code == 401 else f"respondió HTTP {r.status_code}"))
            except httpx.HTTPError as exc:
                salida.append(_chequeo(id_, nombre, False, f"no responde ({type(exc).__name__})"))

        for id_, (nombre, url) in SONDAS_LOGIN.items():
            try:
                r = c.get(url)
                ok = r.status_code in (301, 302, 303) and "/AUT2000/" in r.headers.get("location", "")
                salida.append(_chequeo(id_, nombre, ok, "responde" if ok else
                                       f"respondió HTTP {r.status_code} (¿cambió de dirección?)"))
            except httpx.HTTPError as exc:
                salida.append(_chequeo(id_, nombre, False, f"no responde ({type(exc).__name__})"))

        id_, nombre, url = SONDA_MISII
        try:
            r = c.post(url, data={"opc": "112"})
            ok = r.status_code == 200 and r.json().get("codigoResp") == -2
            salida.append(_chequeo(id_, nombre, ok, "responde" if ok else
                                   f"respondió HTTP {r.status_code} sin el aviso de autenticación (¿cambió?)"))
        except (httpx.HTTPError, ValueError) as exc:
            salida.append(_chequeo(id_, nombre, False, f"no responde ({type(exc).__name__})"))

        id_, nombre, url, aviso = SONDA_MISII_TABLAS
        try:
            r = c.post(url, content="OPT=8&VIEW=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
            ok = r.status_code == 200 and aviso in r.text
            salida.append(_chequeo(id_, nombre, ok, "responde" if ok else
                                   f"respondió HTTP {r.status_code} sin la página de login (¿cambió?)"))
        except httpx.HTTPError as exc:
            salida.append(_chequeo(id_, nombre, False, f"no responde ({type(exc).__name__})"))

        id_, nombre, url, aviso = SONDA_BTE
        try:
            for intento in range(INTENTOS_ZEUS):
                try:
                    r = c.get(url)
                    break
                except httpx.HTTPError:
                    if intento == INTENTOS_ZEUS - 1:
                        raise
                    time.sleep(1)
            r.encoding = "iso-8859-1"
            ok = r.status_code == 200 and aviso in r.text
            salida.append(_chequeo(id_, nombre, ok, "responde" if ok else
                                   f"respondió HTTP {r.status_code} sin el aviso de sesión (¿cambió?)"))
        except httpx.HTTPError as exc:
            salida.append(_chequeo(id_, nombre, False, f"no responde ({type(exc).__name__})"))

        for id_, (nombre, base, modulo, servicio) in SONDAS_GWT.items():
            try:
                perms = re.findall(r"'([0-9A-F]{32})'", c.get(f"{base}{modulo}.nocache.js").text)
                if not perms:
                    salida.append(_chequeo(id_, nombre, False, "el cargador de la aplicación cambió (sin permutaciones)"))
                    continue
                if c.head(f"{base}{perms[0]}.cache.html").status_code != 200:
                    salida.append(_chequeo(id_, nombre, False, "no se encuentra el código de la aplicación"))
                    continue
                r = c.post(f"{base}{servicio}", content=f"7|0|4|{base}|0|x|y|1|2|3|4|0|".encode(),
                           headers={"Content-Type": "text/x-gwt-rpc; charset=utf-8"})
                ok = r.status_code == 200 and r.text.startswith("//EX") and "AUT2000" in r.text
                salida.append(_chequeo(id_, nombre, ok, "responde" if ok else
                                       f"respondió HTTP {r.status_code} sin el aviso de login (¿cambió?)"))
            except httpx.HTTPError as exc:
                salida.append(_chequeo(id_, nombre, False, f"no responde ({type(exc).__name__})"))
    return salida


def trafico(con: sqlite3.Connection) -> list[dict]:
    filas = con.execute(
        "SELECT ruta, COUNT(*) AS total, "
        f"SUM(CASE WHEN error IN ({','.join('?' * len(ERRORES_DEL_SII))}) THEN 1 ELSE 0 END) AS fallas "
        "FROM tb_auditoria WHERE ruta LIKE '/v1/sii/%' AND at > datetime('now','localtime','-24 hours') "
        "GROUP BY ruta", ERRORES_DEL_SII).fetchall()
    salida = []
    for f in filas:
        malo = f["fallas"] >= MIN_FALLAS and f["fallas"] / f["total"] >= MIN_PROPORCION
        salida.append(_chequeo(f"trafico:{f['ruta']}", f"Extractor {f['ruta'].removeprefix('/v1/sii/')}",
                               not malo, f"{f['fallas']} de {f['total']} llamadas fallaron en 24 h"))
    return salida


def procesar(con: sqlite3.Connection, chequeos: list[dict], avisar: Callable[[str], bool],
             ahora: datetime | None = None) -> dict:
    """Guarda el estado de cada chequeo y avisa los cambios. Devuelve un resumen."""
    ahora = ahora or datetime.now()
    ts = ahora.strftime("%Y-%m-%d %H:%M:%S")
    fallas, recuperados, avisos = [], [], 0
    for c in chequeos:
        antes = con.execute("SELECT * FROM tb_vigia WHERE chequeo = ?", (c["id"],)).fetchone()
        if c["estado"] == "falla":
            fallas.append(c["id"])
            nueva = not antes or antes["estado"] != "falla"
            vencido = antes and antes["avisado_at"] and \
                datetime.strptime(antes["avisado_at"], "%Y-%m-%d %H:%M:%S") <= ahora - timedelta(hours=REPETIR_HORAS)
            avisado = antes["avisado_at"] if antes and not nueva else None
            if nueva or vencido or not avisado:
                if avisar(f"⚠️ api.provea.cl — Falla: {c['nombre']}\n{c['detalle']}"):
                    avisado, avisos = ts, avisos + 1
            desde = antes["desde"] if antes and not nueva else ts
        else:
            if antes and antes["estado"] == "falla":
                recuperados.append(c["id"])
                if avisar(f"✅ api.provea.cl — Recuperado: {c['nombre']}\n{c['detalle']}"):
                    avisos += 1
            avisado = None
            desde = antes["desde"] if antes and antes["estado"] == "ok" else ts
        con.execute("INSERT OR REPLACE INTO tb_vigia (chequeo, estado, detalle, desde, revisado_at, avisado_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)", (c["id"], c["estado"], c["detalle"], desde, ts, avisado))
    con.commit()
    return {"chequeos": len(chequeos), "fallas": fallas, "recuperados": recuperados, "avisos": avisos}
