"""RUT chileno: separar, calcular y validar el dígito verificador (módulo 11)."""


def calcular_dv(cuerpo: str) -> str:
    suma, factor = 0, 2
    for d in reversed(cuerpo):
        suma += int(d) * factor
        factor = 2 if factor == 7 else factor + 1
    resto = 11 - suma % 11
    return {11: "0", 10: "K"}.get(resto, str(resto))


def separar_rut(rut: str) -> tuple[str, str]:
    """'16.458.204-3' -> ('16458204', '3'). Sin guion calcula el DV.
    ValueError si el formato o el DV no son válidos."""
    limpio = (rut or "").replace(".", "").replace(" ", "").upper()
    if "-" in limpio:
        cuerpo, dv = limpio.split("-", 1)
    else:
        cuerpo, dv = limpio, ""
    cuerpo = cuerpo.lstrip("0")
    if not cuerpo.isdigit():
        raise ValueError("RUT inválido")
    if not dv:
        dv = calcular_dv(cuerpo)
    if dv != calcular_dv(cuerpo):
        raise ValueError("Dígito verificador incorrecto")
    return cuerpo, dv
