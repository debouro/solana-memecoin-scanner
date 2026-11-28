"""Envoi de messages Telegram via l'API HTTP du bot (utilisé par le collecteur pour les alertes)."""

import requests


def send_telegram_message(token: str, chat_id: int, text_html: str, buttons=None, timeout: float = 15.0):
    """Envoie un message HTML. buttons : [[(label, url), ...]] -> clavier inline."""
    payload = {
        "chat_id": chat_id,
        "text": text_html,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if buttons:
        payload["reply_markup"] = {
            "inline_keyboard": [[{"text": label, "url": url} for label, url in row] for row in buttons]
        }
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=timeout
    )
    r.raise_for_status()
    return r.json()
