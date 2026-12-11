"""Qué página devuelve Previred al entrar a una empresa sin nóminas (solo DNPA). Solo lectura, un ingreso.
    python lab/explorar_previred4.py 16758048-3 77463111"""
import re
import sys
from pathlib import Path

import keyring

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from services.previred import consultas  # noqa: E402
from services.previred.sesion import SesionPrevired, campos  # noqa: E402

SALIDA = Path(r"C:\Users\iquir\AppData\Local\Temp\claude\s\633071966709\scratchpad\previred\sesion\sin_nominas")


def resumen(nombre: str, pagina: str) -> None:
    (SALIDA / f"{nombre}.html").write_text(pagina, encoding="utf-8")
    texto = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style).*?</\1>", " ", pagina, flags=re.S | re.I)))
    c = campos(pagina)
    print(f"== {nombre}: {len(pagina)} bytes · web_rut_pagador={c.get('web_rut_pagador')!r} · web_periodo={c.get('web_periodo')!r}")
    print("   títulos:", re.findall(r"<h[1-4][^>]*>(.*?)</h[1-4]>", pagina, re.S | re.I)[:6])
    print("   texto:", texto.strip()[:900])


def main() -> int:
    rut_login, empresa = sys.argv[1], sys.argv[2]
    SALIDA.mkdir(parents=True, exist_ok=True)
    clave = keyring.get_password("provea_previred", rut_login.replace(".", "").replace("-", ""))
    with SesionPrevired.iniciar(rut_login, clave, "empresas") as s:
        listado = s.pagina
        s.paso("prgseleccionmodalidad", listado, web_rut_pagador=empresa, web_cod_division="00")
        resumen("1_seleccionmodalidad", s.pagina)
        s.paso("prglistadonominasremuneraciones")
        resumen("2_nominas", s.pagina)
    return 0


if __name__ == "__main__":
    sys.exit(main())
