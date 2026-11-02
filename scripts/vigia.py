#!/usr/bin/env python
"""Vigía de api.provea.cl: revisa el SII (sin claves) y el tráfico real, y avisa por
Telegram al fallar y al recuperarse. En el VPS lo corre un timer de systemd.

Uso:  python scripts/vigia.py            (revisa y avisa)
      python scripts/vigia.py --prueba   (solo manda un aviso de prueba)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> int:
    from services import avisos
    if "--prueba" in sys.argv:
        ok = avisos.enviar("🔔 api.provea.cl — aviso de prueba del vigía. Si lo ves, Telegram quedó listo.")
        print("Aviso enviado." if ok else "No se pudo enviar (revisar TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID).")
        return 0 if ok else 1

    from app.database import conectar
    from services import vigia
    con = conectar()
    try:
        r = vigia.procesar(con, vigia.sondas_sii() + vigia.trafico(con), avisos.enviar)
    finally:
        con.close()
    print(f"[vigia] {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
