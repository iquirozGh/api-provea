"""Exploración de Previred por HTTP (sin navegador) — SOLO LECTURA.

Uso (en una consola; la clave se pide oculta y no se guarda):
    venv\\Scripts\\python.exe lab\\explorar_previred.py 16.758.048-3 [--salida CARPETA]

Qué hace:
  1. GET /wPortal/login/login.jsp → cookies + `token` del formulario.
  2. POST /wPortal/CtrlFce (reqName=prgloginvalidaexpiracion, destino prgroles), igual que el botón «Ingresar».
  3. Guarda cada respuesta HTML en la carpeta de salida y resume: título, mensajes de error, formularios (acción, campos
     y valores ocultos), enlaces y llamadas JS a reqName (las «pantallas» de Previred).
  4. Por cada módulo (--modulos empresas,deudas): un ingreso, el paso al módulo como el botón «Ingresar» (prglogoff del
     portal + prglogin con web_id_context), guarda su pantalla y su JS específico, y cierra sesión (prglogoff).

Reglas: UN solo intento de ingreso por módulo (si Previred rechaza, se detiene: los reintentos pueden bloquear la clave). No envía
ningún otro formulario (nada de declarar, pagar ni modificar). La salida contiene datos de las empresas: queda en el PC.
"""
import argparse
import getpass
import html
import re
import sys
from datetime import datetime
from pathlib import Path

import httpx

BASE = "https://www.previred.com"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
SALIDA = Path(r"C:\Users\iquir\AppData\Local\Temp\claude\s\633071966709\scratchpad\previred\sesion")


def rut_partes(rut: str) -> tuple[str, str]:
    limpio = re.sub(r"[^0-9kK]", "", rut)
    return limpio[:-1], limpio[-1].upper()


def texto(fragmento: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragmento))).strip()


def resumir(nombre: str, r: httpx.Response, carpeta: Path) -> str:
    t = decodificar(r)
    (carpeta / f"{nombre}.html").write_text(t, encoding="utf-8")
    lineas = [f"== {nombre}: HTTP {r.status_code} {r.url} ({len(t)} bytes)"]
    titulo = re.search(r"<title[^>]*>(.*?)</title>", t, re.I | re.S)
    lineas.append(f"   título: {texto(titulo.group(1)) if titulo else '-'}")
    for m in re.findall(r'class="[^"]*(?:error|alert|mensaje|msg)[^"]*"[^>]*>(.*?)</', t, re.I | re.S):
        if texto(m):
            lineas.append(f"   AVISO: {texto(m)[:200]}")
    for m in re.findall(r"jAlert\(\s*['\"](.*?)['\"]", t):
        lineas.append(f"   ALERTA JS: {m[:200]}")
    for f in re.finditer(r"<form([^>]*)>(.*?)</form>", t, re.I | re.S):
        lineas.append(f"   FORM {texto(f.group(1))[:150]}")
        for i in re.findall(r"<(?:input|select)[^>]*>", f.group(2), re.I):
            nom = re.search(r'name="([^"]*)"', i)
            val = re.search(r'value="([^"]*)"', i)
            tipo = re.search(r'type="([^"]*)"', i)
            if nom:
                lineas.append(f"      {nom.group(1)} [{tipo.group(1) if tipo else 'select'}] = {(val.group(1) if val else '')[:60]}")
    req = sorted(set(re.findall(r"reqName[\"']?\)?\.val\(\s*['\"]([^'\"]+)", t) + re.findall(r"reqName=([A-Za-z0-9_]+)", t)))
    if req:
        lineas.append(f"   reqName usados: {', '.join(req)}")
    enlaces = sorted(set(re.findall(r'href="([^"#][^"]*)"', t)))
    lineas += [f"   enlace: {e}" for e in enlaces if not e.startswith(("http://www.facebook", "http://twitter", "mailto:"))][:60]
    js = sorted(set(re.findall(r'<script[^>]*src="([^"]+)"', t, re.I)))
    lineas += [f"   js: {j}" for j in js if "/especificos/" in j]
    tablas = re.findall(r"<table.*?</table>", t, re.I | re.S)
    for n, tb in enumerate(tablas[:5]):
        filas = [texto(x) for x in re.findall(r"<tr.*?</tr>", tb, re.I | re.S)][:8]
        lineas.append(f"   TABLA {n + 1} ({len(re.findall(r'<tr', tb, re.I))} filas): " + " | ".join(f for f in filas if f)[:400])
    return "\n".join(lineas)


