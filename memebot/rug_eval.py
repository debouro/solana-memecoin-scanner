"""Évaluation du filtre rug (point 2 de la revue : la définition du rug était circulaire).

Vérité terrain INDÉPENDANTE des features d'entrée, basée uniquement sur le résultat :
- dd_15m   : drawdown max depuis le pic dans les 15 min après t_decision (série de prix)
- creator dump : le créateur vend >= 50 % de sa position (à t_decision) dans les 10 min après
rug_true = (dd_15m >= 0.70) OU (creator dump)

Puis chaque règle du filtre d'entrée est mesurée contre rug_true :
TP = règle vraie & rug vrai, FP = règle vraie & pas rug, FN = règle fausse & rug vrai.
"""

from . import db

DD_15M_S = 900.0      # fenêtre drawdown post-décision
DD_RUG_PCT = 0.70     # drawdown >= 70 % en 15 min -> rug
CREATOR_DUMP_S = 600.0
CREATOR_DUMP_PCT = 0.50

# Règles évaluées (mêmes seuils que rug.py / .env.example)
RULES = [
    ("creator_share>=25%", "creator_share", 0.25, "ge"),
    ("top10>=55%", "top10_weight", 0.55, "ge"),
    ("fees<2 SOL", "fees_paid_sol", 2.0, "lt"),
    ("dust>=50%", "dust_wallet_pct", 0.50, "ge"),
    ("bundle>0", "bundles_count", 0, "gt0"),
    ("mint_auth active", "mint_auth_active", None, "flag"),
    ("freeze_auth active", "freeze_auth_active", None, "flag"),
    ("fresh_holdings>=90%", "fresh_holdings_pct", 0.90, "ge"),
    ("wash: unique/buy<20%", "wash_ratio", 0.20, "lt"),
    ("sniper_buys>0", "sniper_buys", 0, "gt0"),
    ("creator_history>=3", "creator_prior_launches", 3, "ge"),
]


def _dd_15m(prices, t_dec):
    """Drawdown max depuis le pic running sur [t_dec, t_dec+900s]. prices = [(ts, price)] triés."""
    peak = 0.0
    worst = 0.0
    for ts, p in prices:
        if ts < t_dec or ts > t_dec + DD_15M_S:
            continue
        if p > peak:
            peak = p
        if peak > 0:
            worst = max(worst, 1.0 - p / peak)
    return worst


def compute_ground_truth(conn, now=None) -> int:
    """Remplit rug_eval pour tous les coins ayant un snapshot de décision (mcap_12000)."""
    import time as _time
    now = now if now is not None else _time.time()
    n = 0
    rows = conn.execute(
        "SELECT s.mint, MIN(s.ts) FROM snapshots s WHERE s.trigger='mcap_12000' GROUP BY s.mint"
    ).fetchall()
    for mint, t_dec in rows:
        if t_dec is None:
            continue
        prices = [(ts, p) for ts, p in conn.execute(
            "SELECT ts, price_usd FROM snapshots WHERE mint=? AND price_usd IS NOT NULL", (mint,)
        ).fetchall()]
        prices += conn.execute(
            "SELECT ts, price_usd FROM post_migration_prices WHERE mint=? AND price_usd IS NOT NULL",
            (mint,),
        ).fetchall()
        prices = sorted(prices)
        dd = _dd_15m(prices, t_dec)
        crow = conn.execute("SELECT creator FROM coins WHERE mint=?", (mint,)).fetchone()
        creator = crow[0] if crow else None
        cpos = csold = 0.0
        if creator:
            for trader, side, amt in conn.execute(
                "SELECT trader, side, token_amount FROM trades WHERE mint=? AND ts<=?", (mint, t_dec)
            ).fetchall():
                if trader == creator and amt is not None:  # amt NULL = événement WS incomplet
                    cpos += amt if side == "buy" else -amt
            cpos = max(0.0, cpos)
            for side, amt in conn.execute(
                "SELECT side, token_amount FROM trades WHERE mint=? AND trader=? AND ts>? AND ts<=?",
                (mint, creator, t_dec, t_dec + CREATOR_DUMP_S),
            ).fetchall():
                if side == "sell" and amt is not None:
                    csold += amt
        dump = cpos > 0 and csold >= CREATOR_DUMP_PCT * cpos
        rug_true = 1 if (dd >= DD_RUG_PCT or dump) else 0
        conn.execute(
            "INSERT OR REPLACE INTO rug_eval(mint, t_decision, dd_15m, creator_pos, creator_sold_10m, rug_true) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (mint, t_dec, dd, cpos, csold, rug_true),
        )
        n += 1
    conn.commit()
    return n


