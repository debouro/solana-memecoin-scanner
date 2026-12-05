"""Parsing pur (stdlib) des transactions pump.fun : extraction des trades (buy/sell).

Utilisé pour alimenter la table trades -> signaux (bundles, acheteurs uniques, ventes du créateur).
"""

import base64
import struct

PUMPFUN_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
BUY_DISCRIMINATOR = bytes([102, 6, 61, 18, 1, 218, 235, 234])
SELL_DISCRIMINATOR = bytes([51, 230, 133, 164, 1, 127, 131, 173])
LAMPORTS_PER_SOL = 1_000_000_000
RAW_PER_TOKEN = 1_000_000

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        n = n * 58 + _B58.index(ch)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    pad = len(s) - len(s.lstrip("1"))
    return b"\x00" * pad + raw


def b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(b) - len(b.lstrip(b"\x00"))
    return "1" * pad + out


def ix_data_candidates(ix: dict):
    """Décodages possibles du champ data d'une instruction (base58, base64, ou paire [data, enc])."""
    d = ix.get("data")
    if isinstance(d, (list, tuple)) and len(d) == 2:
        raw = d[0]  # on essaie les deux décodages, le discriminateur choisira
        out = []
        for dec in (b58decode, lambda s: base64.b64decode(s, validate=True)):
            try:
                out.append(dec(raw))
            except Exception:
                pass
        return out
    if isinstance(d, str):
        out = []
        for dec in (b58decode, lambda s: base64.b64decode(s, validate=True)):
            try:
                out.append(dec(d))
            except Exception:
                pass
        return out
    return []


def ix_data(ix: dict) -> bytes:
    """Premier décodage valide du champ data (base58 prioritaire, sinon base64)."""
    cands = ix_data_candidates(ix)
    return cands[0] if cands else b""


def parse_trade_tx(tx: dict, program_id: str = PUMPFUN_PROGRAM_ID):
    """Extrait les trades pump.fun d'une transaction RPC (format JSON standard).

    Retourne [{side, sol_amount, token_amount, trader, is_bundle}] ([] si pas un trade).
    Le trader = premier signataire (payeur des frais) ; le côté/achat vient du discriminateur
    d'instruction ; is_bundle si plusieurs instructions pump.fun dans la même tx.
    """
    meta = tx.get("meta") or {}
    txobj = tx.get("transaction") or {}
    if isinstance(txobj, list):
        # encodages base64/base58 : transaction = [signatures, message]
        msg = txobj[1] if len(txobj) > 1 and isinstance(txobj[1], dict) else {}
    else:
        # encodage json/jsonParsed : transaction = {"signatures": ..., "message": ...}
        msg = txobj.get("message") or {}
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in msg.get("accountKeys", [])]
    trader = keys[0] if keys else None
    pre = (meta.get("preBalances") or [0])[0]
    post = (meta.get("postBalances") or [0])[0]
    sol_delta = (post - pre) / LAMPORTS_PER_SOL

    ixs = list(msg.get("instructions", []))
    for inner in meta.get("innerInstructions", []):
        ixs.extend(inner.get("instructions", []))

    pump_ixs = [ix for ix in ixs if ix.get("programId") == program_id]
    if not pump_ixs:
        return []
    bundle = len(pump_ixs) > 1
    fee = (meta.get("fee") or 5000) / LAMPORTS_PER_SOL

    trades = []
    for ix in pump_ixs:
        for data in ix_data_candidates(ix):
            if len(data) >= 8 and data[:8] in (BUY_DISCRIMINATOR, SELL_DISCRIMINATOR):
                amount = struct.unpack_from("<Q", data, 8)[0] if len(data) >= 16 else 0
                second = struct.unpack_from("<Q", data, 16)[0] if len(data) >= 24 else 0
                if data[:8] == BUY_DISCRIMINATOR:
                    trades.append({"side": "buy", "token_amount": amount / RAW_PER_TOKEN,
                                   "sol_amount": second / LAMPORTS_PER_SOL})
                else:
                    trades.append({"side": "sell", "token_amount": amount / RAW_PER_TOKEN,
                                   "sol_amount": abs(sol_delta) if sol_delta > 0 else 0.0})
                break
    if not trades:
        # repli robuste : compte avec la plus forte variation de solde SOL (le vrai acheteur/vendeur,
        # pas forcément le payeur en cas de bundle/CPI) ; fee ~0.000005 SOL
        pre_b = meta.get("preBalances") or []
        post_b = meta.get("postBalances") or []
        deltas = [(p - q) for p, q in zip(post_b, pre_b)]
        fee_lamports = meta.get("fee") or 5000
        if deltas:
            i_min = min(range(len(deltas)), key=lambda i: deltas[i])
            i_max = max(range(len(deltas)), key=lambda i: deltas[i])
            if deltas[i_min] < -fee_lamports:
                trader = keys[i_min] if i_min < len(keys) else trader
                trades.append({"side": "buy", "token_amount": None,
                               "sol_amount": (-deltas[i_min] - fee_lamports) / LAMPORTS_PER_SOL})
            elif deltas[i_max] > 0:
                trader = keys[i_max] if i_max < len(keys) else trader
                trades.append({"side": "sell", "token_amount": None,
                               "sol_amount": deltas[i_max] / LAMPORTS_PER_SOL})
    return [{"side": t["side"], "sol_amount": t["sol_amount"], "token_amount": t["token_amount"],
             "trader": trader, "is_bundle": bundle} for t in trades]
