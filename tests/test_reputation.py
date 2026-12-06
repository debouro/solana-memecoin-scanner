import sqlite3
import tempfile
import unittest
from pathlib import Path

from memebot import db, reputation, rug_eval

MINT_X = "So11111111111111111111111111111111111111112"   # coin évalué à t0=10000
MINT_Y = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"   # rug connu AVANT t0
MINT_Z = "metaqgxxP stelt..."  # placeholder remplacé ci-dessous
MINT_Z = "9j9z8Y7x6Wv5Vu4Tn3Sm2Rq1Pp0Oo9Nn8Mm7Ll6Kk5Jj"
CREATOR = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TRADER = "11111111111111111111111111111111"


class TestPointInTime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _coin(self, mint, creator, created, t_dec, price_after):
        db.insert_coin(self.conn, mint, "N", "S", creator, created, curve_type="standard")
        db.insert_snapshot(self.conn, mint=mint, ts=t_dec, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        # crash -> rug_true=1 (dd 75 % dans les 15 min)
        db.insert_post_migration_price(self.conn, mint=mint, ts=t_dec + 100, offset_label="+100s",
                                        price_usd=price_after, liquidity_usd=None, volume_usd=None)

    def test_no_lookahead(self):
        # Y : rug avec t_dec_Y=1000 -> connu à 1000+900=1900 <= t0=10000 -> COMPTE
        # Z : rug avec t_dec_Z=9500 -> connu à 9500+900=10400 > 10000 -> NE COMPTE PAS (futur)
        self._coin(MINT_Y, CREATOR, 500.0, 1000.0, 0.2)
        self._coin(MINT_Z, CREATOR, 9000.0, 9500.0, 0.2)
        # X : coin évalué à t0=10000 ; TRADER en est premier acheteur
        self._coin(MINT_X, CREATOR, 9900.0, 10000.0, 1.5)  # X sain (pas de crash)
        for y in (MINT_Y, MINT_Z):
            db.insert_trade(self.conn, signature=f"b{y[:4]}", mint=y, ts=1000.0 if y == MINT_Y else 9600.0,
                            side="buy", sol_amount=1.0, token_amount=100.0, trader=TRADER)
        db.insert_trade(self.conn, signature="bx", mint=MINT_X, ts=9950.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader=TRADER)
        rug_eval.compute_ground_truth(self.conn)  # truth pour les 3 coins (tier 12k)
        seen = reputation.seen_before_count(self.conn, MINT_X, 10000.0)
        self.assertEqual(seen, 1)  # seul Y compte, Z est dans le futur -> anti-lookahead OK
        hist = reputation.creator_rug_history(self.conn, CREATOR, 10000.0)
        self.assertEqual(hist, 1)  # idem pour l'historique créateur


if __name__ == "__main__":
    unittest.main()
