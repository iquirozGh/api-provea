"""Exploración Previred, pasada 2 — SOLO LECTURA (consultas JSON y pantallas de consulta).

    venv\\Scripts\\python.exe lab\\explorar_previred2.py 16758048-3 --empresa 16458204 [--division 00]

  A. Deudas: GET verDeudas / verPagos / verDNPA (listados JSON de empleadores con deuda, pagos, DNPA).
  B. Empresas: POST rest/dnp/obtieneDNPPendientesPago (JSON) de la empresa y la pantalla que abre «Ingresar»
     (reqName=prgnominaspublicadas), con su JS específico.
Clave: la guardada con lab/guardar_clave_previred.py. Un ingreso por sesión, sin reintentos; cierra con prglogoff.
"""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import httpx
import keyring

sys.path.insert(0, str(Path(__file__).parent))
from explorar_previred import BASE, MODULOS, SALIDA, UA, decodificar, descargar_js, ingresar, ocultos, resumir  # noqa: E402


def cliente() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": UA, "Accept-Language": "es-CL,es;q=0.9"}, follow_redirects=True, timeout=30)


def entrar_modulo(c, rut, clave, carpeta, informe, mod, pre):
    r = ingresar(c, rut, clave, carpeta, informe, pre)
    if r is None:
        return None, None
    datos = ocultos(r.text)
    accion, extra = MODULOS[mod]
    c.post(f"{BASE}/wPortal/CtrlFce", data=datos | {"reqName": "prglogoff"})
    r = c.post(f"{BASE}{accion}", data=datos | extra, headers={"Referer": f"{BASE}/wPortal/CtrlFce", "Origin": BASE})
    return r, accion


def guardar_json(nombre: str, r: httpx.Response, carpeta: Path, informe: list[str]) -> None:
    (carpeta / f"{nombre}.txt").write_bytes(r.content)
    try:
        j = r.json()
        resumen = json.dumps(j, ensure_ascii=False)[:1500]
    except ValueError:
        resumen = "NO ES JSON: " + re.sub(r"\s+", " ", decodificar(r))[:300]
    informe.append(f"== {nombre}: HTTP {r.status_code} {r.headers.get('content-type')}\n   {resumen}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("rut")
    ap.add_argument("--empresa", required=True, help="RUT del empleador sin DV (como en Previred)")
    ap.add_argument("--division", default="00")
    ap.add_argument("--programa", default="prgseleccionmodalidad",
                    help="pantalla de la empresa: prgseleccionmodalidad (menú) | prgnominaspublicadas (pago total DNP)")
    ap.add_argument("--sin-deudas", action="store_true")
    ap.add_argument("--luego", default="", help="programas de CONSULTA a encadenar desde esa pantalla (coma)")
    a = ap.parse_args()
    carpeta = SALIDA / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-p2")
    carpeta.mkdir(parents=True, exist_ok=True)
    clave = keyring.get_password("provea_previred", re.sub(r"[^0-9kK]", "", a.rut).upper())
    if not clave:
        print("No hay clave guardada (lab/guardar_clave_previred.py).")
        return 1
    informe: list[str] = []
    xhr = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*; q=0.01"}

    if not a.sin_deudas:
        with cliente() as c:                                                   # A. Deudas
            r, accion = entrar_modulo(c, a.rut, clave, carpeta, informe, "deudas", "A")
            if r is not None:
                for q in ("verDeudas", "verPagos", "verDNPA"):
                    guardar_json(f"A_{q}", c.get(f"{BASE}/wDeudas/rest/Deudas/ListadoEmpresas/{q}/",
                                                 headers=xhr | {"Referer": f"{BASE}{accion}"}), carpeta, informe)
                c.post(f"{BASE}{accion}", data=ocultos(decodificar(r)) | {"reqName": "prglogoff"})
                informe.append("   sesión de deudas cerrada")

    with cliente() as c:                                                       # B. Empresa
        r, accion = entrar_modulo(c, a.rut, clave, carpeta, informe, "empresas", "B")
        if r is not None:
            guardar_json("B_dnp_pendientes", c.post(f"{BASE}/wEmpresas/rest/dnp/obtieneDNPPendientesPago/",
                                                    data={"rutPagador": a.empresa, "codDivision": a.division},
                                                    headers=xhr | {"Referer": f"{BASE}{accion}"}), carpeta, informe)
            datos = ocultos(decodificar(r)) | {"web_rut_pagador": a.empresa, "web_cod_division": a.division,
                                                "reqName": a.programa}
            r = c.post(f"{BASE}{accion}", data=datos, headers={"Referer": f"{BASE}{accion}", "Origin": BASE})
            informe.append(resumir("B_empresa_ingresar", r, carpeta))
            descargar_js(c, decodificar(r), carpeta)
            base = None                    # el 1.º de --luego se abre desde el menú; los demás desde esa pantalla (menú lateral)
            for n, prg in enumerate(x for x in a.luego.split(",") if x):
                r = c.post(f"{BASE}{accion}", data=ocultos(decodificar(base or r)) | {"reqName": prg},
                           headers={"Referer": f"{BASE}{accion}", "Origin": BASE})
                base = base or r
                informe.append(resumir(f"B{n + 1}_{prg}", r, carpeta))
                descargar_js(c, decodificar(r), carpeta)
            c.post(f"{BASE}{accion}", data=ocultos(decodificar(r)) | {"reqName": "prglogoff"})
            informe.append("   sesión de empresas cerrada")
    del clave
    (carpeta / "informe.txt").write_text("\n".join(informe), encoding="utf-8")
    print("\n".join(informe))
    print(f"\nGuardado en {carpeta}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
