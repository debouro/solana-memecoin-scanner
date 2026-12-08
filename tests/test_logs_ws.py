import asyncio
import json
import unittest

from memebot import db
from memebot.sources.logs_ws import (
    LogsSubscriber, compute_sub_diff, parse_notification, select_subs, ws_url_for,
)
from tests.test_collector import FakeDex, FakeRpcPoll, make_collector

PROGRAM = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"


class FakeWS:
    """WebSocket fake : file de messages à lire, envois tracés."""

    def __init__(self, incoming=None):
        self.incoming = list(incoming or [])
        self.sent = []
        self.closed = False

    async def send(self, payload):
        self.sent.append(json.loads(payload))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.incoming:
            await asyncio.sleep(3600)  # bloque "à l'infini" (test cancelé avant)
        return self.incoming.pop(0)


class FakeConnect:
    """connect(url) -> FakeWS ; compte les connexions (pour tester le resubscribe).
    Fonction SYNCHRONE : `async with connect(url)` exige un context manager, pas une coroutine."""

    def __init__(self, ws):
        self.ws = ws
        self.calls = 0

    def __call__(self, url):
        self.calls += 1
        return _Ctx(self.ws)


class _Ctx:
    def __init__(self, ws):
        self.ws = ws

    async def __aenter__(self):
        return self.ws

    async def __aexit__(self, *a):
        return False


def notif(sub, sig, slot=100, err=None):
    return json.dumps({"jsonrpc": "2.0", "method": "logsNotification",
                       "params": {"subscription": sub, "result": {"value": {
                           "signature": sig, "slot": slot, "err": err, "logs": []}}}})


class TestPureHelpers(unittest.TestCase):
    def test_select_subs_caps_and_keeps_priority_order(self):
        desired = [(f"M{i}", f"pda{i}") for i in range(10)]
        self.assertEqual(select_subs(desired, 3), desired[:3])
        self.assertEqual(select_subs(desired, 0), [])

    def test_compute_sub_diff(self):
        current = {1: ("A", "pa"), 2: ("B", "pb")}
        to_add, to_remove = compute_sub_diff(current, [("B", "pb"), ("C", "pc")])
        self.assertEqual(to_add, [("C", "pc")])
        self.assertEqual(to_remove, [1])

    def test_parse_notification(self):
        sub2mint = {7: "MINT_A"}
        got = parse_notification(json.loads(notif(7, "sig1", slot=42)), sub2mint)
        self.assertEqual(got[:4], ("MINT_A", "sig1", 42, None))
        self.assertIsNone(parse_notification(json.loads(notif(99, "sigX")), sub2mint))
        self.assertIsNone(parse_notification({"method": "other"}, sub2mint))

    def test_ws_url_for(self):
        self.assertEqual(ws_url_for("https://rpc.helius.xyz/?api-key=k"), "wss://rpc.helius.xyz/?api-key=k")


class TestLogsSubscriberRun(unittest.TestCase):
    def test_subscribe_on_connect_and_callback_on_notification(self):
        received = []
        ws = FakeWS(incoming=[
            json.dumps({"jsonrpc": "2.0", "id": 1, "result": 555}),  # confirmation sub
            notif(555, "sigABC", slot=10),
        ])
        sub = LogsSubscriber("wss://x", lambda m, s, sl, e, ts, logs: received.append((m, s, sl)),
                             connect=FakeConnect(ws))
        sub.sync([("MINT_A", "pdaA")])

        async def go():
            task = asyncio.create_task(sub.run(lambda: False))
            await asyncio.sleep(0.2)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(go())
        # un logsSubscribe envoyé avec mentions=[pdaA]
        subs = [m for m in ws.sent if m["method"] == "logsSubscribe"]
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0]["params"][0]["mentions"], ["pdaA"])
        self.assertEqual(received, [("MINT_A", "sigABC", 10)])

    def test_resubscribe_all_after_reconnect(self):
        # ws1 confirme la 1ère sub puis "tombe" (lève une exception) -> run reconnecte sur ws2
        # et renvoie logsSubscribe pour TOUT le desired set (current vidé au finally).
        class FailingWS(FakeWS):
            async def __anext__(self):
                if not self.incoming:
                    raise ConnectionError("ws down")
                return self.incoming.pop(0)

        ws1 = FailingWS(incoming=[json.dumps({"jsonrpc": "2.0", "id": 1, "result": 1})])
        ws2 = FakeWS(incoming=[])
        conns = [ws1, ws2]
        state = {"i": 0}

        def connect(url):
            ws = conns[min(state["i"], len(conns) - 1)]
            state["i"] += 1
            return _Ctx(ws)

        sub = LogsSubscriber("wss://x", lambda *a: None, connect=connect, backoff0=0.01)
        sub.sync([("M1", "p1"), ("M2", "p2")])

        async def go():
            task = asyncio.create_task(sub.run(lambda: False))
            for _ in range(100):
                await asyncio.sleep(0.02)
                if state["i"] >= 2:
                    break
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(go())
        self.assertGreaterEqual(state["i"], 2)  # reconnexion effectuée
        subs_ws2 = [m for m in ws2.sent if m["method"] == "logsSubscribe"]
        self.assertEqual(len(subs_ws2), 2)  # tout le set resouscrit après reconnect
        self.assertEqual({m["params"][0]["mentions"][0] for m in subs_ws2}, {"p1", "p2"})


