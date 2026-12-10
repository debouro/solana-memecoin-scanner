"""Évaluation du filtre rug (point 2/5 de la revue) — v2.

Principes (garde-fous validés avec la revue croisée) :
- Vérité terrain INDÉPENDANTE des features d'entrée, basée sur le résultat :
  dd_15m >= 70 % (drawdown depuis le pic dans les 15 min après t) OU créateur vend
  >= 50 % de sa position dans les 10 min après t.
- Évaluation PAR RÈGLE avec dénominateurs propres (n_eval = coins où la feature existe),
  lift = précision / taux de base DU SOUS-ENSEMBLE, AUC binaire, et IC bootstrap (2.5/97.5 %).
- Évaluation PAR PALIER (--tier mcap_15000...) : les features sont recalculées depuis les
  trades à t_palier (point-in-time : ts <= t_palier), la vérité terrain aussi depuis t_palier.
  -> pas de lookahead : on ne lit jamais après t_palier.
- Réputation inter-coins STRICTEMENT point-in-time (voir reputation.py) :
  un wallet n'est « connu rugueux » que si le outcome du coin Y était connu avant t_X
  (t_dec_Y + horizon <= t_X).
"""

import math
import random

from . import db, holders

DD_15M_S = 900.0
DD_RUG_PCT = 0.70
CREATOR_DUMP_S = 600.0
CREATOR_DUMP_PCT = 0.50
HORIZON_S = DD_15M_S  # horizon après t_decision auquel le rug est connu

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
    ("seen_before>=1", "seen_before_count", 1, "ge"),
    ("seen_before>=2", "seen_before_count", 2, "ge"),
    ("creator_rug_hist>=1", "creator_rug_history", 1, "ge"),
    # nouvelles features (brief Phase 1/2) : snapshot de décision + signaux gratuits
    ("time_to_thr<=60s", "time_to_threshold_s", 60.0, "le"),
    ("velocity<0/min", "velocity_usd_min", 0.0, "lt"),
    ("launch_burst>=5", "launch_burst", 5, "ge"),
    ("sigs_total>=100", "sigs_total", 100, "ge"),
    ("holders_chain<20", "holders_chain", 20, "lt"),
    ("dev_sold>=50%", "dev_sold_pct", 0.5, "ge"),
    ("rugcheck_score>=50", "rugcheck_score", 50, "ge"),
    ("st_risk>=6", "st_risk_score", 6, "ge"),
    ("st_risk>=8", "st_risk_score", 8, "ge"),
    # features "bloc de lancement" (mesure seule, pas de règle live)
    ("launch_block_buyers>=5", "launch_block_buyers", 5, "ge"),
    ("same_slot_as_dev>=2", "same_slot_as_dev", 2, "ge"),
    # launch_block_share = burst/total : invariant d'échelle (le burst absolu explose avec
    # les logs complets : 67-110 sur des coins sains -> faux positifs en live 08/12)
    ("launch_block_share>=30%", "launch_block_share", 0.30, "ge"),
    ("launch_block_share>=50%", "launch_block_share", 0.50, "ge"),
    ("launch_block_share>=70%", "launch_block_share", 0.70, "ge"),
    # fresh_holdings à plusieurs seuils (seuil perso 15 % observé sur padre ; l'ancienne
    # règle >=90 % était mesurée sur des trades incomplets -> à réévaluer avec logs complets)
    ("fresh>=13%", "fresh_holdings_pct", 0.13, "ge"),
    ("fresh>=15%", "fresh_holdings_pct", 0.15, "ge"),
    ("fresh>=25%", "fresh_holdings_pct", 0.25, "ge"),
    ("fresh>=50%", "fresh_holdings_pct", 0.50, "ge"),
]

