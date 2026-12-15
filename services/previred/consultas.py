"""Consultas de Previred (solo lectura). Lectores puros (`leer_*`, probados con HTML de ejemplo) + recorridos con una
sesión abierta. No guardan nada: devuelven.
"""
import html
import io
import re

from pypdf import PdfReader, PdfWriter

from services.previred.sesion import PreviredDatosEmpresa, PreviredSesionPerdida, PreviredSinEmpresa, PreviredSinPlanillas, SesionPrevired, campos
from services.sii.rut import calcular_dv, separar_rut

BARRA = "/wEmpresas/include/barra_menu_empresa.jsp"        # menú lateral (AJAX): trae web_funcionalidad y compañía


def _limpio(fragmento: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragmento or ""))).strip()


def _monto(t: str) -> int | None:
    m = re.search(r"\$\s*([\d.]+)", t or "")
    return int(m.group(1).replace(".", "")) if m else None


# ── Lectores ─────────────────────────────────────────────────────────
def leer_empresas(pagina: str) -> list[dict]:
    """Listado de empleadores: botón `empresa#RUT#DIVISION#veDNP` y la razón social en la misma fila."""
    salida = []
    for fila in re.findall(r"<tr.*?</tr>", pagina or "", re.S | re.I):
        m = re.search(r'id="empresa#(\d+)#([^#"]*)#(true|false)"', fila)
        if not m:
            continue
        celdas = [_limpio(c) for c in re.findall(r"<td.*?</td>", fila, re.S | re.I)]
        rut_txt = next((c for c in celdas if re.fullmatch(r"[\d.]+-[\dkK]", c)), None)
        razon = next((c for c in celdas if c and c != rut_txt and not re.fullmatch(r"(Ingresar|Modificar|Eliminar|\s)*", c)), None)
        salida.append({"rut": f"{m.group(1)}-{calcular_dv(m.group(1))}", "division": m.group(2).strip(), "razon_social": razon,
                       "ve_dnp": m.group(3) == "true"})
    return salida


def leer_nominas_actuales(pagina: str) -> list[dict]:
    """Nóminas del período vigente (por pagar): checkbox `web_check_nominas#ID`, nombre, tipo y total."""
    salida = []
    for fila in re.findall(r"<tr.*?</tr>", pagina or "", re.S | re.I):
        m = re.search(r'id="web_check_nominas#(\d+)"', fila)
        if not m:
            continue
        celdas = [_limpio(c) for c in re.findall(r"<td.*?</td>", fila, re.S | re.I)]
        total = re.search(rf'id="texto_total#{m.group(1)}".*?\$\s*([\d.]+)', fila, re.S)
        salida.append({"id": m.group(1), "nombre": celdas[1] if len(celdas) > 1 else None,
                       "tipo": celdas[2] if len(celdas) > 2 else None,
                       "total": int(total.group(1).replace(".", "")) if total else None})
    return salida


def leer_periodo_vigente(pagina: str) -> str | None:
    m = re.search(r'id="web_periodo"[^>]*value="(\d{6})"', pagina or "") or re.search(r'value="(\d{6})"[^>]*id="web_periodo"', pagina or "")
    return m.group(1) if m else None


def leer_opciones(fragmento: str) -> list[tuple[str, str]]:
    return [(v, _limpio(t)) for v, t in re.findall(r'<option[^>]*value="([^"]*)"[^>]*>(.*?)</option>', fragmento or "", re.S | re.I)
            if v not in ("", "-1")]


def leer_planillas(pagina: str) -> list[dict]:
    """Resultado de «Planillas pagadas»: encabezado por tipo (SEGURO SOCIAL, AFP, ISAPRE…) y una fila por planilla
    con institución, folio, total pagado e id para el PDF (`planilla_individual#folio#gravamenes#cifrado#institución`)."""
    salida, tipo = [], None
    for fila in re.findall(r"<tr.*?</tr>", pagina or "", re.S | re.I):
        m = re.search(r'id="planilla_individual#([^#"]*)#([^#"]*)#([^#"]*)#([^"]*)"', fila)
        if m:
            labels = [_limpio(x) for x in re.findall(r"<label>(.*?)</label>", fila, re.S | re.I)]
            salida.append({"tipo": tipo, "institucion": (labels[0] if labels else None) or m.group(4).strip(),
                           "folio": m.group(1).strip(), "total": _monto(_limpio(fila)),
                           "_pdf": (m.group(1).strip(), m.group(2).strip(), m.group(3).strip(), m.group(4).strip())})
            continue
        cabecera = re.search(r"<span[^>]*>\s*<strong>([^<]+)</strong>\s*</span>", fila)
        if cabecera and _monto(_limpio(fila)) is not None:
            tipo = _limpio(cabecera.group(1))
    return salida


