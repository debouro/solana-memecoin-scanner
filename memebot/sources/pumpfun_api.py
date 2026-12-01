"""API HTTP publique du frontend pump.fun : liste des derniers coins créés.

Backfill de secours quand le WebSocket PumpPortal est indisponible (HTTP 502, quota) :
aucun nouveau coin n'est perdu pendant une panne du flux WS. L'insertion est idempotente
(INSERT OR IGNORE côté db), donc WS + backfill peuvent tourner en parallèle sans doublon.
"""

import time

import requests


class PumpFunApiSource:
    def __init__(self, base_url: str, timeout_s: float = 15.0, session=None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout_s
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; memebot-paper/1.0)"})

    def latest_coins(self, limit: int = 100, offset: int = 0) -> list:
        """Page de coins triés par date de création décroissante."""
        r = self.session.get(
            f"{self.base_url}/coins",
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
        return data if isinstance(data, list) else []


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
