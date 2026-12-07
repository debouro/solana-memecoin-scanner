"""Analyse hors ligne : étiquettes « pépite », signaux à l'instant de décision, verdict.

Lit uniquement la base (ou une copie faite avec --backup-to), ne touche jamais au collecteur.
"""

import time

from . import db, holders, labels, signals as signals_mod, verdict as verdict_mod


def decision_time(conn, mint, threshold_usd: float):
    row = conn.execute(
        "SELECT MIN(ts) FROM snapshots WHERE mint=? AND trigger=?",
        (mint, f"mcap_{int(threshold_usd)}"),
    ).fetchone()
    return row[0] if row and row[0] is not None else None


def price_series_for(conn, mint):
    rows = conn.execute(
        "SELECT ts, price_usd FROM snapshots WHERE mint=? AND price_usd IS NOT NULL", (mint,)
    ).fetchall()
    rows += conn.execute(
        "SELECT ts, price_usd FROM post_migration_prices WHERE mint=? AND price_usd IS NOT NULL", (mint,)
    ).fetchall()
    return sorted((ts, p) for ts, p in rows if p is not None)


def run_labels(conn, settings) -> int:
    n = 0
    threshold = settings.mcap_thresholds_usd[0]
    for mint, curve_type, created_at, status, discovered_late in conn.execute(
        "SELECT mint, curve_type, created_at, status, discovered_late FROM coins"
    ).fetchall():
        if curve_type != "standard":
            continue  # mayhem / hors SOL / inconnu : enregistrés, mais exclus de l'analyse
        if status in ("out", "rug"):
            continue  # filtré par le collecteur (vélocité / rug-check) : jamais d'étiquette
        if discovered_late:
            continue  # découvert tard (backfill/boosts) : données de lancement incomplètes -> pas de label
        t_dec = decision_time(conn, mint, threshold)
        series = price_series_for(conn, mint)
        if t_dec is None or not series:
            continue
        dec_row = conn.execute(
            "SELECT enrich_ok FROM snapshots WHERE mint=? AND trigger=? ORDER BY ts LIMIT 1",
            (mint, f"mcap_{int(threshold)}"),
        ).fetchone()
        if dec_row and dec_row[0] == 0:
            continue  # enrichissement incomplet à la décision (erreur RPC fees/auth) : label exclu
        if db.gap_overlaps(conn, mint, created_at or 0.0, t_dec + settings.label_window_s):
            continue  # trou dans la fenêtre (création -> fin de la fenêtre d'étiquette) : exclu, jamais de label douteux
        res = labels.simulate_entry(
            series, t_dec,
            delay_s=settings.entry_delay_s,
            ticket_usd=settings.ticket_usd,
            slippage_pct=settings.slippage_pct,
            fee_pct_per_leg=settings.fee_pct_per_leg,
            win_pct=settings.win_pct,
            loss_pct=settings.loss_pct,
            window_s=settings.label_window_s,
        )
        if res is None:
            continue
        db.insert_label(
            conn, mint=mint, t_decision=t_dec, label=res.label,
            entry_price_usd=res.entry_price_usd, exit_price_usd=res.exit_price_usd,
            exit_ts=res.exit_ts, pnl_pct=res.pnl_pct,
        )
        n += 1
    return n


def run_signals(conn, settings) -> int:
    n = 0
    threshold = settings.mcap_thresholds_usd[0]
    for mint, curve_type, status in conn.execute("SELECT mint, curve_type, status FROM coins").fetchall():
        if curve_type != "standard":
            continue  # idem : seuls les coins standard prouvés sont analysés
        if status in ("out", "rug"):
            continue  # filtré par le collecteur : jamais de signaux
        t_dec = decision_time(conn, mint, threshold)
        if t_dec is None:
            continue
        created = conn.execute("SELECT created_at FROM coins WHERE mint=?", (mint,)).fetchone()
        if db.gap_overlaps(conn, mint, created[0] if created else 0.0, t_dec):
            continue  # trou avant la décision : signaux non fiables, coin exclu
        trades = [
            {"ts": ts, "side": side, "sol_amount": sol, "trader": trader,
             "is_creator": bool(ic), "is_bundle": bool(ib)}
            for ts, side, sol, trader, ic, ib in conn.execute(
                "SELECT ts, side, sol_amount, trader, is_creator, is_bundle FROM trades WHERE mint=?",
                (mint,),
            ).fetchall()
        ]
        snaps = [
            {"ts": ts, "mcap_usd": mcap, "holders": holders, "top10_weight": top10, "curve_progress": cp}
            for ts, mcap, holders, top10, cp in conn.execute(
                "SELECT ts, mcap_usd, holders, top10_weight, curve_progress FROM snapshots WHERE mint=?",
                (mint,),
            ).fetchall()
        ]
        social = conn.execute("SELECT social_json FROM coins WHERE mint=?", (mint,)).fetchone()
        creator_row = conn.execute("SELECT creator FROM coins WHERE mint=?", (mint,)).fetchone()
        trows = conn.execute(
            "SELECT trader, side, token_amount FROM trades WHERE mint=? AND ts<=?", (mint, t_dec)
        ).fetchall()
        hstats = holders.compute_holder_stats(
            [{"trader": r[0], "side": r[1], "token_amount": r[2]} for r in trows],
            creator=creator_row[0] if creator_row else None,
        )
        events = {
            "created_ts": created[0] if created else None,
            "trades": trades,
            "snapshots": snaps,
            "has_social": bool(social and social[0]),
            "sol_price_usd": None,
            "holder_stats": hstats,
        }
        sig = signals_mod.compute_signals(events, t_dec)
        for name, value in sig.items():
            db.insert_signal(conn, mint, t_dec, name, value)
        n += 1
    return n


def run_verdict(conn, settings) -> verdict_mod.VerdictResult:
    labels_map = {
        m: {"label": lab, "pnl_pct": pnl}
        for m, lab, pnl in conn.execute("SELECT mint, label, pnl_pct FROM labels").fetchall()
    }
    signals_map: dict = {}
    for m, name, value in conn.execute("SELECT mint, name, value FROM signals").fetchall():
        signals_map.setdefault(m, {})[name] = value
    result = verdict_mod.compute_verdict(
        labels_map, signals_map,
        min_coins=settings.min_coins_for_verdict,
        min_winners=settings.min_winners_for_verdict,
        min_alerts=settings.min_alerts_for_verdict,
        lift_min=settings.lift_min,
    )
    db.insert_verdict(conn, time.time(), result.verdict.value, {
        "baseline_precision": result.baseline_precision,
        "best_signal": result.best_signal,
        "best_lift": result.best_lift,
        "net_paper_gain_pct": result.net_paper_gain_pct,
        "details": result.details,
    })
    return result
