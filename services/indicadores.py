"""Indicadores económicos: UF, dólar observado, UTM e IPC (variación mensual).

Fuente principal: Banco Central de Chile (SieteRestWS), la oficial; entrega además la UF de fechas
futuras ya publicadas (del 10 de un mes al 9 del siguiente). Respaldo: findic.cl (sin credenciales).
mindicador.cl no se usa: rechaza conexiones desde el VPS.

Reglas:
  · diarios (uf, dolar): el valor del día; si ese día no hay (dólar en fin de semana o feriado), el
    último día hábil anterior.
  · mensuales (utm, ipc): el del mes de la fecha.
  · fecha futura aún no publicada: el último valor publicado, marcado como tal (`exacto = False`).
Solo se guarda en caché lo exacto.
"""
import json
import sqlite3
from datetime import date, timedelta

import httpx

from app import config

BCCH = "https://si3.bcentral.cl/SieteRestWS/SieteRestWS.ashx"
FINDIC = "https://findic.cl/api"
SERIES = {   # codigo -> (serie del Banco Central, frecuencia, nombre)
    "uf": ("F073.UFF.PRE.Z.D", "diaria", "Unidad de fomento"),
    "dolar": ("F073.TCO.PRE.Z.D", "diaria", "Dólar observado"),
    "utm": ("F073.UTR.PRE.Z.M", "mensual", "Unidad tributaria mensual"),
    "ipc": ("F074.IPC.VAR.Z.2023.C.M", "mensual", "IPC variación mensual (%)"),
}
VENTANA_DIAS = 12          # hacia atrás, para hallar el último día hábil

# Las pruebas lo reemplazan por un httpx.MockTransport.
TRANSPORTE: httpx.BaseTransport | None = None


class IndicadorNoDisponible(Exception):
    pass


def _cliente() -> httpx.Client:
    return httpx.Client(timeout=8, transport=TRANSPORTE)


def _bcch(serie: str, desde: date, hasta: date) -> list[tuple[date, float]]:
    """Observaciones válidas [(fecha, valor)] de la serie entre dos fechas (vacío si no hay credencial o falla)."""
    if not (config.BCCH_USER and config.BCCH_PASS):
        return []
    try:
        with _cliente() as c:
            r = c.get(BCCH, params={"user": config.BCCH_USER, "pass": config.BCCH_PASS, "function": "GetSeries",
                                    "timeseries": serie, "firstdate": desde.isoformat(), "lastdate": hasta.isoformat()})
        if r.status_code != 200:
            return []
        datos = json.loads(r.content.decode("latin-1"))          # el BCCh responde en latin-1
    except (httpx.HTTPError, ValueError):
        return []
    if datos.get("Codigo") != 0:
        return []
    salida = []
    for o in (datos.get("Series") or {}).get("Obs") or []:
        if o.get("statusCode") != "OK":
            continue
        try:
            d, m, a = o["indexDateString"].split("-")
            salida.append((date(int(a), int(m), int(d)), float(o["value"])))
        except (KeyError, ValueError):
            continue
    return sorted(salida)


def _findic(codigo: str, fecha: date | None) -> tuple[date, float] | None:
    ruta = f"{FINDIC}/{codigo}" + (f"/{fecha:%d-%m-%Y}" if fecha else "")
    try:
        with _cliente() as c:
            r = c.get(ruta)
        if r.status_code != 200:
            return None
        serie = r.json().get("serie") or []
    except (httpx.HTTPError, ValueError):
        return None
    for s in serie:
        try:
            return date.fromisoformat(str(s["fecha"])[:10]), float(s["valor"])
        except (KeyError, ValueError, TypeError):
            continue
    return None


def _normalizar(codigo: str, fecha: date) -> date:
    return fecha.replace(day=1) if SERIES[codigo][1] == "mensual" else fecha


def valor(con: sqlite3.Connection, codigo: str, fecha: date, hoy: date | None = None) -> dict:
    """{codigo, nombre, fecha, valor, fecha_dato, exacto, fuente}. Errores: IndicadorNoDisponible."""
    if codigo not in SERIES:
        raise IndicadorNoDisponible(f"Indicador desconocido: {codigo}")
    hoy = hoy or date.today()
    serie, frecuencia, nombre = SERIES[codigo]
    fecha = _normalizar(codigo, fecha)
    base = {"codigo": codigo, "nombre": nombre, "fecha": fecha.isoformat()}

    fila = con.execute("SELECT valor, fuente FROM tb_indicador WHERE codigo = ? AND fecha = ?", (codigo, fecha.isoformat())).fetchone()
    if fila:
        return base | {"valor": fila["valor"], "fecha_dato": fecha.isoformat(), "exacto": True, "fuente": fila["fuente"]}

    # 1) Banco Central: la observación de la fecha o, si no hay, la última hábil anterior.
    desde = fecha - timedelta(days=VENTANA_DIAS) if frecuencia == "diaria" else fecha
    obs = [o for o in _bcch(serie, desde, fecha) if o[0] <= fecha]
    hallado, fuente = (obs[-1], "bcentral") if obs else (None, None)
    # 2) findic.cl
    if not hallado:
        hallado, fuente = _findic(codigo, fecha), "findic"
        if hallado and hallado[0] > fecha:
            hallado = None
    exacto = bool(hallado) and (hallado[0] == fecha or frecuencia == "diaria" and fecha < hoy)
    # 3) Fecha futura aún no publicada: el último valor publicado.
    if not hallado and fecha >= hoy:
        ultimos = _bcch(serie, hoy - timedelta(days=40), hoy + timedelta(days=40))
        hallado, fuente = (ultimos[-1], "bcentral") if ultimos else (_findic(codigo, None), "findic")
        exacto = False
    if not hallado:
        raise IndicadorNoDisponible(f"No hay {nombre} para {fecha:%d-%m-%Y}.")
    if exacto:
        con.execute("INSERT OR REPLACE INTO tb_indicador (codigo, fecha, valor, fuente) VALUES (?,?,?,?)",
                    (codigo, fecha.isoformat(), hallado[1], fuente))
        con.commit()
    return base | {"valor": hallado[1], "fecha_dato": hallado[0].isoformat(), "exacto": exacto, "fuente": fuente}
