"""Marketcap actuel d'un mint quelconque : bonding curve pump.fun si le compte existe, sinon DexScreener."""

from . import bonding


def current_market_cap_usd_with_source(mint, rpc, dexscreener, coingecko):
    """Retourne (mcap_usd, source) ; source = 'courbe standard' | 'dexscreener' | None.

    La courbe n'est utilisée que si elle est standard prouvée (bonding.market_cap
    renvoie None sinon : mayhem / hors SOL -> repli DexScreener).
    """
    try:
        raw = rpc.get_bonding_curve(mint)
    except Exception:
        raw = None
    if raw is not None:
        try:
            bc = bonding.parse_bonding_curve(raw)
        except ValueError:
            bc = None
        if bc is not None and not bc.complete:
            try:
                sol_price = coingecko.sol_price_usd()
            except Exception:
                sol_price = None
            _, mcap_usd = bonding.market_cap(bc, sol_price)
            if mcap_usd is not None:
                return mcap_usd, "courbe standard"
    try:
        pair = dexscreener.token_prices([mint]).get(mint)
    except Exception:
        pair = None
    if pair and pair.get("marketCap") is not None:
        return float(pair["marketCap"]), "dexscreener"
    return None, None


def current_market_cap_usd(mint, rpc, dexscreener, coingecko):
    """Retourne le marketcap en USD du mint, ou None si introuvable.

    rpc / dexscreener / coingecko : objets sources (méthodes get_bonding_curve,
    token_prices, sol_price_usd).
    """
    return current_market_cap_usd_with_source(mint, rpc, dexscreener, coingecko)[0]
