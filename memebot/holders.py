"""Stats de holders calculées depuis les trades collectés (à un instant donné).

holders = nombre de traders avec un solde net de tokens > 0 ;
top10_weight / top_wallet_weight = part des 10 / du plus gros portefeuille ;
creator_share = part du créateur. Retournent None si aucune donnée (jamais zéro).
"""


def compute_holder_stats(trades, creator=None) -> dict:
    """trades : [{trader, side, token_amount, is_creator}] -> dict de stats (ou None)."""
    per_trader = {}
    for t in trades:
        if t.get("side") != "buy" or not t.get("token_amount"):
            continue
        per_trader[t.get("trader")] = per_trader.get(t.get("trader"), 0.0) + t["token_amount"]
    for t in trades:
        if t.get("side") == "sell" and t.get("token_amount") and t.get("trader") in per_trader:
            per_trader[t["trader"]] = max(0.0, per_trader[t["trader"]] - t["token_amount"])
    if not per_trader:
        return {"holders": None, "top10_weight": None, "top_wallet_weight": None, "creator_share": None}
    total = sum(per_trader.values())
    if total <= 0:
        return {"holders": None, "top10_weight": None, "top_wallet_weight": None, "creator_share": None}
    sorted_shares = sorted(per_trader.values(), reverse=True)
    return {
        "holders": sum(1 for v in per_trader.values() if v > 0),
        "top10_weight": sum(sorted_shares[:10]) / total,
        "top_wallet_weight": sorted_shares[0] / total,
        "creator_share": (per_trader.get(creator, 0.0) / total) if creator else None,
    }
