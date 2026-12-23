"""Montos de la DNPA (solo lectura, dos ingresos): empresas con DNPA (módulo Deudas) y, por cada una, «DNP pendientes de
pago» (módulo Empresas, JSON). Guarda lo crudo en la carpeta indicada; imprime la estructura.
    python lab/explorar_previred6.py 16758048-3 <carpeta>"""
import json
import sys
from pathlib import Path

import keyring

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from services.previred import consultas  # noqa: E402
from services.previred.sesion import SesionPrevired  # noqa: E402


def estructura(x, nivel=0, max_nivel=4):
    pre = "  " * nivel
    if isinstance(x, dict):
        for k, v in list(x.items())[:40]:
            if isinstance(v, (dict, list)) and nivel < max_nivel:
                print(f"{pre}{k}: {type(v).__name__}{f' [{len(v)}]' if isinstance(v, list) else ''}")
                estructura(v, nivel + 1, max_nivel)
            else:
                print(f"{pre}{k}: {str(v)[:60]!r}")
    elif isinstance(x, list) and x:
        estructura(x[0], nivel, max_nivel)


def main() -> int:
    rut_login, carpeta = sys.argv[1], Path(sys.argv[2])
    carpeta.mkdir(parents=True, exist_ok=True)
    clave = keyring.get_password("provea_previred", rut_login.replace(".", "").replace("-", ""))
    with SesionPrevired.iniciar(rut_login, clave, "deudas") as s:
        d = consultas.deudas(s)
    dnpa = d["dnpa"]
    print("Empresas con DNPA:", len(dnpa))
    with SesionPrevired.iniciar(rut_login, clave, "empresas") as s:
        for e in dnpa:
            cuerpo = e["rut"].split("-")[0]
            js = s.post_json("/wEmpresas/rest/dnp/obtieneDNPPendientesPago/", {"rutPagador": cuerpo, "codDivision": e["division"] or "00"})
            (carpeta / f"dnp_{cuerpo}.json").write_text(json.dumps(js, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"\n== {cuerpo}: resultado={js.get('resultado')!r}")
            estructura(js.get("objetoRespuesta"))
    del clave
    return 0


if __name__ == "__main__":
    sys.exit(main())
