import asyncio
import unittest

from memebot import bonding, db
from tests.test_collector import FakeDex, FakeRpcPoll, make_account, make_collector


class TestVelocityFilter(unittest.TestCase):
    def test_coin_sans_6k_en_5min_devient_dead(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "SLOW"
        db.insert_coin(conn, mint, "S", "S", "cr", 1000.0, curve_type="standard")
        # courbe standard valide mais mcap faible (< 6k$)
        raw = make_account(30_000_000_000_000, 1_073_000_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 1000.0 + 100, raw)   # jeune : rien
        self.assertEqual(db.get_status(conn, mint) if hasattr(db, "get_status") else
                         conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0], "active")
        col.process_coin(mint, 1000.0 + 301, raw)   # > 5 min, toujours < 6k$
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "dead")
        self.assertTrue(any(e.get("type") == "velocity_filter_dead" for e in journal.events))

    def test_coin_atteignant_6k_rapidement_reste_actif(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "FAST"
        db.insert_coin(conn, mint, "F", "F", "cr", 1000.0, curve_type="standard")
        # mcap via DexScreener fallback (courbe illisible) à 8000$ -> atteint le seuil
        col.dexscreener = FakeDex({mint: 8000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 1000.0 + 60, raw, dex_fallback=True)
        col.process_coin(mint, 1000.0 + 301, raw, dex_fallback=True)  # > 5 min mais a atteint 6k
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "active")


class TestRugCheck(unittest.TestCase):
    def test_creator_share_eleve_flag_rug_au_12k(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "RUG1"
        db.insert_coin(conn, mint, "R", "R", "creatorX", 1000.0, curve_type="standard")
        # trades : le créateur détient tout -> creator_share ~ 1.0
        db.insert_trade(conn, signature="s1", mint=mint, ts=1001.0, side="buy",
                        sol_amount=1.0, token_amount=1000.0, trader="creatorX", is_creator=1)
        col.dexscreener = FakeDex({mint: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)  # mcap dex 13k -> franchit 12k
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "rug")
        self.assertTrue(any(e.get("type") == "rug_flagged" for e in journal.events))

    def test_coin_sain_pas_flag_rug(self):
        col, conn, journal = make_collector(FakeDex({}))
        mint = "OK1"
        db.insert_coin(conn, mint, "O", "O", "creatorY", 1000.0, curve_type="standard")
        for i in range(20):  # 20 petits acheteurs différents, créateur quasi rien
            db.insert_trade(conn, signature=f"s{i}", mint=mint, ts=1001.0 + i, side="buy",
                            sol_amount=0.1, token_amount=10.0, trader=f"w{i}", is_creator=0)
        col.dexscreener = FakeDex({mint: 13000.0})
        raw = make_account(3_300_000_000_000, 30_000_000_000, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        col.process_coin(mint, 2000.0, raw, dex_fallback=True)
        status = conn.execute("SELECT status FROM coins WHERE mint=?", (mint,)).fetchone()[0]
        self.assertEqual(status, "active")


class TestRugModule(unittest.TestCase):
    def test_seuils(self):
        from memebot import rug
        r, why = rug.is_rug(creator_share=0.5, s=None)
        self.assertTrue(r) and self.assertTrue(any("creator" in w for w in why))
        r, _ = rug.is_rug(creator_share=0.1, top10_weight=0.2, s=None)
        self.assertFalse(r)
        r, _ = rug.is_rug(bundle_buys=2, s=None)
        self.assertTrue(r)


if __name__ == "__main__":
    unittest.main()
