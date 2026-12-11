"""Exploración Previred, pasada 3 — Planillas pagadas de un período (SOLO LECTURA).

    venv\\Scripts\\python.exe lab\\explorar_previred3.py 16758048-3 --empresa 16458204 --periodo 202610

Empresas → empresa (prgseleccionmodalidad) → Remuneraciones (prglistadonominasremuneraciones) → Planillas pagadas
(prgconsultaplanillaspagadas) → nóminas del período (prgnominaspagadasperiodorem, fragmento) → tipos de institución
(prgtipoinstituciones, fragmento) → Buscar (prgconsultaplanillaspagadas con la nómina y «todos los tipos»).
No pide PDF todavía (solo anota los folios que lo permitirían).
"""
import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

import keyring

sys.path.insert(0, str(Path(__file__).parent))
from explorar_previred import BASE, SALIDA, decodificar, descargar_js, ocultos, resumir  # noqa: E402
from explorar_previred2 import cliente, entrar_modulo  # noqa: E402


def opciones(fragmento: str) -> list[tuple[str, str]]:
    return [(v, re.sub(r"\s+", " ", t).strip()) for v, t in re.findall(r'<option[^>]*value="([^"]*)"[^>]*>(.*?)</option>', fragmento, re.S | re.I)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("rut")
    ap.add_argument("--empresa", required=True)
    ap.add_argument("--division", default="00")
    ap.add_argument("--periodo", required=True, help="AAAAMM")
    ap.add_argument("--probar", default="", help="otros períodos (coma) de los que solo se listan las nóminas pagadas")
    a = ap.parse_args()
    carpeta = SALIDA / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-p3")
    carpeta.mkdir(parents=True, exist_ok=True)
    clave = keyring.get_password("provea_previred", re.sub(r"[^0-9kK]", "", a.rut).upper())
    informe: list[str] = []
    with cliente() as c:
        r, accion = entrar_modulo(c, a.rut, clave, carpeta, informe, "empresas", "C")
        del clave
        if r is None:
            return 1
        url, ref = f"{BASE}{accion}", {"Referer": f"{BASE}{accion}", "Origin": BASE}
        paso = lambda r, prg, **extra: c.post(url, data=ocultos(decodificar(r)) | {"reqName": prg} | extra, headers=ref)  # noqa: E731
        r = paso(r, "prgseleccionmodalidad", web_rut_pagador=a.empresa, web_cod_division=a.division)
        r = paso(r, "prglistadonominasremuneraciones")
        pp = paso(r, "prgconsultaplanillaspagadas")
        informe.append(resumir("C1_planillas_pagadas", pp, carpeta))
        for otro in a.probar.split(","):                    # solo listar nóminas pagadas de otros períodos
            if otro:
                nom = opciones(decodificar(paso(pp, "prgnominaspagadasperiodorem", periodo_busqueda=otro)))
                informe.append(f"   nóminas {otro}: {nom[1:]}")
        f_nom = paso(pp, "prgnominaspagadasperiodorem", periodo_busqueda=a.periodo)
        (carpeta / "C2_nominas_fragmento.html").write_text(decodificar(f_nom), encoding="utf-8")
        nominas = opciones(decodificar(f_nom))
        informe.append(f"== C2 nóminas {a.periodo}: {nominas}")
        f_tip = paso(pp, "prgtipoinstituciones", periodo_busqueda=a.periodo)
        (carpeta / "C3_tipos_fragmento.html").write_text(decodificar(f_tip), encoding="utf-8")
        tipos = opciones(decodificar(f_tip))
        informe.append(f"== C3 tipos: {tipos}")
        validas = [v for v, _ in nominas if v not in ("", "-1")]
        todos = next((v for v, t in tipos if "todos" in t.lower()), None)
        if validas and todos is not None:
            r = paso(pp, "prgconsultaplanillaspagadas", web_primera_vez="true", web_mes=a.periodo[4:], web_year=a.periodo[:4],
                     web_tipo_institucion=todos, web_institucion="", web_tipo_busqueda="0", web_id_nomina=validas[0],
                     periodo_busqueda=a.periodo, mesR0=a.periodo[4:], yearR0=a.periodo[:4], combo_nominas=validas[0],
                     combo_tipo_institucion=todos)
            informe.append(resumir("C4_resultado", r, carpeta))
            folios = re.findall(r'id="planilla_individual#([^"]+)"', decodificar(r))
            informe.append(f"   planillas con PDF: {len(folios)} → " + "; ".join(f.split('#')[0] + ' ' + f.split('#')[-1] for f in folios[:20]))
            descargar_js(c, decodificar(r), carpeta)
        else:
            informe.append("   sin nómina pagada o sin opción «todos los tipos»: no se busca")
        c.post(url, data=ocultos(decodificar(pp)) | {"reqName": "prglogoff"})
        informe.append("   sesión cerrada")
    (carpeta / "informe.txt").write_text("\n".join(informe), encoding="utf-8")
    print("\n".join(informe))
    print(f"\nGuardado en {carpeta}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
