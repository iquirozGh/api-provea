"""Crea (o renueva) la llave de acceso de un cliente de la API.

Uso (en el VPS, con las variables del entorno cargadas):
    python scripts/crear_cliente.py --env test --nombre portal
    python scripts/crear_cliente.py --env test --nombre portal --desactivar

El token se muestra UNA sola vez: guardarlo en el .env del cliente. En la BD
queda solo su HMAC; si se pierde, se genera otro (el anterior deja de servir).
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", required=True, choices=["dev", "test", "prod"])
    ap.add_argument("--nombre", required=True)
    ap.add_argument("--desactivar", action="store_true")
    a = ap.parse_args()
    os.environ["PROVEA_ENV"] = a.env

    from app.database import aplicar_migraciones, conectar
    from app.security import crear_cliente
    aplicar_migraciones()
    con = conectar()
    try:
        if a.desactivar:
            n = con.execute("UPDATE tb_cliente_api SET activo = 0 WHERE nombre = ?", (a.nombre,)).rowcount
            con.commit()
            print(f"Cliente '{a.nombre}' desactivado." if n else f"No existe el cliente '{a.nombre}'.")
            return
        token = crear_cliente(con, a.nombre)
    finally:
        con.close()
    print(f"Cliente '{a.nombre}' listo. Token (se muestra solo esta vez):\n{token}")


if __name__ == "__main__":
    main()
