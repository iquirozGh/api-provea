"""Indicadores: Banco Central primero, findic de respaldo, último hábil y fechas futuras (red simulada)."""
from datetime import date

import httpx
import pytest

from app import config
from app.database import conectar
from services import indicadores

HOY = date(2026, 11, 3)


class Red:
    """Banco Central y findic simulados. `bcch` = {serie: {fecha: valor}}; `findic` = {codigo: {fecha|None: valor}}."""
    def __init__(self):
        self.bcch = {"F073.UFF.PRE.Z.D": {date(2026, 10, 31): 41247.63, date(2026, 11, 9): 41270.0},
                     "F073.TCO.PRE.Z.D": {date(2026, 10, 30): 993.22, date(2026, 11, 2): 992.66},
                     "F073.UTR.PRE.Z.M": {date(2026, 11, 1): 72440.0}}
        self.findic = {"uf": {date(2025, 1, 15): 38000.0, None: 41263.57}}
        self.caido = False
        self.pedidos = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.pedidos.append(req.url.host)
        if req.url.host == "si3.bcentral.cl":
            if self.caido:
                return httpx.Response(503)
            p = req.url.params
            d1, d2 = date.fromisoformat(p["firstdate"]), date.fromisoformat(p["lastdate"])
            obs = [{"indexDateString": f"{f:%d-%m-%Y}", "value": str(v), "statusCode": "OK"}
                   for f, v in sorted(self.bcch.get(p["timeseries"], {}).items()) if d1 <= f <= d2]
            return httpx.Response(200, content=__import__("json").dumps({"Codigo": 0, "Series": {"Obs": obs}}).encode("latin-1"))
        partes = req.url.path.strip("/").split("/")          # api/<codigo>[/<dd-mm-aaaa>]
        codigo = partes[1]
        fecha = None
        if len(partes) > 2:
            d, m, a = partes[2].split("-")
            fecha = date(int(a), int(m), int(d))
        v = self.findic.get(codigo, {}).get(fecha)
        if v is None:
            return httpx.Response(200, json={"serie": []})
        return httpx.Response(200, json={"serie": [{"fecha": (fecha or date(2026, 11, 3)).isoformat(), "valor": v}]})


@pytest.fixture
def red(monkeypatch):
    r = Red()
    monkeypatch.setattr(indicadores, "TRANSPORTE", httpx.MockTransport(r))
    monkeypatch.setattr(config, "BCCH_USER", "u")
    monkeypatch.setattr(config, "BCCH_PASS", "p")
    c = conectar()
    c.execute("DELETE FROM tb_indicador")
    c.commit()
    c.close()
    return r


def test_uf_del_banco_central_y_queda_en_cache(red):
    con = conectar()
    r = indicadores.valor(con, "uf", date(2026, 10, 31), HOY)
    assert (r["valor"], r["fuente"], r["exacto"]) == (41247.63, "bcentral", True)
    red.caido = True
    assert indicadores.valor(con, "uf", date(2026, 10, 31), HOY)["valor"] == 41247.63      # desde la caché


def test_uf_futura_publicada_y_no_publicada(red):
    con = conectar()
    assert indicadores.valor(con, "uf", date(2026, 11, 9), HOY)["exacto"] is True          # el BCCh ya la publicó
    r = indicadores.valor(con, "uf", date(2026, 11, 30), HOY)
    assert (r["valor"], r["fecha_dato"], r["exacto"]) == (41270.0, "2026-11-09", False)     # último publicado


def test_dolar_en_fin_de_semana_usa_el_ultimo_habil(red):
    r = indicadores.valor(conectar(), "dolar", date(2026, 11, 1), HOY)
    assert (r["valor"], r["fecha_dato"]) == (993.22, "2026-10-30")


def test_utm_mensual(red):
    assert indicadores.valor(conectar(), "utm", date(2026, 11, 20), HOY)["fecha"] == "2026-11-01"


def test_sin_banco_central_usa_findic(red):
    red.caido = True
    r = indicadores.valor(conectar(), "uf", date(2025, 1, 15), HOY)
    assert (r["valor"], r["fuente"]) == (38000.0, "findic")


def test_ruta_con_token(cliente, token, red):
    assert cliente.get("/v1/indicadores/uf", params={"fecha": "2026-10-31"}).status_code == 401
    h = {"Authorization": f"Bearer {token}"}
    assert cliente.get("/v1/indicadores/uf", params={"fecha": "2026-10-31"}, headers=h).json()["valor"] == 41247.63
    r = cliente.get("/v1/indicadores/ipc", params={"fecha": "2020-01-01"}, headers=h)
    assert r.status_code == 404 and r.json()["error"] == "indicador_no_disponible"
    todos = cliente.get("/v1/indicadores", params={"fecha": "2026-10-31"}, headers=h).json()
    assert todos["uf"]["valor"] == 41247.63 and todos["ipc"] is None
