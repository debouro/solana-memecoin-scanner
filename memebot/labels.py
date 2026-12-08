"""Étiquette « pépite », fixée avant tout résultat : entrée simulée en PAPER, jamais un vrai ordre."""

from dataclasses import dataclass


@dataclass
class LabelResult:
    label: str  # 'gem' ou 'dead'
    t_decision: float
    entry_ts: float
    entry_price_usd: float
    exit_ts: float
    exit_price_usd: float
    pnl_pct: float


def simulate_entry(prices, t_decision: float, *, delay_s: float, ticket_usd: float,
                   slippage_pct: float, fee_pct_per_leg: float, win_pct: float,
                   loss_pct: float, window_s: float):
    """Simule une entrée `delay_s` après la décision sur la série de prix (ts, prix_usd).

    Prix d'entrée = dernier prix connu à la décision (t_decision). Gagnant (« gem ») si le
    prix atteint +win_pct avant de tomber à loss_pct, dans une fenêtre de window_s après
    l'entrée. Le ticket subit le slippage et les frais à chaque jambe.
    Retourne None si aucune donnée de prix n'existe dans la fenêtre.
    """
    prices = sorted(prices)
    t_entry = t_decision + delay_s
    # prix d'entrée RÉALISTE : l'achat a lieu à t_entry, pas à t_decision — on prend le
    # PREMIER prix connu à/après t_entry (sinon dernier prix avant, repli).
    # (avant : p0 = prix à t_decision -> labels optimistes, un coin déjà +30 % à l'entrée
    # pouvait être étiqueté gem alors que l'achat réel était déjà perdant)
    entry = next((p for p in prices if p[0] >= t_entry), None)
    if entry is not None:
        p0 = entry[1]
    else:
        before = [p for p in prices if p[0] <= t_decision]
        if not before:
            return None
        p0 = before[-1][1]
    if p0 <= 0:
        return None
    effective_price = p0 * (1.0 + slippage_pct / 100.0)
    tokens = ticket_usd * (1.0 - fee_pct_per_leg / 100.0) / effective_price
    win_price = p0 * (1.0 + win_pct / 100.0)
    loss_price = p0 * (1.0 + loss_pct / 100.0)
    t_end = t_entry + window_s
    exit_ts = exit_price = None
    outcome = "timeout"
    for ts, p in prices:
        if ts < t_entry or ts > t_end:
            continue
        if p >= win_price:
            exit_ts, exit_price, outcome = ts, p, "win"
            break
        if p <= loss_price:
            exit_ts, exit_price, outcome = ts, p, "loss"
            break
    if exit_ts is None:
        tail = [p for p in prices if t_entry <= p[0] <= t_end]
        if not tail:
            return None
        exit_ts, exit_price = tail[-1]
    pnl_pct = (tokens * exit_price * (1.0 - fee_pct_per_leg / 100.0)) / ticket_usd - 1.0
    return LabelResult(
        label="gem" if outcome == "win" else "dead",
        t_decision=t_decision,
        entry_ts=t_entry,
        entry_price_usd=p0,
        exit_ts=exit_ts,
        exit_price_usd=exit_price,
        pnl_pct=pnl_pct,
    )
