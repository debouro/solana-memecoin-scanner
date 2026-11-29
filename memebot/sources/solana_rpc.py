"""RPC Solana public : état de la bonding curve et signatures récentes (lecture seule)."""

import base64

import requests
from solders.pubkey import Pubkey


class SolanaRpcSource:
    def __init__(self, rpc_url: str, program_id: str, timeout_s: float = 15.0, session=None):
        self.rpc_url = rpc_url
        self.program_id = program_id
        self.timeout = timeout_s
        self.session = session or requests.Session()

    def bonding_curve_address(self, mint: str) -> str:
        program = Pubkey.from_string(self.program_id)
        mint_pk = Pubkey.from_string(mint)
        addr, _ = Pubkey.find_program_address([b"bonding-curve", bytes(mint_pk)], program)
        return str(addr)

    def _post(self, method: str, params: list):
        r = self.session.post(
            self.rpc_url,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=self.timeout,
        )
        r.raise_for_status()
        data = r.json()
        if "error" in data:
            raise RuntimeError(f"{method}: {data['error'].get('message')}")
        return data["result"]

    def get_bonding_curve(self, mint: str):
        """Données brutes (bytes) du compte bonding curve, ou None si le compte n'existe pas."""
        addr = self.bonding_curve_address(mint)
        result = self._post("getAccountInfo", [addr, {"encoding": "base64"}])
        value = result.get("value")
        if value is None:
            return None
        return base64.b64decode(value["data"][0])

    def recent_signatures(self, mint: str, limit: int = 100) -> list:
        addr = self.bonding_curve_address(mint)
        result = self._post("getSignaturesForAddress", [addr, {"limit": limit}])
        return [s["signature"] for s in result]

    def get_transaction(self, signature: str):
        # base64 : compatible transactions versionnées (v0) ; data des instructions en base64
        return self._post("getTransaction", [signature, {"encoding": "base64", "maxSupportedTransactionVersion": 0}])

    def get_bonding_curves(self, mints: list, chunk: int = 100) -> dict:
        """Batch : {mint: bytes | None} via getMultipleAccounts (100 comptes max par appel)."""
        out = {}
        for i in range(0, len(mints), chunk):
            part = mints[i : i + chunk]
            addr_to_mint = {self.bonding_curve_address(m): m for m in part}
            addrs = list(addr_to_mint)
            result = self._post("getMultipleAccounts", [addrs, {"encoding": "base64"}])
            for addr, acc in zip(addrs, result.get("value", [])):
                mint = addr_to_mint.get(addr)
                out[mint] = base64.b64decode(acc["data"][0]) if acc else None
        return out
