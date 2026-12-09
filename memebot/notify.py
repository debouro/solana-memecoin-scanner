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
        # préfixe "cb:" -> bouton CALLBACK (callback_data) ; sinon bouton URL
        # (Telegram refuse les URL du type "rugtest:..." -> 400 "Wrong port number")
        payload["reply_markup"] = {
            "inline_keyboard": [
                [{"text": label, "callback_data": u[3:]} if u.startswith("cb:")
                 else {"text": label, "url": u} for label, u in row]
                for row in buttons
            ]
        }
    # Telegram refuse > 4096 caractères (400) -> on tronque PROPREMENT avant l'envoi,
    # à la limite d'une ligne, pour ne pas couper la carte en plein milieu
    if len(text_html) > 4000:
        cut = text_html.rfind("\n", 0, 3900)
        text_html = text_html[: cut if cut > 2000 else 3900] + "\n… (fiche tronquée)"
        payload["text"] = text_html
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=timeout
    )
    if r.status_code == 400:
        # 400 = HTML mal formé (champ non échappé) ou message > 4096 -> repli PROPRE :
        # on retire les balises et on unescape, tronqué à 4000 caractères
        import re as _re
        import html as _html
        # ne strippe que les VRAIES balises (</?lettre...>) : un '<' isolé dans le texte ne doit
        # pas être pris pour une balise et avaler les lignes suivantes (bug vu en live 09/12)
        plain = _html.unescape(_re.sub(r"</?[a-zA-Z][^>]*>", "", text_html))[:4000]
        payload2 = dict(payload)
        payload2.pop("parse_mode", None)
        payload2["text"] = plain
        r2 = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage", json=payload2, timeout=timeout
        )
        if r2.status_code != 200:
            raise RuntimeError(f"telegram 400 même en texte brut: {r.text[:200]} / {r2.text[:200]}")
        return r2.json()
    r.raise_for_status()
    return r.json()
