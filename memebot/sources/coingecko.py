"""CoinGecko : prix du SOL en USD (gratuit)."""

import requests


class CoinGeckoSource:
    def __init__(self, base_url: str, timeout_s: float = 15.0, session=None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout_s
        self.session = session or requests.Session()

    def sol_price_usd(self):
        r = self.session.get(
            f"{self.base_url}/simple/price",
            params={"ids": "solana", "vs_currencies": "usd"},
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json()["solana"]["usd"]
