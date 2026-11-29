"""Math pure de la bonding curve pump.fun (programme 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P)."""

import struct
from dataclasses import dataclass

LAMPORTS_PER_SOL = 1_000_000_000
RAW_PER_WHOLE_TOKEN = 1_000_000  # 6 décimales
STANDARD_SUPPLY_RAW = 1_000_000_000_000_000  # 1 milliard de tokens
MAYHEM_SUPPLY_RAW = 2_000_000_000_000_000    # 2 milliards (mode « mayhem »)
STANDARD_VIRTUAL_TOKEN_GAP = 73_000_000_000_000    # vtr - rtr, constant sur une courbe standard
STANDARD_VIRTUAL_SOL_LAMPORTS = 30_000_000_000     # vsr - rsr (30 SOL), idem

_DISCRIMINATOR_LEN = 8


@dataclass
class BondingCurve:
    virtual_token_reserves: int
    virtual_sol_reserves: int
    real_token_reserves: int
    real_sol_reserves: int
    token_total_supply: int
    complete: bool


def parse_bonding_curve(data: bytes) -> BondingCurve:
    if len(data) < _DISCRIMINATOR_LEN + 41:
        raise ValueError("compte bonding curve trop court")
    vtr, vsr, rtr, rsr, supply = struct.unpack_from("<5Q", data, _DISCRIMINATOR_LEN)
    complete = data[_DISCRIMINATOR_LEN + 40] != 0
    return BondingCurve(vtr, vsr, rtr, rsr, supply, complete)


def curve_type(token_total_supply: int) -> str:
    if token_total_supply == STANDARD_SUPPLY_RAW:
        return "standard"
    if token_total_supply == MAYHEM_SUPPLY_RAW:
        return "mayhem"
    return "unknown"


def is_standard_curve(bc: BondingCurve) -> bool:
    """True seulement si la courbe standard est prouvée : offre 1 Md ET écarts virtuels exacts.

    Sur une vraie courbe pump.fun standard, vtr - rtr vaut toujours 73e12 et vsr - rsr 30 SOL.
    En mode mayhem un agent déplace la réserve de SOL (et offre = 2 Md) ; hors SOL idem :
    sans preuve de cotation en SOL, la market cap reste vide — jamais devinée.
    """
    return (
        curve_type(bc.token_total_supply) == "standard"
        and bc.virtual_token_reserves - bc.real_token_reserves == STANDARD_VIRTUAL_TOKEN_GAP
        and bc.virtual_sol_reserves - bc.real_sol_reserves == STANDARD_VIRTUAL_SOL_LAMPORTS
    )


def classify_curve(bc: BondingCurve) -> str:
    """'standard' (prouvée), 'mayhem' (offre 2 Md) ou 'unknown' — enregistrée, jamais devinée."""
    if is_standard_curve(bc):
        return "standard"
    t = curve_type(bc.token_total_supply)
    return t if t == "mayhem" else "unknown"


def price_lamports_per_raw_token(bc: BondingCurve):
    """Prix d'un token brut en lamports (réserves virtuelles, produit constant)."""
    if bc.virtual_token_reserves <= 0:
        return None
    return bc.virtual_sol_reserves / bc.virtual_token_reserves


def price_usd_per_token(bc: BondingCurve, sol_price_usd):
    if not is_standard_curve(bc) or sol_price_usd is None:
        return None
    price_lamports = price_lamports_per_raw_token(bc)
    if price_lamports is None:
        return None
    return price_lamports * RAW_PER_WHOLE_TOKEN / LAMPORTS_PER_SOL * sol_price_usd


def market_cap(bc: BondingCurve, sol_price_usd):
    """Retourne (mcap_sol, mcap_usd). (None, None) si la courbe n'est pas standard prouvée : jamais deviné."""
    if not is_standard_curve(bc):
        return None, None
    price_lamports = price_lamports_per_raw_token(bc)
    if price_lamports is None:
        return None, None
    mcap_sol = price_lamports * bc.token_total_supply / LAMPORTS_PER_SOL
    mcap_usd = mcap_sol * sol_price_usd if sol_price_usd is not None else None
    return mcap_sol, mcap_usd


def simulate_buy_sol(bc: BondingCurve, amount_sol: float, fee_pct: float = 0.0, slippage_pct: float = 0.0) -> float:
    """Achat simulé à travers la courbe à produit constant. Retourne les tokens bruts reçus.

    Les frais réduisent la mise réellement placée ; le slippage réduit les tokens reçus
    (prix effectif plus haut), comme dans la simulation d'étiquetage.
    """
    if amount_sol <= 0:
        return 0.0
    net_lamports = amount_sol * LAMPORTS_PER_SOL * (1.0 - fee_pct / 100.0)
    k = bc.virtual_token_reserves * bc.virtual_sol_reserves
    new_vsr = bc.virtual_sol_reserves + net_lamports
    if new_vsr <= 0:
        return 0.0
    tokens = bc.virtual_token_reserves - k / new_vsr
    return tokens / (1.0 + slippage_pct / 100.0)
