"""API RugCheck (https://api.rugcheck.xyz) — rapport de sécurité token, GRATUIT et sans clé.

GET /v1/tokens/{mint}/report/summary -> {score, risks[], lpLockedPct, ...}
- score : 0-100+, PLUS IL EST HAUT PLUS C'EST RISQUÉ (0 = sûr). C'est un VERDICT calculé
  par RugCheck à partir des données on-chain (authorités mint/freeze, LP lock, concentration
  des holders, insiders) — le /report complet renvoie aussi les données brutes.
- On n'appelle que le /summary, et UNIQUEMENT à la décision 12k$ (~160 appels/jour,
  très sous les rate limits du free tier). 0 crédit RPC.
"""

import requests

BASE_URL = "https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary"


def fetch_summary(mint: str, timeout_s: float = 10.0, session=None) -> dict:
    """Résumé RugCheck d'un mint. Retourne {score, risks: [str], lpLockedPct} ou
    lève en cas d'erreur HTTP/réseau (l'appelant journalise et met None)."""
    http = session or requests
    r = http.get(BASE_URL.format(mint=mint), timeout=timeout_s)
    r.raise_for_status()
    data = r.json()
    risks = []
    for rk in data.get("risks") or []:
        risks.append(rk if isinstance(rk, str) else str(rk.get("message") or rk))
    return {
        "score": data.get("score"),
        "risks": risks,
        "lpLockedPct": data.get("lpLockedPct"),
    }
