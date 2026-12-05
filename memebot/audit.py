"""Audit de complétude : compare l'API frontend pump.fun à la base locale (LECTURE SEULE).

`python3 -m memebot.cli audit --window-hours 24` page l'API des coins les plus récents
jusqu'à sortir de la fenêtre, et liste les mints présents côté API mais absents de la
base. Aucune écriture en base : sans risque pour le collecteur en cours."""

import time


def audit_coverage(conn, api, window_s: float = 86400.0, limit: int = 100, max_pages: int = 500) -> dict:
    """Page l'API pump.fun sur `window_s` et compare aux mints connus en base.

    Retourne {"window_s", "api_coins", "db_coins_window", "missing": [mint, ...]}.
    Lecture seule."""
    now = time.time()
    cutoff = now - window_s
    api_mints = []
    errors = 0
    for page in range(max_pages):
        try:
            coins = api.latest_coins(limit=limit, offset=page * limit)
        except Exception:
            errors += 1  # page illisible (challenge Cloudflare, 429...) : on compte, on ne plante pas
            if errors >= 3:
                break
            continue
        if not coins:
            break
        stop = False
        for c in coins:
            ts = c.get("created_timestamp") or 0
            if ts > 1e11:  # l'API renvoie des millisecondes
                ts /= 1000.0
            if ts < cutoff:
                stop = True  # tri DESC : tout le reste est hors fenêtre
                break
            mint = c.get("mint")
            if mint:
                api_mints.append(mint)
        if stop:
            break
    db_count = conn.execute(
        "SELECT COUNT(*) FROM coins WHERE created_at >= ?", (cutoff,)
    ).fetchone()[0]
    missing = []
    for i in range(0, len(api_mints), 500):
        chunk = api_mints[i : i + 500]
        q = ",".join("?" * len(chunk))
        known = {r[0] for r in conn.execute(f"SELECT mint FROM coins WHERE mint IN ({q})", chunk)}
        missing.extend(m for m in chunk if m not in known)
    return {
        "window_s": window_s,
        "api_coins": len(api_mints),
        "db_coins_window": db_count,
        "missing": missing,
        "api_errors": errors,
    }


def format_report(report: dict) -> str:
    w_h = report["window_s"] / 3600.0
    lines = [
        f"Audit de complétude sur les dernières {w_h:.0f} h (lecture seule)",
        f"Coins vus côté API pump.fun : {report['api_coins']}",
        f"Coins en base sur la fenêtre : {report['db_coins_window']}",
        f"Manquants (chez l'API, pas en base) : {len(report['missing'])}",
        f"Erreurs de lecture API (pages illisibles) : {report.get('api_errors', 0)}",
    ]
    for m in report["missing"][:20]:
        lines.append(f"  - {m}")
    if len(report["missing"]) > 20:
        lines.append(f"  ... et {len(report['missing']) - 20} autres")
    return "\n".join(lines)
