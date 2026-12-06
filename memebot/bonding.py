"""Math pure de la bonding curve pump.fun (programme 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P)."""

import struct
from dataclasses import dataclass

LAMPORTS_PER_SOL = 1_000_000_000
RAW_PER_WHOLE_TOKEN = 1_000_000  # 6 décimales
STANDARD_SUPPLY_RAW = 1_000_000_000_000_000  # 1 milliard de tokens
MAYHEM_SUPPLY_RAW = 2_000_000_000_000_000    # 2 milliards (mode « mayhem »)
STANDARD_VIRTUAL_TOKEN_RESERVES_0 = 1_073_000_000_000_000  # vtr à la création (constante)
STANDARD_VIRTUAL_SOL_RESERVES_0 = 30_000_000_000           # vsr à la création : 30 SOL (preuve de cotation en SOL)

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
    """True si la courbe est standard prouvée : offre 1 Md ET produit constant initial respecté.

    À la création d'une courbe standard : vtr = 1.073e15 et vsr = 30 SOL, donc
    vtr*vsr == 1.073e15 * 30 SOL (k0) à l'arrondi près, à tout moment de la vie de la courbe.
    Si un agent déplace la réserve de SOL (mayhem / coté hors SOL), le produit ne colle plus
    (cas réel Pork Pork : vsr à 159 696 SOL au lieu de ~30) -> non prouvé, mcap vide, jamais devinée.
    """
    if curve_type(bc.token_total_supply) != "standard":
        return False
    if bc.virtual_token_reserves <= 0 or bc.virtual_sol_reserves <= 0:
        return False
    k = bc.virtual_token_reserves * bc.virtual_sol_reserves
    k0 = STANDARD_VIRTUAL_TOKEN_RESERVES_0 * STANDARD_VIRTUAL_SOL_RESERVES_0
    return abs(k - k0) <= 1e-4 * k0


def classify_curve(bc: BondingCurve) -> str:
    """'standard' (prouvée), 'mayhem' (offre 2 Md) ou 'unknown' — enregistrée, jamais devinée.

    Une courbe clôturée (complete=1, réserves à zéro) avec offre 1 Md est un coin standard migré.
    """
    if is_standard_curve(bc):
        return "standard"
    t = curve_type(bc.token_total_supply)
    if t == "mayhem":
        return "mayhem"
    if bc.complete and t == "standard":
        return "standard"  # courbe standard migrée (réserves vidées à la migration)
    return "unknown"


def curve_diag(bc: BondingCurve) -> str:
    """Pourquoi la courbe n'est pas standard prouvée (diagnostic lisible)."""
    if is_standard_curve(bc):
        return "standard prouvée"
    if curve_type(bc.token_total_supply) != "standard":
        return f"supply={bc.token_total_supply} (ni 1 Md ni 2 Md)"
    if bc.virtual_token_reserves <= 0 or bc.virtual_sol_reserves <= 0:
        return f"réserves virtuelles nulles (vtr={bc.virtual_token_reserves}, vsr={bc.virtual_sol_reserves})"
    k = bc.virtual_token_reserves * bc.virtual_sol_reserves
    k0 = STANDARD_VIRTUAL_TOKEN_RESERVES_0 * STANDARD_VIRTUAL_SOL_RESERVES_0
    return (f"produit constant faux de {abs(k - k0) / k0 * 100:.2f} % "
            f"(vtr={bc.virtual_token_reserves}, vsr={bc.virtual_sol_reserves}, k0 attendu={k0})")


RENT_EXEMPT_CURVE_LAMPORTS = 2_039_280  # minimum de rent du compte bonding curve (~0,002 SOL)


SPL_TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"  # pump.fun migre ses mints en Token-2022
ATA_PROGRAM_ID = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"  # Associated Token Program


def token_account_address(owner: str, mint: str, token_program: str = SPL_TOKEN_PROGRAM_ID) -> str:
    """Adresse de l'ATA (compte token) d'un wallet pour un mint.

    token_program : programme du MINT (Tokenkeg classique ou TokenzQd Token-2022) —
    l'ATA Token-2022 se dérive avec TokenzQd dans les seeds, pas Tokenkeg."""
    from solders.pubkey import Pubkey
    return str(Pubkey.find_program_address(
        [bytes(Pubkey.from_string(owner)),
         bytes(Pubkey.from_string(token_program)),
         bytes(Pubkey.from_string(mint))],
        Pubkey.from_string(ATA_PROGRAM_ID),
    )[0])


def parse_mint_authorities(data: bytes):
    """Parse un compte SPL Mint (82 octets) -> (mint_auth, freeze_auth) en base58.

    None = autorité révoquée (COption tag=0). Lève ValueError si le buffer est trop court.
    Layout : [0:4] tag mint_auth, [4:36] mint_auth, [36:44] supply, [44] decimals,
             [45] is_initialized, [46:50] tag freeze_auth, [50:82] freeze_auth."""
    if len(data) < 82:
        raise ValueError("compte mint trop court")
    from .txparse import b58encode

    def coption(off):
        tag = struct.unpack_from("<I", data, off)[0]
        if tag == 0:
            return None
        return b58encode(data[off + 4 : off + 36])

    return coption(0), coption(46)


def fees_paid_sol(account_lamports: int, bc: BondingCurve = None):
    """Fees réellement payées sur la bonding curve (en SOL) = solde compte - rent - real_sol_reserves.

    Depuis la MAJ du programme pump (sept. 2025), les fees (protocole + créateur) sont
    CONSERVÉES sur le compte de la bonding curve et ne partent vers le fee_recipient que via
    les instructions de sweep (notamment à la migration). Donc :
        solde compte = rent + real_sol_reserves + fees_accumulées
    (vérifié on-chain : solde - rent > real_sol_reserves, l'écart = les fees payées).
    Les réserves virtuelles ne sont PAS dans le compte. Passer toujours bc pour avoir les
    vraies fees ; sans bc on retourne le solde-rent (borne haute, trompeuse)."""
    if account_lamports is None:
        return None
    real = bc.real_sol_reserves if bc is not None else 0
    return max(0.0, (account_lamports - RENT_EXEMPT_CURVE_LAMPORTS - real) / LAMPORTS_PER_SOL)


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
