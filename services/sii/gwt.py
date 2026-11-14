"""Cliente GWT-RPC genérico para las aplicaciones GWT del SII (Consulta Integral F29, Giros).

Por qué: esas páginas no tienen API JSON; el navegador habla GWT-RPC (texto `7|0|n|…` con un objeto Java serializado y
un «código de política» que cambia con cada versión que publica el SII). Aquí todo se obtiene del propio JavaScript
público de la aplicación, sin escribir estructuras a mano:

  · `Modulo.cargar(url_base, nombre)`: lee `<nombre>.nocache.js` → una permutación `<hash>.cache.html` y de ahí
    · las políticas de cada servicio (`.call(this, base(), 'formularioFacade', '<política>', …)`),
    · la estructura de cada clase: la tabla `a[tipo]=[instanciar, leer, escribir]` y, en la función «leer», la
      secuencia de lecturas (texto, entero, largo, booleano, decimal, objeto) y la llamada a la clase padre.
  · `pedido(...)`: arma el cuerpo de una llamada (cadena de tipos + valores).
  · `decodificar(...)`: lee la respuesta `//OK[…]` (se lee de atrás hacia adelante) y devuelve objetos Python:
    {"_clase": "…", "_campos": [v0, v1, …]} en el orden en que el SII los serializa (orden alfabético del nombre
    del campo en Java, padre primero). Los nombres los pone cada extractor según el significado de cada posición.

Si el SII publica una versión nueva, basta con volver a cargar el módulo (lo hace la caché por hora).
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789$_"
TIPOS = {
    "string": "java.lang.String/2004016611",
    "int": "java.lang.Integer/3438268394",
    "long": "java.lang.Long/4227064769",
    "bool": "java.lang.Boolean/476441737",
}


class ErrorGWT(Exception):
    """La aplicación cambió de forma que no se puede leer (o el SII respondió //EX)."""


# ── Utilidades ───────────────────────────────────────────────────────
def long_a_int(s: str) -> int:
    """Largo de GWT (base64 propio, 6 bits por dígito) → entero de Python con signo de 64 bits."""
    n = 0
    for ch in s:
        n = n * 64 + _B64.index(ch)
    n &= (1 << 64) - 1
    return n - (1 << 64) if n >> 63 else n


def int_a_long(n: int) -> str:
    n &= (1 << 64) - 1
    if n == 0:
        return "A"
    s = ""
    while n:
        s = _B64[n & 63] + s
        n >>= 6
    return s


def _funcion(js: str, nombre: str) -> str | None:
    """Cuerpo de `function nombre(...){…}` (llaves balanceadas)."""
    m = re.search(r"function " + re.escape(nombre) + r"\([^)]*\)\{", js)
    if not m:
        return None
    nivel = 0
    for j in range(m.end() - 1, len(js)):
        if js[j] == "{":
            nivel += 1
        elif js[j] == "}":
            nivel -= 1
            if nivel == 0:
                return js[m.end():j]
    return None


# Lectores del flujo en el JS ofuscado: se reconocen por lo que hacen, no por su nombre (que cambia con cada versión).
def _lectores(js: str) -> dict[str, str]:
    """{nombre_función: 'int'|'long'|'bool'|'double'|'string_idx'|'object'} a partir de las clases básicas."""
    def deser_de(clase: str) -> tuple[str | None, str | None]:
        var = re.search(r"([\w$]+)='" + re.escape(clase) + "'", js)
        if not var:
            return None, None
        t = re.search(r"a\[" + re.escape(var.group(1)) + r"\]=\[([\w$]+),([\w$]+)", js)
        return (t.group(1), t.group(2)) if t else (None, None)

    lect = {}
    inst, _ = deser_de(TIPOS["int"])               # function X(a){return wMf(Zwf(a))}
    m = re.search(r"\(([\w$]+)\(a\)\)", _funcion(js, inst) or "")
    if not m:
        raise ErrorGWT("No se encontró el lector de enteros.")
    lect[m.group(1)] = "int"
    for clase, tipo in ((TIPOS["long"], "long"), (TIPOS["bool"], "bool"), ("java.lang.Double/858496421", "double")):
        inst, _ = deser_de(clase)
        cuerpo = _funcion(js, inst) or "" if inst else ""
        for f in re.findall(r"([\w$]+)\(a\)", cuerpo):
            if f not in lect:
                lect[f] = tipo
                break
    inst, _ = deser_de("java.math.BigDecimal/8151472")
    m = re.search(r"([\w$]+)\(a,([\w$]+)\(a\)\)", _funcion(js, inst) or "") if inst else None
    if m:
        lect[m.group(1)] = "string_idx"
    # readObject: el que hace «b<0 ? referencia : …» (único con ese patrón)
    ent = next(k for k, v in lect.items() if v == "int")
    m = re.search(r"function ([\w$]+)\(a\)\{var b,c,d,e;b=" + re.escape(ent) + r"\(a\);if\(b<0\)", js)
    if not m:
        raise ErrorGWT("No se encontró el lector de objetos.")
    lect[m.group(1)] = "object"
    if "string_idx" not in lect.values():
        m = re.search(r"([\w$]+)\(a," + re.escape(ent) + r"\(a\)\)", js)
        lect[m.group(1)] = "string_idx"
    return lect


@dataclass
class Modulo:
    """Una aplicación GWT del SII: base, permutación, políticas por servicio y estructura de las clases."""
    base: str
    permutacion: str
    politicas: dict[str, str]
    clases: dict[str, tuple[str, str]]          # firma → (función instanciar, función leer)
    js: str = field(repr=False)
    lectores: dict[str, str] = field(repr=False)
    _plan: dict[str, list] = field(default_factory=dict, repr=False)

    @classmethod
    def desde_js(cls, base: str, permutacion: str, js: str) -> "Modulo":
        politicas = {}
        for m in re.finditer(r"\.call\(this,[\w$]+\(\),(?:'([\w./]+)'|([\w$]+)),'([0-9A-F]{32})'", js):
            ruta = m.group(1)
            if not ruta:
                v = re.search(r"[,;\s]" + re.escape(m.group(2)) + r"='([^']*)'", js)
                ruta = v.group(1) if v else None
            if ruta:
                politicas[ruta] = m.group(3)
        variables = dict(re.findall(r"([\w$]+)='([\w.$\[;]+/\d+)'", js))
        clases = {}
        for var, inst, leer in re.findall(r"a\[([\w$]+)\]=\[([\w$]+),([\w$]+)", js):
            # Hay una tabla por servicio; en algunas la clase figura como «undefined» (ese servicio no la recibe).
            if var in variables and leer != "undefined":
                clases[variables[var]] = (inst, leer)
        if not politicas or not clases:
            raise ErrorGWT("La aplicación del SII cambió: no se encontraron servicios o clases.")
        return cls(base, permutacion, politicas, clases, js, _lectores(js))

    @classmethod
    def cargar(cls, cliente, base: str, nombre: str) -> "Modulo":
        """Descarga `<base><nombre>.nocache.js` y una permutación (archivos públicos, sin sesión)."""
        nocache = cliente.get(f"{base}{nombre}.nocache.js").text
        perms = re.findall(r"'([0-9A-F]{32})'", nocache)
        if not perms:
            raise ErrorGWT("No se encontraron permutaciones en el nocache.js.")
        for p in perms:
            r = cliente.get(f"{base}{p}.cache.html")
            if r.status_code == 200 and ".call(this," in r.text:
                return cls.desde_js(base, p, r.text)
        raise ErrorGWT("No se pudo descargar ninguna permutación de la aplicación.")

    # ── Pedido ──
    def pedido(self, servicio: str, interfaz: str, metodo: str, args: list[tuple]) -> str:
        """Cuerpo GWT-RPC. args: [(tipo, valor)], donde tipo es
          · "string" (String), "int"/"long"/"bool" (Integer/Long/Boolean, objetos), "I"/"J"/"Z"/"C" (primitivos
            int/long/boolean/char), o una firma completa de clase con valor = lista de campos [(tipo, valor)] en el
            orden en que Java los serializa (alfabético, padre primero); "mapa" = HashMap vacío.
        valor None = null."""
        tabla: list[str] = []

        def idx(s: str) -> int:
            if s not in tabla:
                tabla.append(s)
            return tabla.index(s) + 1

        def valor(tipo: str, v) -> list:
            if tipo in ("I", "C"):
                return [ord(v) if isinstance(v, str) else int(v)]
            if tipo == "J":
                return [int_a_long(int(v))]
            if tipo == "Z":
                return [1 if v else 0]
            if tipo == "mapa":
                return [idx("java.util.HashMap/1797211028"), 0]
            if v is None:
                return [0]
            if tipo == "string":
                return [idx(str(v))]
            if tipo == "int":
                return [idx(TIPOS["int"]), int(v)]
            if tipo == "long":
                return [idx(TIPOS["long"]), int_a_long(int(v))]
            if tipo == "bool":
                return [idx(TIPOS["bool"]), 1 if v else 0]
            salida = [idx(tipo)]                                   # objeto: firma + campos
            for t, x in v:
                salida += valor(t, x)
            return salida

        def firma(tipo: str) -> str:
            return {"string": TIPOS["string"], "int": TIPOS["int"], "long": TIPOS["long"], "bool": TIPOS["bool"],
                    "mapa": "java.util.Map"}.get(tipo, tipo)

        datos = [idx(self.base), idx(self.politicas[servicio]), idx(interfaz), idx(metodo), len(args)]
        datos += [idx(firma(t)) for t, _ in args]
        for t, v in args:
            datos += valor(t, v)
        return "|".join(["7", "0", str(len(tabla))] + tabla + [str(x) for x in datos]) + "|"

    def llamar(self, cliente, servicio: str, interfaz: str, metodo: str, args: list[tuple]):
        """Hace la llamada y devuelve el valor decodificado. Respuesta que no es GWT → ErrorGWT (el llamador decide
        si es sesión vencida mirando la respuesta en `exc.respuesta`)."""
        r = cliente.post(self.base + servicio, content=self.pedido(servicio, interfaz, metodo, args).encode("utf-8"),
                         headers=self.encabezados())
        if not r.text.startswith("//OK"):
            # //EX: excepción del servidor. Sin sesión el SII responde //EX[…"302|https://zeusr…/AUT2000/…"].
            e = ErrorGWT("El SII respondió con una excepción GWT." if r.text.startswith("//EX") else "Respuesta no GWT.")
            e.respuesta = r
            raise e
        return decodificar(self, r.text)

    def encabezados(self) -> dict[str, str]:
        return {"Content-Type": "text/x-gwt-rpc; charset=utf-8", "X-GWT-Module-Base": self.base,
                "X-GWT-Permutation": self.permutacion, "Origin": "https://www4.sii.cl", "Referer": self.base}

    # ── Estructura de las clases ──
    def _secuencia(self, funcion: str) -> list:
        """Lecturas que hace una función del JS, en orden: tipos o ('padre', función)."""
        cuerpo = _funcion(self.js, funcion) or ""
        nombres = "|".join(re.escape(k) for k in self.lectores)
        sec = []
        for m in re.finditer(r"(" + nombres + r")\(a(?:,([\w$]+)\(a\))?\)|([\w$]+)\(a,b\)", cuerpo):
            if m.group(1):
                t = self.lectores[m.group(1)]
                sec.append("string" if t == "string_idx" else t)
            elif m.group(3) in self._leer_conocidas:
                sec.append(("padre", m.group(3)))
        return sec

    @property
    def _leer_conocidas(self) -> set[str]:
        if not hasattr(self, "_leer_cache"):
            self._leer_cache = {leer for _, leer in self.clases.values()}
        return self._leer_cache

    def plan(self, firma: str) -> tuple[list, list]:
        if firma not in self._plan:
            if firma not in self.clases:
                raise ErrorGWT(f"Clase desconocida en la respuesta: {firma}")
            inst, leer = self.clases[firma]
            self._plan[firma] = (self._secuencia(inst), self._secuencia(leer))
        return self._plan[firma]

    # ── Nombres de los campos ──
    def _propiedades(self, funcion: str) -> list:
        """Propiedad JS que recibe cada lectura de la función «leer» (o ('padre', función)), en orden."""
        cuerpo = _funcion(self.js, funcion) or ""
        nombres = "|".join(re.escape(k) for k in self.lectores)
        props = []
        for m in re.finditer(r"(?:([\w$]+)\(b,|b\.([\w$]+)=)(?:[\w$]+\()?(?:" + nombres + r")\(|([\w$]+)\(a,b\)", cuerpo):
            if m.group(3):
                if m.group(3) in self._leer_conocidas:
                    props.append(("padre", m.group(3)))
            elif m.group(2):
                props.append(m.group(2))
            else:
                setter = _funcion(self.js, m.group(1)) or ""
                p = re.search(r"a\.([\w$]+)=b", setter)
                props.append(p.group(1) if p else None)
        return props

    def _tostring(self, simple: str) -> dict[str, str]:
        """{propiedad JS: nombre del campo Java} desde el toString() de la clase («Clase [campo=…, otro=…]»)."""
        m = re.search(r"return '" + re.escape(simple) + r" \[([^}]*)", self.js)
        if not m:
            return {}
        texto, salida = "'" + m.group(0)[len("return '"):], {}
        previo = ""
        for parte in texto.split("+"):
            parte = parte.strip()
            p = re.fullmatch(r"(?:gUf\()?this\.([\w$]+)\)?|[\w$]+\(this\.([\w$]+)\)", parte)
            if p:
                nombre = re.search(r"([\w]+)=\s*$", previo)
                if nombre:
                    salida[p.group(1) or p.group(2)] = nombre.group(1)
                previo = ""
                continue
            if parte.startswith("'"):
                previo += parte.strip("'")
            else:
                v = re.search(r"[,;\s]" + re.escape(parte) + r"='([^']*)'", self.js)
                previo += v.group(1) if v else ""
        return salida

    def nombres(self, firma: str) -> list[str | None]:
        """Nombre Java de cada campo, alineado con `_campos` (padre primero). None si no se pudo saber."""
        clave = "nombres:" + firma
        if clave not in self._plan:
            _, leer = self.clases[firma]
            salida = []
            for p in self._propiedades(leer):
                if isinstance(p, tuple):
                    padre = next(f for f, (_, l) in self.clases.items() if l == p[1])
                    salida += self.nombres(padre)
                else:
                    salida.append((p, firma))
            # resolver con el toString de la clase y de sus padres
            mapa: dict[str, str] = {}
            for f in {f for _, f in [x for x in salida if isinstance(x, tuple)]} | {firma}:
                mapa |= self._tostring(f.split("/")[0].rsplit(".", 1)[-1])
            self._plan[clave] = [mapa.get(x[0]) if isinstance(x, tuple) else x for x in salida]
        return self._plan[clave]


# ── Respuesta ────────────────────────────────────────────────────────
def _tokens(texto: str) -> list:
    if texto.startswith("//EX"):
        raise ErrorGWT("El SII respondió con una excepción GWT.")
    if not texto.startswith("//OK"):
        raise ErrorGWT("Respuesta GWT inesperada.")
    return json.loads(_a_json(texto[4:].replace("].concat([", ",")))


def _a_json(js: str) -> str:
    """Literal JS de GWT → JSON. Fuera de los textos, los largos van entre comillas simples ('EiRcA'); dentro de los
    textos (comillas dobles) hay escapes \\xNN y \\' que JSON no acepta. Se recorre carácter a carácter para no tocar
    comillas simples que son parte de un texto (HTML con atributos 'x')."""
    salida, i, n = [], 0, len(js)
    while i < n:
        c = js[i]
        if c == '"':                                       # texto: copiar hasta la comilla de cierre, arreglando escapes
            salida.append(c)
            i += 1
            while i < n:
                if js[i] == '"':
                    if js[i + 1:i + 3] == '+"':            # GWT parte los textos largos: "…"+"…"
                        i += 3
                        continue
                    break
                if js[i] == "\\" and i + 1 < n:
                    s = js[i + 1]
                    if s == "x" and i + 3 < n:
                        salida.append("\\u00" + js[i + 2:i + 4])
                        i += 4
                        continue
                    salida.append("'" if s == "'" else js[i:i + 2])
                    i += 2
                    continue
                salida.append(js[i])
                i += 1
            salida.append('"')
            i += 1
        elif c == "'":                                     # largo GWT entre comillas simples
            fin = js.index("'", i + 1)
            salida.append('"' + js[i + 1:fin] + '"')
            i = fin + 1
        else:
            salida.append(c)
            i += 1
    return "".join(salida)


_COLECCIONES = ("java.util.ArrayList/", "java.util.LinkedList/", "java.util.Vector/", "java.util.HashSet/",
                "java.util.LinkedHashSet/", "java.util.Arrays$ArrayList/")
_MAPAS = ("java.util.HashMap/", "java.util.LinkedHashMap/", "java.util.TreeMap/", "java.util.IdentityHashMap/")


class _Lector:
    def __init__(self, modulo: Modulo, texto: str):
        t = _tokens(texto)
        self.m, self.cadenas, self.datos, self.pos = modulo, t[-3], t[:-3], len(t) - 3
        self.vistos: list = []

    def _sig(self):
        self.pos -= 1
        if self.pos < 0:
            raise ErrorGWT("La respuesta se acabó antes de tiempo (cambió la estructura).")
        return self.datos[self.pos]

    def leer(self, tipo: str):
        if tipo == "int":
            return int(self._sig())
        if tipo == "long":
            v = self._sig()
            return long_a_int(v) if isinstance(v, str) else int(v)
        if tipo == "bool":
            return bool(self._sig())
        if tipo == "double":
            return float(self._sig())
        if tipo == "string":
            i = int(self._sig())
            return self.cadenas[i - 1] if i > 0 else None
        if tipo == "object":
            return self.objeto()
        raise ErrorGWT(f"Lectura desconocida: {tipo}")

    def objeto(self):
        i = int(self._sig())
        if i < 0:
            return self.vistos[-(i + 1)]
        if i == 0:
            return None
        firma = self.cadenas[i - 1]
        n = len(self.vistos)
        self.vistos.append(None)
        if firma.startswith("java.lang.String/"):
            v = self.leer("string")
        elif firma.startswith(("java.lang.Integer/", "java.lang.Short/", "java.lang.Byte/")):
            v = self.leer("int")
        elif firma.startswith("java.lang.Long/"):
            v = self.leer("long")
        elif firma.startswith("java.lang.Boolean/"):
            v = self.leer("bool")
        elif firma.startswith(("java.lang.Double/", "java.lang.Float/")):
            v = self.leer("double")
        elif firma.startswith(("java.math.BigDecimal/", "java.math.BigInteger/")):
            v = self.leer("string")
        elif firma.startswith(("java.util.Date/", "java.sql.Date/")):
            v = self.leer("long")
        elif firma.startswith("java.sql.Timestamp/"):
            v = self.leer("long")
            self.leer("int")                                       # nanos
        elif firma.startswith(_COLECCIONES):
            v = []
            self.vistos[n] = v
            v.extend(self.objeto() for _ in range(self.leer("int")))
        elif firma.startswith(_MAPAS):
            if firma.startswith("java.util.LinkedHashMap/"):
                self.leer("bool")                                  # accessOrder
            elif firma.startswith("java.util.TreeMap/"):
                self.objeto()                                      # comparador
            v = {}
            self.vistos[n] = v
            for _ in range(self.leer("int")):
                k = self.objeto()
                v[k if isinstance(k, (str, int, float, bool, type(None))) else json.dumps(k, default=str)] = self.objeto()
        elif firma.startswith("[L"):
            largo = self.leer("int")
            v = []
            self.vistos[n] = v
            v.extend(self.objeto() for _ in range(largo))
        elif firma.startswith("["):                                # arreglo de primitivos: [I, [J, [Z…
            tipo = {"[I": "int", "[J": "long", "[Z": "bool", "[D": "double"}.get(firma.split("/")[0], "int")
            v = [self.leer(tipo) for _ in range(self.leer("int"))]
        else:
            inst, leer = self.m.plan(firma)
            v = {"_clase": firma.split("/")[0].rsplit(".", 1)[-1], "_campos": []}
            self.vistos[n] = v
            if inst:                                               # enums: el ordinal se lee al instanciar
                v["_campos"] += [self.leer(t) for t in inst if isinstance(t, str)]
            self._campos(v["_campos"], leer)
            if not inst:                                           # nombres Java (si la clase trae toString)
                for nombre, x in zip(self.m.nombres(firma), v["_campos"]):
                    if nombre:
                        v[nombre] = x
        self.vistos[n] = v
        return v

    def _campos(self, destino: list, secuencia: list):
        for paso in secuencia:
            if isinstance(paso, tuple):                            # la clase padre se lee en su lugar
                firma = next(f for f, (_, leer) in self.m.clases.items() if leer == paso[1])
                self._campos(destino, self.m.plan(firma)[1])
            else:
                destino.append(self.leer(paso))


def decodificar(modulo: Modulo, texto: str):
    """Valor que devolvió el método remoto (un objeto, lista, número…)."""
    return _Lector(modulo, texto).objeto()


_CACHE: dict[str, tuple[float, Modulo]] = {}
TTL = 3600


def modulo(cliente, base: str, nombre: str, renovar: bool = False) -> Modulo:
    """Módulo con caché de una hora (el SII publica versiones nuevas sin aviso: `renovar` fuerza la recarga)."""
    clave = base + nombre
    if not renovar and clave in _CACHE and time.monotonic() - _CACHE[clave][0] < TTL:
        return _CACHE[clave][1]
    m = Modulo.cargar(cliente, base, nombre)
    _CACHE[clave] = (time.monotonic(), m)
    return m