# Règles composites (évaluées à part, après les règles unitaires).
# "hybrid" = ce que fait le mode hybrid live (calibré eval 07/12) :
# auth OU same_slot>=2 OU launch_burst>=5 OU seen_before>=1 (fresh OFF : lift 0,83 anti-prédictif)
# Verdict live hybrid actuel = auth seule (same_slot/launch_burst/seen_before cassés par
# l'échelle des logs complets -> off en attendant le recalibrage J+3-5)
_HYBRID = lambda f: bool(f.get("mint_auth_active") or f.get("freeze_auth_active"))
COMPOSITE_RULES = [
    ("hybrid", _HYBRID),
    ("hybrid+fresh15%", lambda f: (_HYBRID(f)
                                   or (f.get("fresh_holdings_pct") is not None and f["fresh_holdings_pct"] >= 0.15))),
    ("hybrid+rugcheck>=50", lambda f: (_HYBRID(f)
                                       or (f.get("rugcheck_score") is not None and f["rugcheck_score"] >= 50))),
    ("same_slot>=2 seul", lambda f: (f.get("same_slot_as_dev") is not None and f["same_slot_as_dev"] >= 2)),
    ("launch_block_share>=50% seul", lambda f: (f.get("launch_block_share") is not None
                                                 and f["launch_block_share"] >= 0.50)),
    # version RELATIVE de same_slot (invariante d'échelle) : share des buyers du bloc de
    # lancement qui sont dans le même slot que le dev
    ("same_slot_share>=50%", lambda f: (
        f.get("same_slot_as_dev") is not None and f.get("launch_block_buyers")
        and f["launch_block_buyers"] > 0 and f["same_slot_as_dev"] / f["launch_block_buyers"] >= 0.50)),
    ("same_slot_share>=70%", lambda f: (
        f.get("same_slot_as_dev") is not None and f.get("launch_block_buyers")
        and f["launch_block_buyers"] > 0 and f["same_slot_as_dev"] / f["launch_block_buyers"] >= 0.70)),
]


def _dd(prices, t0, window):
    peak = 0.0
    worst = 0.0
    for ts, p in prices:
        if ts < t0 or ts > t0 + window:
            continue
        if p > peak:
            peak = p
        if peak > 0:
            worst = max(worst, 1.0 - p / peak)
    return worst


def ground_truth_at(conn, mint, t0):
    """rug_true à partir de t0 (résultat uniquement) : dd 15 min ou dump créateur 10 min.
    Série de prix : price_usd (échelle prix) pour les coins sur courbe ; pour les coins
    MIGRÉS, mcap_usd (échelle mcap, rafraîchi via DexScreener) car price_usd y est gelé.
    Le dd est un ratio -> invariant d'échelle, donc chaque coin utilise UNE seule échelle."""
    crow0 = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()
    status = crow0[0] if crow0 else None
    if status == "migrated":
        prices = [(ts, p) for ts, p in conn.execute(
            "SELECT ts, mcap_usd FROM snapshots WHERE mint=? AND mcap_usd IS NOT NULL", (mint,)
        ).fetchall()]
    else:
        prices = [(ts, p) for ts, p in conn.execute(
            "SELECT ts, price_usd FROM snapshots WHERE mint=? AND price_usd IS NOT NULL", (mint,)
        ).fetchall()]
        prices += conn.execute(
            "SELECT ts, price_usd FROM post_migration_prices WHERE mint=? AND price_usd IS NOT NULL",
            (mint,),
        ).fetchall()
    prices_in_window = [(ts, p) for ts, p in prices if t0 < ts <= t0 + DD_15M_S]
    if not prices_in_window:
        # PAS de données de prix post-décision (panne, blacklist, coin non sondé) :
        # on ne sait PAS -> rug_true = -1 (inconnu), EXCLU de l'eval — jamais compté "pas rug".
        return -1, 0.0, 0.0, 0.0
    dd = _dd(sorted(prices), t0, DD_15M_S)
    crow = conn.execute("SELECT creator FROM coins WHERE mint=?", (mint,)).fetchone()
    creator = crow[0] if crow else None
    cpos = csold = 0.0
    if creator:
        for trader, side, amt in conn.execute(
            "SELECT trader, side, token_amount FROM trades WHERE mint=? AND ts<=?", (mint, t0)
        ).fetchall():
            if trader == creator and amt is not None:
                cpos += amt if side == "buy" else -amt
        cpos = max(0.0, cpos)
        for side, amt in conn.execute(
            "SELECT side, token_amount FROM trades WHERE mint=? AND trader=? AND ts>? AND ts<=?",
            (mint, creator, t0, t0 + CREATOR_DUMP_S),
        ).fetchall():
            if side == "sell" and amt is not None:
                csold += amt
    dump = cpos > 0 and csold >= CREATOR_DUMP_PCT * cpos
    return 1 if (dd >= DD_RUG_PCT or dump) else 0, dd, cpos, csold


