"""Consulta Integral F29 y Giros de impuestos (GWT-RPC) contra un SII simulado.

El SII simulado sirve el JavaScript PÚBLICO real de las dos aplicaciones (tests/fixtures/sii_gwt, sin datos de
clientes) y responde las llamadas con datos inventados, serializados con un escritor GWT de prueba que usa la misma
estructura que el decodificador saca del JavaScript.
"""
import gzip
import json
import re
from pathlib import Path

import httpx
import pytest

from services.sii import gwt, integral, sesion
from tests.test_sii import CLAVE, SIIFalso

FIX = Path(__file__).parent / "fixtures" / "sii_gwt"
RUT, DV = 16458204, "3"                           # el RUT de login del SII simulado


def _js(nombre: str) -> str:
    return gzip.decompress((FIX / f"{nombre}.gz").read_bytes()).decode("utf-8", errors="replace")


@pytest.fixture(scope="module")
def modulos():
    return {"giros": gwt.Modulo.desde_js(integral.BASE_GIROS, "P", _js("giros.cache.html")),
            "integral": gwt.Modulo.desde_js(integral.BASE_INTEGRAL, "P", _js("integral.cache.html"))}


@pytest.fixture(autouse=True)
def _sin_cache():
    gwt._CACHE.clear()
    yield
    gwt._CACHE.clear()


# ── Escritor GWT de prueba (el inverso del decodificador) ────────────
class Escritor:
    def __init__(self, m: gwt.Modulo):
        self.m, self.tabla, self.seq = m, [], []

    def _idx(self, s):
        if s not in self.tabla:
            self.tabla.append(s)
        return self.tabla.index(s) + 1

    def firma(self, sufijo: str) -> str:
        return next(f for f in self.m.clases if f.split("/")[0].endswith(sufijo))

    def valor(self, tipo, v):
        if tipo == "string":
            self.seq.append(self._idx(v) if v is not None else 0)
        elif tipo == "long":
            self.seq.append("'" + gwt.int_a_long(v or 0) + "'")
        elif tipo == "bool":
            self.seq.append(1 if v else 0)
        elif tipo in ("int", "double"):
            self.seq.append(v or 0)
        else:
            self.objeto(v)

    def objeto(self, v):
        """v: None · ("Integer"|"Long"|"String", x) · ("lista", [..]) · ("mapa", {k: v}) · ("arreglo", sufijo, [..])
        · (sufijo_de_clase, {campo: valor} o [valores en orden])."""
        if v is None:
            self.seq.append(0)
            return
        if isinstance(v, (int, str)) and not isinstance(v, bool):        # comodidad: número → Long, texto → String
            v = ("Long" if isinstance(v, int) else "String", v)
        clase, x = v[0], v[1]
        if clase in ("Integer", "Long", "String"):
            f = {"Integer": gwt.TIPOS["int"], "Long": gwt.TIPOS["long"], "String": gwt.TIPOS["string"]}[clase]
            self.seq.append(self._idx(f))
            self.valor({"Integer": "int", "Long": "long", "String": "string"}[clase], x)
        elif clase == "lista":
            self.seq += [self._idx("java.util.ArrayList/4159755760"), len(x)]
            for e in x:
                self.objeto(e)
        elif clase == "mapa":
            self.seq += [self._idx("java.util.LinkedHashMap/3008245022"), 0, len(x)]
            for k, e in x.items():
                self.objeto(k)
                self.objeto(e)
        elif clase == "arreglo":
            f = next(f for f in self.m.clases if f.startswith("[L") and f.split("/")[0].endswith(f".{v[1]};"))
            self.seq += [self._idx(f), len(v[2])]
            for e in v[2]:
                self.objeto(e)
        else:
            f = self.firma(clase)
            _, leer = self.m.plan(f)
            tipos = self._tipos(leer)
            if isinstance(x, dict):
                nombres = self.m.nombres(f)
                valores = [x.get(n) for n in nombres]
            else:
                valores = list(x) + [None] * (len(tipos) - len(x))
            self.seq.append(self._idx(f))
            for t, e in zip(tipos, valores):
                self.valor(t, e)

    def _tipos(self, leer):
        out = []
        for p in leer:
            if isinstance(p, tuple):
                padre = next(f for f, (_, l) in self.m.clases.items() if l == p[1])
                out += self._tipos(self.m.plan(padre)[1])
            else:
                out.append(p)
        return out

    def respuesta(self, raiz) -> str:
        self.objeto(raiz)
        return "//OK[" + ",".join(str(x) for x in reversed(self.seq)) + "," + json.dumps(self.tabla) + ",0,7]"


