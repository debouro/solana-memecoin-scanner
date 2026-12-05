"""Fiche détaillée d'un coin (/fiche <mint>) — lecture seule, style des alertes.

Règle : une donnée absente s'affiche « — », jamais zéro.
"""

import html
import json
import time

from .alerts import DEXSCREENER_TOKEN_URL, fmt_age, fmt_pct, fmt_usd

PUMPFUN_TOKEN_URL = "https://pump.fun/coin/{mint}"


def coin_stats(conn, mint: str) -> dict:
    one = lambda sql: conn.execute(sql, (mint,)).fetchone()[0]
    return {
        "trades": one("SELECT COUNT(*) FROM trades WHERE mint=?"),
        "bundles": one("SELECT COUNT(*) FROM trades WHERE mint=? AND is_bundle=1"),
        "snapshots": one("SELECT COUNT(*) FROM snapshots WHERE mint=?"),
        "gaps": one("SELECT COUNT(*) FROM gaps WHERE mint=?"),
        "signals": one("SELECT COUNT(DISTINCT name) FROM signals WHERE mint=?"),
        "watch_alerts": conn.execute(
            "SELECT id, threshold_usd, direction, fired_at, active FROM watch_alerts "
            "WHERE mint=? ORDER BY id",
            (mint,),
        ).fetchall(),
        "label": conn.execute(
            "SELECT label, pnl_pct FROM labels WHERE mint=?", (mint,)
        ).fetchone(),
    }


def _fmt_ts(ts):
    return time.strftime("%d/%m à %H:%M", time.gmtime(ts)) if ts else "—"


def build_fiche(conn, mint: str, *, mcap_now=None, mcap_source=None, now=None):
    """Retourne (texte_html, boutons) pour /fiche <mint>. mcap_now/mcap_source : lecture live."""
    now = now if now is not None else time.time()
    coin = conn.execute(
        "SELECT name, symbol, creator, created_at, curve_type, status, migrated_at, social_json "
        "FROM coins WHERE mint=?",
        (mint,),
    ).fetchone()
    stats = coin_stats(conn, mint)
    snap = conn.execute(
        "SELECT trigger, ts, mcap_usd, price_usd, holders, top10_weight, creator_share, curve_progress "
        "FROM snapshots WHERE mint=? ORDER BY ts DESC LIMIT 1",
        (mint,),
    ).fetchone()

    if coin:
        name, symbol, creator, created_at, curve_type, status, migrated_at, social_json = coin
        title = " ".join(p for p in [name, f"({symbol})" if symbol else None] if p) or mint[:12]
    else:
        name = symbol = creator = created_at = curve_type = status = migrated_at = social_json = None
        title = mint[:12]

    status_txt = {"active": "actif 🟢", "migrated": f"migré 🚀 le {_fmt_ts(migrated_at)}"}.get(status, status or "—")
    curve_txt = {"standard": "standard ✅ (prouvée)", "mayhem": "mayhem ⚠️ (mcap non fiable)",
                 "unknown": "inconnue ⚠️ (mcap non fiable)"}.get(curve_type, "non lue —")
    social = "—"
    if social_json:
        try:
            uri = (json.loads(social_json) or {}).get("uri")
            social = html.escape(str(uri)) if uri else "—"
        except (ValueError, TypeError):
            social = "—"
    mcap_src_txt = {"courbe standard": "courbe standard prouvée", "dexscreener": "DexScreener"}.get(mcap_source, "inconnue")

    lines = [
        f"📋 <b>Fiche</b> · <b>{html.escape(str(title))}</b> · {_fmt_ts(now)}",
        f"<code>{html.escape(mint)}</code>",
        "" if coin else "(coin pas encore suivi par le collecteur — seule la lecture live est affichée)",
        f"├ Statut : {status_txt}",
        f"├ Type de courbe : {curve_txt}",
        f"├ Créé le : {_fmt_ts(created_at)}"
        + (f" (âge : {fmt_age(now - created_at)})" if created_at else ""),
        f"└ Créateur : <code>{html.escape(str(creator)[:16] + '…') if creator else '—'}</code>",
        "",
        f"💰 Marketcap actuel : {fmt_usd(mcap_now)} (source : {mcap_src_txt})",
        "",
        "📸 Dernier instantané"
        + (f" ({html.escape(str(snap[0]))} · {_fmt_ts(snap[1])}, il y a {fmt_age(now - snap[1])})" if snap else " : —"),
    ]
    if snap:
        lines += [
            f"├ Marketcap : {fmt_usd(snap[2])}",
            f"├ Prix : {fmt_usd(snap[3])} / token",
            f"├ Holders : {snap[4] if snap[4] is not None else '—'}"
            f" · Top 10 : {fmt_pct(snap[5] * 100) if snap[5] is not None else '—'}"
            f" · Dev : {fmt_pct(snap[6] * 100) if snap[6] is not None else '—'}",
            f"└ Progression courbe : {fmt_pct(snap[7] * 100) if snap[7] is not None else '—'}",
        ]
    lines += [
        "",
        "📊 Collecte :",
        f"├ Trades lus : {stats['trades']} (dont bundles : {stats['bundles']})",
        f"├ Instantanés : {stats['snapshots']} · trous notés : {stats['gaps']}",
        f"├ Signaux calculés : {stats['signals']}",
        "└ Étiquette : "
        + (f"{html.escape(str(stats['label'][0]))} ({fmt_pct(stats['label'][1])})" if stats["label"] and stats["label"][1] is not None
           else (html.escape(str(stats['label'][0])) if stats["label"] else "aucune (pas encore d'analyse)")),
        "",
        "🔔 Alertes de seuil :",
    ]
    if stats["watch_alerts"]:
        for i, (aid, threshold, direction, fired_at, active) in enumerate(stats["watch_alerts"]):
            arrow = "📈" if direction == "up" else "📉"
            state = "déclenchée ✅" if fired_at else ("en attente ⏳" if active else "inactive")
            branch = "└" if i == len(stats["watch_alerts"]) - 1 else "├"
            lines.append(f"{branch} #{aid} {arrow} {fmt_usd(threshold)} · {state}")
    else:
        lines.append("└ aucune")
    lines += [
        "",
        f"🌐 Social : {social}",
        "",
        "Consultation seule (mode PAPER) — pas un conseil financier.",
    ]
    text = "\n".join(lines)
    buttons = [
        [("📈 Chart", DEXSCREENER_TOKEN_URL.format(mint=mint)), ("🐸 pump.fun", PUMPFUN_TOKEN_URL.format(mint=mint))],
    ]
    return text, buttons
