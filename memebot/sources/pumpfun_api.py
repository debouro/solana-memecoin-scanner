"""API HTTP publique du frontend pump.fun : liste des derniers coins créés.

Backfill de secours quand le WebSocket PumpPortal est indisponible (HTTP 502, quota) :
aucun nouveau coin n'est perdu pendant une panne du flux WS. L'insertion est idempotente
(INSERT OR IGNORE côté db), donc WS + backfill peuvent tourner en parallèle sans doublon.
"""

import time

import requests


class PumpFunApiSource:
    """Plusieurs base URLs possibles : failover + round-robin (si l'une renvoie 530/502, on prend la suivante)."""

    def __init__(self, base_urls, timeout_s: float = 15.0, session=None):
        if isinstance(base_urls, str):
            base_urls = [base_urls]
        self.base_urls = [u.rstrip("/") for u in base_urls if u.strip()]
        self.timeout = timeout_s
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; memebot-paper/1.0)"})
        self._next = 0

    def latest_coins(self, limit: int = 100, offset: int = 0) -> list:
        """Page de coins triés par date de création décroissante. Lève la dernière erreur si tout échoue."""
        last_exc = None
        for i in range(len(self.base_urls)):
            base = self.base_urls[(self._next + i) % len(self.base_urls)]
            try:
                r = self.session.get(
                    f"{base}/coins",
                    params={
                        "offset": offset,
                        "limit": limit,
                        "sort": "created_timestamp",
                        "order": "DESC",
                        "includeNsfw": "true",
                    },
                    timeout=self.timeout,
                )
                r.raise_for_status()
                data = r.json()
                self._next = (self._next + i + 1) % len(self.base_urls)  # répartit la charge entre miroirs
                return data if isinstance(data, list) else []
            except Exception as exc:  # 530/502/timeout sur ce miroir -> on essaie le suivant
                last_exc = exc
        raise last_exc


def coin_to_event(coin: dict) -> dict:
    """Adapte une entrée de l'API frontend au format d'événement attendu par handle_new_token."""
    ts = coin.get("created_timestamp") or 0
    if ts > 1e11:  # l'API renvoie des millisecondes (epoch s ~1.8e9, ms ~1.8e12) -> secondes
        ts = ts / 1000.0
    return {
        "mint": coin.get("mint"),
        "name": coin.get("name"),
        "symbol": coin.get("symbol"),
        "traderPublicKey": coin.get("creator"),
        "timestamp": ts or time.time(),
        "pool": "pump",  # l'API frontend ne liste que des coins pump.fun
        "uri": coin.get("uri") or coin.get("image_uri") or coin.get("metadata_uri"),
        "is_mayhem_mode": bool(coin.get("is_mayhem_mode") or coin.get("mayhem_mode")),
        "source": "http_backfill",
    }
