"""Validation de la base collectée avant analyse — lecture seule, aucun effet de bord.

Règles contrôlées (esprit PDF : une donnée absente est NULL, jamais zéro) :
- mints au format base58 valide, curve_type/status/direction dans les valeurs prévues
- snapshots : mcap/prix > 0 si présents, poids (top10/dev/progress) dans [0, 1],
  et un snapshot 'mcap_X' a bien mcap_usd >= X
- trades : side buy/sell, montants >= 0, ts valides
- gaps : end_ts > start_ts ; watch_alerts : seuil > 0
- info : orphelins (trades de mints jamais vus), coins étiquetables (standard + mcap_12000)
"""

import time

BASE58_ALPHABET = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
CURVE_TYPES = (None, "standard", "mayhem", "unknown")
STATUSES = ("active", "migrated", "out", "rug")


def _valid_mint(mint) -> bool:
    return isinstance(mint, str) and 32 <= len(mint) <= 44 and all(c in BASE58_ALPHABET for c in mint)


def validate_db(conn, now=None) -> dict:
    now = now if now is not None else time.time()
    issues = []
    stats = {}
    info = {}

    coins = conn.execute("SELECT mint, curve_type, status, created_at FROM coins").fetchall()
    stats["coins"] = len(coins)
    stats["curve_types"] = {}
    for _, ct, _, _ in coins:
        stats["curve_types"][ct or "non_classe"] = stats["curve_types"].get(ct or "non_classe", 0) + 1
    stats["statuts"] = {}
    for _, _, st, _ in coins:
        stats["statuts"][st] = stats["statuts"].get(st, 0) + 1
    bad = [m for m, _, _, _ in coins if not _valid_mint(m)]
    if bad:
        issues.append(f"{len(bad)} mint(s) au format invalide (base58), ex: {bad[0][:12]}…")
    bad = [m for m, ct, _, _ in coins if ct not in CURVE_TYPES]
    if bad:
        issues.append(f"{len(bad)} coin(s) avec curve_type inconnu du schéma: {bad[0][:12]}…")
    bad = [m for m, _, st, _ in coins if st not in STATUSES]
    if bad:
        issues.append(f"{len(bad)} coin(s) avec status invalide: {bad[0][:12]}…")
    bad = [m for m, _, _, ca in coins if ca is not None and (ca <= 0 or ca > now + 3600)]
    if bad:
        issues.append(f"{len(bad)} coin(s) avec created_at absurde, ex: {bad[0][:12]}…")

    snaps = conn.execute(
        "SELECT mint, ts, trigger, mcap_usd, price_usd, holders, top10_weight, creator_share, curve_progress "
        "FROM snapshots"
    ).fetchall()
    stats["snapshots"] = len(snaps)
    n_bad = 0
    for mint, ts, trigger, mcap, price, holders, top10, creator, prog in snaps:
        if not ts or ts <= 0 or ts > now + 3600:
            n_bad += 1
            continue
        if mcap is not None and mcap <= 0:
            n_bad += 1
            continue
        if price is not None and price <= 0:
            n_bad += 1
            continue
        if holders is not None and holders < 0:
            n_bad += 1
            continue
        if any(w is not None and not (0.0 <= w <= 1.0) for w in (top10, creator, prog)):
            n_bad += 1
            continue
        if trigger.startswith("mcap_"):
            try:
                th = float(trigger[5:])
            except ValueError:
                n_bad += 1
                continue
            if mcap is not None and mcap < th:
                n_bad += 1  # un franchissement de seuil doit avoir mcap >= seuil
    if n_bad:
        issues.append(f"{n_bad} snapshot(s) incohérent(s) (mcap/prix <= 0, poids hors [0,1], ts absurde, ou mcap < seuil du trigger)")

    stats["trades"] = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM trades WHERE side IS NULL OR side NOT IN ('buy','sell')").fetchone()[0]
    if n:
        issues.append(f"{n} trade(s) avec side invalide (attendu buy/sell)")
    n = conn.execute("SELECT COUNT(*) FROM trades WHERE sol_amount < 0 OR token_amount < 0 OR ts <= 0 OR ts > ?", (now + 3600,)).fetchone()[0]
    if n:
        issues.append(f"{n} trade(s) avec montant négatif ou ts absurde")
    info["trades_orphelins"] = conn.execute(
        "SELECT COUNT(*) FROM trades t WHERE NOT EXISTS (SELECT 1 FROM coins c WHERE c.mint = t.mint)"
    ).fetchone()[0]

    stats["gaps"] = conn.execute("SELECT COUNT(*) FROM gaps").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM gaps WHERE end_ts <= start_ts").fetchone()[0]
    if n:
        issues.append(f"{n} trou(x) avec end_ts <= start_ts")

    stats["watch_alerts"] = conn.execute("SELECT COUNT(*) FROM watch_alerts").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM watch_alerts WHERE threshold_usd <= 0 OR direction NOT IN ('up','down')").fetchone()[0]
    if n:
        issues.append(f"{n} alerte(s) de seuil invalide(s) (seuil <= 0 ou direction inconnue)")

    stats["post_migration_prices"] = conn.execute("SELECT COUNT(*) FROM post_migration_prices").fetchone()[0]
    n = conn.execute("SELECT COUNT(*) FROM post_migration_prices WHERE price_usd IS NOT NULL AND price_usd <= 0").fetchone()[0]
    if n:
        issues.append(f"{n} prix post-migration <= 0")

    info["standard_ayant_franchi_12k"] = conn.execute(
        "SELECT COUNT(DISTINCT s.mint) FROM snapshots s JOIN coins c ON c.mint = s.mint "
        "WHERE s.trigger LIKE 'mcap_%' AND c.curve_type='standard'"
    ).fetchone()[0]
    info["snapshots_derniere_heure"] = conn.execute(
        "SELECT COUNT(*) FROM snapshots WHERE ts > ?", (now - 3600,)
    ).fetchone()[0]
    info["snapshots_derniere_24h"] = conn.execute(
        "SELECT COUNT(*) FROM snapshots WHERE ts > ?", (now - 86400,)
    ).fetchone()[0]

    return {"ok": not issues, "stats": stats, "info": info, "issues": issues[:50], "n_issues": len(issues)}


def format_report(report: dict) -> str:
    s = report["stats"]
    lines = [
        "🔍 Validation de la base (lecture seule)",
        f"Coins : {s['coins']} — statuts : {s.get('statuts')} — types de courbe : {s.get('curve_types')}",
        f"Trades : {s['trades']} (orphelins : {report['info']['trades_orphelins']}) · Instantanés : {s['snapshots']} · Trous : {s['gaps']}",
        f"Alertes de seuil : {s['watch_alerts']} · Prix post-migration : {s['post_migration_prices']}",
        f"🎯 Coins étiquetables (standard + seuil franchi) : {report['info']['standard_ayant_franchi_12k']}",
        f"🫀 Détection vivante ? instantanés dernière heure : {report['info']['snapshots_derniere_heure']}"
        f" · dernières 24 h : {report['info']['snapshots_derniere_24h']}",
    ]
    if report["ok"]:
        lines.append("✅ Aucun problème détecté : la base est cohérente, l'analyse peut tourner.")
    else:
        lines.append(f"❌ {report['n_issues']} problème(s) détecté(s) :")
        lines += [f"- {i}" for i in report["issues"]]
    return "\n".join(lines)
