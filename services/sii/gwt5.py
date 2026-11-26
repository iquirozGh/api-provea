"""Cliente GWT-RPC para las aplicaciones GWT ANTIGUAS del SII (protocolo versión 5, GWT 1.5/1.6), p. ej. Peticiones
Administrativas (`sispadinternet`). Las modernas (Consulta Integral, Giros) van por `gwt.py` (versión 7).

Diferencias con la versión 7 que obligan a un lector aparte (vistas el 14-nov-2026):
  · el mensaje empieza con «5|0|…» (con «7» el SII responde IncompatibleRemoteServiceException);
  · el JavaScript (nocache.js y permutaciones `.cache.html`) exige sesión, y los proxies no usan `.call(this,…)` sino
    `zl(a,$moduleBase,<política>,<serializador>)`: se conocen las políticas, no a qué servicio va cada una → se prueba
    cada una con la primera llamada de LECTURA a ese servicio y se recuerda (una política ajena responde
    IncompatibleRemoteServiceException o 500, sin efecto);
  · cada clase se lee en línea dentro de su función: `U1b(a,a.b[--a.a])` texto, `MIb(G1b(a),7)` objeto,
    `[a.b[--a.a],a.b[--a.a]]` largo, `!!a.b[--a.a]` booleano, `a.b[--a.a]` número;
  · los nombres reales de los campos salen del toString de cada clase («PeticionTo [petcId=" + this.g + ", …»).
Nada está escrito a mano: si el SII publica otra versión, se vuelve a leer del JavaScript.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field


class ErrorGWT5(Exception):
    """La aplicación cambió de forma que no se puede leer, o el SII respondió //EX."""


_ENTERO = "java.lang.Integer/3438268394"
_TEXTO = "java.lang.String/2004016611"
_LISTAS = ("java.util.ArrayList/", "java.util.Vector/", "java.util.LinkedList/", "java.util.Stack/",
           "java.util.Arrays$ArrayList/", "java.util.HashSet/", "java.util.LinkedHashSet/")
_NUMEROS = ("java.lang.Integer/", "java.lang.Short/", "java.lang.Byte/", "java.lang.Double/", "java.lang.Float/")
_FECHAS = ("java.util.Date/", "java.sql.Date/", "java.sql.Time/")


def _funcion(js: str, nombre: str) -> str | None:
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