# ── Recorridos ───────────────────────────────────────────────────────
def empresas(s: SesionPrevired) -> list[dict]:
    return leer_empresas(s.pagina)


def deudas(s: SesionPrevired) -> dict:
    """Módulo Deudas: empleadores con deudas pendientes, con pagos de deudas/regularizaciones y con DNPA."""
    salida = {}
    for clave, ruta in (("deudas", "verDeudas"), ("pagos", "verPagos"), ("dnpa", "verDNPA")):
        js = s.get_json(f"/wDeudas/rest/Deudas/ListadoEmpresas/{ruta}/")
        salida[clave] = [{"rut": f"{p.get('rutPagador')}-{p.get('dvPagador')}", "division": p.get("codDivision"),
                          "razon_social": p.get("razonSocial"), "empleados": p.get("numeroEmpleados")}
                         for p in (js.get("pagadores") or [])]
    return salida


_MES_CORTO = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "oct": 10, "nov": 11, "dic": 12}


def leer_dnpa(pagina: str) -> dict:
    """Pantalla «Regularizar Mora Presunta y/o DNPA» (módulo Deudas) AGREGADA: trabajadores distintos y, por institución y
    período, cuántos. Nunca devuelve nombres ni RUT de trabajadores (Previred no informa montos: los calcula cada
    institución)."""
    filas, ruts = {}, set()
    for m in re.finditer(r'<tr id="tr_dnpa#(\d+)".*?</tr>', pagina, re.S):
        celdas = {k: _limpio(v) for k, v in re.findall(r'<td id="col_([a-f])#\d+"[^>]*>(.*?)</td>', m.group(0), re.S)}
        inst, per = celdas.get("d") or "", (celdas.get("e") or "").lower()
        mm = re.match(r"([a-záéíóú]{3})\w*\s+(\d{4})", per)
        periodo = f"{mm.group(2)}{_MES_CORTO.get(mm.group(1)[:3], 0):02d}" if mm else per
        ruts.add(celdas.get("b"))
        filas[(inst, periodo)] = filas.get((inst, periodo), 0) + 1
    act = re.search(r"actualizada al:?\s*(?:</?\w+[^>]*>\s*)*(\d{2}/\d{2}/\d{4})", pagina)
    return {"trabajadores": len(ruts - {None}), "actualizado": act.group(1) if act else None,
            "detalle": [{"institucion": i, "periodo": p, "trabajadores": n} for (i, p), n in sorted(filas.items(), key=lambda x: (x[0][1], x[0][0]))]}


def dnpa_detalle(s: SesionPrevired, rut: str, division: str | None) -> dict | None:
    """Abre la DNPA de UNA empresa (botón «Ingresar» del listado DNPA del módulo Deudas) y la entrega agregada.
    None si la empresa no está en el listado DNPA."""
    cuerpo = separar_rut(rut)[0]
    lista = s.get_json("/wDeudas/rest/Deudas/ListadoEmpresas/verDNPA/").get("pagadores") or []
    listado = s.pagina
    for i, p in enumerate(lista, 1):
        if str(p.get("rutPagador")) != cuerpo:
            continue
        r = s.post_json("/wDeudas/rest/Deudas/ListadoEmpresas/seleccionEmpresa/",
                        {"tipo": "dnpa", "idPagador": i, "rutPagador": cuerpo, "codDivision": p.get("codDivision") or division or "00"})
        if (r or {}).get("programa") != "prgrmpdnpa":                   # solo la pantalla de consulta conocida
            raise PreviredSesionPerdida(f"Previred no abrió la DNPA de la empresa {cuerpo} ({(r or {}).get('programa')!r}).")
        return leer_dnpa(s.paso("prgrmpdnpa", listado))
    return None


REINGRESOS = 2                          # por recorrido (el freno permite 4 ingresos por minuto)
ACTUALIZAR_DATOS = re.compile(r"Actualizaci(?:&oacute;|ó|o)n Datos de Empresa", re.I)


def _en_empresa(pagina: str, rut: str) -> bool:
    """Las pantallas de una empresa llevan su RUT (cuerpo) en `web_rut_pagador`. Previred a veces devuelve otra página
    sin avisar (p. ej. el listado): sin esta marca se leería como «sin nóminas»."""
    return (campos(pagina).get("web_rut_pagador") or "").strip() == rut


