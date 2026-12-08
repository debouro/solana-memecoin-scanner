"""Ingestion des transactions pump.fun par logs WebSocket PAR COIN (collecte 3).

Une SEULE connexion WS (Helius par défaut) avec une `logsSubscribe mentions=[PDA bonding
curve]` par coin suivi. Chaque transaction qui touche la courbe est poussée en direct :
0 crédit DAS (les subscriptions WS ne consomment pas les crédits), débit mesuré ~0,43 msg/s
pour 20 coins (tools/logs_probe.py --per-coin).

Les logs ne portent PAS les montants : on enregistre juste les signatures (table coin_sigs) ;
les getTransaction (1 crédit) ne sont faits qu'à la décision 12k$ sur ces signatures ->
historique complet à t0. Le polling getSignaturesForAddress (10 crédits/appel) est alors
inutile pour les coins couverts (fallback conservé si la WS tombe).

Gardes-fous : plafond d'abonnements (max_subs, priorité aux coins les plus chauds pasado),
reconnexion avec backoff + resubscribe de tout le set, diff subscribe/unsubscribe à chaque sync.
"""

import asyncio
import json
import time


def ws_url_for(http_url: str) -> str:
    return http_url.replace("https://", "wss://").replace("http://", "wss://")


def curve_pda(mint: str, program_id: str) -> str:
    from solders.pubkey import Pubkey

    addr, _ = Pubkey.find_program_address(
        [b"bonding-curve", bytes(Pubkey.from_string(mint))], Pubkey.from_string(program_id)
    )
    return str(addr)


def select_subs(desired: list, max_subs: int) -> list:
    """`desired` = [(mint, pda), ...] DÉJÀ triés par priorité (chauds d'abord).
    Retourne au plus max_subs entrées (les premières = prioritaires)."""
    return list(desired[: max(0, max_subs)])


def compute_sub_diff(current: dict, desired: list) -> tuple:
    """current: {sub_id: (mint, pda)} ; desired: [(mint, pda), ...] trié par priorité.
    Retourne (to_add, to_remove) : to_add = [(mint, pda)] absents de current,
    to_remove = [sub_id] dont le mint n'est plus désiré."""
    desired_mints = {m for m, _ in desired}
    to_remove = [sid for sid, (m, _) in current.items() if m not in desired_mints]
    have = {m for m, _ in current.values()}
    to_add = [(m, p) for m, p in desired if m not in have]
    return to_add, to_remove


def parse_notification(data: dict, sub2mint: dict) -> tuple | None:
    """Notification logsNotification -> (mint, signature, slot, err, logs) ou None si sans intérêt."""
    if data.get("method") != "logsNotification":
        return None
    params = data.get("params") or {}
    sub = params.get("subscription")
    mint = sub2mint.get(sub)
    if mint is None:
        return None
    value = (params.get("result") or {}).get("value") or {}
    sig = value.get("signature")
    if not sig:
        return None
    return mint, sig, value.get("slot"), value.get("err"), value.get("logs") or []


