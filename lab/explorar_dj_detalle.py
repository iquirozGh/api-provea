"""
Exploración (solo lectura) del detalle de las DJ de Renta en la app «djconsultarentaui» del SII.

Paso 1 (por defecto): inicia sesión y baja la página y los .js de la app (código Angular) a --salida, para estudiar qué
parámetros piden los métodos de lectura (getDjResumen, getDjDetalle, getDjHistorial…). No llama a ningún método.

Paso 2 (--metodo M --datos JSON): llama UN método de LECTURA de la lista PERMITIDOS con el cuerpo dado y guarda la
respuesta en --salida. Los métodos de escritura (anularDJ, createMessage, updateMessage) están prohibidos.

La clave NUNCA se imprime ni se guarda: Administrador de credenciales de Windows (--keyring-key, la de ContaBach),
variable de entorno SII_CLAVE o se pide por teclado (getpass).

Uso (desde la carpeta api.provea.cl):
  venv\\Scripts\\python lab\\explorar_dj_detalle.py --rut 77797991-4 --salida C:\\ruta\\dj
  venv\\Scripts\\python lab\\explorar_dj_detalle.py --rut 77797991-4 --salida C:\\ruta\\dj --metodo getDjResumen --datos "{...}"
"""
import argparse
import getpass
import json
import os
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.sii import dj  # noqa: E402
from services.sii.sesion import SesionSII  # noqa: E402

APP = dj._APP
PERMITIDOS = {"obtenerPeriodo", "getDjIntegralAnual", "getDjIntegralAnualDetalle", "getDjIntegralMensual",
              "getDjIntegralMensualDetalle", "getDjResumen", "getDjDetalle", "getDjHistorial", "getDjObservacion",
              "getObsInconsistencia", "getCertificado"}


def main() -> int:
    a = argparse.ArgumentParser()
    a.add_argument("--rut", required=True, help="RUT con que se inicia sesión (el de la empresa), con guion")
    a.add_argument("--salida", required=True)
    a.add_argument("--metodo")
    a.add_argument("--datos", default="{}")
    a.add_argument("--keyring-key", help="llave de la clave en el Administrador de credenciales de Windows (ContaBach)")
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

    if not args.metodo:
        r = s.client.get(APP)
        (salida / "index.html").write_text(r.text, encoding="utf-8")
        base = str(r.url).rsplit("/", 1)[0] + "/"
        scripts = re.findall(r'src="([^"]+\.js)"', r.text)
        print(f"index.html ({len(r.text)} car.) · scripts: {scripts}")
        for src in scripts:
            if src.startswith("http") and "djconsultarentaui" not in src:
                continue
            url = src if src.startswith("http") else (f"https://www4.sii.cl{src}" if src.startswith("/") else base + src)
            js = s.client.get(url)
            nombre = re.sub(r"[^\w.-]", "_", src.rsplit("/", 1)[-1])
            (salida / nombre).write_text(js.text, encoding="utf-8")
            metodos = sorted(set(re.findall(r"facadeService/(\w+)", js.text)) | set(re.findall(r"FacadeService/(\w+)", js.text)))
            print(f"  {nombre}: {len(js.text)} car. · métodos: {metodos}")
        # El código Angular lo carga DepLoader desde archivos .json de configuración: se siguen (solo rutas de la app).
        pendientes = re.findall(r"'(/djconsultarentaui/[^']+\.json)'", r.text)
        vistos: set[str] = set()
        while pendientes:
            ruta = pendientes.pop(0)
            if ruta in vistos or len(vistos) > 200:
                continue
            vistos.add(ruta)
            x = s.client.get(f"https://www4.sii.cl{ruta}")
            nombre = re.sub(r"[^\w.-]", "_", ruta.strip("/"))
            (salida / nombre).write_text(x.text, encoding="utf-8")
            metodos = sorted(set(re.findall(r"[Ff]acadeService/(\w+)", x.text)) | set(re.findall(r"['\"](get\w+|obtener\w+)['\"]", x.text)))
            print(f"  {ruta}: HTTP {x.status_code} · {len(x.text)} car." + (f" · métodos: {metodos}" if metodos else ""))
            base_ruta = ruta.rsplit("/", 1)[0]
            for ref in re.findall(r"""["']([^"'\s]+\.(?:js|json|html))["']""", x.text):
                if ref.startswith("http"):
                    continue
                completa = ref if ref.startswith("/") else f"{base_ruta}/{ref}"
                if completa.startswith("/djconsultarentaui/") or completa.startswith("/common-1.0/"):
                    pendientes.append(completa)
        return 0

    if args.metodo not in PERMITIDOS:
        print(f"Método no permitido (solo lectura): {args.metodo}")
        return 2
    s.client.get(APP)
    r = s.client.post(f"{dj._BASE}/{args.metodo}", headers=dj.HEADERS, json={
        "metaData": {"namespace": f"{dj._NS}/{args.metodo}", "conversationId": s.conversation_id,
                     "transactionId": str(uuid.uuid4()), "page": None},
        "data": json.loads(args.datos)})
    archivo = salida / f"{args.metodo}-{uuid.uuid4().hex[:6]}.json"
    archivo.write_bytes(r.content)
    print(f"HTTP {r.status_code} · {len(r.content)} bytes → {archivo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
