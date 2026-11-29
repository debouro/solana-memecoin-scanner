"""Math pure de la bonding curve pump.fun (programme 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P)."""

import struct
from dataclasses import dataclass

LAMPORTS_PER_SOL = 1_000_000_000
RAW_PER_WHOLE_TOKEN = 1_000_000  # 6 décimales
STANDARD_SUPPLY_RAW = 1_000_000_000_000_000  # 1 milliard de tokens
MAYHEM_SUPPLY_RAW = 2_000_000_000_000_000    # 2 milliards (mode « mayhem »)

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


def curve_consistent(bc: BondingCurve) -> bool:
    """Faux si les champs parsés sont physiquement impossibles (mauvais layout de compte).

    Une courbe à produit constant vérifie toujours : réserves virtuelles >= réelles,
    et mcap_sol = vsr/vtr * supply <= ~3.7x vsr (car supply/vtr croît de 0.93 à ~3.7).
    Au-delà, le parse est faux : on ne devine jamais une valeur.
    """
    if bc.virtual_token_reserves <= 0 or bc.virtual_sol_reserves <= 0:
        return False
    if bc.virtual_token_reserves < bc.real_token_reserves:
        return False
    if bc.virtual_sol_reserves < bc.real_sol_reserves:
        return False
    if curve_type(bc.token_total_supply) == "unknown":
        return False
    mcap_sol = bc.virtual_sol_reserves / bc.virtual_token_reserves * bc.token_total_supply / LAMPORTS_PER_SOL
    return mcap_sol <= 4.0 * bc.virtual_sol_reserves / LAMPORTS_PER_SOL


def price_lamports_per_raw_token(bc: BondingCurve):
    """Prix d'un token brut en lamports (réserves virtuelles, produit constant)."""
    if bc.virtual_token_reserves <= 0:
        return None
    return bc.virtual_sol_reserves / bc.virtual_token_reserves


def price_usd_per_token(bc: BondingCurve, sol_price_usd):
    if not curve_consistent(bc) or sol_price_usd is None:
        return None
    price_lamports = price_lamports_per_raw_token(bc)
    if price_lamports is None:
        return None
    return price_lamports * RAW_PER_WHOLE_TOKEN / LAMPORTS_PER_SOL * sol_price_usd


def market_cap(bc: BondingCurve, sol_price_usd):
    """Retourne (mcap_sol, mcap_usd). (None, None) si la courbe est illisible : jamais deviné."""
    if not curve_consistent(bc):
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
