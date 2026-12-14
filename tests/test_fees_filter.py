import unittest

from memebot import bonding, db
from tests.test_collector import FakeDex, FakeRpcPoll, make_account, make_collector

RENT = 2_039_280  # RENT_EXEMPT_CURVE_LAMPORTS (valeur test)
VTR0 = bonding.STANDARD_VIRTUAL_TOKEN_RESERVES_0


def mcap_to_vsr(mcap_usd, sol_usd=100.0):
    # mcap_usd = (vsr/vtr) * 1e15 / 1e9 * sol_usd  ->  vsr = mcap_usd * vtr * 1e9 / (1e15 * sol_usd)
    return int(mcap_usd * VTR0 * 1e9 / (1e15 * sol_usd))


K0 = bonding.STANDARD_VIRTUAL_TOKEN_RESERVES_0 * bonding.STANDARD_VIRTUAL_SOL_RESERVES_0


def curve_for_mcap(mcap_usd, sol_usd=100.0):
    """Courbe standard coh\u00e9rente (vtr*vsr = k0) dont la mcap vaut mcap_usd."""
    mcap_sol = mcap_usd / sol_usd
    price_lamports = mcap_sol * 1e9 / bonding.STANDARD_SUPPLY_RAW      # lamports par raw token
    vsr = int((price_lamports * K0) ** 0.5)
    vtr = int(K0 // vsr)
    return make_account(vtr, vsr, 0, 0, bonding.STANDARD_SUPPLY_RAW)


def lamports_for_fees(fees_sol, real_sol=0.0):
    return int(RENT + real_sol * 1e9 + fees_sol * 1e9)


class TestFeesFilter25k(unittest.TestCase):
    MINT = "So11111111111111111111111111111111111111112"

    def _make(self, tier=25000.0, max_sol=10.0):
        col, conn, journal = make_collector(FakeDex({}))
        col.rpc = FakeRpcPoll(curves={})
        col.s.fees_filter_tier_usd = tier
        col.s.fees_filter_max_sol = max_sol
        col._backfill_mint_now = lambda *a, **k: 0
        import memebot.sources.rugcheck as rc
        if not hasattr(self, "_orig_rc"):
            self._orig_rc = rc.fetch_summary   # une seule fois (sinon on restaurerait le stub)
        rc.fetch_summary = lambda m, **kw: {"score": 10, "risks": [], "lpLockedPct": 100}
        db.insert_coin(conn, self.MINT, "T", "T", "cr", 1000.0, curve_type="standard")
        return col, conn, journal

    def tearDown(self):
        import memebot.sources.rugcheck as rc
        rc.fetch_summary = self._orig_rc

    def _raw(self, mcap):
        return curve_for_mcap(mcap)

    def test_low_fees_at_25k_drops_coin(self):
        col, conn, journal = self._make()
        col.rpc.lamports = lamports_for_fees(5.0)
        col.process_coin(self.MINT, 2000.0, self._raw(24000.0))     # sous le palier : rien
        self.assertEqual(db.get_status(conn, self.MINT) if hasattr(db, "get_status")
                         else conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0], "active")
        col.process_coin(self.MINT, 2060.0, self._raw(26000.0))     # franchit 25k avec fees=5 SOL
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        self.assertEqual(status, "out")
        snap = conn.execute("SELECT fees_paid_sol FROM snapshots WHERE mint=? AND trigger='mcap_25000_fees'",
                            (self.MINT,)).fetchone()
        self.assertIsNotNone(snap)
        self.assertAlmostEqual(snap[0], 5.0, places=3)
        drops = [e for e in journal.events if e.get("type") == "fees_filter_drop"]
        self.assertEqual(len(drops), 1)

    def test_high_fees_keeps_coin_active(self):
        col, conn, journal = self._make()
        col.rpc.lamports = lamports_for_fees(20.0)
        col.process_coin(self.MINT, 2000.0, self._raw(24000.0))
        col.process_coin(self.MINT, 2060.0, self._raw(26000.0))
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        self.assertEqual(status, "active")
        snap = conn.execute("SELECT fees_paid_sol FROM snapshots WHERE mint=? AND trigger='mcap_25000_fees'",
                            (self.MINT,)).fetchone()
        self.assertAlmostEqual(snap[0], 20.0, places=3)
        self.assertFalse([e for e in journal.events if e.get("type") == "fees_filter_drop"])

    def test_filter_off_by_zero_tier(self):
        col, conn, journal = self._make(tier=0.0)
        col.rpc.lamports = lamports_for_fees(20.0)   # assez haut pour ne pas d\u00e9clencher la r\u00e8gle rug \u00e0 12k
        col.process_coin(self.MINT, 2000.0, self._raw(24000.0))
        col.process_coin(self.MINT, 2060.0, self._raw(26000.0))
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        self.assertEqual(status, "active")
        self.assertIsNone(conn.execute(
            "SELECT 1 FROM snapshots WHERE mint=? AND trigger='mcap_25000_fees'", (self.MINT,)).fetchone())

    def test_no_double_drop_and_rpc_error_keeps_coin(self):
        col, conn, journal = self._make()
        col.rpc.lamports = lamports_for_fees(3.0)
        col.process_coin(self.MINT, 2000.0, self._raw(24000.0))
        col.process_coin(self.MINT, 2060.0, self._raw(26000.0))     # drop (fees=3)
        col.process_coin(self.MINT, 2120.0, self._raw(27000.0))     # plus de franchissement -> pas 2e drop
        drops = [e for e in journal.events if e.get("type") == "fees_filter_drop"]
        self.assertEqual(len(drops), 1)
        # erreur RPC au franchissement : le coin reste suivi, erreur journalisée
        col2, conn2, journal2 = self._make()
        class RpcErr(FakeRpcPoll):
            def get_account_lamports(self, addr):
                raise RuntimeError("429")
        col2.rpc = RpcErr(curves={})
        col2.process_coin(self.MINT, 2000.0, self._raw(24000.0))
        col2.process_coin(self.MINT, 2060.0, self._raw(26000.0))
        status = conn2.execute("SELECT status FROM coins WHERE mint=?", (self.MINT,)).fetchone()[0]
        self.assertEqual(status, "active")
        self.assertTrue([e for e in journal2.events if e.get("type") == "fees_filter_error"])


if __name__ == "__main__":
    unittest.main()
