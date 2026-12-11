"""Recorrido completo de remuneraciones guardando cada página que NO es de la empresa pedida (diagnóstico). Un ingreso.
    python lab/explorar_previred5.py 16758048-3 202611"""
import re
import sys
import time
from pathlib import Path

import keyring

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from services.previred import consultas  # noqa: E402
from services.previred.sesion import SesionPrevired  # noqa: E402

SALIDA = Path(r"C:\Users\iquir\AppData\Local\Temp\claude\s\633071966709\scratchpad\previred\sesion\fallas")


def main() -> int:
    SALIDA.mkdir(parents=True, exist_ok=True)
    rut_login, periodo = sys.argv[1], sys.argv[2]
    clave = keyring.get_password("provea_previred", rut_login.replace(".", "").replace("-", ""))
    original, n = SesionPrevired.paso, [0]

    def paso(self, req, base=None, **extra):
        t = time.time()
        r = original(self, req, base, **extra)
        n[0] += 1
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style).*?</\1>", " ", r, flags=re.S | re.I)))
        marca = re.search(r'id="web_rut_pagador"[^>]*value="(\d*)"', r)
        print(f"{n[0]:3} {req:34} {time.time() - t:5.1f}s {len(r):7} rut={marca.group(1) if marca else '-'} | {txt.strip()[:110]}")
        (SALIDA / f"{n[0]:03}_{req}.html").write_text(r, encoding="utf-8")
        return r
    SesionPrevired.paso = paso
    with SesionPrevired.iniciar(rut_login, clave, "empresas") as s:
        r = consultas.remuneraciones(s, periodo)
    for e in r["empresas"]:
        print(e["razon_social"][:30], e.get("error", "ok")[:80])
    return 0


if __name__ == "__main__":
    sys.exit(main())
