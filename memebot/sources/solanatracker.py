"""Solana Tracker Data API (plan gratuit : 2 500 req/mo, 3 rps) — filet de découverte.

GET https://data.solanatracker.io/tokens/latest (header x-api-key) renvoie les derniers
tokens Solana indexés ; on filtre ceux du launchpad pump.fun et on les transforme en events
au format handle_new_token. Sert à rattraper les créations manquées quand le WS PumpPortal
gratuit est throttlé/down (l'API frontend pump.fun étant hors service).
"""

import time

import requests

BASE = "https://data.solanatracker.io"


def _pump_markers(tok: dict) -> list:
    """Toutes les chaînes candidates indiquant le launchpad (token + pools)."""
    markers = []
    for k in ("market", "launchpad", "pool", "dex", "type", "curve_type", "source", "description"):
        v = tok.get(k)
        if isinstance(v, str) and v:
            markers.append(v)
    pools = tok.get("pools") or []
    if isinstance(pools, list):
        for p in pools:
            if not isinstance(p, dict):
                continue
            for k in ("market", "pool", "dex", "name", "type", "source", "id"):
                v = p.get(k)
                if isinstance(v, str) and v:
                    markers.append(v)
    return markers


def _looks_pumpfun(tok: dict) -> bool:
    """True si le token est pump.fun. Deux signaux :
    - un marker contient 'pump' (pumpfun, pump.fun, pumpswap...) + fallback récursif
      borné sur les valeurs string de 'pools' ;
    - OU le mint se termine par 'pump' (vanity suffix signature de pump.fun — dans le
      payload /tokens/latest, pools/market sont souvent null, le suffixe est le seul
      signal fiable). Les faux positifs éventuels n'ont pas de bonding curve pump.fun
      et ne franchiront jamais le seuil 12k chez nous."""
    for m in _pump_markers(tok):
        if "pump" in m.lower():
            return True
    pools = tok.get("pools")
    stack = [pools] if isinstance(pools, (list, dict)) else []
    seen = 0
    while stack and seen < 200:
        node = stack.pop()
        seen += 1
        if isinstance(node, str):
            if "pump" in node.lower():
                return True
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    mint = str(tok.get("mint") or tok.get("address") or "")
    return mint.lower().endswith("pump")


def _parse_risk_payload(d) -> dict:
    """Parse un payload risk ST -> {'score': float|None, 'flags': [str]}.
    Tolérant : nombre brut, {'score':..}, {'riskScore':..}, {'risk': {'score':.., 'risks':[...]}}..."""
    if d is None:
        return {"score": None, "flags": []}
    if isinstance(d, (int, float)):
        return {"score": float(d), "flags": []}
    if not isinstance(d, dict):
        return {"score": None, "flags": []}
    score = d.get("score", d.get("riskScore", d.get("risk_score")))
    if score is None and isinstance(d.get("risk"), dict):
        score = d["risk"].get("score", d["risk"].get("riskScore"))
    if score is None and isinstance(d.get("risk"), (int, float)):
        score = d["risk"]
    flags = d.get("flags") or d.get("riskFlags") or d.get("risk_flags") or d.get("risks") or d.get("risks_list") or []
    if isinstance(flags, dict):
        flags = flags.get("flags") or flags.get("risks") or []
    if isinstance(d.get("risk"), dict):
        rf = d["risk"].get("risks") or d["risk"].get("flags") or []
        if rf and not flags:
            flags = rf
    return {"score": float(score) if score is not None else None,
            "flags": [str(f)[:120] for f in flags][:8]}


class SolanaTrackerClient:
    def __init__(self, api_key: str, timeout_s: float = 15.0, session=None):
        self.api_key = api_key
        self.timeout = timeout_s
        self.session = session or requests.Session()
        self.last_stats = {"items": 0, "matched": 0, "markers": []}
        self.on_request = None  # callback appelé après chaque requête HTTP (comptage budget)

    def _get(self, url: str, params=None, kind: str = "risk") -> "requests.Response":
        r = self.session.get(url, params=params, headers={"x-api-key": self.api_key},
                             timeout=self.timeout)
        if self.on_request is not None:
            try:
                self.on_request(kind)
            except TypeError:
                try:
                    self.on_request()
                except Exception:
                    pass
            except Exception:
                pass
        r.raise_for_status()
        return r

    def latest_pumpfun_events(self, limit: int = 100) -> list:
        """Derniers tokens, filtrés sur le launchpad pump.fun -> events format handle_new_token."""
        r = self._get(f"{BASE}/tokens/latest", params={"limit": min(limit, 100)}, kind="backfill")
        data = r.json()
        items = data if isinstance(data, list) else (data.get("tokens") or data.get("data") or [])
        out = []
        markers_seen = set()
        for it in items:
            # schéma réel observé : [{"token": {"mint": ..., "name": ..., "description": "Pump AMM",
            #                                  "creation": {"creator": ..., "created_tx": ...}},
            #                         "pools": [...], "risk": {...}, "events": ..., ...}]
            # -> pools/risk sont au NIVEAU ITEM, pas dans token. On merge pour la détection.
            tok = it.get("token") if isinstance(it.get("token"), dict) else it
            merged = dict(it) if isinstance(it, dict) else {}
            merged.update(tok)
            mint = tok.get("mint") or tok.get("address")
            if not mint:
                continue
            markers = _pump_markers(merged)
            markers_seen.update(m.lower() for m in markers)
            if not _looks_pumpfun(merged):
                continue
            creation = tok.get("creation") or {}
            ts = creation.get("timestamp") or tok.get("created_timestamp") or tok.get("createdAt") or 0
            if isinstance(ts, (int, float)) and ts > 1e11:
                ts = ts / 1000.0  # ms -> s
            out.append({
                "mint": mint,
                "name": tok.get("name"),
                "symbol": tok.get("symbol"),
                "traderPublicKey": creation.get("creator") or tok.get("creator") or tok.get("deployer") or "",
                "timestamp": ts or time.time(),
                "pool": "pump",
                "txType": "create",
                "source": "solanatracker_backfill",
                "is_mayhem_mode": bool(
                    tok.get("is_mayhem_mode")
                    or "mayhem" in str(tok.get("curve_type") or tok.get("type") or "").lower()
                ),
                # risk inline gratuit (déjà payé par cet appel) -> réutilisé à la décision
                "st_risk": _parse_risk_payload(it.get("risk") if isinstance(it, dict) else None),
            })
        self.last_stats = {
            "items": len(items),
            "matched": len(out),
            "markers": sorted(markers_seen)[:20],
        }
        return out

    def token_risk(self, mint: str) -> dict:
        """GET /tokens/{mint} -> {'score': 0-10 (higher=riskier), 'flags': [...]}.
        Même plan gratuit que /tokens/latest (x-api-key)."""
        r = self._get(f"{BASE}/tokens/{mint}")
        d = r.json()
        if isinstance(d, dict) and isinstance(d.get("risk"), (dict, int, float)):
            return _parse_risk_payload(d["risk"])
        if isinstance(d, dict) and "token" in d and isinstance(d["token"], dict):
            d = d["token"]
        return _parse_risk_payload(d)
