"""Sonde de faisabilité : lire les logs du programme pump.fun en WebSocket (logsSubscribe
`mentions`) au lieu de getTransaction par signature.

Mesure sur une durée donnée (défaut 15 min) le débit de messages de logs du programme
pump.fun sur l'endpoint Helius du .env, et extrapole au jour :
  - si ce débit tient dans les limites WS du tier gratuit -> les logs remplacent avantageusement
    les ~50 getTransaction/décision 12k$ (~237 k crédits Helius/mois économisés) et donnent
    la mcap en flux (le compte bonding curve est dans les accounts de chaque tx) ;
  - sinon on reste sur getSignaturesForAddress + getTransaction (évent. 50 -> 25).

Usage : .venv/bin/python tools/logs_probe.py [--minutes 15] [--tag helius|alchemy]
Aucun effet sur la collecte (lecture seule, 1 connexion WS).
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # racine du repo (run direct)

from memebot.config import Settings

PUMPFUN_PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"


def ws_url_for(http_url: str) -> str:
    return http_url.replace("https://", "wss://").replace("http://", "wss://")


async def probe(ws_url: str, minutes: float) -> None:
    import websockets

    n = 0
    bytes_total = 0
    t0 = time.time()
    async with websockets.connect(ws_url, max_size=10_000_000) as ws:
        await ws.send(json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "logsSubscribe",
            "params": [{"mentions": [PUMPFUN_PROGRAM]}, {"commitment": "confirmed"}],
        }))
        await ws.recv()  # confirmation (subscription id)
        while time.time() - t0 < minutes * 60:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=5)
                n += 1
                bytes_total += len(msg)
            except asyncio.TimeoutError:
                pass
    dt = time.time() - t0
    msg_s = n / dt if dt else 0.0
    print(f"endpoint={ws_url}")
    print(f"messages={n} en {dt:.0f}s -> {msg_s:.2f} msg/s, {bytes_total / 1e6:.1f} Mo")
    print(f"extrapolé : ~{msg_s * 86400:.0f} msg/jour, ~{bytes_total / dt * 86400 / 1e9:.2f} Go/jour")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=15.0)
    ap.add_argument("--tag", default="helius", help="sous-chaîne de l'endpoint RPC à utiliser")
    args = ap.parse_args()
    s = Settings.from_env()
    url = next((u for u in s.solana_rpc_urls if args.tag in u), s.solana_rpc_urls[0])
    asyncio.run(probe(ws_url_for(url), args.minutes))


if __name__ == "__main__":
    main()
