"""Gateways IPFS publics avec failover (lecture des métadonnées pump.fun).

ipfs.io et dweb.link sont sunsetés pour l'accès programmatique depuis le 2026-09-21
(HTTP 429 "service worker gateway only") : on utilise Pinata / Aleph / Filebase, en round-robin.
"""

import re

import requests

DEFAULT_GATEWAYS = (
    "https://gateway.pinata.cloud",
    "https://ipfs.aleph.cloud",
    "https://ipfs.filebase.io",
)

_CID_RE = re.compile(r"ipfs(?:://|/)([a-zA-Z0-9]{40,})")


def extract_cid(uri: str):
    """Extrait le CID d'une URI ipfs://CID, https://ipfs.io/ipfs/CID, https://<gw>/ipfs/CID... (None si absent)."""
    if not uri:
        return None
    m = _CID_RE.search(uri)
    return m.group(1) if m else None


class IpfsGatewaySource:
    def __init__(self, gateways=DEFAULT_GATEWAYS, timeout_s: float = 15.0, session=None):
        if isinstance(gateways, str):
            gateways = [g.strip() for g in gateways.split(",") if g.strip()]
        self.gateways = [g.rstrip("/") for g in gateways]
        self.timeout = timeout_s
        self.session = session or requests.Session()
        self._next = 0

    def fetch_json(self, uri: str):
        """GET <gateway>/ipfs/<CID> en failover ; lève la dernière erreur si tout échoue."""
        cid = extract_cid(uri)
        if not cid:
            raise ValueError(f"pas de CID IPFS dans {uri!r}")
        last_exc = None
        for i in range(len(self.gateways)):
            base = self.gateways[(self._next + i) % len(self.gateways)]
            try:
                r = self.session.get(f"{base}/ipfs/{cid}", timeout=self.timeout)
                r.raise_for_status()
                data = r.json()
                self._next = (self._next + i + 1) % len(self.gateways)  # répartit la charge
                return data
            except Exception as exc:  # 429/530/timeout sur ce gateway -> on essaie le suivant
                last_exc = exc
        raise last_exc