class LogsSubscriber:
    """Gère 1 connexion WS + les subscriptions logs par coin. `on_sig(mint, sig, slot, err, ts)`
    est appelé pour chaque transaction reçue (à brancher sur db.insert_coin_sig)."""

    def __init__(self, ws_url, on_sig, max_subs=500, journal=None, connect=None, program_id=None,
                 backoff0=5.0):
        self.ws_url = ws_url
        self.on_sig = on_sig
        self.max_subs = max_subs
        self.journal = journal
        self.backoff0 = backoff0
        self._connect = connect  # injectable pour les tests (async ws_url -> ws)
        self.program_id = program_id
        self.desired: list = []          # [(mint, pda)] trié par priorité, tel que demandé
        self.current: dict = {}          # {sub_id: (mint, pda)} effectivement souscrit
        self.sub2mint: dict = {}         # {sub_id: mint}
        self._next_id = 1
        self._ws = None
        self._lock = asyncio.Lock()
        self._pending: dict = {}  # req_id -> (mint, pda) en attente de confirmation
        self._sync_event: asyncio.Event | None = None  # posé par sync() -> resubscribe immédiat
        self.connected = False

    def _log(self, type_, **kw):
        if self.journal is not None:
            self.journal.append({"type": type_, "ts": time.time(), **kw})

    def sync(self, desired: list) -> None:
        """Met à jour le set désiré ([(mint, pda), ...] trié par priorité, plafond max_subs).
        Non bloquant : les subscribe/unsubscribe effectifs sont envoyés par la boucle WS
        (immédiatement si un changement est signalé, sinon au resync de 30 s)."""
        self.desired = select_subs(desired, self.max_subs)
        if self._sync_event is not None:
            self._sync_event.set()

    async def _send_subs(self, ws) -> None:
        """Applique le diff entre current et desired sur la connexion ouverte."""
        async with self._lock:
            to_add, to_remove = compute_sub_diff(self.current, self.desired)
            for sid in to_remove:
                mint, _ = self.current.pop(sid)
                self.sub2mint.pop(sid, None)
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": self._next_id,
                                          "method": "logsUnsubscribe", "params": [sid]}))
                self._next_id += 1
            for mint, pda in to_add:
                req_id = self._next_id
                self._next_id += 1
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": "logsSubscribe",
                                          "params": [{"mentions": [pda]}, {"commitment": "confirmed"}]}))
                # la confirmation (result=sub_id) arrivera dans la boucle de lecture :
                # on mappe req_id -> mint en attendant
                self._pending[req_id] = (mint, pda)

    async def _read_loop(self, ws) -> None:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            if "id" in data and "result" in data and data["id"] in self._pending:
                mint, pda = self._pending.pop(data["id"])
                sub_id = data["result"]
                self.current[sub_id] = (mint, pda)
                self.sub2mint[sub_id] = mint
                continue
            if "error" in data:
                self._log("logs_ws_error", error=str(data["error"])[:200])
                continue
            parsed = parse_notification(data, self.sub2mint)
            if parsed is not None:
                mint, sig, slot, err, logs = parsed
                try:
                    self.on_sig(mint, sig, slot, err, time.time(), logs)
                except Exception as exc:
                    self._log("logs_ws_cb_error", mint=mint, error=str(exc)[:200])

    async def run(self, stop_check) -> None:
        """Boucle principale : connexion, resubscribe de tout le set à chaque (re)connexion,
        lecture des notifications, reconnexion avec backoff si la WS tombe."""
        import websockets

        connect = self._connect or (lambda url: websockets.connect(url, max_size=10_000_000))
        backoff = self.backoff0
        while not stop_check():
            try:
                async with connect(self.ws_url) as ws:
                    self._ws = ws
                    self.connected = True
                    self._pending = {}
                    self._log("logs_ws_connected", subs=len(self.desired))
                    await self._send_subs(ws)
                    backoff = self.backoff0
                    # resync périodique (le desired a pu changer entre deux connexions)
                    self._sync_event = asyncio.Event()

                    async def resync():
                        while not stop_check():
                            try:
                                # resubscribe immédiat si sync() a changé le set, sinon toutes les 30 s
                                await asyncio.wait_for(self._sync_event.wait(), timeout=30)
                            except asyncio.TimeoutError:
                                pass
                            self._sync_event.clear()
                            if self._ws is not None:
                                try:
                                    await self._send_subs(self._ws)
                                except Exception:
                                    break
                    resync_task = asyncio.create_task(resync())
                    try:
                        await self._read_loop(ws)
                    finally:
                        resync_task.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._log("logs_ws_down", error=str(exc)[:200])
            finally:
                self.connected = False
                self._ws = None
                self.current = {}
                self.sub2mint = {}
            if stop_check():
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)
