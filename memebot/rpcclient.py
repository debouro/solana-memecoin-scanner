"""Client JSON-RPC Solana : round-robin sur plusieurs endpoints publics, retry+backoff sur 429/5xx,
pacing minimal entre appels. stdlib + session injectable (testable sans réseau)."""

import threading
import time
from urllib.parse import urlparse


class RpcError(RuntimeError):
    pass


def _host_label(url: str) -> str:
    """Clé lisible de l'endpoint pour les compteurs d'usage (ex: 'helius', 'alchemy')."""
    host = urlparse(url).netloc.lower()
    for tag in ("helius", "alchemy", "publicnode", "mainnet-beta"):
        if tag in host:
            return tag
    return host.split(":")[0][:24] or "rpc"


class RpcClient:
    def __init__(self, urls, session, timeout=15.0, max_retries=1, min_interval=0.1):
        self.urls = [urls] if isinstance(urls, str) else list(urls)
        self.session = session
        self.timeout = timeout
        self.max_retries = max_retries
        self.min_interval = min_interval
        self._idx = 0
        self._last = 0.0
        self._lock = threading.Lock()  # appels potentiellement parallèles (batchs concurrents)
        # compteurs d'usage par méthode@endpoint ("getTransaction@helius": 12, "...#err": 3)
        self.usage = {}

    def _bump(self, key: str):
        with self._lock:
            self.usage[key] = self.usage.get(key, 0) + 1

    def _ordered_urls(self, prefer=None):
        if prefer:
            matching = [u for u in self.urls if prefer in u]
            others = [u for u in self.urls if prefer not in u]
            return matching + others  # le préféré d'abord, le reste en secours
        return self.urls

    def _next_url(self, prefer=None):
        with self._lock:
            ordered = self._ordered_urls(prefer)
            url = ordered[self._idx % len(ordered)]
            self._idx += 1
            return url

    def _pace(self):
        with self._lock:
            gap = time.time() - self._last
            if gap < self.min_interval:
                time.sleep(self.min_interval - gap)
            self._last = time.time()

    def post(self, method: str, params: list, prefer: str = None):
        """POST JSON-RPC. Retry avec backoff sur 429/5xx/erreur réseau (endpoint suivant à chaque fois).
        `prefer` = sous-chaîne du host préféré (ex: "helius") : essayé d'abord, les autres en secours.
        Une erreur JSON-RPC valide ("error") est levée immédiatement, sans retry."""
        last_exc = None
        last_url = self.urls[0]
        ordered = self._ordered_urls(prefer)
        for attempt in range(self.max_retries + 1):
            self._pace()
            if prefer:
                url = ordered[attempt % len(ordered)]  # préféré d'abord, puis les autres en secours
            else:
                url = self._next_url()  # round-robin persistant entre appels
            last_url = url
            try:
                r = self.session.post(
                    url,
                    json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    timeout=self.timeout,
                )
            except Exception as exc:
                last_exc = exc
                time.sleep(0.3 * (2 ** attempt))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                last_exc = RpcError(f"HTTP {r.status_code} depuis {url}")
                time.sleep(0.3 * (2 ** attempt))
                continue
            try:
                r.raise_for_status()
                data = r.json()
            except Exception as exc:
                # 4xx (403 / page HTML de blocage IP) ou corps non-JSON (réponse vide) :
                # on NE fait pas échouer l'appel — on essaie l'endpoint suivant.
                last_exc = exc if isinstance(exc, RpcError) else RpcError(
                    f"{method}: réponse invalide depuis {url}: {exc}")
                time.sleep(0.3 * (2 ** attempt))
                continue
            if "error" in data:
                self._bump(f"{method}@{_host_label(url)}#rpc_error")
                raise RpcError(f"{method}: {data['error'].get('message')}")
            self._bump(f"{method}@{_host_label(url)}")
            return data["result"]
        if last_exc is not None:
            self._bump(f"{method}@{_host_label(last_url)}#fail")
        raise last_exc