def compute_ground_truth(conn, tier="mcap_12000") -> int:
    n = 0
    for mint, t0 in conn.execute(
        "SELECT s.mint, MIN(s.ts) FROM snapshots s WHERE s.trigger=? GROUP BY s.mint", (tier,)
    ).fetchall():
        if t0 is None:
            continue
        rug, dd, cpos, csold = ground_truth_at(conn, mint, t0)
        conn.execute(
            "INSERT OR REPLACE INTO rug_eval(mint, tier, t_decision, dd_15m, creator_pos, creator_sold_10m, rug_true) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (mint, tier, t0, dd, cpos, csold, rug),
        )
        n += 1
    conn.commit()
    return n


def ensure_known_before(conn, t0, tier="mcap_12000") -> int:
    """Remplit PARESSEUSEMENT rug_eval pour les décisions du palier dont le résultat
    est OBSERVABLE avant t0 (t_decision + HORIZON_S <= t0) et qui n'y figurent pas encore.

    Sert au rug-check LIVE : reputation.py ne doit s'appuyer que sur des coins dont le
    rug était déjà connu à l'instant t0 (sinon lookahead). Appelé à chaque décision 12k$
    avec t0 = ts de la décision ; coût nul en RPC (SQL uniquement, ground truth depuis
    snapshots/trades déjà en base)."""
    n = 0
    for mint, t_dec in conn.execute(
        "SELECT s.mint, MIN(s.ts) FROM snapshots s WHERE s.trigger=? GROUP BY s.mint", (tier,)
    ).fetchall():
        if t_dec is None or t_dec + HORIZON_S > t0:
            continue
        if conn.execute("SELECT 1 FROM rug_eval WHERE mint=? AND tier=?", (mint, tier)).fetchone():
            continue
        rug, dd, cpos, csold = ground_truth_at(conn, mint, t_dec)
        conn.execute(
            "INSERT OR REPLACE INTO rug_eval(mint, tier, t_decision, dd_15m, creator_pos, creator_sold_10m, rug_true) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (mint, tier, t_dec, dd, cpos, csold, rug),
        )
        n += 1
    conn.commit()
    return n


def trade_features_at(conn, mint, t0, created_at, creator):
    """Features dérivées des trades STRICTEMENT à t0 (ts <= t0) — point-in-time."""
    trows = conn.execute(
        "SELECT trader, side, token_amount, ts, is_bundle FROM trades WHERE mint=? AND ts<=?",
        (mint, t0),
    ).fetchall()
    trades = [{"trader": r[0], "side": r[1], "token_amount": r[2]} for r in trows]
    hs = holders.compute_holder_stats(trades, creator=creator)
    pos, first_buy = {}, {}
    buys, unique, snipers, bundles = 0, set(), 0, 0
    for r in trows:
        trader, side, amt, tts, isb = r
        if amt is None or not trader:
            continue
        if isb:
            bundles += 1
        if side == "buy":
            buys += 1
            unique.add(trader)
            pos[trader] = pos.get(trader, 0.0) + amt
            first_buy[trader] = min(first_buy.get(trader, tts), tts)
            if trader != creator and created_at and created_at <= tts <= created_at + 60:
                snipers += 1
        elif side == "sell":
            pos[trader] = max(0.0, pos.get(trader, 0.0) - amt)
    total = sum(v for v in pos.values() if v > 0)
    fresh = sum(v for w, v in pos.items() if v > 0 and w in first_buy and t0 - first_buy[w] <= 3600)
    return {
        "creator_share": hs["creator_share"], "top10_weight": hs["top10_weight"],
        "fresh_holdings_pct": (fresh / total) if total > 0 else None,
        "unique_buyers": len(unique), "buy_count": buys,
        "wash_ratio": (len(unique) / buys) if buys else None,
        "sniper_buys": snipers, "bundles_count": bundles,
    }


def _rule_fired(key, thr, mode, feat):
    v = feat.get(key)
    if v is None:
        return None
    if mode == "ge":
        return v >= thr
    if mode == "lt":
        return v < thr
    if mode == "le":
        return v <= thr
    if mode == "gt0":
        return v > 0
    return bool(v)


def _auc_binary(tp, fp, fn, tn):
    tpr = tp / (tp + fn) if tp + fn else 0.0
    tnr = tn / (tn + fp) if tn + fp else 0.0
    return 0.5 * (tpr + tnr)


