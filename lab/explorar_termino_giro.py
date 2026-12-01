"""
Exploración (solo lectura) de la consulta de término de giro del SII: https://www4.sii.cl/sistgiInternet/?opc=con

Paso 1 (por defecto): inicia sesión, baja la página y los .js/.json que carga (código de la app) a --salida e imprime
las rutas de servicio que aparecen en ellos. No llama a ningún servicio.

Paso 2 (--get RUTA): hace UN GET de lectura a una ruta de www4.sii.cl (por ejemplo la que llena la tabla de trámites)
y guarda la respuesta. Paso 3 (--post RUTA --datos JSON): UN POST de lectura (solo métodos cuyo nombre empieza con
get/consulta/obtener/listar/buscar). Nada que presente, modifique o desista un trámite.

La clave NUNCA se imprime ni se guarda: Administrador de credenciales de Windows (--keyring-key, la de ContaBach),
variable SII_CLAVE o getpass.

Uso (desde api.provea.cl):
  venv\\Scripts\\python lab\\explorar_termino_giro.py --rut 77797991-4 --salida C:\\ruta\\tg --keyring-key sii_empresa_...
"""
import argparse
import getpass
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.sii.sesion import SesionSII  # noqa: E402

BASE = "https://www4.sii.cl"
APP = f"{BASE}/sistgiInternet/?opc=con"
LECTURA = re.compile(r"(^|/)(get|consulta|obtener|listar|buscar|ver)\w*", re.I)


def _nombre(ruta: str) -> str:
    return re.sub(r"[^\w.-]", "_", ruta.strip("/"))[-120:] or "raiz"


def main() -> int:
    a = argparse.ArgumentParser()
    a.add_argument("--rut", required=True)
    a.add_argument("--salida", required=True)
    a.add_argument("--keyring-key")
    a.add_argument("--get")
    a.add_argument("--post")
    a.add_argument("--datos", default="{}")
    args = a.parse_args()
    salida = Path(args.salida)
    salida.mkdir(parents=True, exist_ok=True)
    rut, _, dv = args.rut.replace(".", "").upper().partition("-")
    clave = None
    if args.keyring_key:
        import keyring
        clave = keyring.get_password("conta_ai_sii", args.keyring_key)
    clave = clave or os.environ.get("SII_CLAVE") or getpass.getpass(f"Clave SII de {rut}-{dv} (no se muestra): ")
    s = SesionSII.iniciar(f"{rut}-{dv}", clave, None)
    del clave
    print("Sesión iniciada.")

    if args.get or args.post:
        ruta = args.get or args.post
        if args.post and not LECTURA.search(ruta.rsplit("?", 1)[0]):
            print(f"POST no permitido (solo lectura): {ruta}")
            return 2
        s.client.get(APP)
        url = ruta if ruta.startswith("http") else BASE + ruta
        r = s.client.get(url) if args.get else s.client.post(url, json=json.loads(args.datos),
                                                              headers={"Content-Type": "application/json"})
        archivo = salida / f"resp-{_nombre(ruta)}.txt"
        archivo.write_bytes(r.content)
        print(f"HTTP {r.status_code} · {r.headers.get('content-type')} · {len(r.content)} bytes → {archivo}")
        return 0

    r = s.client.get(APP)
    (salida / "index.html").write_text(r.text, encoding="utf-8")
    print(f"index: HTTP {r.status_code} · {r.url} · {len(r.text)} car.")
    pendientes = re.findall(r"""(?:src|href)=["']([^"']+\.(?:js|json))["']""", r.text)
    base = str(r.url).split("?", 1)[0].rsplit("/", 1)[0] + "/"
    vistos: set[str] = set()
    rutas: set[str] = set()
    while pendientes and len(vistos) < 80:
        ref = pendientes.pop(0)
        if ref.startswith("http") and "sii.cl" not in ref:
            continue
        url = ref if ref.startswith("http") else (BASE + ref if ref.startswith("/") else base + ref)
        if url in vistos:
            continue
        vistos.add(url)
        x = s.client.get(url)
        (salida / _nombre(url.replace(BASE, ""))).write_text(x.text, encoding="utf-8")
        encontradas = set(re.findall(r"""["'](/?(?:sistgiInternet|[a-zA-Z]+(?:ui|ws|ms|Internet))/[\w/.-]+)["']""", x.text))
        encontradas |= set(re.findall(r"""["']((?:services?|rest|api|facade\w*)/[\w/.-]+)["']""", x.text))
        rutas |= encontradas
        print(f"  {url.replace(BASE, '')}: HTTP {x.status_code} · {len(x.text)} car." + (f" · rutas: {sorted(encontradas)[:15]}" if encontradas else ""))
        for sub in re.findall(r"""["']([^"'\s]+\.(?:js|json))["']""", x.text):
            if not sub.startswith("http") and ("sistgi" in sub or not sub.startswith("/")):
                pendientes.append(sub if sub.startswith("/") else url.rsplit("/", 1)[0] + "/" + sub)
    (salida / "rutas.txt").write_text("\n".join(sorted(rutas)), encoding="utf-8")
    print(f"{len(rutas)} rutas → {salida / 'rutas.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
