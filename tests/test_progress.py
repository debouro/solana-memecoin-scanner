import tempfile
import unittest
from pathlib import Path

from memebot import db, progress


class TestProgression(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_counts(self):
        db.insert_coin(self.conn, "M1", "A", "A", "C", 1.0, curve_type="standard")
        db.insert_coin(self.conn, "M2", "B", "B", "C", 2.0, curve_type="standard")
        db.mark_migrated(self.conn, "M2", 3.0)
        db.insert_snapshot(self.conn, mint="M1", ts=10.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_trade(self.conn, signature="s1", mint="M1", ts=5.0, side="buy",
                        sol_amount=1.0, token_amount=100.0, trader="T")
        db.insert_label(self.conn, mint="M1", t_decision=10.0, label="gem",
                        entry_price_usd=1.0, exit_price_usd=2.0, exit_ts=20.0, pnl_pct=0.9)
        db.add_watch_alert(self.conn, 42, "M1", 20000.0, 10.0)
        db.insert_verdict(self.conn, 30.0, "insuffisant", {})

        stats = progress.progression(self.conn)
        self.assertEqual(stats["coins"], 2)
        self.assertEqual(stats["crossed_decision"], 1)
        self.assertEqual(stats["migrated"], 1)
        self.assertEqual(stats["trades"], 1)
        self.assertEqual(stats["labels"], 1)
        self.assertEqual(stats["gems"], 1)
        self.assertEqual(stats["watch_alerts_active"], 1)
        self.assertEqual(stats["verdict"], "insuffisant")

        text = progress.format_progression(stats)
        self.assertIn("Progression de la collecte", text)
        self.assertIn("Coins collectés : 2", text)
        self.assertIn("Ayant franchi 12k $", text)
        self.assertIn("insuffisant", text)

    def test_crossed_decision_ne_compte_que_les_standard(self):
        # un coin mayhem avec un snapshot mcap_12000 (mcap faussée avant le fix) ne doit pas compter
        db.insert_coin(self.conn, "MStd", "A", "A", "C", 1.0, curve_type="standard")
        db.insert_coin(self.conn, "MMay", "B", "B", "C", 2.0, curve_type="mayhem")
        db.insert_coin(self.conn, "MNull", "C", "C", "C", 3.0)  # non classé
        for m in ("MStd", "MMay", "MNull"):
            db.insert_snapshot(self.conn, mint=m, ts=10.0, trigger="mcap_12000",
                               mcap_usd=12000.0, price_usd=1.0, holders=None,
                               top10_weight=None, creator_share=None)
        stats = progress.progression(self.conn)
        self.assertEqual(stats["crossed_decision"], 1)  # seul MStd
        self.assertEqual(stats["non_standard"], 1)
        self.assertEqual(stats["non_classes"], 1)

    def test_empty_db(self):
        stats = progress.progression(self.conn)
        self.assertEqual(stats["coins"], 0)
        self.assertIsNone(stats["verdict"])
        self.assertIn("aucun", progress.format_progression(stats))


if __name__ == "__main__":
    unittest.main()