# ── Datos inventados ─────────────────────────────────────────────────
def _estado_f29(periodo: int, codigo: str, folio: int, con_pago=True) -> tuple:
    # 21 campos (orden alfabético Java): 2 estado SII, 4 DRCP/DRSP, 14 fecha, 15 folio, 16 período, 19 código.
    c = [DV, RUT, "SINOBS" if codigo[0] == "O" else "REIMPU", 1, "DRCP" if con_pago else "DRSP", 1, "29",
         "Declaración Mensual", "MES", "DPS", codigo[0] != "O", "MPD_PLANT", None, None,
         f"{str(periodo)[:4]}-{int(str(periodo)[4:]) % 12 + 1:02d}-15 10:00:00.0", folio, periodo, 2,
         "N" if codigo[0] == "O" else "S", codigo, "2"]
    return ("EstadoFormulariosDTO", c)


def _integral(celdas: dict[int, tuple], hasta=2026, vigente=202610, vacios=()) -> list:
    """celdas: {AAAAMM: (código, folio)}; el resto, vacío. `vacios`: meses que el SII manda sin datos (None), p. ej. 13."""
    meses = {("Long", mes): None for mes in vacios}
    for mes in range(1, 13):
        if mes in vacios:
            continue
        arr = []
        for i in range(7):
            p = (hasta - i) * 100 + mes
            arr.append(_estado_f29(p, *celdas[p]) if p in celdas else None)
        meses[("Long", mes)] = ("ResumenFiscaAnualDTO", ["29", False, "F29", None, ("arreglo", "EstadoFormulariosDTO", arr),
                                                         None, "Declaración Mensual", "MES"])
    anual = ("ResumenFiscaAnualDTO", ["29", True, "F29", ("mapa", meses), None, None, "Declaración Mensual", "MES"])
    return ("ResumenDeclaracionesTo", [("lista", [anual]), ("Integer", vigente)])


def _giro(periodo: int, folio: int, saldo: int) -> tuple:
    def det(codigo, glosa, valor, tipo="N"):
        return ("SidDetalleForm", {"dfrmCodigo": codigo, "glosa": glosa, "dfrmValor": valor, "tipoDato": tipo})
    detalle = {("Long", 15): det(15, "Fecha de vencimiento legal del impuesto", "20022025", "F"),
               ("Long", 91): det(91, "Monto del Giro", "100000", "M"),
               ("Long", 92): det(92, "Reajustes", "2000", "M"),
               ("Long", 93): det(93, "Intereses y multas", "5000", "M"),
               ("Long", 94): det(94, "Total a pagar con recargo", "107000", "M"),
               ("Long", 8701): det(8701, None, "x")}                       # sin glosa: interno, se omite
    return ("FormularioInterno", {
        "efrmPeriodo": periodo, "efrmFolio": folio, "efrmFechaStr": "15/03/2025", "etfrDescWebFisc": "Vigente ",
        "moneda": "CLP", "efrmSaldoDeudor": ("Long", saldo), "tfrmCodigoOrigen": ("Integer", 21),
        "tfrmCodigoAsociado": ("Integer", 29), "nomPeriodo": "Enero 2025", "mapaCodigosDetalle": ("mapa", detalle),
        "conceptosGiros": ("lista", [("ConceptosGiros", {"cfrmNombre": "Diferencia de impuesto f.29", "dfrmCodigo": 285,
                                                         "dfrmValor": "100000"})]),
        "eventosFormulario": ("lista", [("EventoFormInterno", {"accdCodigo": 43, "accfDescWebCont": "Giro aprobado por Tesorería. ",
                                                               "evfrFecha": ("Long", 1742043600000)})]),
    })