@dataclass
class Modulo5:
    base: str
    permutacion: str
    js: str = field(repr=False)
    politicas: list[str] = field(default_factory=list)
    clases: dict[str, str] = field(default_factory=dict, repr=False)      # firma → función que lee los campos
    textos: dict[str, str] = field(default_factory=dict, repr=False)      # variable → literal del JS
    asignadas: dict[str, str] = field(default_factory=dict)               # servicio → política que le corresponde
    _plan: dict[str, list] = field(default_factory=dict, repr=False)

    @classmethod
    def desde_js(cls, base: str, permutacion: str, js: str) -> "Modulo5":
        textos = dict(re.findall(r"(?<![\w$])([\w$]+)='((?:[^'\\]|\\.)*)'", js))
        politicas = [textos[v] for v in re.findall(r"zl\(a,\$moduleBase,([\w$]+),[\w$]+\)", js) if v in textos]
        clases = {}
        for var, _inst, leer in re.findall(r"[\w$]+\[([\w$]+)\]=\[([\w$]+),([\w$]+)", js):
            if var in textos and "/" in textos[var] and leer != "undefined":
                clases[textos[var]] = leer
        if not politicas or not clases:
            raise ErrorGWT5("La aplicación del SII cambió: no se encontraron servicios o clases.")
        return cls(base, permutacion, js, politicas, clases, textos)

    @classmethod
    def cargar(cls, cliente, base: str, nombre: str) -> "Modulo5":
        """`<nombre>.nocache.js` → una permutación. En estas apps hasta el JavaScript exige la sesión del SII."""
        nocache = cliente.get(f"{base}{nombre}.nocache.js").text
        perms = list(dict.fromkeys(re.findall(r"[0-9A-F]{32}", nocache)))
        if not perms:
            raise ErrorGWT5("No se encontraron permutaciones (¿sesión vencida?).")
        for p in perms:
            r = cliente.get(f"{base}{p}.cache.html")
            if r.status_code == 200 and "zl(a,$moduleBase," in r.text:
                return cls.desde_js(base, p, r.text)
        raise ErrorGWT5("No se pudo descargar ninguna permutación de la aplicación.")

    # ── Pedido ──
    def pedido(self, politica: str, interfaz: str, metodo: str, args: list[tuple[str, object]]) -> str:
        """args: [(firma, valor)] con firma de Integer o String (lo que piden los métodos de lectura)."""
        tabla: list[str] = []

        def idx(s: str) -> int:
            if s not in tabla:
                tabla.append(s)
            return tabla.index(s) + 1

        datos = [idx(self.base), idx(politica), idx(interfaz), idx(metodo), len(args)]
        datos += [idx(f) for f, _ in args]
        for f, v in args:
            if v is None:
                datos.append(0)
            elif f == _ENTERO:
                datos += [idx(_ENTERO), int(v)]
            elif f == _TEXTO:
                datos.append(idx(str(v)))
            else:
                raise ErrorGWT5(f"Tipo de argumento no soportado: {f}")
        return "|".join(["5", "0", str(len(tabla))] + tabla + [str(x) for x in datos]) + "|"

    def encabezados(self) -> dict[str, str]:
        return {"Content-Type": "text/x-gwt-rpc; charset=utf-8", "X-GWT-Module-Base": self.base,
                "X-GWT-Permutation": self.permutacion, "Origin": "https://www3.sii.cl", "Referer": self.base}

    def llamar(self, cliente, servicio: str, interfaz: str, metodo: str, args: list[tuple[str, object]]):
        """Hace la llamada (probando las políticas la primera vez) y devuelve el valor decodificado."""
        candidatas = [self.asignadas[servicio]] if servicio in self.asignadas else self.politicas
        ultima = None
        for pol in candidatas:
            r = cliente.post(self.base + servicio, content=self.pedido(pol, interfaz, metodo, args).encode("utf-8"),
                             headers=self.encabezados())
            ultima = r
            if r.text.startswith("//OK"):
                self.asignadas[servicio] = pol
                return decodificar(self, r.text)
            ajena = "IncompatibleRemoteServiceException" in r.text[:400] or r.status_code == 500
            if not ajena:
                break                                 # otra cosa (sesión vencida, error del SII): no seguir probando
        e = ErrorGWT5("El SII respondió con una excepción GWT." if ultima is not None and ultima.text.startswith("//EX")
                      else "Respuesta no GWT o ninguna política sirvió.")
        e.respuesta = ultima
        raise e

    # ── Estructura de las clases ──
    def plan(self, firma: str) -> list[tuple[str, str]]:
        """[(campo minificado, tipo)] en el orden en que se leen (padre primero). tipo: texto|objeto|largo|bool|numero."""
        if firma in self._plan:
            return self._plan[firma]
        leer = self.clases.get(firma)
        if not leer:
            raise ErrorGWT5(f"Clase desconocida en la respuesta: {firma}")
        self._plan[firma] = self._secuencia(leer)
        return self._plan[firma]

    def elemento(self, firma: str) -> str:
        """Cómo se lee cada elemento de un arreglo, según su función en el JS: `String[]` lee textos directos
        (`b[c]=U1b(a,a.b[--a.a])`), `byte[]`/`char[]` números (`b[c]=a.b[--a.a]`), y los de objetos `D_b(a,b)`."""
        cuerpo = (_funcion(self.js, self.clases[firma]) or "") if firma in self.clases else ""
        asignado = re.search(r"b\[c\]=(.+?)\}", cuerpo)
        if not asignado:
            return "objeto"
        expr = asignado.group(1)
        if re.fullmatch(r"[\w$]+\(a,a\.b\[--a\.a\]\)", expr):
            return "texto"
        if re.fullmatch(r"\[a\.b\[--a\.a\],a\.b\[--a\.a\]\]", expr):
            return "largo"
        if expr == "!!a.b[--a.a]":
            return "bool"
        if re.fullmatch(r"a\.b\[--a\.a\]|String\.fromCharCode\(a\.b\[--a\.a\]\)", expr):
            return "numero"
        return "objeto"

    def _secuencia(self, funcion: str, vistas: frozenset = frozenset()) -> list[tuple[str, str]]:
        cuerpo = _funcion(self.js, funcion) or ""
        salida: list[tuple[str, str]] = []
        padre = re.match(r"([\w$]+)\(a,b\)(?:;|$)", cuerpo)          # una clase sin campos propios: solo el padre
        if padre and padre.group(1) not in vistas:
            salida += self._secuencia(padre.group(1), vistas | {funcion})
        # Subclase con campos propios: primero los suyos y al final el padre («…;KN(a,b)», p. ej. las de MateriaTo).
        al_final = re.search(r";([\w$]+)\(a,b\)$", cuerpo)
        if al_final:
            cuerpo = cuerpo[:al_final.start()]
        # La última asignación de la función no lleva «;» (JavaScript minificado).
        for campo, expr in re.findall(r"b\.([\w$]+)=(.+?)(?:;(?=b\.)|;?$)", cuerpo):
            if re.fullmatch(r"[\w$]+\(a,a\.b\[--a\.a\]\)", expr):
                tipo = "texto"
            elif re.fullmatch(r"\[a\.b\[--a\.a\],a\.b\[--a\.a\]\]", expr):
                tipo = "largo"
            elif expr == "!!a.b[--a.a]":
                tipo = "bool"
            elif re.fullmatch(r"a\.b\[--a\.a\]|String\.fromCharCode\(a\.b\[--a\.a\]\)", expr):
                tipo = "numero"
            elif re.fullmatch(r"(?:[\w$]+\()?[\w$]+\(a\)(?:,\d+\))?", expr):
                tipo = "objeto"
            else:
                raise ErrorGWT5(f"Lectura no reconocida en {funcion}: {expr[:60]}")
            salida.append((campo, tipo))
        if al_final and al_final.group(1) not in vistas:
            salida += self._secuencia(al_final.group(1), vistas | {funcion})
        return salida

    def nombres(self, firma: str) -> dict[str, str]:
        """{campo minificado: nombre Java} según el toString de la clase ("PeticionTo [petcId=" + this.g + ", …")."""
        simple = firma.split("/")[0].split(".")[-1].split("$")[-1]
        inicio = next((v for v, t in self.textos.items() if t.startswith(simple + " [") and t.endswith("=")), None)
        if not inicio:
            return {}
        m = re.search(r"return " + re.escape(inicio) + r"\+this\.[\w$]+(?:\+[\w$]+\+this\.[\w$]+)*", self.js)
        if not m:
            return {}
        pares = re.findall(r"([\w$]+)\+this\.([\w$]+)", m.group(0).removeprefix("return "))
        salida = {}
        for var, campo in pares:
            nombre = re.search(r"(\w+)=$", self.textos.get(var, ""))
            if nombre:
                salida[campo] = nombre.group(1)
        return salida


