"""Alertes personnalisées de seuil de marketcap (/alerte <mint> puis seuil au clavier).

Deux directions : 'up' (📈 notifie quand mcap >= seuil) et 'down' (📉 notifie quand mcap <= seuil).
Ce sont des notifications purement informatives (PAPER) : aucun ordre, aucun conseil.
"""

import re

from . import db
from .alerts import DEXSCREENER_TOKEN_URL, fmt_usd

DIRECTIONS = ("up", "down")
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


def is_due(alert, mcap_usd) -> bool:
    """'up' : mcap >= seuil (détecte aussi les sauts 11k -> 13k) ; 'down' : mcap <= seuil."""
    if mcap_usd is None:
        return False
    if alert.get("direction", "up") == "down":
        return mcap_usd <= alert["threshold_usd"]
    return mcap_usd >= alert["threshold_usd"]


def format_watch_alert(name, symbol, threshold_usd, mint, direction="up"):
    """Message de notification. 'up' : '<Nom (SYM)> est monté à <seuil> de MarketCap !' ;
    'down' : '<Nom (SYM)> a chuté à <seuil> de MarketCap !'. Dans les deux cas : 'CA : <mint>'."""
    if name and symbol:
        title = f"{name} ({symbol})"
    else:
        title = name or symbol or mint[:12]
    if direction == "down":
        headline = f"💰 <b>{title}</b> a chuté à {fmt_usd(threshold_usd)} de MarketCap !"
    else:
        headline = f"💰 <b>{title}</b> est monté à {fmt_usd(threshold_usd)} de MarketCap !"
    text = (
        f"{headline}\n"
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
    for row in db.due_watch_alerts(conn, mint):
        if not is_due(row, mcap_usd):
            continue
        coin = conn.execute("SELECT name, symbol FROM coins WHERE mint=?", (mint,)).fetchone()
        name, symbol = (coin[0], coin[1]) if coin else (None, None)
        text, buttons = format_watch_alert(name, symbol, row["threshold_usd"], mint, row.get("direction", "up"))
        send(row["chat_id"], text, buttons)
        db.mark_watch_fired(conn, row["id"], now)
        fired.append(row["id"])
    return fired
