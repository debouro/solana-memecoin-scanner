import tempfile
import unittest
from pathlib import Path

from memebot import db
from memebot.validate import format_report, validate_db

MINT_OK = "W4ZAQt5UAY3rBjvWkRT2W3msyjpNc1LG5MWmdCC8GZH"  # 44 chars base58


class TestValidate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_base_propre_est_ok(self):
        db.insert_coin(self.conn, MINT_OK, "A", "A", "C", 1000.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint=MINT_OK, ts=1100.0, trigger="mcap_12000",
                           mcap_usd=12500.0, price_usd=0.00001, holders=50,
                           top10_weight=0.2, creator_share=0.03, curve_progress=0.01)
        db.insert_trade(self.conn, signature="s1", mint=MINT_OK, ts=1050.0, side="buy",
                        sol_amount=1.0, token_amount=1000.0, trader="T")
        db.add_gap(self.conn, mint=MINT_OK, start_ts=2000.0, end_ts=2060.0, kind="poll_gap")
        db.add_watch_alert(self.conn, 42, MINT_OK, 25000.0, 1000.0, direction="up")
        rep = validate_db(self.conn, now=10000.0)
        self.assertTrue(rep["ok"], rep["issues"])
        self.assertEqual(rep["stats"]["coins"], 1)
        self.assertEqual(rep["info"]["standard_ayant_franchi_12k"], 1)
        self.assertEqual(rep["info"]["snapshots_derniere_heure"], 0)  # ts=1100, fenêtre = [6400, 10000]
        self.assertEqual(rep["info"]["snapshots_derniere_24h"], 1)
        self.assertIn("✅", format_report(rep))
        self.assertIn("instantanés dernière heure", format_report(rep))

    def test_detecte_les_incoherences(self):
        db.insert_coin(self.conn, "!!!pasbase58!!!", "A", "A", "C", -5.0, curve_type="weird")
        db.insert_snapshot(self.conn, mint=MINT_OK, ts=1100.0, trigger="mcap_12000",
                           mcap_usd=5000.0, price_usd=-1.0, holders=-3,
                           top10_weight=1.5, creator_share=None, curve_progress=None)
        db.insert_trade(self.conn, signature="s1", mint=MINT_OK, ts=1050.0, side="hold",
                        sol_amount=-1.0, token_amount=1000.0, trader="T")
        db.add_gap(self.conn, mint=MINT_OK, start_ts=2060.0, end_ts=2000.0, kind="poll_gap")
        # insertion directe pour simuler une ligne corrompue (le helper valide déjà)
        self.conn.execute(
            "INSERT INTO watch_alerts(chat_id, mint, threshold_usd, created_at, direction) "
            "VALUES (42, ?, -5.0, 1000.0, 'sideways')", (MINT_OK,)
        )
        self.conn.commit()
        rep = validate_db(self.conn, now=3000.0)
        self.assertFalse(rep["ok"])
        self.assertGreaterEqual(rep["n_issues"], 5)
        text = format_report(rep)
        self.assertIn("❌", text)
        # mcap < seuil du trigger détecté (5000 < 12000)
        self.assertTrue(any("snapshot" in i for i in rep["issues"]))

    def test_trade_orphelin_en_info_pas_erreur(self):
        db.insert_trade(self.conn, signature="s9", mint=MINT_OK, ts=1050.0, side="sell",
                        sol_amount=0.5, token_amount=10.0, trader="T")  # mint jamais vu en coins
        rep = validate_db(self.conn, now=3000.0)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["info"]["trades_orphelins"], 1)


if __name__ == "__main__":
    unittest.main()
