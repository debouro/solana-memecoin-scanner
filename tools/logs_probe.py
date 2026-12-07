"""Sonde de faisabilité : lire les logs du programme pump.fun en WebSocket (logsSubscribe
`mentions`) au lieu de getTransaction par signature.

Mesure sur une durée donnée (défaut 15 min) le débit de messages de logs du programme
pump.fun sur l'endpoint Helius du .env, et extrapole au jour :
  - si ce débit tient dans les limites WS du tier gratuit -> les logs remplacent avantageusement
    les ~50 getTransaction/décision 12k$ (~237 k crédits Helius/mois économisés) et donnent
    la mcap en flux (le compte bonding curve est dans les accounts de chaque tx) ;
  - sinon on reste sur getSignaturesForAddress + getTransaction (évent. 50 -> 25).

Usage : .venv/bin/python tools/logs_probe.py [--minutes 15] [--tag helius|alchemy]
       .venv/bin/python tools/logs_probe.py --per-coin [--limit 20] [--minutes 10]

Mode --per-coin : une SEULE connexion WS avec une logsSubscribe par bonding curve des
derniers coins à 12k$ (mentions=[PDA courbe]) -> mesure le débit réel de logs PAR COIN suivi.
La DB est ouverte en lecture seule (mode=ro). Aucun effet sur la collecte.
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


def recent_decision_mints(db_path: str, limit: int = 20, hours: float = 24.0) -> list:
    """Derniers mints passés à 12k$ (snapshots), DB ouverte en LECTURE SEULE."""
    import sqlite3
    import time

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT mint FROM snapshots WHERE trigger='mcap_12000' AND ts > ? "
            "ORDER BY ts DESC LIMIT ?",
            (time.time() - hours * 3600, limit),
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


def curve_pda(mint: str, program_id: str) -> str:
    from solders.pubkey import Pubkey

    addr, _ = Pubkey.find_program_address(
        [b"bonding-curve", bytes(Pubkey.from_string(mint))], Pubkey.from_string(program_id)
    )
    return str(addr)


async def probe_per_coin(ws_url: str, mints: list, program_id: str, minutes: float) -> None:
    """Une connexion WS, une logsSubscribe mentions=[courbe] par mint. Compte les
    notifications reçues par subscription -> débit de logs PAR COIN suivi."""
    import websockets

    pdas = [curve_pda(m, program_id) for m in mints]
    pda2mint = dict(zip(pdas, mints))
    counts: dict = {}   # subscription id -> nb de notifications
    sub2mint: dict = {}
    errors = 0
    async with websockets.connect(ws_url, max_size=10_000_000) as ws:
        for i, pda in enumerate(pdas):
            await ws.send(json.dumps({
                "jsonrpc": "2.0", "id": 1000 + i, "method": "logsSubscribe",
                "params": [{"mentions": [pda]}, {"commitment": "confirmed"}],
            }))
        t0 = time.time()
        while time.time() - t0 < minutes * 60:
            try:
                msg = await asyncio.wait_for(ws.recv(), timeout=5)
            except asyncio.TimeoutError:
                continue
            try:
                data = json.loads(msg)
            except ValueError:
                continue
            if "id" in data and "result" in data and 1000 <= data["id"] < 1000 + len(pdas):
                sub2mint[data["result"]] = pda2mint[pdas[data["id"] - 1000]]  # confirmation
            elif "error" in data:
                errors += 1
            elif data.get("method") == "logsNotification":
                sub = data["params"].get("subscription")
                counts[sub] = counts.get(sub, 0) + 1
    dt = time.time() - t0
    total = sum(counts.values())
    print(f"endpoint={ws_url}")
    print(f"{len(mints)} coins suivis, {errors} erreurs de subscription, {dt:.0f}s de mesure")
    print(f"TOTAL: {total} logs -> {total / dt:.2f} msg/s, ~{total / dt * 86400:.0f} msg/jour pour cet échantillon")
    per = sorted(((counts.get(s, 0), m) for s, m in sub2mint.items()), reverse=True)
    for n, m in per[:10]:
        print(f"  {n:5d} logs  {m[:16]}...  ({n / dt * 60:.2f}/min)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=15.0)
    ap.add_argument("--tag", default="helius", help="sous-chaîne de l'endpoint RPC à utiliser")
    ap.add_argument("--per-coin", action="store_true",
                    help="logsSubscribe par bonding curve des derniers coins 12k$ (1 connexion WS)")
    ap.add_argument("--limit", type=int, default=20, help="nb de coins à suivre en mode --per-coin")
    args = ap.parse_args()
    s = Settings.from_env()
    url = next((u for u in s.solana_rpc_urls if args.tag in u), s.solana_rpc_urls[0])
    if args.per_coin:
        minutes = args.minutes if args.minutes != 15.0 else 10.0
        mints = recent_decision_mints(s.database_path, limit=args.limit)
        print(f"{len(mints)} derniers coins 12k$ trouvés dans {s.database_path} (lecture seule)")
        asyncio.run(probe_per_coin(ws_url_for(url), mints, s.pumpfun_program_id, minutes))
    else:
        asyncio.run(probe(ws_url_for(url), args.minutes))


if __name__ == "__main__":
    main()
