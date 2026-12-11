"""Guarda (o borra) la clave Previred en el Administrador de credenciales de Windows, para la exploración.

    venv\\Scripts\\python.exe lab\\guardar_clave_previred.py 16758048-3            # la pide oculta y la guarda
    venv\\Scripts\\python.exe lab\\guardar_clave_previred.py 16758048-3 --borrar   # la quita al terminar

Queda como servicio «provea_previred», usuario = RUT. Los scripts de lab la leen con keyring y solo la envían a
www.previred.com; nunca la imprimen ni la escriben en archivos.
"""
import argparse
import getpass
import re

import keyring

SERVICIO = "provea_previred"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("rut")
    ap.add_argument("--borrar", action="store_true")
    a = ap.parse_args()
    rut = re.sub(r"[^0-9kK]", "", a.rut).upper()
    if a.borrar:
        try:
            keyring.delete_password(SERVICIO, rut)
            print("Clave borrada.")
        except keyring.errors.PasswordDeleteError:
            print("No había clave guardada.")
        return
    clave = getpass.getpass("Clave Previred (no se muestra): ")
    if not clave or clave != getpass.getpass("Repítela: "):
        print("No coinciden o está vacía: no se guardó nada.")
        return
    keyring.set_password(SERVICIO, rut, clave)
    print(f"Guardada en Windows como «{SERVICIO}» / {rut}.")


if __name__ == "__main__":
    main()
