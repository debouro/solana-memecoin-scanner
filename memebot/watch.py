"""Alertes personnalisées de seuil de marketcap (/alerte <mint> puis seuil au clavier).

Ce sont des notifications purement informatives (PAPER) : aucun ordre, aucun conseil.
"""

import re

from . import db
from .alerts import DEXSCREENER_TOKEN_URL, fmt_usd

_THRESHOLD_RE = re.compile(r"(\d+(?:[.,]\d+)?)(k|m)?$")


def parse_threshold(text):
    """'25000', '25k', '25K $', '1.5m' -> float ; None si invalide."""
    if not text:
        return None
    t = text.strip().lower().replace(" ", "").replace("$", "").replace("usd", "")
    m = _THRESHOLD_RE.fullmatch(t)
    if not m:
        return None
    value = float(m.group(1).replace(",", "."))
    mult = m.group(2)
    if mult == "k":
        value *= 1_000.0
    elif mult == "m":
        value *= 1_000_000.0
    return value if value > 0 else None


def format_watch_alert(name, symbol, threshold_usd, mint):
    """Message de notification : '<nom> a atteint <seuil> de MarketCap !' + 'CA : <mint>'."""
    title = " ".join(p for p in [name, symbol] if p) or mint[:12]
    text = (
        f"💰 <b>{title}</b> a atteint {fmt_usd(threshold_usd)} de MarketCap !\n"
        f"CA : <code>{mint}</code>\n"
        "\n"
        "Notification PAPER — pas un conseil financier."
    )
    buttons = [[("📈 Chart", DEXSCREENER_TOKEN_URL.format(mint=mint))]]
    return text, buttons


def fire_due(conn, mint, mcap_usd, now, send):
    """Déclenche les alertes dues pour ce mint. send(chat_id, texte_html, boutons).

    Retourne la liste des id d'alertes déclenchées (chaque alerte ne part qu'une fois).
    """
    fired = []
    if mcap_usd is None:
        return fired
    for row in db.due_watch_alerts(conn, mint, mcap_usd):
        coin = conn.execute("SELECT name, symbol FROM coins WHERE mint=?", (mint,)).fetchone()
        name, symbol = (coin[0], coin[1]) if coin else (None, None)
        text, buttons = format_watch_alert(name, symbol, row["threshold_usd"], mint)
        send(row["chat_id"], text, buttons)
        db.mark_watch_fired(conn, row["id"], now)
        fired.append(row["id"])
    return fired
