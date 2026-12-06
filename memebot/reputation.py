"""Réputation inter-coins STRICTEMENT point-in-time (anti-lookahead).

Règle absolue : pour un coin X décidé à t0, on ne considère comme « connu rugueux » un
coin Y que si le résultat de Y était OBSERVABLE avant t0, c'est-à-dire
t_decision(Y) + HORIZON_S <= t0. Sinon l'AUC serait gonflé par le futur.

- seen_before_count(mint, t0)  : nb de premiers acheteurs de X déjà vus sur un coin
  connu-rug avant t0. (Ce n'est PAS de l'« ancienneté de wallet » — d'où le renommage
  suggéré par la revue : c'est un signal de réputation, pas de freshness.)
- creator_rug_history(creator, t0) : nb de coins déjà lancés par ce créateur et
  connus-rug avant t0.
"""

HORIZON_S = 900.0  # horizon après t_decision auquel le rug est connu (dd_15m) — cf rug_eval
FIRST_BUY_WINDOW_S = 600.0  # un « premier acheteur » = achat dans les 10 min après la création


def known_rugs_before(conn, t0, tier="mcap_12000") -> dict:
    """{mint: t_decision} des coins rug_true=1 dont le résultat était connu avant t0."""
    out = {}
    for mint, t_dec, rug in conn.execute(
        "SELECT mint, t_decision, rug_true FROM rug_eval WHERE tier=? AND rug_true=1", (tier,)
    ).fetchall():
        if t_dec is not None and t_dec + HORIZON_S <= t0:
            out[mint] = t_dec
    return out


def seen_before_count(conn, mint, t0, tier="mcap_12000") -> int:
    known = known_rugs_before(conn, t0, tier)
    if not known:
        return 0
    crow = conn.execute("SELECT created_at FROM coins WHERE mint=?", (mint,)).fetchone()
    created = crow[0] if crow and crow[0] else None
    tmax = (created + FIRST_BUY_WINDOW_S) if created else t0
    first_buyers = {r[0] for r in conn.execute(
        "SELECT DISTINCT trader FROM trades WHERE mint=? AND side='buy' AND ts<=? AND trader IS NOT NULL",
        (mint, tmax),
    ).fetchall()}
    if not first_buyers:
        return 0
    rug_traders = set()
    for y in known:
        rug_traders.update(r[0] for r in conn.execute(
            "SELECT DISTINCT trader FROM trades WHERE mint=? AND side='buy' AND trader IS NOT NULL",
            (y,),
        ).fetchall())
    return len(first_buyers & rug_traders)


def creator_rug_history(conn, creator, t0, tier="mcap_12000") -> int:
    if not creator:
        return 0
    return conn.execute(
        "SELECT COUNT(*) FROM rug_eval e JOIN coins c ON c.mint=e.mint "
        "WHERE e.tier=? AND e.rug_true=1 AND c.creator=? AND e.t_decision + ? <= ?",
        (tier, creator, HORIZON_S, t0),
    ).fetchone()[0]
