"""Solana Tracker Data API (plan gratuit : 2 500 req/mo, 3 rps) — filet de découverte.

GET https://data.solanatracker.io/tokens/latest (header x-api-key) renvoie les derniers
tokens Solana indexés ; on filtre ceux du launchpad pump.fun et on les transforme en events
au format handle_new_token. Sert à rattraper les créations manquées quand le WS PumpPortal
gratuit est throttlé/down (l'API frontend pump.fun étant hors service).
"""

import time

import requests

BASE = "https://data.solanatracker.io"


class SolanaTrackerClient:
    def __init__(self, api_key: str, timeout_s: float = 15.0, session=None):
        self.api_key = api_key
        self.timeout = timeout_s
        self.session = session or requests.Session()

    def latest_pumpfun_events(self, limit: int = 100) -> list:
        """Derniers tokens, filtrés sur le launchpad pump.fun -> events format handle_new_token."""
        r = self.session.get(
            f"{BASE}/tokens/latest",
            params={"limit": min(limit, 100)},
            headers={"x-api-key": self.api_key},
            timeout=self.timeout,
        )
        r.raise_for_status()
        data = r.json()
        items = data if isinstance(data, list) else (data.get("tokens") or data.get("data") or [])
        out = []
        for it in items:
            # schéma observé : [{"token": {"mint": ..., "creation": {"creator": ..., "timestamp": ...},
            #                                "pools": [{"market": "pumpfun"...}], ...}}]
            tok = it.get("token") if isinstance(it.get("token"), dict) else it
            mint = tok.get("mint") or tok.get("address")
            if not mint:
                continue
            pools = tok.get("pools") or []
            market = str(tok.get("market") or tok.get("launchpad") or "").lower()
            if not market:
                market = " ".join(str(p.get("market") or p.get("pool") or p.get("dex") or "") for p in pools).lower()
            if "pump" not in market:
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
            })
        return out

    def token_risk(self, mint: str) -> dict:
        """GET /tokens/{mint} -> {'score': 0-10 (higher=riskier), 'flags': [...]}.
        Même plan gratuit que /tokens/latest (x-api-key)."""
        r = self.session.get(f"{BASE}/tokens/{mint}", headers={"x-api-key": self.api_key},
                             timeout=self.timeout)
        r.raise_for_status()
        d = r.json()
        if isinstance(d, dict) and "token" in d and isinstance(d["token"], dict):
            d = d["token"]
        score = d.get("riskScore", d.get("risk_score", d.get("risk", {})))
        if isinstance(score, dict):
            score = score.get("score")
        flags = d.get("riskFlags") or d.get("risk_flags") or d.get("risks") or []
        if isinstance(flags, dict):
            flags = flags.get("flags") or []
        return {"score": float(score) if score is not None else None,
                "flags": [str(f)[:120] for f in flags][:8]}