# ── Respuesta ────────────────────────────────────────────────────────
class _Lector:
    """Lee //OK[valores…, [tabla de textos], banderas, versión] de atrás hacia adelante, como el cliente GWT."""

    def __init__(self, modulo: Modulo5, texto: str):
        import json
        datos = json.loads(texto[4:])
        if not isinstance(datos, list) or len(datos) < 3 or not isinstance(datos[-3], list):
            raise ErrorGWT5("Respuesta GWT con forma desconocida.")
        self.m, self.tabla, self.valores, self.i, self.vistos = modulo, datos[-3], datos[:-3], len(datos) - 3, []

    def _sig(self):
        self.i -= 1
        if self.i < 0:
            raise ErrorGWT5("La respuesta GWT se acabó antes de tiempo.")
        return self.valores[self.i]

    def _texto(self):
        t = int(self._sig())
        return self.tabla[t - 1] if t > 0 else None

    def _largo(self) -> int:
        return int(self._sig() + self._sig())

    def objeto(self):
        t = int(self._sig())
        if t < 0:
            return self.vistos[-t - 1]
        if t == 0:
            return None
        firma = self.tabla[t - 1]
        if firma.startswith(_TEXTO.split("/")[0] + "/"):
            v = self._texto()
            self.vistos.append(v)
            return v
        if firma.startswith(_NUMEROS):
            v = self._sig()
            v = int(v) if not firma.startswith(("java.lang.Double/", "java.lang.Float/")) else v
            self.vistos.append(v)
            return v
        if firma.startswith("java.lang.Long/"):
            v = self._largo()
            self.vistos.append(v)
            return v
        if firma.startswith("java.lang.Boolean/"):
            v = bool(self._sig())
            self.vistos.append(v)
            return v
        if firma.startswith(_FECHAS):
            v = self._largo()                                   # milisegundos desde 1970
            self.vistos.append(v)
            return v
        if firma.startswith("java.sql.Timestamp/"):
            v = self._largo()
            self.vistos.append(v)
            self._sig()                                         # nanosegundos: no se usan
            return v
        if firma.startswith("["):                               # arreglo: largo + elementos (según su tipo)
            n = int(self._sig())
            lista: list = []
            self.vistos.append(lista)
            lista += [self._valor(self.m.elemento(firma)) for _ in range(n)]
            return lista
        if firma.startswith("java.util.Arrays$ArrayList/"):     # Arrays.asList: el arreglo es un objeto aparte
            lista = self.objeto() or []
            self.vistos.append(lista)
            return lista
        if firma.startswith(_LISTAS):
            lista = []
            self.vistos.append(lista)
            n = int(self._sig())
            lista += [self.objeto() for _ in range(n)]
            return lista
        if firma.startswith(("java.util.HashMap/", "java.util.LinkedHashMap/", "java.util.TreeMap/")):
            d: dict = {}
            self.vistos.append(d)
            for _ in range(int(self._sig())):
                k = self.objeto()
                d[k] = self.objeto()
            return d
        obj: dict = {"_clase": firma.split("/")[0].split(".")[-1]}
        self.vistos.append(obj)
        nombres = self.m.nombres(firma)
        for campo, tipo in self.m.plan(firma):
            obj[nombres.get(campo, "_" + campo)] = self._valor(tipo)
        return obj

    def _valor(self, tipo: str):
        if tipo == "texto":
            return self._texto()
        if tipo == "largo":
            return self._largo()
        if tipo == "bool":
            return bool(self._sig())
        if tipo == "numero":
            return self._sig()
        return self.objeto()


def decodificar(modulo: Modulo5, texto: str):
    """Decodifica y comprueba que se consumió TODA la respuesta: si sobra algo, la estructura leída no es la real."""
    lector = _Lector(modulo, texto)
    valor = lector.objeto()
    if lector.i != 0:
        raise ErrorGWT5(f"La respuesta no calza con la estructura de la aplicación ({lector.i} valores sin leer).")
    return valor


_CACHE: dict[tuple[str, str], tuple[float, Modulo5]] = {}
_HORA = 3600


def modulo(cliente, base: str, nombre: str, renovar: bool = False) -> Modulo5:
    """El módulo en caché por una hora (la estructura y las políticas asignadas se reutilizan entre sesiones)."""
    k = (base, nombre)
    if not renovar and k in _CACHE and time.monotonic() - _CACHE[k][0] < _HORA:
        return _CACHE[k][1]
    m = Modulo5.cargar(cliente, base, nombre)
    _CACHE[k] = (time.monotonic(), m)
    return m