def _bootstrap_ci(rows, stat_fn, n_boot=200, seed=42):
    """rows = [(fired, rug)] ; IC 95 % bootstrap de la stat."""
    rng = random.Random(seed)
    vals = []
    n = len(rows)
    for _ in range(n_boot):
        sample = [rows[rng.randrange(n)] for _ in range(n)]
        vals.append(stat_fn(sample))
    vals.sort()
    lo = vals[int(0.025 * n_boot)]
    hi = vals[int(0.975 * n_boot) - 1]
    return lo, hi


def eval_rules(conn, tier="mcap_12000", n_boot=200, seed=42, with_reputation=True) -> dict:
    from .reputation import seen_before_count, creator_rug_history  # point-in-time
    report = {"tier": tier, "n": 0, "n_rug": 0, "rules": {}}
    rows_all = []
    for mint, t0, rug in conn.execute(
        "SELECT mint, t_decision, rug_true FROM rug_eval WHERE tier=? AND rug_true IN (0,1)", (tier,)
    ).fetchall():
        crow = conn.execute(
            "SELECT creator, created_at FROM coins WHERE mint=?", (mint,)
        ).fetchone()
        creator, created_at = (crow[0], crow[1]) if crow else (None, None)
        snap = conn.execute(
            "SELECT fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth, top10_weight_chain, "
            "creator_share_chain, creator_prior_launches, top10_weight, creator_share, "
            "velocity_usd_min, time_to_threshold_s, holders_chain, dev_sold_pct, rugcheck_score FROM snapshots "
            "WHERE mint=? AND trigger=? ORDER BY ts LIMIT 1",
            (mint, tier),
        ).fetchone()
        feat = trade_features_at(conn, mint, t0, created_at, creator)
        if snap:
            feat["fees_paid_sol"] = snap[0]
            feat["dust_wallet_pct"] = snap[1]
            feat["mint_auth_active"] = bool(snap[2])
            feat["freeze_auth_active"] = bool(snap[3])
            if snap[4] is not None:  # on-chain prioritaire
                feat["top10_weight"] = snap[4]
            elif feat["top10_weight"] is None:
                feat["top10_weight"] = snap[7]  # repli: colonne trade du snapshot
            if snap[5] is not None:
                feat["creator_share"] = snap[5]
            elif feat["creator_share"] is None:
                feat["creator_share"] = snap[8]
            feat["creator_prior_launches"] = snap[6]
            feat["velocity_usd_min"] = snap[9]
            feat["time_to_threshold_s"] = snap[10]
            feat["holders_chain"] = snap[11]
            feat["dev_sold_pct"] = snap[12]
            feat["rugcheck_score"] = snap[13]
        # signaux gratuits stockés à la décision (backfill Phase 2.4)
        for sname in ("sigs_total", "launch_burst", "launch_block_share", "launch_block_buyers", "same_slot_as_dev", "st_risk_score"):
            srow = conn.execute(
                "SELECT value FROM signals WHERE mint=? AND name=? ORDER BY as_of DESC LIMIT 1",
                (mint, sname),
            ).fetchone()
            if srow and srow[0] is not None:
                feat[sname] = srow[0]
        if with_reputation and creator:
            feat["seen_before_count"] = seen_before_count(conn, mint, t0, tier)
            feat["creator_rug_history"] = creator_rug_history(conn, creator, t0, tier)
        rows_all.append((mint, rug, feat))
        report["n"] += 1
        report["n_rug"] += rug
    base = report["n_rug"] / report["n"] if report["n"] else 0.0
    report["base_rate"] = base
    report["n_unknown"] = conn.execute(
        "SELECT COUNT(*) FROM rug_eval WHERE tier=? AND rug_true=-1", (tier,)).fetchone()[0]
    for name, key, thr, mode in RULES:
        rows = [(1 if _rule_fired(key, thr, mode, f) else 0, rug)
                for _, rug, f in rows_all if _rule_fired(key, thr, mode, f) is not None]
        tp = sum(1 for fr, r in rows if fr and r)
        fp = sum(1 for fr, r in rows if fr and not r)
        fn = sum(1 for fr, r in rows if not fr and r)
        tn = sum(1 for fr, r in rows if not fr and not r)
        prec = tp / (tp + fp) if tp + fp else None
        rec = tp / (tp + fn) if tp + fn else None
        lift = (prec / base) if prec is not None and base > 0 else None
        auc = _auc_binary(tp, fp, fn, tn)

        def _lift_of(sample):
            tp_s = sum(1 for f, r in sample if f and r)
            fp_s = sum(1 for f, r in sample if f and not r)
            base_s = sum(1 for _, r in sample if r) / len(sample)
            return (tp_s / (tp_s + fp_s) / base_s) if tp_s + fp_s and base_s > 0 else 0.0

        def _auc_of(sample):
            return _auc_binary(
                sum(1 for f, r in sample if f and r),
                sum(1 for f, r in sample if f and not r),
                sum(1 for f, r in sample if not f and r),
                sum(1 for f, r in sample if not f and not r),
            )

        lift_ci = _bootstrap_ci(rows, _lift_of, n_boot, seed) if rows else (None, None)
        auc_ci = _bootstrap_ci(rows, _auc_of, n_boot, seed) if rows else (None, None)
        report["rules"][name] = {
            "n_eval": len(rows), "n_rug": sum(1 for _, r in rows if r),
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": prec, "recall": rec, "lift": lift, "auc": auc,
            "lift_ci": lift_ci, "auc_ci": auc_ci,
            # métrique clé pour l'objectif "≤10 % de rugs parmi les coins étiquetés" :
            # taux de rugs parmi les coins NON flagués par la règle
            "rug_restant": (fn / (fn + tn)) if (fn + tn) else None,
        }
    # règles composites (hybrid, etc.) sur le même échantillon
    for name, fired_fn in COMPOSITE_RULES:
        rows = [(1 if fired_fn(f) else 0, rug) for _, rug, f in rows_all
                if any(f.get(k) is not None for k in
                       ("mint_auth_active", "freeze_auth_active", "same_slot_as_dev",
                        "time_to_threshold_s", "fresh_holdings_pct", "rugcheck_score"))]
        tp = sum(1 for fr, r in rows if fr and r)
        fp = sum(1 for fr, r in rows if fr and not r)
        fn = sum(1 for fr, r in rows if not fr and r)
        tn = sum(1 for fr, r in rows if not fr and not r)
        prec = tp / (tp + fp) if tp + fp else None
        lift = (prec / base) if prec is not None and base > 0 else None
        report["rules"][name] = {
            "n_eval": len(rows), "n_rug": sum(1 for _, r in rows if r),
            "tp": tp, "fp": fp, "fn": fn, "tn": tn,
            "precision": prec, "recall": tp / (tp + fn) if tp + fn else None,
            "lift": lift, "auc": _auc_binary(tp, fp, fn, tn),
            "lift_ci": (None, None), "auc_ci": (None, None),
            "rug_restant": (fn / (fn + tn)) if (fn + tn) else None,
        }
    return report


