"""DexScreener : prix après migration. Limite : 30 adresses par appel."""

import requests


class DexScreenerSource:
    def __init__(self, base_url: str, timeout_s: float = 15.0, max_addresses: int = 30, session=None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout_s
        self.max_addresses = max_addresses
        self.session = session or requests.Session()

    def token_prices(self, addresses: list) -> dict:
        """Retourne {mint: pair} pour les adresses demandées, par paquets de max_addresses."""
        out = {}
        for i in range(0, len(addresses), self.max_addresses):
            chunk = addresses[i : i + self.max_addresses]
            r = self.session.get(
                f"{self.base_url}/tokens/v1/solana/{','.join(chunk)}",
                timeout=self.timeout,
            )
            r.raise_for_status()
            for pair in r.json():
                mint = pair.get("baseToken", {}).get("address")
                if mint:
                    out[mint] = pair
        return out

    def latest_boosted_mints(self, limit: int = 25) -> list:
        """Filet de secours : derniers tokens boostés/profilés (liste 'latest').

        Utilisé comme backfill des nouveaux coins quand l'API pump.fun est indisponible.
        Retourne [{"mint", "name", "symbol"}], uniquement chaîne Solana quand chainId est présent.
        """
        out = []
        for path in ("/token-boosts/latest/v1", "/token-profiles/latest/v1"):
            try:
                r = self.session.get(f"{self.base_url}{path}", timeout=self.timeout)
                r.raise_for_status()
                data = r.json()
            except Exception:
                continue  # un endpoint en panne ne bloque pas l'autre
            if not isinstance(data, list):
                continue
            for item in data:
                if not isinstance(item, dict):
                    continue
                mint = item.get("address") or item.get("mint")
                chain = item.get("chainId")
                if mint and chain in (None, "solana"):
                    out.append({"mint": mint, "name": item.get("name"), "symbol": item.get("symbol")})
            if len(out) >= limit:
                break
        return out[:limit]
