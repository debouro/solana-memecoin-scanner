"""Alertes PAPER formatées pour Telegram (aucun ordre n'est jamais passé).

Règle : une donnée absente s'affiche « — », jamais zéro.
"""

import html
import time

from . import __version__

DEXSCREENER_TOKEN_URL = "https://dexscreener.com/solana/{mint}"

PROFILE_A_ZONE_MIN_USD = 12000.0
PROFILE_A_ZONE_MAX_USD = 20000.0
PROFILE_A_MIN_HOLDERS = 100
PROFILE_A_MAX_DEV_PCT = 10.0
DEV_SOLD_MAX_PCT = 50.0  # affichage Profil A : le dev a vendu > 50 % de son achat initial -> ❌
TOP10_RULE_PCT = 25.0
FEES_RULE_MIN_SOL = 2.0    # fees payées à 12k$ < 2 SOL -> suspect (meme seuil que rug.py)
DUST_RULE_MAX_PCT = 50.0   # >= 50 % de wallets poussière -> suspect (meme seuil que rug.py)
FRESH_RULE_MAX_PCT = 15.0  # >= 15 % de fresh wallets -> suspect (seuil perso, mode hybrid)


def fmt_usd(v):
    """15200 -> '15.2K $', 950 -> '950 $', None -> '—'."""
    if v is None:
        return "—"
    if v >= 1000:
        return f"{v / 1000:.1f}K $"
    return f"{v:.0f} $"


def fmt_pct(v):
    if v is None:
        return "—"
    return f"{v:.2f} %".replace(".", ",")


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


def fmt_sol(v):
    """12.345 -> '12.35 SOL', None -> '—'."""
    if v is None:
        return "—"
    return f"{v:.2f} SOL"


def alert_badge(status: str) -> str:
    """Badge de sécurité : 'non validé' tant que le verdict n'est pas confirmé."""
    return "PAPER - non validé" if status != "confirmé" else "PAPER"


def profile_checks(info: dict):
    """Les 6 contrôles du profil A. ok = True/False, ou None si la donnée est INCONNUE.
    Affichage 3 états : ✅ ok, ❌ ko, — inconnu (jamais compté comme ok)."""
    def tri(cond):
        return None if cond is None else bool(cond)
    zone = info.get("zone_mcap_usd")
    vel = info.get("velocity_usd_min")
    dev = info.get("creator_share_pct")
    bundles = info.get("bundles_count")
    holders_n = info.get("holders")
    mcap = info.get("mcap_usd")
    dev_sold = info.get("dev_sold_pct")
    checks = [
        {"label": "Zone", "ok": tri(zone is not None and PROFILE_A_ZONE_MIN_USD <= zone <= PROFILE_A_ZONE_MAX_USD) if zone is not None else None,
         "detail": fmt_usd(zone)},
        {"label": "Montée", "ok": tri(vel > 0) if vel is not None else None,
         "detail": (fmt_usd(vel) + "/min") if vel is not None else "—"},
        {"label": "Dev",
         # seuil configurable via .env (DEV_SOLD_MAX_PCT), défaut = constante module
         "ok": (tri(dev_sold <= (info.get("dev_sold_max_pct") or DEV_SOLD_MAX_PCT) / 100)
                if dev_sold is not None
                else (tri(dev < PROFILE_A_MAX_DEV_PCT) if dev is not None else None)),
         "detail": ((f"a vendu {dev_sold * 100:.0f} % de l'achat initial" if dev_sold > 0
                     else "n'a rien vendu de l'achat initial") if dev_sold is not None
                    else fmt_pct(dev))},
        {"label": "Bundles", "ok": tri(bundles == 0) if bundles is not None else None,
         "detail": str(bundles) if bundles is not None else "—"},
        {"label": "Holders", "ok": tri(holders_n >= PROFILE_A_MIN_HOLDERS) if holders_n is not None else None,
         "detail": str(holders_n) if holders_n is not None else "—"},
        {"label": "Zone décision", "ok": tri(mcap >= PROFILE_A_ZONE_MIN_USD) if mcap is not None else None,
         "detail": fmt_usd(mcap)},
    ]
    return checks


