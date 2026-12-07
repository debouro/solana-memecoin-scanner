import unittest

from memebot import db, rug
from tests.test_collector import FakeDex, FakeRpcPoll, make_account, make_collector


class TestRugHybridRules(unittest.TestCase):
    """Règles same_slot_as_dev / time_to_thr : OFF par défaut (own inchangé), actives en hybrid."""

    def test_off_by_default(self):
        r, why = rug.is_rug(same_slot_as_dev=5, time_to_thr_s=10, s=None)
        self.assertFalse(r)

    def test_on_with_thresholds(self):
        r, why = rug.is_rug(same_slot_as_dev=3, s=_S(rug_same_slot_min=2))
        self.assertTrue(r)
        self.assertTrue(any("same_slot" in w for w in why))
        r, why = rug.is_rug(time_to_thr_s=30.0, s=_S(rug_time_to_thr_max_s=60.0))
        self.assertTrue(r)
        self.assertTrue(any("time_to_thr" in w for w in why))


def _S(**kw):
    from types import SimpleNamespace
    base = dict(rug_creator_share_max=0.25, rug_top10_max=0.55, rug_fees_min_sol=2.0,
                rug_dust_wallet_max=0.5, rug_fresh_holdings_max=0.9, rug_bundle_max=0,
                rug_seen_before_min=2, rug_creator_rug_hist_min=1,
                rug_same_slot_min=9999, rug_time_to_thr_max_s=-1.0)
    base.update(kw)
    return SimpleNamespace(**base)


class TestHybridMode(unittest.TestCase):
    """RUG_MODE=hybrid : auth + same_slot + time_to_thr + fresh(15%) ; dust/creator_rug_hist OFF."""

    MINT = "So11111111111111111111111111111111111111112"

    def _decide(self, mode, same_slot=None, fresh=0.0, dust=0.0, time_to_thr=None):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000
        col.s.rug_mode = mode
        col.s.rug_hybrid_same_slot_min = 2
        col.s.rug_hybrid_time_to_thr_max_s = 60.0
        col.s.rug_hybrid_fresh_max = 0.15
        db.insert_coin(conn, self.MINT, "C", "C", "cr", 1000.0, curve_type="standard")
        if same_slot is not None:
            db.insert_signal(conn, self.MINT, 2000.0, "same_slot_as_dev", float(same_slot))
        # dust simulé via un snapshot ? non : dust vient de _enrich ; on le force via meta enrich —
        # plus simple : on teste dust via le mode own vs hybrid sur fresh/same_slot uniquement.
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        import memebot.sources.rugcheck as rc
        orig = rc.fetch_summary
        rc.fetch_summary = lambda m, timeout_s=10.0: {"score": 10, "risks": [], "lpLockedPct": 100}
        try:
            raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, 1_000_000_000_000_000)
            # time_to_thr = ts - created_at = 2000 - 1000 = 1000 s (> 60) sauf si on triche created_at
            if time_to_thr is not None:
                conn.execute("UPDATE coins SET created_at=? WHERE mint=?", (2000.0 - time_to_thr, self.MINT))
                conn.commit()
            # fresh_holdings_pct vient des trades : on insère un fresh buyer qui détiendrait tout
            if fresh > 0:
                db.insert_trade(conn, signature="f1", mint=self.MINT, ts=1990.0, side="buy",
                                sol_amount=1.0, token_amount=900_000_000.0, trader="fresh1")
                db.insert_trade(conn, signature="f2", mint=self.MINT, ts=1995.0, side="buy",
                                sol_amount=1.0, token_amount=100_000_000.0, trader="old1")
            col.process_coin(self.MINT, 2000.0, raw, dex_fallback=True)
        finally:
            rc.fetch_summary = orig
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        reasons = db.get_meta(conn, f"rug_reasons_{self.MINT}") or ""
        return status, reasons

    def test_hybrid_flags_same_slot(self):
        status, reasons = self._decide("hybrid", same_slot=3)
        self.assertEqual(status, "rug")
        self.assertIn("same_slot_as_dev", reasons)

    def test_hybrid_flags_fast_launch(self):
        status, reasons = self._decide("hybrid", time_to_thr=30)
        self.assertEqual(status, "rug")
        self.assertIn("time_to_thr", reasons)

    def test_hybrid_flags_fresh_15(self):
        # 90 % de la supply chez un wallet fresh (< 1 h) -> fresh=0.9 >= 0.15 -> rug
        status, reasons = self._decide("hybrid", fresh=0.9)
        self.assertEqual(status, "rug")
        self.assertIn("fresh=", reasons)

    def test_hybrid_clean_coin_stays_active(self):
        status, reasons = self._decide("hybrid")
        self.assertEqual(status, "active")
        self.assertEqual(reasons, "")
