"""Montos de la DNPA en el módulo Deudas (solo lectura, un ingreso): por cada empleador con DNPA, el «Ingresar» de la
lista (seleccionEmpresa → programa) y la pantalla que abre. Nunca abre programas de escritura. Guarda HTML y JS.
    python lab/explorar_previred7.py 16758048-3 <carpeta>"""
import re
import sys
from pathlib import Path

import keyring

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from services.previred.sesion import BASE, SesionPrevired  # noqa: E402

ESCRITURA = re.compile(r"elimin|pago|paga|banco|actualiza|envio|libera|modific|maletin|exclusion|registra|acepta", re.I)


def texto(pagina: str) -> str:
    sin = re.sub(r"<(script|style).*?</\1>", " ", pagina, flags=re.S | re.I)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", sin)).strip()


def main() -> int:
    rut_login, carpeta = sys.argv[1], Path(sys.argv[2])
    carpeta.mkdir(parents=True, exist_ok=True)
    clave = keyring.get_password("provea_previred", rut_login.replace(".", "").replace("-", ""))
    with SesionPrevired.iniciar(rut_login, clave, "deudas") as s:
        del clave
        lista = s.get_json("/wDeudas/rest/Deudas/ListadoEmpresas/verDNPA/").get("pagadores") or []
        print("Empleadores con DNPA:", len(lista))
        listado = s.pagina
        for i, p in enumerate(lista, 1):
            cuerpo = str(p.get("rutPagador"))
            r = s.post_json("/wDeudas/rest/Deudas/ListadoEmpresas/seleccionEmpresa/",
                            {"tipo": "dnpa", "idPagador": i, "rutPagador": cuerpo, "codDivision": p.get("codDivision")})
            programa = (r or {}).get("programa") or ""
            print(f"\n== {cuerpo}: seleccionEmpresa → {programa!r} · claves {sorted(r)}")
            if not programa.startswith("prg") or ESCRITURA.search(programa):
                print("   (no se abre: no parece de consulta)")
                continue
            pagina = s.paso(programa, listado)
            (carpeta / f"dnpa_{cuerpo}.html").write_text(pagina, encoding="utf-8")
            for js in set(re.findall(r'src="(/wDeudas/[^"]+\.js)"', pagina)):
                try:
                    (carpeta / js.strip("/").replace("/", "_")).write_text(s.client.get(BASE + js).text, encoding="utf-8")
                except Exception:  # noqa: BLE001
                    pass
            t = texto(pagina)
            print("   montos:", re.findall(r"\$\s?[\d.]+", t)[:20])
            print("   texto:", t[:1200])
            print("   rest:", sorted(set(re.findall(r"rest/[A-Za-z/]+", pagina)))[:20])
            print("   prg:", sorted(set(re.findall(r"prg[a-z]+", pagina)))[:30])
    return 0


if __name__ == "__main__":
    sys.exit(main())