def format_report(report: dict) -> str:
    b = report.get("base_rate")
    lines = [
        f"Palier {report['tier']} : {report['n']} coins, {report['n_rug']} rugs (taux de base "
        f"{'—' if b is None else f'{b:.3f}'})"
        + (f" · {report.get('n_unknown', 0)} inconnus (pas de données post-décision, exclus)"
           if report.get("n_unknown") else ""),
        f"{'règle':<24} {'n':>4} {'rug':>4} {'TP':>3} {'FP':>3} {'FN':>3} {'lift':>6} {'IC95':>13} {'AUC':>5} {'IC95':>11} {'rug%rest':>8}",
    ]
    for name, r in report["rules"].items():
        lift = "—" if r["lift"] is None else f"{r['lift']:.2f}"
        lci = "—" if r["lift_ci"][0] is None else f"{r['lift_ci'][0]:.2f}-{r['lift_ci'][1]:.2f}"
        auc = f"{r['auc']:.2f}"
        aci = "—" if r["auc_ci"][0] is None else f"{r['auc_ci'][0]:.2f}-{r['auc_ci'][1]:.2f}"
        rr = "—" if r.get("rug_restant") is None else f"{100 * r['rug_restant']:.1f}%"
        lines.append(
            f"{name:<24} {r['n_eval']:>4} {r['n_rug']:>4} {r['tp']:>3} {r['fp']:>3} {r['fn']:>3} "
            f"{lift:>6} {lci:>13} {auc:>5} {aci:>11} {rr:>8}"
        )
    return "\n".join(lines)