MODULOS = {  # roles_new.js: cada «Ingresar» cierra la sesión del portal (prglogoff) y entrega web_id_context al módulo
    "empresas": ("/wEmpresas/CtrlFce", {"web_rol": "TE", "web_prg_destino": "prgloginempresas", "reqName": "prglogin"}),
    "deudas": ("/wDeudas/CtrlFce", {"web_prg_destino": "prglistadopagadores", "reqName": "prglogin"}),
}


def decodificar(r: httpx.Response) -> str:
    t = r.text
    return r.content.decode("cp1252", errors="replace") if "\ufffd" in t else t


def ocultos(t: str) -> dict[str, str]:
    form = re.search(r'<form[^>]*id="form1".*?</form>', t, re.I | re.S)
    datos = {}
    for i in re.findall(r"<input[^>]*>", form.group(0) if form else "", re.I):
        n, v = re.search(r'name="([^"]*)"', i), re.search(r'value="([^"]*)"', i)
        if n:
            datos[n.group(1)] = html.unescape(v.group(1)) if v else ""
    return datos


def ingresar(c: httpx.Client, rut: str, clave: str, carpeta: Path, informe: list[str], pre: str) -> httpx.Response | None:
    cuerpo, dv = rut_partes(rut)
    r = c.get(f"{BASE}/wPortal/login/login.jsp")
    token = re.search(r'name="token"[^>]*value="([^"]*)"', r.text)
    r = c.post(f"{BASE}/wPortal/CtrlFce", headers={"Referer": f"{BASE}/wPortal/login/login.jsp", "Origin": BASE}, data={
        "reqName": "prgloginvalidaexpiracion", "web_rut": cuerpo, "web_dv": dv, "web_prg_destino": "prgroles",
        "token": token.group(1) if token else "", "plog": "", "web_rut2": rut, "web_password": clave})
    informe.append(resumir(f"{pre}_roles", r, carpeta))
    if 'id="web_password"' in r.text or "web_id_context" not in r.text:
        informe.append(">>> El ingreso NO funcionó. No se reintenta.")
        return None
    return r


def descargar_js(c: httpx.Client, t: str, carpeta: Path) -> None:
    for js in sorted(set(re.findall(r'<script[^>]*src="([^"]+)"', t, re.I))):
        if "/especificos/" in js:
            nombre = re.sub(r"[^A-Za-z0-9_.-]", "_", js.split("?")[0].strip("/"))
            (carpeta / nombre).write_bytes(c.get(httpx.URL(BASE).join(js)).content)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("rut", help="RUT del usuario Previred (con DV)")
    ap.add_argument("--modulos", default="empresas,deudas", help="empresas,deudas")
    ap.add_argument("--salida", type=Path, default=SALIDA)
    a = ap.parse_args()
    carpeta = a.salida / datetime.now().strftime("%Y%m%d-%H%M%S")
    carpeta.mkdir(parents=True, exist_ok=True)
    import keyring                                   # guardada con lab/guardar_clave_previred.py; si no, se pide
    clave = keyring.get_password("provea_previred", re.sub(r"[^0-9kK]", "", a.rut).upper()) \
        or getpass.getpass("Clave Previred (no se muestra ni se guarda): ")
    informe: list[str] = []
    for n, mod in enumerate(m.strip() for m in a.modulos.split(",")):
        accion, extra = MODULOS[mod]
        with httpx.Client(headers={"User-Agent": UA, "Accept-Language": "es-CL,es;q=0.9"}, follow_redirects=True, timeout=30) as c:
            r = ingresar(c, a.rut, clave, carpeta, informe, f"{n + 1}{mod[0]}")
            if r is None:
                break
            datos = ocultos(r.text)
            c.post(f"{BASE}/wPortal/CtrlFce", data=datos | {"reqName": "prglogoff"})          # como el botón: suelta el portal
            r = c.post(f"{BASE}{accion}", data=datos | extra, headers={"Referer": f"{BASE}/wPortal/CtrlFce", "Origin": BASE})
            informe.append(resumir(f"{n + 1}{mod[0]}_{mod}", r, carpeta))
            descargar_js(c, decodificar(r), carpeta)
            final = ocultos(decodificar(r))
            c.post(f"{BASE}{accion}", data=final | {"reqName": "prglogoff"})                 # cerrar sesión del módulo
            informe.append(f"   sesión de {mod} cerrada (prglogoff)")
    del clave
    (carpeta / "informe.txt").write_text("\n".join(informe), encoding="utf-8")
    print("\n".join(informe))
    print(f"\nGuardado en {carpeta}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