class TestCollectorIntegration(unittest.TestCase):
    def _collector_with_logs(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.s.logs_ws_enabled = True
        col.s.logs_ws_max_subs = 5
        from memebot.sources.logs_ws import LogsSubscriber
        col._curve_pda = lambda m: "pda-" + m
        received = []
        col.logs_ws = LogsSubscriber("wss://fake", lambda m, s, sl, e, ts, logs: (
            db.insert_coin_sig(conn, signature=s, mint=m, slot=sl, ts=ts), received.append((m, s))),
            max_subs=5)
        col.logs_ws.connected = True
        return col, conn, journal, received

    def test_poll_active_syncs_capped_priority(self):
        col, conn, journal, received = self._collector_with_logs()
        now = 1_000_000.0
        for i in range(8):  # 8 jeunes coins -> plafond à 5
            db.insert_coin(conn, f"M{i}", "C", "C", "cr", now - 10 - i, curve_type="standard")
        asyncio.run(col.poll_active(now))
        self.assertIsNotNone(col.logs_ws)
        self.assertEqual(len(col.logs_ws.desired), 5)  # plafond max_subs=5
        self.assertEqual(col.logs_ws.desired[0][0], "M0")  # le plus jeune prioritaire

    def test_on_log_sig_marks_coverage(self):
        col, conn, journal, received = self._collector_with_logs()
        db.insert_coin(conn, "MINTX", "C", "C", "cr", 100.0, curve_type="standard")
        col._on_log_sig("MINTX", "sig1", 10, None, 200.0)
        col._on_log_sig("MINTX", "sig2", 11, {"err": "x"}, 201.0)  # err -> ignorée
        self.assertEqual(db.get_meta(conn, "logs_cov_MINTX"), "1")
        sigs = conn.execute("SELECT signature FROM coin_sigs WHERE mint='MINTX'").fetchall()
        self.assertEqual([s[0] for s in sigs], ["sig1"])

    def test_poll_trades_uses_coin_sigs_when_covered(self):
        # coin couvert par les logs : 0 appel recent_signatures, getTransaction sur coin_sigs
        col, conn, journal, received = self._collector_with_logs()
        now = 1_000_000.0
        db.insert_coin(conn, "COV", "C", "C", "cr", now - 60, curve_type="standard")
        db.insert_snapshot(conn, mint="COV", ts=now - 60, trigger="mcap_12000",
                           mcap_usd=12500.0, price_usd=0.00001, holders=50,
                           top10_weight=0.2, creator_share=0.03)
        db.insert_coin_sig(conn, signature="logsig1", mint="COV", slot=10, ts=now - 50)
        db.set_meta(conn, "logs_cov_COV", "1")
        col.rpc.txs = {}  # getTransaction -> None (rien d'inséré, appel tracé)
        col._poll_trades(now)
        self.assertEqual(col.rpc.sig_mints, [])       # PAS de getSignaturesForAddress
        self.assertEqual(col.rpc.tx_calls, ["logsig1"])  # mais getTransaction sur la sig des logs


class TestDecisionBackfillUsesCoinSigs(unittest.TestCase):
    def test_backfill_mint_now_uses_coin_sigs_when_logs_covered(self):
        # coin couvert par les logs : 0 appel recent_signatures_meta, getTransaction sur coin_sigs
        col, conn, journal, received = TestCollectorIntegration()._collector_with_logs()
        now = 2_000_000.0
        db.insert_coin(conn, "COV2", "C", "C", "cr", now - 60, curve_type="standard")
        db.set_meta(conn, "logs_cov_COV2", "1")
        for i in range(10):
            db.insert_coin_sig(conn, signature=f"cs{i}", mint="COV2", slot=100 + i, ts=now - 50 + i)
        col.rpc.txs = {}  # getTransaction -> None (rien inséré, appel tracé)
        col._backfill_mint_now("COV2", "cr", now)
        # 1 seul appel signatures : le rattrapage avant-souscription (until=plus vieille sig des logs)
        self.assertEqual(col.rpc.sig_calls, 1)
        self.assertEqual(col.rpc.tx_calls, [f"cs{i}" for i in range(10)])  # toutes les sigs lues
        sigs_total = conn.execute("SELECT value FROM signals WHERE mint='COV2' AND name='sigs_total'").fetchone()
        self.assertEqual(sigs_total[0], 10.0)           # total = historique complet
        self.assertEqual(db.get_meta(conn, "trade_coverage_incomplete_COV2"), "0")  # logs = complet

    def test_backfill_mint_now_rpc_fallback_when_not_covered(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.logs_ws = None  # pas de logs -> chemin RPC classique
        now = 2_000_000.0
        db.insert_coin(conn, "NOCOV", "C", "C", "cr", now - 60, curve_type="standard")
        col.rpc.sig_pages = {"NOCOV": {"__recent__": [f"r{i}" for i in range(30)]}}
        col._backfill_mint_now("NOCOV", "cr", now)
        self.assertEqual(col.rpc.sig_calls, 1)          # getSignaturesForAddress appelé (fallback)


class TestBackfillPreSubscriptionGap(unittest.TestCase):
    def test_covered_coin_also_fetches_pre_subscription_sigs(self):
        # coin couvert : coin_sigs a 3 sigs (slots 100-102) ; le RPC renvoie 2 sigs plus anciennes
        # (avant souscription) -> sigs_total = 5, getTransaction sur les 5
        col, conn, journal, _ = TestCollectorIntegration()._collector_with_logs()
        now = 2_000_000.0
        db.insert_coin(conn, "COV3", "C", "C", "cr", now - 60, curve_type="standard")
        db.set_meta(conn, "logs_cov_COV3", "1")
        for i in range(3):
            db.insert_coin_sig(conn, signature=f"cs{i}", mint="COV3", slot=100 + i, ts=now - 50 + i)
        # recent_signatures_meta(mint, until="cs0") -> page "cs0" (le fake prend des strings)
        col.rpc.sig_pages = {"COV3": {"cs0": ["old1", "old0"]}}
        col.rpc.txs = {}
        col._backfill_mint_now("COV3", "cr", now)
        self.assertEqual(col.rpc.sig_calls, 1)  # 1 seul appel signatures (rattrapage avant-souscription)
        sigs_total = conn.execute("SELECT value FROM signals WHERE mint='COV3' AND name='sigs_total'").fetchone()
        self.assertEqual(sigs_total[0], 5.0)     # 2 anciennes + 3 logs
        self.assertEqual(sorted(col.rpc.tx_calls), ["cs0", "cs1", "cs2", "old0", "old1"])


def _trade_event_log(mint_b58: str, trader_b58: str, is_buy: bool, sol_raw: int, tok_raw: int) -> str:
    import base64
    from memebot.txparse import TRADE_EVENT_DISCRIMINATOR, b58decode
    data = TRADE_EVENT_DISCRIMINATOR + b"\x00" * 64 + b58decode(mint_b58) + b58decode(trader_b58)
    data += bytes([1 if is_buy else 0]) + sol_raw.to_bytes(8, "little") + tok_raw.to_bytes(8, "little")
    return "Program data: " + base64.b64encode(data).decode()


class TestTradeEventFromLogs(unittest.TestCase):
    def test_trade_event_log_inserts_trade_without_gettransaction(self):
        from memebot import txparse
        # construit un faux event pour un mint connu
        col, conn, journal, received = TestCollectorIntegration()._collector_with_logs()
        mint = "So11111111111111111111111111111111111111112"
        trader = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
        db.insert_coin(conn, mint, "C", "C", "creatorX", 100.0, curve_type="standard")
        log = _trade_event_log(mint, trader, True, 2_000_000_000, 500_000_000)  # 2 SOL, 500 tokens
        ev = txparse.parse_trade_event_log(log, expected_mint=mint)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["side"], "buy")
        self.assertAlmostEqual(ev["sol_amount"], 2.0)
        self.assertAlmostEqual(ev["token_amount"], 500.0)
        self.assertEqual(ev["trader"], trader)
        # via le callback collector : trade inséré directement, 0 getTransaction
        col.rpc.txs = {}
        col._on_log_sig(mint, "sigEV1", 10, None, 200.0, logs=[log])
        row = conn.execute("SELECT side, sol_amount, token_amount, trader FROM trades WHERE signature='sigEV1'").fetchone()
        self.assertEqual(row[0], "buy")
        self.assertAlmostEqual(row[1], 2.0)
        self.assertAlmostEqual(row[2], 500.0)
        self.assertEqual(row[3], trader)
        self.assertEqual(col.rpc.tx_calls, [])  # aucun getTransaction
        # et la sig n'est plus "non traitée"
        self.assertEqual(db.get_unprocessed_coin_sigs(conn, mint), [])
