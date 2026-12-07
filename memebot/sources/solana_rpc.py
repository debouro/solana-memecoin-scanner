"""RPC Solana public : état de la bonding curve et signatures récentes (lecture seule).

Les appels passent par RpcClient : round-robin multi-endpoints + retry/backoff sur 429.
"""

import base64

import requests
from solders.pubkey import Pubkey

from ..rpcclient import RpcClient, RpcError


class SolanaRpcSource:
    def __init__(self, rpc_urls, program_id: str, timeout_s: float = 15.0, session=None):
        self.client = RpcClient(rpc_urls, session or requests.Session(), timeout=timeout_s)
        self.program_id = program_id
        self.timeout = timeout_s

    def bonding_curve_address(self, mint: str) -> str:
        program = Pubkey.from_string(self.program_id)
        mint_pk = Pubkey.from_string(mint)
        addr, _ = Pubkey.find_program_address([b"bonding-curve", bytes(mint_pk)], program)
        return str(addr)

    def _post(self, method: str, params: list, prefer: str = None):
        return self.client.post(method, params, prefer=prefer)

    def get_bonding_curve(self, mint: str):
        """Données brutes (bytes) du compte bonding curve, ou None si le compte n'existe pas."""
        addr = self.bonding_curve_address(mint)
        result = self._post("getAccountInfo", [addr, {"encoding": "base64"}], prefer="alchemy")
        value = result.get("value")
        if value is None:
            return None
        return base64.b64decode(value["data"][0])

    def recent_signatures(self, mint: str, limit: int = 100, until: str = None, prefer: str = "helius") -> list:
        """Signatures du compte courbe, les plus récentes d'abord (transactions en ERREUR exclues).
        `until` = curseur de marche arrière (pagination) pour récupérer l'historique même tard."""
        return [s["signature"] for s in self.recent_signatures_meta(mint, limit=limit, until=until, prefer=prefer)
                if not s.get("err")]

    def recent_signatures_meta(self, mint: str, limit: int = 100, until: str = None, prefer: str = "helius") -> list:
        """Entrées complètes de getSignaturesForAddress : [{signature, slot, blockTime, err}, ...],
        les plus récentes d'abord. Sert au backfill de décision (sigs_total, launch_burst)."""
        addr = self.bonding_curve_address(mint)
        opts = {"limit": limit}
        if until:
            opts["until"] = until
        result = self._post("getSignaturesForAddress", [addr, opts], prefer=prefer)
        return result or []

    def get_transaction(self, signature: str, prefer: str = "helius"):
        # jsonParsed : la tx est renvoyée en JSON parsé (accountKeys en objets, data des instructions
        # en paire [base64, "base64"]) — indispensable pour lire les instructions pump.fun.
        # pump.fun émet des tx v1 -> maxSupportedTransactionVersion=1, avec repli sur 0.
        for mstv in (1, 0):
            try:
                return self._post("getTransaction", [signature, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": mstv}], prefer=prefer)
            except RpcError as exc:
                if "version" in str(exc).lower() and mstv == 1:
                    continue
                raise
        raise RpcError("getTransaction: aucune version supportée")

    def get_account_lamports(self, addr: str):
        """Lamports du compte (solde SOL) — sert à lire les fees payés sur la bonding curve."""
        result = self._post("getAccountInfo", [addr, {"encoding": "base64"}], prefer="alchemy")
        value = result.get("value")
        return value.get("lamports") if value else None

    def get_account_owner(self, addr: str, prefer: str = "helius") -> str | None:
        """Programme propriétaire d'un compte (ex: Tokenkeg vs TokenzQd pour savoir
        comment dériver les ATA du mint) — 1 crédit."""
        result = self._post("getAccountInfo", [addr, {"encoding": "base64"}], prefer=prefer)
        value = result.get("value")
        return value.get("owner") if value else None

    def get_token_accounts_by_mint(self, mint: str, token_program: str = None,
                                   limit: int = 1000, prefer: str = "helius") -> list:
        """TOUS les comptes token d'un mint via DAS getProgramAccounts (Helius free : 10 crédits,
        2 req/s) : filtre memcmp sur le mint (offset 0) UNIQUEMENT — PAS de dataSize 165 :
        les comptes Token-2022 avec extensions font plus de 165 octets et seraient exclus
        (sous-comptage des holders, creator_share_chain à 0). Le layout de base (mint/owner/
        amount) est aux mêmes offsets avec ou sans extensions.
        Retourne [{owner (base58, data[32:64]), amount_raw (u64 LE, data[64:72])}].
        Sert à holders_chain (nb de holders) à la décision — Phase 2.1 du brief."""
        from ..bonding import TOKEN_2022_PROGRAM_ID
        from ..txparse import b58encode
        prog = token_program or TOKEN_2022_PROGRAM_ID  # pump.fun = Token-2022
        result = self._post("getProgramAccounts", [
            prog,
            {"encoding": "base64", "limit": limit,
             "filters": [{"memcmp": {"offset": 0, "bytes": mint}}]},
        ], prefer=prefer)
        out = []
        for entry in result or []:
            acc = entry.get("account") or {}
            data = acc.get("data") or ["", "base64"]
            raw = base64.b64decode(data[0]) if data and data[0] else b""
            if len(raw) < 72:
                continue
            out.append({"owner": b58encode(raw[32:64]),
                        "amount_raw": int.from_bytes(raw[64:72], "little")})
        return out

    def get_token_largest_accounts(self, mint: str, limit: int = 20, prefer: str = "helius") -> list:
        """Top comptes du mint : [{"address", "amount_raw"}] (getTokenLargestAccounts, ~10 crédits).

        Sert à lire la concentration des holders directement on-chain (audit / top10 exact),
        sans dépendre de l'historique de trades collecté. Exclure soi-même le compte bonding
        curve (il détient la supply non vendue)."""
        result = self._post("getTokenLargestAccounts", [mint, {"commitment": "finalized"}], prefer=prefer)
        out = []
        for acc in result.get("value", [])[:limit]:
            out.append({"address": acc.get("address"), "amount_raw": int(acc.get("amount", "0"))})
        return out

    def get_token_account_balance(self, ata: str, prefer: str = "helius") -> int:
        """Solde brut (raw) d'un compte token ATA — 1 crédit."""
        result = self._post("getTokenAccountBalance", [ata, {"commitment": "finalized"}], prefer=prefer)
        return int(result.get("value", {}).get("amount", "0"))

    def get_mint_authorities(self, mint: str):
        """(mint_auth, freeze_auth) en base58 ; None = autorité révoquée.

        1 seul getAccountInfo sur le compte du mint (coût ~1 crédit) — appelé uniquement
        au franchissement du seuil de décision. Lève ValueError si le compte n'est pas
        un Mint (owner inattendu).
        Les mints pump.fun sont en TOKEN-2022 (TokenzQd...) : le layout de base du Mint
        (mint_authority/supply/decimals/is_initialized/freeze_authority sur les 82
        premiers octets) est identique au SPL Token, extensions ajoutées après —
        parse_mint_authorities fonctionne donc pour les deux programmes."""
        from ..bonding import SPL_TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID, parse_mint_authorities
        result = self._post("getAccountInfo", [mint, {"encoding": "base64"}], prefer="alchemy")
        value = result.get("value")
        if not value:
            raise ValueError(f"compte mint inexistant: {mint}")
        if value.get("owner") not in (SPL_TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID):
            raise ValueError(f"owner inattendu pour le mint {mint}: {value.get('owner')}")
        return parse_mint_authorities(base64.b64decode(value["data"][0]))

    def get_wallet_balances(self, pubkeys: list, chunk: int = 100) -> dict:
        """{pubkey: lamports} via getMultipleAccounts (batch) — pour le % de wallets 'dust'."""
        out = {}
        for i in range(0, len(pubkeys), chunk):
            part = pubkeys[i : i + chunk]
            result = self._post("getMultipleAccounts", [part, {"encoding": "base64"}], prefer="alchemy")
            for pk, acc in zip(part, result.get("value", [])):
                out[pk] = acc.get("lamports") if acc else 0
        return out

    def get_bonding_curves(self, mints: list, chunk: int = 100) -> dict:
        """Batch : {mint: bytes | None} via getMultipleAccounts (100 comptes max par appel)."""
        out = {}
        for i in range(0, len(mints), chunk):
            part = mints[i : i + chunk]
            addr_to_mint = {self.bonding_curve_address(m): m for m in part}
            addrs = list(addr_to_mint)
            result = self._post("getMultipleAccounts", [addrs, {"encoding": "base64"}], prefer="alchemy")
            for addr, acc in zip(addrs, result.get("value", [])):
                mint = addr_to_mint.get(addr)
                out[mint] = base64.b64decode(acc["data"][0]) if acc else None
        return out
