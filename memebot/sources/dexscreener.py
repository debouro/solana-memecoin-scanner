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
