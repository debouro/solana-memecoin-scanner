"""Progression de la collecte : compteurs lisibles depuis Telegram (/progression)."""

from . import db


def progression(conn, decision_threshold_usd: float = 12000.0) -> dict:
    """Compteurs de la collecte : coins, franchissements du seuil de décision, migrations, trades,
    étiquettes, verdict, alertes de seuil actives."""
    trigger = f"mcap_{int(decision_threshold_usd)}"
    one = lambda sql, params=(): conn.execute(sql, params).fetchone()[0]
    stats = {
        "coins": one("SELECT COUNT(*) FROM coins"),
        "crossed_decision": one(
            "SELECT COUNT(DISTINCT s.mint) FROM snapshots s JOIN coins c ON c.mint=s.mint "
            "WHERE s.trigger=? AND c.curve_type='standard'",  # seuls les standard prouvés comptent
            (trigger,),
        ),
        "non_standard": one("SELECT COUNT(*) FROM coins WHERE curve_type IN ('mayhem','unknown')"),
        "non_classes": one("SELECT COUNT(*) FROM coins WHERE curve_type IS NULL"),
        "migrated": one("SELECT COUNT(*) FROM coins WHERE status='migrated'"),
        "trades": one("SELECT COUNT(*) FROM trades"),
        "snapshots": one("SELECT COUNT(*) FROM snapshots"),
        "gaps": one("SELECT COUNT(*) FROM gaps"),
        "post_migration_prices": one("SELECT COUNT(*) FROM post_migration_prices"),
        "labels": one("SELECT COUNT(*) FROM labels"),
        "gems": one("SELECT COUNT(*) FROM labels WHERE label='gem'"),
        "signals": one("SELECT COUNT(*) FROM signals"),
        "watch_alerts_active": one("SELECT COUNT(*) FROM watch_alerts WHERE active=1"),
        "pools_ignores": int(db.get_meta(conn, "ignored_non_pump_pools") or 0),
        "out": one("SELECT COUNT(*) FROM coins WHERE status='out'"),
        "rugs": one("SELECT COUNT(*) FROM coins WHERE status='rug'"),
        "verdict": (db.latest_verdict(conn) or {}).get("verdict"),
    }
    # Taux de rug flaggé = rugs / franchissements du seuil de décision. L'ancien calcul
    # rugs/(labels+rugs) affichait 100 % tant qu'aucun label n'existait (artefact).
    denom = stats["crossed_decision"]
    stats["rug_rate_pct"] = round(100.0 * stats["rugs"] / denom, 1) if denom else 0.0
    return stats


def format_progression(stats: dict, decision_threshold_usd: float = 12000.0) -> str:
    verdict = stats.get("verdict") or "aucun (pas encore d'analyse)"
    return (
        "📊 Progression de la collecte\n"
        f"🪙 Coins collectés : {stats['coins']}\n"
        f"🎯 Ayant franchi {decision_threshold_usd / 1000:.0f}k $ (standard prouvé uniquement) : {stats['crossed_decision']}\n"
        f"⚠️ mayhem/hors SOL (exclus de l'analyse) : {stats['non_standard']} · non classés : {stats['non_classes']}\n"
        f"🚀 Migrés : {stats['migrated']} (prix post-migration : {stats['post_migration_prices']})\n"
        f"💱 Trades on-chain lus : {stats['trades']}\n"
        f"📸 Instantanés : {stats['snapshots']} · trous notés : {stats['gaps']}\n"
        f"🏷️ Étiquettes : {stats['labels']} (dont gems : {stats['gems']}) · signaux : {stats['signals']}\n"
        f"🚫 Filtrés par nous : out {stats['out']} · rugs {stats['rugs']} → taux de rug flaggé {stats['rug_rate_pct']} % (rugs / franchissements 12k$)\n"
        f"🔔 Alertes de seuil actives : {stats['watch_alerts_active']}\n"
        f"🚫 Pools non « pump » ignorés : {stats['pools_ignores']}\n"
        f"⚖️ Dernier verdict : {verdict}"
    )