def _entrar(s: SesionPrevired, listado: str, rut: str, division: str) -> str:
    """Abre las nóminas de la empresa; si Previred devuelve otra página, vuelve al listado y reintenta una vez.
    Devuelve el listado vigente (por si se recargó)."""
    for intento in range(2):
        if intento:
            listado = s.paso("prglistadoempresas")
        s.paso("prgseleccionmodalidad", listado, web_rut_pagador=rut, web_cod_division=division)
        if ACTUALIZAR_DATOS.search(s.pagina):
            raise PreviredDatosEmpresa("Previred pide actualizar los datos de la empresa antes de mostrar sus nóminas "
                                       "(hacerlo en previred.com).")
        s.paso("prglistadonominasremuneraciones")
        if _en_empresa(s.pagina, rut):
            return listado
    raise PreviredSesionPerdida(f"Previred no abrió las nóminas de la empresa {rut} (devolvió otra página).")


def _abrir_pagadas(s: SesionPrevired, periodo: str, rut: str) -> dict:
    """Desde la pantalla de nóminas: abre «Planillas pagadas» y trae los campos del menú lateral (sin ellos Previred
    devuelve la lista de nóminas vacía). Devuelve la base para las búsquedas por período."""
    vigente = leer_periodo_vigente(s.pagina) or periodo
    pp = s.paso("prgconsultaplanillaspagadas", periodo_busqueda=vigente, web_tipo_institucion="")
    if not _en_empresa(pp, rut):
        raise PreviredSesionPerdida(f"Previred no abrió las planillas pagadas de la empresa {rut} (devolvió otra página).")
    return campos(pp) | campos(s.fragmento(BARRA, campos(pp)))


def _nominas_pagadas(s: SesionPrevired, base: dict, periodo: str) -> list[dict]:
    """Cada nómina pagada del período con sus planillas (búsquedas AJAX sobre la pantalla ya abierta)."""
    nominas = []
    for id_nomina, nombre in leer_opciones(s.ajax("prgnominaspagadasperiodorem", base, periodo_busqueda=periodo)):
        r = s.ajax("prgconsultaplanillaspagadas", base, web_primera_vez="true", web_mes=periodo[4:], web_year=periodo[:4],
                   web_tipo_institucion="", web_institucion="", web_tipo_busqueda="0", web_id_nomina=id_nomina,
                   periodo_busqueda=periodo)
        planillas = leer_planillas(r)
        nominas.append({"id": id_nomina, "nombre": nombre, "planillas": planillas, "_base": campos(r),
                        "total": sum(p["total"] or 0 for p in planillas)})
    return nominas


def _pagadas(s: SesionPrevired, periodo: str, rut: str) -> tuple[dict, list[dict]]:
    base = _abrir_pagadas(s, periodo, rut)
    return base, _nominas_pagadas(s, base, periodo)


def _sin_internos(nominas: list[dict]) -> list[dict]:
    return [{k: v for k, v in n.items() if k != "_base"} | {"planillas": [{k: v for k, v in p.items() if k != "_pdf"}
                                                                          for p in n["planillas"]]} for n in nominas]


