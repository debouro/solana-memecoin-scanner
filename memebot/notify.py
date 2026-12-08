"""Envoi de messages Telegram via l'API HTTP du bot (utilisé par le collecteur pour les alertes)."""

import requests


def send_telegram_message(token: str, chat_id: int, text_html: str, buttons=None, timeout: float = 15.0, thread_id: int = None):
    """Envoie un message HTML. buttons : [[(label, url), ...]] -> clavier inline.
    thread_id : sujet (topic) du supergroup cible (message_thread_id)."""
    payload = {
        "chat_id": chat_id,
        "text": text_html,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if thread_id:
        payload["message_thread_id"] = thread_id
    if buttons:
        payload["reply_markup"] = {
            "inline_keyboard": [[{"text": label, "url": url} for label, url in row] for row in buttons]
        }
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=timeout
    )
    if r.status_code == 400:
        # 400 = HTML mal formé (champ non échappé) ou message > 4096 -> repli texte brut tronqué
        payload2 = dict(payload)
        payload2.pop("parse_mode", None)
        payload2["text"] = text_html[:4000]
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage", json=payload2, timeout=timeout
        )
    r.raise_for_status()
    return r.json()