def format_alert(mint: str, info: dict, *, status: str):
    """Construit le message d'alerte au format Telegram HTML.

    Retourne (texte_html, boutons) où boutons = [[(label, url), ...]].
    """
    title = " ".join(p for p in [info.get("name"), info.get("symbol")] if p) or mint[:12]
    when = time.strftime("%d/%m à %H:%M", time.gmtime(info.get("now") or time.time()))
    created = info.get("created_at")
    created_str = time.strftime("%H:%M:%S", time.gmtime(created)) if created else "—"
    t0 = info.get("t0_offset_s")
    badge = alert_badge(status)
    checks = profile_checks(info)
    score = sum(1 for c in checks if c["ok"] is True)
    n_unknown = sum(1 for c in checks if c["ok"] is None)
    top10 = info.get("top10_pct")
    # 3 états comme le Profil A : inconnu (None) -> "—", JAMAIS ✅ (un ✅ sur donnée inconnue mentirait)
    top10_mark = ("🚫" if top10 >= TOP10_RULE_PCT else "✅") if top10 is not None else "—"
    top10_detail = (f"{fmt_pct(top10)} (seuil &lt; {TOP10_RULE_PCT:.0f} %, hors règle)"
                    if top10 is not None and top10 >= TOP10_RULE_PCT
                    else (fmt_pct(top10) if top10 is not None else "—"))
    fees = info.get("fees_paid_sol")
    fees_mark = "—" if fees is None else ("✅" if fees >= FEES_RULE_MIN_SOL else "❌")
    fees_detail = fmt_sol(fees)
    if fees is not None and fees < FEES_RULE_MIN_SOL:
        fees_detail += f" (rug si &lt; {FEES_RULE_MIN_SOL:.0f} SOL)"
    dust = info.get("dust_wallet_pct")
    dust_mark = "—" if dust is None else ("❌" if dust >= DUST_RULE_MAX_PCT else "✅")
    dust_detail = fmt_pct(dust)
    if dust is not None and dust >= DUST_RULE_MAX_PCT:
        dust_detail += f" (rug si ≥ {DUST_RULE_MAX_PCT:.0f} %)"
    fresh = info.get("fresh_holdings_pct")
    fresh_mark = "—" if fresh is None else ("❌" if fresh >= FRESH_RULE_MAX_PCT else "✅")
    fresh_detail = fmt_pct(fresh)
    if fresh is not None and fresh >= FRESH_RULE_MAX_PCT:
        fresh_detail += f" (rug si ≥ {FRESH_RULE_MAX_PCT:.0f} %)"
    decision_time = ""
    if t0 is not None and created is not None:
        decision_time = time.strftime("%H:%M:%S", time.gmtime(created + t0))

    def auth_mark(v):
        # True = révoquée (✅), False = active (❌), None = inconnu (—)
        return "—" if v is None else ("✅" if v else "❌")
    mint_mark = auth_mark(info.get("mint_auth_revoked"))
    freeze_mark = auth_mark(info.get("freeze_auth_revoked"))
    rc_score = info.get("rugcheck_score")
    if rc_score is None:
        rc_mark, rc_detail = "—", "—"
    else:
        rc_mark = "✅" if rc_score < 30 else ("⚠️" if rc_score < 60 else "❌")
        rc_detail = f"score {rc_score:g}"
        try:
            import json as _json
            risks = _json.loads(info.get("rugcheck_risks") or "[]")
        except Exception:
            risks = []
        if risks:
            # chaque risque peut être un dict -> on prend son name, ET on échappe (sinon 400 Telegram)
            parts = []
            for rk in risks[:2]:
                if isinstance(rk, dict):
                    parts.append(html.escape(str(rk.get("name", "?"))))
                else:
                    parts.append(html.escape(str(rk)))
            rc_detail += " · " + "; ".join(parts)

    lines = [
        f"<b>{html.escape(str(title))}</b> · {when}",
        f"🚨 <b>Banger Alert</b> 🚨 · <b>{html.escape(badge)}</b>",
        f"⚡ <b>{html.escape(str(info.get('signal') or 'RALLY'))}</b> · {html.escape(str(info.get('profile') or 'Rally'))}",
        f"├ Age: {fmt_age(info.get('age_s'))} (créé à {created_str})",
        f"└ Bot @ {fmt_usd(info.get('mcap_usd'))} [{fmt_x(info.get('entry_x'))}]"
        + (f" ({fmt_age(t0)})" if t0 is not None else ""),
        "",
        f"<code>{html.escape(mint)}</code>",
        "",
        f"Marketcap = {fmt_usd(info.get('mcap_usd'))} (relevé {html.escape(str(info.get('trigger') or ''))}"
        + (f", t0 + {t0} s)" if t0 is not None else ")"),
        f"Volume = {fmt_usd(info.get('volume_usd'))} (depuis création)",
        f"Holders = {info['holders'] if info.get('holders') is not None else '—'}",
        "",
        (f"{'✅' if score == len(checks) else '⚠️'} Profil A {score}/{len(checks)}"
         + (f" ({n_unknown} inconnu{'s' if n_unknown > 1 else ''})" if n_unknown else "")
         + (' ✅' if score == len(checks) else '')).rstrip(),
        *[
            (f"{'└' if i == len(checks) - 1 else '├'} {c['label']} "
             + ('✅' if c['ok'] is True else ('❌' if c['ok'] is False else '—'))
             + f" {c['detail']}")
            for i, c in enumerate(checks)
        ],
        "",
        "Auditor (info, avant migration)",
        f"├ Top 10 {top10_mark} {top10_detail}",
        f"├ Fees {fees_mark} {fees_detail}",
        f"├ Dust wallets {dust_mark} {dust_detail}",
        f"├ Fresh wallets {fresh_mark} {fresh_detail}",
        f"├ RugCheck {rc_mark} {rc_detail}",
        f"└ Mint {mint_mark} · Freeze {freeze_mark} · LP · Pool · Délégations : n/a avant migration",
        "",
        f"Règle v{__version__} · profil A · décision à t0 + {t0} s" + (f" ({decision_time})" if decision_time else ""),
        "Aucun ordre passé par le bot (mode PAPER).",
        f"<b>{html.escape(badge)}</b> — simulation, pas un conseil financier",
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