# ── SII simulado ─────────────────────────────────────────────────────
class SIIGwt(SIIFalso):
    def __init__(self, modulos, celdas=None, giros=None, forma_rara=False, vacios=(), **kw):
        super().__init__(**kw)
        self.mods, self.celdas, self.giros_por_anio = modulos, celdas or {}, giros or {}
        self.vacios = vacios
        self.forma_rara, self.rpc, self.estaticos = forma_rara, [], 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        u = str(req.url)
        for base, nombre, clave in ((integral.BASE_INTEGRAL, "sifmConsulta", "integral"), (integral.BASE_GIROS, "rfi", "giros")):
            if u == f"{base}{nombre}.nocache.js":                       # archivos públicos: sin sesión
                self.estaticos += 1
                return httpx.Response(200, text=_js(f"{clave}.nocache.js"))
            if u.startswith(base) and u.endswith(".cache.html"):
                self.estaticos += 1
                return httpx.Response(200, text=_js(f"{clave}.cache.html"))
        if req.method == "POST" and u.startswith((integral.BASE_INTEGRAL, integral.BASE_GIROS)):
            sid = req.headers.get("cookie", "").split("CSESSIONID=")[-1].split(";")[0]
            if sid not in self.validas:                                 # forma real: //EX con 302 al login
                return httpx.Response(200, text='//EX[2,1,["cl.sii.sdi.core.web.aa.gwt.shared.SdiSerializableServiceException/1",'
                                                '"302|https://zeusr.sii.cl/AUT2000/InicioAutenticacion/IngresoRutClave.html"],0,7]')
            cuerpo = req.content.decode()
            self.rpc.append(cuerpo)
            if "|getInfoIntegral|" in cuerpo:
                if self.forma_rara:
                    return httpx.Response(200, text='//OK[1,0,["java.util.ArrayList/4159755760"],0,7]')
                return httpx.Response(200, text=Escritor(self.mods["integral"]).respuesta(_integral(self.celdas, vacios=self.vacios)))
            if "|findGiros|" in cuerpo:
                anio = int(re.search(r"\|5\|(\d{4})\|0\|0\|5\|", cuerpo).group(1))   # 1er argumento: Integer año
                lista = self.giros_por_anio.get(anio)
                if not lista:
                    return httpx.Response(200, text="//OK[0,[],0,7]")
                return httpx.Response(200, text=Escritor(self.mods["giros"]).respuesta(("arreglo", "FormularioInterno", lista)))
        return super().__call__(req)


@pytest.fixture
def sii_gwt(monkeypatch, modulos):
    def _instalar(**kw):
        falso = SIIGwt(modulos, **kw)
        monkeypatch.setattr(sesion, "TRANSPORTE", httpx.MockTransport(falso))
        return falso
    return _instalar


def _post(cliente, token, ruta, **extra):
    cuerpo = {"rut_login": "16.458.204-3", "clave": CLAVE, **extra}
    return cliente.post(ruta, json=cuerpo, headers={"Authorization": f"Bearer {token}"})


# ── Piezas ───────────────────────────────────────────────────────────
def test_largo_gwt_ida_y_vuelta():
    for n in (0, 1, 63, 64, 76093184, 1742043600000, -1):
        assert gwt.long_a_int(gwt.int_a_long(n)) == n
    assert gwt.long_a_int("EiRcA") == 76093184                        # forma real de un RUT


def test_estructura_sacada_del_javascript_real(modulos):
    g, i = modulos["giros"], modulos["integral"]
    assert set(g.lectores.values()) == set(i.lectores.values()) == {"int", "long", "bool", "double", "string_idx", "object"}
    assert len(g.politicas["formularioFacade"]) == 32 and len(i.politicas["svcConsulta"]) == 32
    nombres = g.nombres(next(f for f in g.clases if ".FormularioInterno/" in f))
    assert len(nombres) == 70 and nombres[30] == "efrmSaldoDeudor" and None not in nombres
    assert len(i.plan(next(f for f in i.clases if ".EstadoFormulariosDTO/" in f))[1]) == 21


def test_pedido_de_giros(modulos):
    m = modulos["giros"]
    p = m.pedido("formularioFacade", integral.FACADE, "findGiros",
                 [("int", 2025), ("int", None), ("long", None), ("int", 11111111), ("string", "1"), ("bool", False)])
    assert p == ("7|0|9|https://www4.sii.cl/rfiInternet/|" + m.politicas["formularioFacade"] + "|" + integral.FACADE +
                 "|findGiros|java.lang.Integer/3438268394|java.lang.Long/4227064769|java.lang.String/2004016611|"
                 "java.lang.Boolean/476441737|1|1|2|3|4|6|5|5|6|5|7|8|5|2025|0|0|5|11111111|9|8|0|")


