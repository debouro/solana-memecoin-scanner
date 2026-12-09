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

    def test_sentinel_minus1_off_never_fires(self):
        # RÉGRESSION bug live 08/12 : "off"=9999 faisait quand même tirer la règle car les
        # compteurs dépassent 9999 avec les logs complets (launch_burst x11631 flaggé).
        # -1 = off, ne tire JAMAIS, même avec un compteur énorme.
        self.assertFalse(rug.is_rug(same_slot_as_dev=99999, s=_S(rug_same_slot_min=-1))[0])
        self.assertFalse(rug.is_rug(launch_burst=99999, s=_S(rug_launch_burst_min=-1))[0])
        self.assertFalse(rug.is_rug(launch_block_share=5.0, s=_S(rug_launch_block_share_min=-1.0))[0])
        # et 9999 "off" est dangereux (documente le bug) :
        self.assertTrue(rug.is_rug(launch_burst=99999, s=_S(rug_launch_burst_min=9999))[0])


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

    def _decide(self, mode, same_slot=None, launch_burst=None, fresh_max=2.0, time_to_thr=None,
                fresh_supply=0.0):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000
        col.s.rug_mode = mode
        col.s.rug_hybrid_same_slot_min = 2
        col.s.rug_hybrid_launch_burst_min = 9999  # off par défaut (faux positifs live avec logs complets)
        col.s.rug_hybrid_seen_before_min = 1
        col.s.rug_hybrid_fresh_max = fresh_max
        db.insert_coin(conn, self.MINT, "C", "C", "cr", 1000.0, curve_type="standard")
        if same_slot is not None:
            db.insert_signal(conn, self.MINT, 2000.0, "same_slot_as_dev", float(same_slot))
        if launch_burst is not None:
            # le backfill de décision recalcule launch_burst depuis les signatures du fake RPC
            # (fenêtre de 3 slots max) -> on stubbe le backfill pour poser le signal voulu
            def _fake_backfill(mint, creator, ts, _lb=launch_burst):
                db.insert_signal(conn, mint, ts, "launch_burst", float(_lb))
                return 0
            col._backfill_mint_now = _fake_backfill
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
            # fresh_holdings_pct vient des trades : un fresh buyer (< 1 h) détenant fresh_supply
            if fresh_supply > 0:
                db.insert_trade(conn, signature="f1", mint=self.MINT, ts=1990.0, side="buy",
                                sol_amount=1.0, token_amount=900_000_000.0 * fresh_supply, trader="fresh1")
                db.insert_trade(conn, signature="f2", mint=self.MINT, ts=1995.0, side="buy",
                                sol_amount=1.0, token_amount=900_000_000.0 * (1 - fresh_supply), trader="old1")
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

    def test_hybrid_launch_burst_off_by_default_launch_block_share_toggleable(self):
        # launch_burst ABSOLU off par défaut (faux positifs live avec logs complets :
        # burst 67-110 sur coins sains). La version relative launch_block_share reste activable.
        status, reasons = self._decide("hybrid", launch_burst=8)
        self.assertEqual(status, "active")  # plus de flag sur le burst absolu
        self.assertNotIn("launch_burst", reasons)

    def test_hybrid_flags_launch_block_share(self):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.rpc.lamports = 2_039_280 + 8_000_000_000
        col.s.rug_mode = "hybrid"
        col.s.rug_hybrid_same_slot_min = 2
        col.s.rug_hybrid_launch_burst_min = 9999
        col.s.rug_hybrid_launch_block_share_min = 0.5
        col.s.rug_hybrid_seen_before_min = 1
        col.s.rug_hybrid_fresh_max = 2.0
        db.insert_coin(conn, self.MINT, "C", "C", "cr", 1000.0, curve_type="standard")
        db.insert_signal(conn, self.MINT, 2000.0, "launch_block_share", 0.8)
        col.dexscreener = FakeDex({self.MINT: 13000.0})
        import memebot.sources.rugcheck as rc
        orig = rc.fetch_summary
        rc.fetch_summary = lambda m, timeout_s=10.0: {"score": 10, "risks": [], "lpLockedPct": 100}
        try:
            raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, 1_000_000_000_000_000)
            col.process_coin(self.MINT, 2000.0, raw, dex_fallback=True)
        finally:
            rc.fetch_summary = orig
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        reasons = db.get_meta(conn, f"rug_reasons_{self.MINT}") or ""
        self.assertEqual(status, "rug")
        self.assertIn("launch_block_share", reasons)

    def test_hybrid_fresh_off_by_default_but_toggleable(self):
        # fresh>=15 % est anti-prédictif sur données partielles (lift 0,83, eval 07/12)
        # -> OFF par défaut en hybrid ; activable explicitement via RUG_HYBRID_FRESH_MAX
        # seuil à 2.0 (off) + fresh buyer à 90 % -> PAS de flag
        status, _ = self._decide("hybrid", fresh_max=2.0, fresh_supply=0.9)
        self.assertEqual(status, "active")
        # seuil explicite à 0.15 + même fresh buyer -> rug
        status, reasons = self._decide("hybrid", fresh_max=0.15, fresh_supply=0.9)
        self.assertEqual(status, "rug")
        self.assertIn("fresh=", reasons)

    def test_hybrid_time_to_thr_off_by_default(self):
        # time_to_thr<=60s : IC95 0,89-1,42 (n'inclut pas >1) -> OFF par défaut en hybrid
        status, reasons = self._decide("hybrid", time_to_thr=30)
        self.assertEqual(status, "active")

    def test_hybrid_clean_coin_stays_active(self):
        status, reasons = self._decide("hybrid")
        self.assertEqual(status, "active")
        self.assertEqual(reasons, "")


class TestHybridDevSold(unittest.TestCase):
    def test_hybrid_flags_dev_sold_50(self):
        # eval 09/12 : dev_sold>=50% lift 1,20 IC95 1,05-1,28 -> ON par défaut en hybrid
        r, why = rug.is_rug(dev_sold_pct=0.8, s=_S(rug_dev_sold_min=50.0))
        self.assertTrue(r)
        self.assertTrue(any("dev_sold" in w for w in why))
        # off par défaut en mode own (-1)
        r, _ = rug.is_rug(dev_sold_pct=0.8, s=_S(rug_dev_sold_min=-1.0))
        self.assertFalse(r)
