import json
import unittest

from memebot.sources import rugcheck


class FakeResp:
    def __init__(self, payload):
        self._p = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


class FakeHttp:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def get(self, url, timeout=None):
        self.urls.append(url)
        return FakeResp(self.payload)


class TestRugcheckSource(unittest.TestCase):
    def test_fetch_summary_parse(self):
        http = FakeHttp({"score": 12, "risks": [{"level": "LOW", "message": "metadata mutable"}],
                         "lpLockedPct": 100})
        out = rugcheck.fetch_summary("MINT", session=http)
        self.assertEqual(out["score"], 12)
        self.assertEqual(out["risks"], ["metadata mutable"])
        self.assertEqual(out["lpLockedPct"], 100)
        self.assertIn("/v1/tokens/MINT/report/summary", http.urls[0])

    def test_fetch_summary_risks_strings(self):
        http = FakeHttp({"score": 80, "risks": ["mint active", "LP not locked"]})
        out = rugcheck.fetch_summary("MINT", session=http)
        self.assertEqual(out["risks"], ["mint active", "LP not locked"])


class TestRugcheckAtDecision(unittest.TestCase):
    def test_score_stocke_dans_snapshot(self):
        from tests.test_collector import FakeDex, FakeRpcPoll, make_account, make_collector
        from memebot import bonding, db

        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000
        mint = "So11111111111111111111111111111111111111112"
        db.insert_coin(conn, mint, "C", "C", "cr", 1000.0, curve_type="standard")
        col.dexscreener = FakeDex({mint: 13000.0})

        import memebot.sources.rugcheck as rc
        orig = rc.fetch_summary
        rc.fetch_summary = lambda m, timeout_s=10.0: {"score": 7, "risks": [], "lpLockedPct": 100}
        try:
            raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
            col.process_coin(mint, 2000.0, raw, dex_fallback=True)
        finally:
            rc.fetch_summary = orig
        row = conn.execute(
            "SELECT rugcheck_score, rugcheck_risks FROM snapshots WHERE mint=? AND trigger='mcap_12000'",
            (mint,)).fetchone()
        self.assertEqual(row[0], 7)
        self.assertEqual(json.loads(row[1]), [])

    def test_erreur_rugcheck_non_bloquante(self):
        from tests.test_collector import FakeDex, FakeRpcPoll, make_account, make_collector
        from memebot import bonding, db
        import memebot.sources.rugcheck as rc

        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000
        mint = "So11111111111111111111111111111111111111112"
        db.insert_coin(conn, mint, "C", "C", "cr", 1000.0, curve_type="standard")
        col.dexscreener = FakeDex({mint: 13000.0})
        orig = rc.fetch_summary

        def boom(m, timeout_s=10.0):
            raise ConnectionError("rugcheck down")
        rc.fetch_summary = boom
        try:
            raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
            col.process_coin(mint, 2000.0, raw, dex_fallback=True)
        finally:
            rc.fetch_summary = orig
        row = conn.execute(
            "SELECT rugcheck_score, enrich_ok FROM snapshots WHERE mint=? AND trigger='mcap_12000'",
            (mint,)).fetchone()
        self.assertIsNone(row[0])   # None, pas 0
        self.assertEqual(row[1], 1)  # enrich_ok non pénalisé par rugcheck
        self.assertTrue(any(e.get("type") == "enrich_error" and e.get("field") == "rugcheck"
                            for e in journal.events))