def _rule_value(snap, bundles, mint_auth, freeze_auth, key):
    if key == "bundles_count":
        return bundles
    if key == "mint_auth_active":
        return bool(mint_auth)  # pubkey non vide = active
    if key == "freeze_auth_active":
        return bool(freeze_auth)
    if key == "wash_ratio":
        ub, bc = snap.get("unique_buyers"), snap.get("buy_count")
        if ub is None or not bc:
            return None
        return ub / bc
    return snap.get(key)


def eval_rules(conn) -> dict:
    """Pour chaque règle : TP/FP/FN/TN vs rug_true. Préférence aux valeurs on-chain (chain)."""
    report = {"n": 0, "n_rug": 0, "rules": {}}
    for name, key, thr, mode in RULES:
        report["rules"][name] = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    for mint, t_dec, rug_true in conn.execute(
        "SELECT mint, t_decision, rug_true FROM rug_eval"
    ).fetchall():
        snap = conn.execute(
            "SELECT creator_share, top10_weight, fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth, "
            "top10_weight_chain, creator_share_chain, fresh_holdings_pct, unique_buyers, buy_count, "
            "sniper_buys, creator_prior_launches FROM snapshots "
            "WHERE mint=? AND trigger='mcap_12000' ORDER BY ts LIMIT 1",
            (mint,),
        ).fetchone()
        if not snap:
            continue
        s = {
            "creator_share": snap[7] if snap[7] is not None else snap[0],
            "top10_weight": snap[6] if snap[6] is not None else snap[1],
            "fees_paid_sol": snap[2],
            "dust_wallet_pct": snap[3],
            "fresh_holdings_pct": snap[8],
            "unique_buyers": snap[9],
            "buy_count": snap[10],
            "sniper_buys": snap[11],
            "creator_prior_launches": snap[12],
        }
        bundles = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE mint=? AND is_bundle=1", (mint,)
        ).fetchone()[0]
        mint_auth, freeze_auth = snap[4], snap[5]
        report["n"] += 1
        report["n_rug"] += rug_true
        for name, key, thr, mode in RULES:
            v = _rule_value(s, bundles, mint_auth, freeze_auth, key)
            if v is None:
                continue  # donnée manquante : la règle ne s'applique pas, on ne compte pas
            if mode == "ge":
                fired = v >= thr
            elif mode == "lt":
                fired = v < thr
            elif mode == "gt0":
                fired = v > 0
            else:
                fired = bool(v)
            r = report["rules"][name]
            if fired and rug_true:
                r["tp"] += 1
            elif fired and not rug_true:
                r["fp"] += 1
            elif not fired and rug_true:
                r["fn"] += 1
            else:
                r["tn"] += 1
    for name, r in report["rules"].items():
        tp, fp, fn = r["tp"], r["fp"], r["fn"]
        r["precision"] = tp / (tp + fp) if tp + fp else None
        r["recall"] = tp / (tp + fn) if tp + fn else None
    return report


def format_report(report: dict) -> str:
    lines = [
        f"Évaluation des règles rug vs vérité terrain (rug_true) : {report['n']} coins, {report['n_rug']} rugs",
        f"{'règle':<22} {'TP':>4} {'FP':>4} {'FN':>4} {'TN':>4} {'précision':>9} {'rappel':>7}",
    ]
    for name, r in report["rules"].items():
        p = "—" if r["precision"] is None else f"{r['precision']:.2f}"
        rc = "—" if r["recall"] is None else f"{r['recall']:.2f}"
        lines.append(f"{name:<22} {r['tp']:>4} {r['fp']:>4} {r['fn']:>4} {r['tn']:>4} {p:>9} {rc:>7}")
    return "\n".join(lines)
