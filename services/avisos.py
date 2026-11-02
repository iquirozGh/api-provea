"""Avisos al dueño por Telegram (bot propio).

Configuración (en /etc/provea/api*.env): TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID.
Sin ellas, los avisos solo se imprimen (el vigía igual registra el estado).
Los avisos nunca llevan RUT, claves ni datos tributarios: solo qué falló.
"""
import os

import httpx

_URL = "https://api.telegram.org/bot{token}/sendMessage"


def configurado() -> bool:
    return bool(os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"))


def enviar(texto: str) -> bool:
    """True si Telegram lo aceptó. Nunca lanza: un aviso fallido no debe botar al vigía."""
    if not configurado():
        print(f"[aviso sin Telegram] {texto}")
        return False
    try:
        r = httpx.post(_URL.format(token=os.environ["TELEGRAM_BOT_TOKEN"]), timeout=15,
                       json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": texto,
                             "disable_web_page_preview": True})
        return r.status_code == 200 and r.json().get("ok") is True
    except (httpx.HTTPError, ValueError) as exc:
        print(f"[aviso] Telegram no respondió: {type(exc).__name__}")
        return False