# ── Endpoints ────────────────────────────────────────────────────────
def test_f29_integral(cliente, token, sii_gwt):
    falso = sii_gwt(celdas={202601: ("OPVPHHA", 9001), 202509: ("YPVPHHA", 8009), 202508: ("IXXXXXX", 8008),
                            202010: ("OPVPHHA", 5010)})
    js = _post(cliente, token, "/v1/sii/f29/integral", hasta=2026).json()
    p = {x["periodo"]: x for x in js["periodos"]}
    assert js["periodo_vigente"] == "202610" and js["anios"] == 7
    assert "202611" not in p and "202610" in p                         # nada después del período vigente
    assert p["202601"] | {} == {"periodo": "202601", "estado": "O", "texto": "Declaración sin observaciones.",
                                "declarada": True, "con_observaciones": False, "pide_declarar": False, "folio": 9001,
                                "fecha_presentacion": "2026-02-15 10:00:00", "con_pago": True, "estado_sii": "SINOBS",
                                "codigo": "OPVPHHA"}
    assert p["202509"]["con_observaciones"] and "nueva información" in p["202509"]["texto"]
    assert p["202508"]["estado"] == "I" and p["202508"]["con_observaciones"]
    assert p["202610"]["estado"] == "-" and p["202610"]["pide_declarar"] and p["202610"]["folio"] is None
    assert js["con_observaciones"] == ["202508", "202509"]
    assert len(js["periodos"]) == 7 * 12 - 2                           # 2020-01 … 2026-10
    cuerpo = falso.rpc[0]
    assert "|getInfoIntegral|" in cuerpo and "|2026|7|" in cuerpo and gwt.int_a_long(RUT) in cuerpo
    assert "clave" not in cuerpo.lower() and CLAVE not in cuerpo


def test_giros_impuestos(cliente, token, sii_gwt):
    falso = sii_gwt(giros={2025: [_giro(202501, 7000001, 107000), _giro(202412, 7000002, 0)]})
    js = _post(cliente, token, "/v1/sii/giros/impuestos", anio=2025).json()
    assert js["anios"] == [2025] and js["con_saldo"] == [7000001] and js["total_saldo"] == 107000
    g = js["giros"][1]
    assert g["periodo"] == "202501" and g["folio"] == 7000001 and g["formulario"] == 21 and g["formulario_asociado"] == 29
    assert g["fecha_emision"] == "2025-03-15" and g["fecha_vencimiento"] == "2025-02-20" and g["estado"] == "Vigente"
    assert g["montos"] == {"giro": 100000, "reajustes": 2000, "intereses_multas": 5000, "total_con_recargo": 107000,
                           "condonacion_pct": None}
    assert g["conceptos"] == [{"concepto": "Diferencia de impuesto f.29", "codigo": 285, "monto": 100000}]
    assert g["eventos"][0]["evento"] == "Giro aprobado por Tesorería." and g["eventos"][0]["fecha"] == "2025-03-15"
    assert [d["codigo"] for d in g["detalle"]] == [15, 91, 92, 93, 94]   # el interno sin glosa no se muestra
    assert len(falso.rpc) == 1


def test_giros_siete_anios_por_defecto(cliente, token, sii_gwt):
    from datetime import date
    falso = sii_gwt(giros={date.today().year - 3: [_giro(202301, 1, 0)]})
    js = _post(cliente, token, "/v1/sii/giros/impuestos").json()
    assert len(falso.rpc) == 7 and len(js["anios"]) == 7 and len(js["giros"]) == 1
    assert falso.estaticos == 2                                        # el JavaScript se baja una vez (caché)


def test_sesion_vencida_vuelve_a_entrar(cliente, token, sii_gwt):
    falso = sii_gwt(celdas={202601: ("OPVPHHA", 1)})
    assert _post(cliente, token, "/v1/sii/f29/integral").status_code == 200
    falso.expirar()                                                    # el SII responde //EX con 302 al login
    assert _post(cliente, token, "/v1/sii/f29/integral").status_code == 200 and falso.logins == 2


def test_forma_desconocida_es_error_del_sii(cliente, token, sii_gwt):
    sii_gwt(forma_rara=True)
    r = _post(cliente, token, "/v1/sii/f29/integral")
    assert r.status_code == 502 and "cambió" in r.json()["mensaje"]


def test_solo_rut_de_login(cliente, token, sii_gwt):
    sii_gwt()
    assert _post(cliente, token, "/v1/sii/giros/impuestos", rut="11.111.111-1").status_code == 403
    assert _post(cliente, token, "/v1/sii/f29/integral", rut="11.111.111-1").status_code == 403


def test_integral_con_meses_vacios_no_cae(cliente, token, sii_gwt):
    """Caso real nov-2026 (3 clientes, 25 caídas 500): el SII manda un «mes 13» vacío o meses sin datos. Se ignoran."""
    sii_gwt(celdas={202601: ("OPVPHHA", 9001)}, vacios=(13, 5))
    r = _post(cliente, token, "/v1/sii/f29/integral", hasta=2026)
    assert r.status_code == 200, r.text
    p = {x["periodo"] for x in r.json()["periodos"]}
    assert "202601" in p and not any(x.endswith(("05", "13")) for x in p)