def manual_label_report(conn, tier="mcap_12000", n_boot=200, seed=42) -> dict:
    """Évalue les règles contre les LABELS MANUELS (boutons Telegram 'rug test') :
    un clic = certitude humaine à t0. Retourne aussi l'accord auto↔manuel."""
    from .reputation import seen_before_count, creator_rug_history

    labels = db.get_rug_labels(conn)  # {mint: 'rug'|'pas_rug'}
    auto = {m: r for m, r in conn.execute(
        "SELECT mint, rug_true FROM rug_eval WHERE tier=? AND rug_true IN (0,1)", (tier,)).fetchall()}
    both = {m: (labels[m], auto[m]) for m in labels if m in auto}
    agree = sum(1 for m, (lab, a) in both.items() if (lab == "rug") == bool(a))
    out = {"tier": tier, "n_labels": len(labels), "n_avec_auto": len(both),
           "accord_pct": (100.0 * agree / len(both)) if both else None,
           "rules": {}}
    # mêmes features que eval_rules, sur le sous-ensemble labellisé
    rows = []
    for mint, verdict in labels.items():
        t0row = conn.execute("SELECT t_decision FROM rug_eval WHERE mint=? AND tier=?",
                             (mint, tier)).fetchone()
        if not t0row:
            continue
        t0 = t0row[0]
        crow = conn.execute("SELECT creator, created_at FROM coins WHERE mint=?", (mint,)).fetchone()
        creator, created_at = (crow[0], crow[1]) if crow else (None, None)
        feat = trade_features_at(conn, mint, t0, created_at, creator)
        snap = conn.execute(
            "SELECT fees_paid_sol, dust_wallet_pct, mint_auth, freeze_auth, top10_weight_chain, "
            "creator_share_chain, velocity_usd_min, time_to_threshold_s, holders_chain, dev_sold_pct, "
            "rugcheck_score FROM snapshots WHERE mint=? AND trigger=? ORDER BY ts LIMIT 1",
            (mint, tier)).fetchone()
        if snap:
            feat.update({"fees_paid_sol": snap[0], "dust_wallet_pct": snap[1],
                         "mint_auth_active": bool(snap[2]), "freeze_auth_active": bool(snap[3]),
                         "top10_weight": snap[4], "creator_share": snap[5],
                         "velocity_usd_min": snap[6], "time_to_threshold_s": snap[7],
                         "holders_chain": snap[8], "dev_sold_pct": snap[9], "rugcheck_score": snap[10]})
        for sname in ("sigs_total", "launch_burst", "launch_block_share", "launch_block_buyers", "same_slot_as_dev", "st_risk_score"):
            srow = conn.execute("SELECT value FROM signals WHERE mint=? AND name=? ORDER BY as_of DESC LIMIT 1",
                                (mint, sname)).fetchone()
            if srow and srow[0] is not None:
                feat[sname] = srow[0]
        if creator:
            feat["seen_before_count"] = seen_before_count(conn, mint, t0, tier)
            feat["creator_rug_history"] = creator_rug_history(conn, creator, t0, tier)
        rows.append((mint, verdict == "rug", feat))
    n = len(rows)
    n_rug = sum(1 for _, r, _ in rows if r)
    out["n"] = n
    out["n_rug"] = n_rug
    if n and n_rug:
        base = n_rug / n
        for name, key, thr, op in RULES:
            vals = [(m, r, f) for m, r, f in rows if f.get(key) is not None]
            if not vals:
                continue
            hit = [r for _, r, f in vals if _rule_fired(key, thr, op, f)]
            if not hit:
                continue
            lift = (sum(hit) / len(hit)) / base
            out["rules"][name] = {"n": len(vals), "hit": len(hit), "lift": round(lift, 2)}
    return out


def format_manual_report(rep: dict) -> str:
    lines = [f"=== Labels manuels (boutons rug test) — palier {rep['tier']} ===",
             f"labels: {rep['n_labels']} · avec vérité auto: {rep['n_avec_auto']} · "
             f"accord auto↔manuel: {rep['accord_pct'] and round(rep['accord_pct'], 1)} %",
             f"sous-ensemble évalué: n={rep['n']} (rugs: {rep['n_rug']})"]
    for name, m in sorted(rep["rules"].items(), key=lambda kv: -kv[1]["lift"]):
        lines.append(f"  {name:32s} n={m['n']:3d} hit={m['hit']:3d} lift={m['lift']}")
    return "\n".join(lines)
