"""Audit : concentration des holders calculée depuis les trades vs lue on-chain.

Objectif (point 1 de la revue) : décider si creator_share / top10 calculés depuis les
trades collectés sont fiables, ou s'il faut lire l'état on-chain
(getTokenLargestAccounts, en excluant le compte bonding curve).

Définitions alignées sur holders.compute_holder_stats :
- côté trades : parts sur le total de tokens détenus par les traders (à t_decision)
- côté on-chain : parts sur la supply vendue = token_total_supply - real_token_reserves
  (le compte bonding curve détient la supply non vendue et est exclu du top)

ATTENTION : la lecture on-chain est faite à l'instant de l'audit (maintenant), pas à
t_decision -> n'auditer que des coins dont la décision est récente (--hours).
"""

import math

from . import bonding, holders


def _pearson(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return num / (dx * dy) if dx > 0 and dy > 0 else None


def chain_holder_stats(rpc, mint: str, creator: str | None) -> dict:
    """Stats on-chain à l'instant présent : top10_weight, creator_share (parts sur la supply vendue)."""
    raw = rpc.get_bonding_curve(mint)
    if not raw:
        return {"top10_weight": None, "creator_share": None, "error": "courbe illisible"}
    bc = bonding.parse_bonding_curve(raw)
    if bc.complete:
        # courbe migrée : la supply invendue a été versée dans le pool DEX (PumpSwap/Raydium),
        # le plus gros compte = le pool -> les parts ne veulent plus rien dire pour un rug à 12k$
        return {"top10_weight": None, "creator_share": None, "error": "courbe complete (migre)"}
    sold = bc.token_total_supply - bc.real_token_reserves  # tokens effectivement vendus
    if sold <= 0:
        return {"top10_weight": None, "creator_share": None, "error": "rien de vendu"}
    # Le PDA de la bonding curve est le mint authority ; la supply INVENDUE est détenue par
    # son ATA (compte token), pas par le PDA lui-même -> exclure les DEUX, sinon top10 > 1.
    # ATTENTION : pump.fun crée ses mints en Token-2022 (TokenzQd) -> l'ATA se dérive avec
    # le programme du MINT dans les seeds. On exclut les deux variantes (SPL + 2022).
    mint_owner = None
    try:
        mint_owner = rpc.get_account_owner(mint, prefer="alchemy")
    except Exception:
        pass
    token_prog = mint_owner if mint_owner in (bonding.SPL_TOKEN_PROGRAM_ID, bonding.TOKEN_2022_PROGRAM_ID) else bonding.SPL_TOKEN_PROGRAM_ID
    curve_addr = rpc.bonding_curve_address(mint)
    excluded = {
        curve_addr,
        bonding.token_account_address(curve_addr, mint, bonding.SPL_TOKEN_PROGRAM_ID),
        bonding.token_account_address(curve_addr, mint, bonding.TOKEN_2022_PROGRAM_ID),
    }
    accs = [a for a in rpc.get_token_largest_accounts(mint, limit=20)
            if a["address"] and a["address"] not in excluded]
    if not accs:
        return {"top10_weight": None, "creator_share": None, "error": "aucun compte"}
    amounts = sorted((a["amount_raw"] for a in accs), reverse=True)
    top10 = sum(amounts[:10]) / sold
    creator_share = None
    if creator:
        from .rpcclient import RpcError
        ata = bonding.token_account_address(creator, mint, token_prog)  # même programme que le mint
        try:
            bal = rpc.get_token_account_balance(ata)
        except RpcError as exc:
            if "could not find account" in str(exc):
                bal = 0  # ATA inexistant = le créateur ne détient rien (jamais acheté / compte fermé)
            else:
                raise
        creator_share = bal / sold
    return {"top10_weight": top10, "creator_share": creator_share, "error": None}


def das_holder_stats(rpc, mint: str, creator: str | None) -> dict:
    """Stats on-chain COMPLÈTES à l'instant présent via DAS getProgramAccounts (Helius free,
    ~11 crédits : 1 getAccountInfo pour le programme du mint + 1 getProgramAccounts limit 1000) :
    - holders_chain   : nb d'owners distincts avec solde > 0, hors bonding curve (PDA + ses 2 ATA)
    - top10_weight    : part du top 10 sur la supply vendue (total_supply - real_token_reserves)
    - creator_share   : solde du compte du créateur / supply vendue (lu directement dans la liste,
      sans appel ATA supplémentaire)
    Phase 2.1 du brief. Repli si DAS indisponible : chain_holder_stats (getTokenLargestAccounts,
    holders_chain reste NULL)."""
    raw = rpc.get_bonding_curve(mint)
    if not raw:
        return {"holders_chain": None, "top10_weight": None, "creator_share": None, "error": "courbe illisible"}
    bc = bonding.parse_bonding_curve(raw)
    if bc.complete:
        return {"holders_chain": None, "top10_weight": None, "creator_share": None,
                "error": "courbe complete (migre)"}
    sold = bc.token_total_supply - bc.real_token_reserves
    if sold <= 0:
        return {"holders_chain": None, "top10_weight": None, "creator_share": None, "error": "rien de vendu"}
    mint_owner = None
    try:
        mint_owner = rpc.get_account_owner(mint, prefer="alchemy")
    except Exception:
        pass
    token_prog = mint_owner if mint_owner in (bonding.SPL_TOKEN_PROGRAM_ID, bonding.TOKEN_2022_PROGRAM_ID) else bonding.TOKEN_2022_PROGRAM_ID
    curve_addr = rpc.bonding_curve_address(mint)
    excluded = {
        curve_addr,
        bonding.token_account_address(curve_addr, mint, bonding.SPL_TOKEN_PROGRAM_ID),
        bonding.token_account_address(curve_addr, mint, bonding.TOKEN_2022_PROGRAM_ID),
    }
    accs = [a for a in rpc.get_token_accounts_by_mint(mint, token_program=token_prog, limit=1000, prefer="helius")
            if a["owner"] not in excluded]
    live = [a for a in accs if a["amount_raw"] > 0]
    if not live:
        # DAS vide -> on laisse le repli getTokenLargestAccounts décider (holders_chain NULL)
        return {"holders_chain": None, "top10_weight": None, "creator_share": None, "error": "aucun compte"}
    holders_chain = len({a["owner"] for a in live})
    amounts = sorted((a["amount_raw"] for a in live), reverse=True)
    top10 = sum(amounts[:10]) / sold if amounts else None
    creator_share = None
    creator_bal_raw = None
    if creator:
        creator_bal_raw = sum(a["amount_raw"] for a in live if a["owner"] == creator)
        creator_share = creator_bal_raw / sold
    # top 200 owners par solde : sert au calcul du dust_wallet_pct (Phase 2.2 — plus fiable
    # que les acheteurs de la table trades, qui dépendent de la complétude du backfill)
    owners_top = [a["owner"] for a in sorted(live, key=lambda a: -a["amount_raw"])[:200]]
    return {"holders_chain": holders_chain, "top10_weight": top10, "creator_share": creator_share,
            "creator_balance_raw": creator_bal_raw, "owners_top": owners_top, "error": None}


def audit_holders(conn, rpc, limit: int = 50, hours: float = 6.0, now: float | None = None) -> dict:
    """Compare, pour les `limit` derniers coins passés à 12k$ (fenêtre `hours`),
    les stats trades (à t_decision) vs on-chain (maintenant)."""
    import time as _time
    now = now if now is not None else _time.time()
    decision_label = "mcap_12000"
    rows = conn.execute(
        "SELECT s.mint, MIN(s.ts) FROM snapshots s "
        "WHERE s.trigger=? AND s.ts > ? GROUP BY s.mint ORDER BY 2 DESC LIMIT ?",
        (decision_label, now - hours * 3600.0, limit),
    ).fetchall()
    out = []
    for mint, t_dec in rows:
        crow = conn.execute(
            "SELECT creator, status, curve_type FROM coins WHERE mint=?", (mint,)
        ).fetchone()
        if not crow or crow[2] != "standard" or crow[1] == "migrated":
            continue
        creator, status = crow[0], crow[1]
        trows = conn.execute(
            "SELECT trader, side, token_amount, is_creator FROM trades WHERE mint=? AND ts<=?",
            (mint, t_dec),
        ).fetchall()
        tstats = holders.compute_holder_stats(
            [{"trader": r[0], "side": r[1], "token_amount": r[2], "is_creator": r[3]} for r in trows],
            creator=creator,
        )
        # Préférer les stats on-chain ENREGISTRÉES à t_decision (même instant que les trades) :
        # la lecture live est à l'instant de l'audit, faussée par le temps écoulé.
        stored = conn.execute(
            "SELECT top10_weight_chain, creator_share_chain FROM snapshots "
            "WHERE mint=? AND trigger=? ORDER BY ts LIMIT 1",
            (mint, decision_label),
        ).fetchone()
        if stored and (stored[0] is not None or stored[1] is not None):
            cstats = {"top10_weight": stored[0], "creator_share": stored[1], "error": None, "source": "stored@t_dec"}
        else:
            try:
                cstats = chain_holder_stats(rpc, mint, creator)
                cstats["source"] = "live"
            except Exception as exc:
                cstats = {"top10_weight": None, "creator_share": None, "error": f"{type(exc).__name__}: {exc}"}
        out.append({
            "mint": mint, "t_dec": t_dec, "status": status,
            "trades": len(trows),
            "top10_trades": tstats["top10_weight"], "creator_trades": tstats["creator_share"],
            "holders_trades": tstats["holders"],
            "top10_chain": cstats["top10_weight"], "creator_chain": cstats["creator_share"],
            "chain_error": cstats.get("error"),
        })
    # résumé
    def diffs(key_t, key_c):
        d = [abs(r[key_t] - r[key_c]) for r in out
             if r[key_t] is not None and r[key_c] is not None]
        return d
    d_top10 = diffs("top10_trades", "top10_chain")
    d_creator = diffs("creator_trades", "creator_chain")
    summary = {
        "n": len(out),
        "n_compared_top10": len(d_top10),
        "n_compared_creator": len(d_creator),
        "mean_abs_diff_top10": (sum(d_top10) / len(d_top10)) if d_top10 else None,
        "mean_abs_diff_creator": (sum(d_creator) / len(d_creator)) if d_creator else None,
        "n_top10_diff_gt_10pct": sum(1 for d in d_top10 if d > 0.10),
        "n_creator_diff_gt_10pct": sum(1 for d in d_creator if d > 0.10),
        "corr_top10": _pearson([r["top10_trades"] for r in out if r["top10_trades"] is not None and r["top10_chain"] is not None],
                               [r["top10_chain"] for r in out if r["top10_trades"] is not None and r["top10_chain"] is not None]),
        "corr_creator": _pearson([r["creator_trades"] for r in out if r["creator_trades"] is not None and r["creator_chain"] is not None],
                                 [r["creator_chain"] for r in out if r["creator_trades"] is not None and r["creator_chain"] is not None]),
        "chain_errors": sum(1 for r in out if r["chain_error"]),
    }
    return {"rows": out, "summary": summary}


def format_report(report: dict) -> str:
    s = report["summary"]
    lines = [
        f"Audit holders (trades à t_decision vs on-chain maintenant) : {s['n']} coins, "
        f"{s['chain_errors']} erreurs on-chain",
        f"  top10   : comparés {s['n_compared_top10']}, |diff| moyen {_f(s['mean_abs_diff_top10'])}, "
        f">10 pts : {s['n_top10_diff_gt_10pct']}, corr {_f(s['corr_top10'])}",
        f"  creator : comparés {s['n_compared_creator']}, |diff| moyen {_f(s['mean_abs_diff_creator'])}, "
        f">10 pts : {s['n_creator_diff_gt_10pct']}, corr {_f(s['corr_creator'])}",
        "",
        f"{'mint':<12} {'trades':>6} {'top10_tr':>8} {'top10_ch':>8} {'crea_tr':>8} {'crea_ch':>8}",
    ]
    for r in report["rows"]:
        lines.append(
            f"{r['mint'][:12]:<12} {r['trades']:>6} "
            f"{_f(r['top10_trades']):>8} {_f(r['top10_chain']):>8} "
            f"{_f(r['creator_trades']):>8} {_f(r['creator_chain']):>8}"
            + (f"  ERR {r['chain_error']}" if r["chain_error"] else "")
        )
    return "\n".join(lines)


def _f(v):
    return "—" if v is None else f"{v:.3f}"

