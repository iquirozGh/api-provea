"""
Fase 1 — Prueba de concepto: login al SII por HTTP puro (sin navegador).

Qué hace:
  1. Abre la página de login del SII (como lo haría el navegador) para recibir
     las cookies iniciales.
  2. Envía el formulario de login (RUT + clave) directo al servidor del SII.
  3. Revisa si el SII entregó las cookies de sesión (CSESSIONID / TOKEN).
  4. Con esas cookies consulta el resumen del RCV (compras y ventas) de un mes.

La clave NUNCA se imprime ni se guarda. Se toma, en este orden, de:
  - la variable de entorno SII_CLAVE, o
  - el Administrador de credenciales de Windows (--keyring-key, solo en el PC), o
  - se pide por teclado sin mostrarla (getpass).

Uso (desde el PC, con el Python de ContaBach que ya trae httpx y keyring):
  python lab/poc_login_sii.py --rut 16.758.048-3 --keyring-key <llave> --periodo 202610
"""
import argparse
import getpass
import os
import sys
import uuid

import httpx

LOGIN_PAGE = ("https://zeusr.sii.cl//AUT2000/InicioAutenticacion/IngresoRutClave.html"
              "?https://misiir.sii.cl/cgi_misii/siihome.cgi")
LOGIN_POST = "https://zeusr.sii.cl/cgi_AUT2000/CAutInicio.cgi"
REFERENCIA = "https://misiir.sii.cl/cgi_misii/siihome.cgi"

RCV_URL = "https://www4.sii.cl/consdcvinternetui/services/data/facadeService/getResumen"
RCV_NAMESPACE = "cl.sii.sdi.lob.diii.consdcv.data.api.interfaces.FacadeService/getResumen"

# El SII rechaza peticiones que no "parecen" un navegador: mandamos los mismos
# encabezados que Chrome.
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36")
HEADERS_RCV = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "es-419,es;q=0.9",
    "Referer": "https://www4.sii.cl/consdcvinternetui/",
    "Origin": "https://www4.sii.cl",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}


def calcular_dv(cuerpo: str) -> str:
    """Dígito verificador por módulo 11 (el mismo cálculo que valida el SII)."""
    suma, factor = 0, 2
    for d in reversed(cuerpo):
        suma += int(d) * factor
        factor = 2 if factor == 7 else factor + 1
    resto = 11 - suma % 11
    return {11: "0", 10: "K"}.get(resto, str(resto))


def separar_rut(rut: str) -> tuple[str, str]:
    """'16.758.048-3' -> ('16758048', '3'); sin guion -> calcula el DV."""
    limpio = rut.replace(".", "").replace(" ", "").upper()
    if "-" not in limpio:
        return limpio.lstrip("0"), calcular_dv(limpio)
    cuerpo, dv = limpio.split("-")
    return cuerpo.lstrip("0"), dv


def obtener_clave(keyring_key: str | None, desde_stdin: bool) -> str:
    if desde_stdin:
        # La clave llega por la "tubería" (stdin): no queda en disco ni en la lista de procesos.
        return sys.stdin.readline().rstrip("\r\n")
    if os.environ.get("SII_CLAVE"):
        return os.environ["SII_CLAVE"]
    if keyring_key:
        import keyring
        clave = keyring.get_password("conta_ai_sii", keyring_key)
        if clave:
            return clave
        sys.exit("No hay clave en el Administrador de credenciales para esa llave.")
    return getpass.getpass("Clave SII (no se muestra): ")


def login(client: httpx.Client, rut: str, clave: str) -> bool:
    cuerpo, dv = separar_rut(rut)

    r = client.get(LOGIN_PAGE)
    print(f"[1] Página de login: HTTP {r.status_code}")

    datos = {
        "rut": cuerpo,
        "dv": dv,
        "referencia": REFERENCIA,
        "411": "",
        "rutcntr": rut,
        "clave": clave,
    }
    r = client.post(LOGIN_POST, data=datos,
                    headers={"Referer": LOGIN_PAGE, "Origin": "https://zeusr.sii.cl"})
    saltos = " -> ".join(str(h.url.host) for h in r.history) or "(sin redirecciones)"
    print(f"[2] Envío del formulario: HTTP {r.status_code}, final en {r.url.host}  [{saltos}]")

    nombres = sorted({c.name for c in client.cookies.jar})
    print(f"[3] Cookies recibidas (solo nombres): {', '.join(nombres) or 'ninguna'}")

    ok = any(c.name == "CSESSIONID" for c in client.cookies.jar)
    if not ok:
        # El SII muestra el motivo en la misma página (clave incorrecta, bloqueo...)
        txt = r.text.lower()
        for pista in ("clave incorrecta", "bloquead", "captcha", "intente", "error"):
            if pista in txt:
                print(f"    Pista en la respuesta: contiene '{pista}'")
                break
    return ok


def consultar_rcv(client: httpx.Client, rut: str, periodo: str) -> None:
    cuerpo, dv = separar_rut(rut)
    conv = client.cookies.get("CSESSIONID", domain=".sii.cl") or client.cookies.get("CSESSIONID") or ""
    for operacion in ("VENTA", "COMPRA"):
        payload = {
            "metaData": {"namespace": RCV_NAMESPACE, "conversationId": conv,
                         "transactionId": str(uuid.uuid4()), "page": None},
            "data": {"rutEmisor": cuerpo, "dvEmisor": dv, "ptributario": periodo,
                     "estadoContab": "REGISTRO", "operacion": operacion,
                     "busquedaInicial": True},
        }
        r = client.post(RCV_URL, json=payload, headers=HEADERS_RCV)
        if r.status_code != 200:
            print(f"[4] RCV {operacion}: HTTP {r.status_code}")
            continue
        js = r.json()
        est = js.get("respEstado") or {}
        filas = js.get("data") or []
        total = sum((f.get("rsmnMntTotal") or 0) for f in filas)
        docs = sum((f.get("rsmnTotDoc") or 0) for f in filas)
        print(f"[4] RCV {operacion} {periodo}: código {est.get('codRespuesta')} {est.get('msgeRespuesta') or ''} "
              f"- {len(filas)} tipos de documento, {docs} documentos, "
              f"total ${total:,.0f}".replace(",", "."))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rut", required=True)
    ap.add_argument("--keyring-key")
    ap.add_argument("--periodo", required=True, help="AAAAMM, ej. 202610")
    ap.add_argument("--rut-empresa", help="RUT a consultar en el RCV si es distinto del que entra")
    ap.add_argument("--clave-stdin", action="store_true", help="leer la clave desde la entrada estándar")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    clave = obtener_clave(a.keyring_key, a.clave_stdin)
    with httpx.Client(timeout=30, follow_redirects=True,
                      headers={"User-Agent": UA, "Accept-Language": "es-419,es;q=0.9"}) as client:
        if not login(client, a.rut, clave):
            sys.exit("RESULTADO: login HTTP FALLÓ (no llegó CSESSIONID).")
        print("RESULTADO: login HTTP OK, sin navegador.")
        consultar_rcv(client, a.rut_empresa or a.rut, a.periodo)


if __name__ == "__main__":
    main()
