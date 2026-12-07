import unittest
from types import SimpleNamespace

from memebot import db
from tests.test_collector import FakeDex, FakeRpcPoll, make_account, make_collector


class TestRugModeRugcheck(unittest.TestCase):
    """RUG_MODE=rugcheck : le verdict vient du score RugCheck (>= RUGCHECK_RUG_SCORE -> rug),
    avec repli sur nos propres règles si RugCheck est indisponible (score None)."""

    MINT = "So11111111111111111111111111111111111111112"

    def _decide(self, rugcheck, mode="rugcheck"):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000  # 8 SOL de fees -> pas de flag fees
        col.s.rug_mode = mode
        col.s.rugcheck_rug_score = 50
        db.insert_coin(conn, self.MINT, "C", "C", "cr", 1000.0, curve_type="standard")
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, 1_000_000_000_000_000)
        # _enrich_at_decision appelle fetch_summary ; on le stubbe
        import memebot.sources.rugcheck as rc
        orig = rc.fetch_summary
        rc.fetch_summary = lambda m, timeout_s=10.0: rugcheck
        try:
            col.process_coin(self.MINT, 2000.0, raw, dex_fallback=True)
        finally:
            rc.fetch_summary = orig
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        reasons = db.get_meta(conn, f"rug_reasons_{self.MINT}")
        events = [e for e in journal.events if e.get("type") == "rugcheck_verdict"]
        return status, reasons, events

    def test_score_haut_flag_rugcheck(self):
        status, reasons, events = self._decide({"score": 82, "risks": ["LP not locked"], "lpLockedPct": 0})
        self.assertEqual(status, "rug")
        self.assertIn("rugcheck_score=82", reasons)
        self.assertEqual(events[0]["mode"], "rugcheck")
        self.assertTrue(events[0]["rug"])

    def test_score_faible_pas_rug(self):
        status, reasons, events = self._decide({"score": 10, "risks": [], "lpLockedPct": 100})
        self.assertEqual(status, "active")
        self.assertIsNone(reasons)
        self.assertFalse(events[0]["rug"])

    def test_fallback_sur_nos_regles_si_rugcheck_indispo(self):
        # RugCheck down (None) + créateur avec un coin déjà connu-rug -> fallback = nos règles
        col_status = None
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000
        col.s.rug_mode = "rugcheck"
        col.s.rugcheck_rug_score = 50
        # coin précédent du même créateur, connu rug (t_dec=1000, horizon 900 -> connu à t=2000)
        db.insert_coin(conn, "PRIOR", "P", "P", "cr", 900.0, curve_type="standard")
        db.insert_snapshot(conn, mint="PRIOR", ts=1000.0, trigger="mcap_12000", mcap_usd=12000.0,
                           price_usd=1.0, holders=None, top10_weight=None, creator_share=None)
        db.insert_snapshot(conn, mint="PRIOR", ts=1100.0, trigger="mcap_15000", mcap_usd=13000.0,
                           price_usd=0.2, holders=None, top10_weight=None, creator_share=None)
        db.insert_coin(conn, self.MINT, "C", "C", "cr", 1500.0, curve_type="standard")
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        import memebot.sources.rugcheck as rc
        orig = rc.fetch_summary
        rc.fetch_summary = lambda m, timeout_s=10.0: (_ for _ in ()).throw(ConnectionError("down"))
        try:
            raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, 1_000_000_000_000_000)
            col.process_coin(self.MINT, 2000.0, raw, dex_fallback=True)
        finally:
            rc.fetch_summary = orig
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        reasons = db.get_meta(conn, f"rug_reasons_{self.MINT}")
        events = [e for e in journal.events if e.get("type") == "rugcheck_verdict"]
        self.assertEqual(events[0]["mode"], "fallback_own")
        self.assertEqual(status, "rug")  # creator_rug_hist x1 via le fallback
        self.assertIn("creator_rug_hist", reasons)