def remuneraciones(s: SesionPrevired, periodo: str, ruts: list[str] | None = None) -> dict:
    """Por empresa: nóminas por pagar del período vigente y planillas pagadas de `periodo`. Una sola sesión."""
    listado = s.pagina
    lista = leer_empresas(listado)
    if ruts:
        pedidos = {separar_rut(r)[0] for r in ruts}
        lista = [e for e in lista if e["rut"].split("-")[0] in pedidos]
    salida, reingresos = [], 0
    for e in lista:
        rut = e["rut"].split("-")[0]
        while True:
            fila = dict(e)
            try:
                listado = _entrar(s, listado, rut, e["division"])
                fila["periodo_vigente"] = leer_periodo_vigente(s.pagina)
                fila["por_pagar"] = leer_nominas_actuales(s.pagina)
                _, nominas = _pagadas(s, periodo, rut)
                fila["pagadas"] = _sin_internos(nominas)
                fila["total_pagado"] = sum(n["total"] for n in nominas)
            except PreviredSesionPerdida as exc:
                if reingresos < REINGRESOS:                       # sesión trabada o cortada: entrar de nuevo y repetir
                    reingresos += 1
                    try:
                        s.reabrir()
                        listado = s.pagina
                        continue
                    except Exception as exc2:  # noqa: BLE001
                        fila["error"] = f"{type(exc2).__name__}: {str(exc2)[:200]}"
                        salida.append(fila)
                        return {"periodo": periodo, "empresas": salida, "reingresos": reingresos}
                fila["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            except Exception as exc:  # noqa: BLE001  (una empresa con problemas no corta las demás)
                fila["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            break
        salida.append(fila)
        try:
            listado = s.paso("prglistadoempresas")
        except Exception:  # noqa: BLE001  (sin listado no se puede seguir: se entrega lo leído)
            break
    return {"periodo": periodo, "empresas": salida, "reingresos": reingresos}


def historial(s: SesionPrevired, rut: str, periodos: list[str]) -> dict:
    """UNA empresa, varios períodos en un solo ingreso (diagnóstico): nóminas por pagar del período vigente y, por cada
    período pedido, lo pagado por institución. Si la sesión se traba se reingresa y se sigue desde el período en que iba.
    Solo devuelve la empresa pedida (aunque el usuario de Previred tenga otras)."""
    cuerpo = separar_rut(rut)[0]
    e = next((x for x in leer_empresas(s.pagina) if x["rut"].split("-")[0] == cuerpo), None)
    if not e:
        raise PreviredSinEmpresa("La empresa no está entre los empleadores de este usuario de Previred.")
    fila = dict(e)
    meses, pendientes, reingresos = [], sorted(set(periodos), reverse=True), 0
    listado = s.pagina
    while True:
        try:
            listado = _entrar(s, listado, cuerpo, e["division"])
            if "periodo_vigente" not in fila:
                fila["periodo_vigente"] = leer_periodo_vigente(s.pagina)
                fila["por_pagar"] = leer_nominas_actuales(s.pagina)
            base = _abrir_pagadas(s, pendientes[0] if pendientes else fila["periodo_vigente"] or "", cuerpo)
            while pendientes:
                nominas = _sin_internos(_nominas_pagadas(s, base, pendientes[0]))
                planillas = [p for n in nominas for p in n["planillas"]]
                meses.append({"periodo": pendientes[0], "total_pagado": sum(p["total"] or 0 for p in planillas),
                              "nominas": len(nominas), "planillas": planillas})
                pendientes.pop(0)
            break
        except PreviredSesionPerdida as exc:
            if reingresos >= REINGRESOS:
                fila["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                break
            reingresos += 1
            s.reabrir()
            listado = s.pagina
    fila["meses"] = sorted(meses, key=lambda m: m["periodo"])
    fila["sin_leer"] = sorted(pendientes)
    fila["reingresos"] = reingresos
    return fila


def planillas_pdf(s: SesionPrevired, rut: str, division: str, periodo: str, folios: list[str] | None = None) -> tuple[bytes, list[dict]]:
    """PDF oficial de las planillas pagadas del período (todas o las de `folios`), unidas en un solo archivo."""
    cuerpo = separar_rut(rut)[0]
    e = next((x for x in leer_empresas(s.pagina) if x["rut"].split("-")[0] == cuerpo and (not division or x["division"] == division)), None)
    if not e:
        raise PreviredSinEmpresa("La empresa no está entre los empleadores de este usuario de Previred.")
    _entrar(s, s.pagina, cuerpo, e["division"])
    _, nominas = _pagadas(s, periodo, cuerpo)
    salida, incluidas = PdfWriter(), []
    for n in nominas:
        for p in n["planillas"]:
            if folios and p["folio"] not in folios:
                continue
            folio, grav, cifrado, institucion = p["_pdf"]
            base = n["_base"] | {"web_glosa_institucion": institucion, "web_folios_gravamenes_impresion": f"{folio},{grav}"}
            extra = "&pdf_conGravamenes=1" if grav == "1" else ""
            contenido = s.pdf(f"&pdf_tipoPdf=PLANILLA_NORMAL&pdf_folio={cifrado}&pdf_pdfValido=1&pdf_modo=0{extra}", base)
            if not contenido:
                continue
            for pagina in PdfReader(io.BytesIO(contenido)).pages:
                salida.add_page(pagina)
            incluidas.append({"tipo": p["tipo"], "institucion": p["institucion"], "folio": folio, "total": p["total"]})
    if not incluidas:
        raise PreviredSinPlanillas(f"Previred no tiene planillas pagadas de {periodo[4:]}-{periodo[:4]} para esta empresa.")
    buf = io.BytesIO()
    salida.write(buf)
    return buf.getvalue(), incluidas
