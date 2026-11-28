"""Alertes PAPER formatées pour Telegram (aucun ordre n'est jamais passé)."""

import html
import time

DEXSCREENER_TOKEN_URL = "https://dexscreener.com/solana/{mint}"


def fmt_usd(v):
    """15200 -> '15.2K $', 950 -> '950 $', None -> '—'."""
    if v is None:
        return "—"
    if v >= 1000:
        return f"{v / 1000:.1f}K $"
    return f"{v:.0f} $"


def fmt_age(seconds):
    """190 -> '3m', 45 -> '45s', 3600 -> '1h', None -> '—'."""
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def fmt_x(v):
    """1.04 -> '1.0x', None -> '—'."""
    if v is None:
        return "—"
    return f"{v:.1f}x"


def alert_badge(status: str) -> str:
    """Badge de sécurité : 'non validé' tant que le verdict n'est pas confirmé."""
    return "PAPER - non validé" if status != "confirmé" else "PAPER"


def format_alert(mint: str, info: dict, *, status: str):
    """Construit le message d'alerte au format Telegram HTML.

    Retourne (texte_html, boutons) où boutons = [[(label, url), ...]].
    info : name, symbol, created_at, age_s, mcap_usd, entry_x, trigger,
           t0_offset_s, volume_usd, signal, profile.
    """
    title = " ".join(p for p in [info.get("name"), info.get("symbol")] if p) or mint[:12]
    when = time.strftime("%d/%m à %H:%M", time.gmtime(info.get("now") or time.time()))
    created = info.get("created_at")
    created_str = time.strftime("%H:%M:%S", time.gmtime(created)) if created else "—"
    t0 = info.get("t0_offset_s")
    lines = [
        f"<b>{html.escape(str(title))}</b> · {when}",
        f"🚨 <b>Banger Alert</b> 🚨 · <b>{html.escape(alert_badge(status))}</b>",
        f"⚡ <b>{html.escape(str(info.get('signal') or 'RALLY'))}</b> · {html.escape(str(info.get('profile') or 'Rally'))}",
        f"├ Age: {fmt_age(info.get('age_s'))} (créé à {created_str})",
        f"└ Bot @ {fmt_usd(info.get('mcap_usd'))} [{fmt_x(info.get('entry_x'))}]"
        + (f" ({t0}s)" if t0 is not None else ""),
        "",
        f"<code>{html.escape(mint)}</code>",
        "",
        f"Marketcap = {fmt_usd(info.get('mcap_usd'))} (relevé {html.escape(str(info.get('trigger') or ''))})",
        f"Volume = {fmt_usd(info.get('volume_usd'))} (depuis création)",
        "",
        "Ce message n'est pas un conseil financier.",
    ]
    text = "\n".join(lines)
    buttons = [[("📈 Chart", DEXSCREENER_TOKEN_URL.format(mint=mint))]]
    return text, buttons


def build_alert(mint: str, signal_details: dict, *, verdict, allow_unvalidated: bool):
    """Retourne le message d'alerte, ou None si les alertes sont verrouillées.

    Tant que le verdict n'est pas « confirmé », aucune alerte n'est envoyée ;
    si allow_unvalidated est vrai, le message porte la mention « NON VALIDÉ ».
    """
    if verdict != "confirmé":
        if not allow_unvalidated:
            return None
        prefix = "⚠️ NON VALIDÉ (aucun signal confirmé à ce jour) — "
    else:
        prefix = ""
    lines = [f"{prefix}Alerte PAPER (aucun ordre passé) : {mint}"]
    for key in sorted(signal_details):
        value = signal_details[key]
        if value is not None:
            lines.append(f"- {key}: {value}")
    lines.append("Ce message n'est pas un conseil financier.")
    return "\n".join(lines)
