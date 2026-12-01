import tempfile
import unittest
from pathlib import Path

from memebot import db
from memebot.profile import format_profile, gem_profile


class TestGemProfile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _coin(self, mint, label, t_dec, montee, top10):
        db.insert_coin(self.conn, mint, "C", "C", "CR", 1000.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint=mint, ts=t_dec, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=100,
                           top10_weight=top10, creator_share=0.01, curve_progress=0.02)
        db.insert_label(self.conn, mint=mint, t_decision=t_dec, label=label,
                        entry_price_usd=1.0, exit_price_usd=2.0, exit_ts=t_dec + 60, pnl_pct=1.0)
        db.insert_signal(self.conn, mint, as_of=t_dec, name="montée_$min", value=montee)

    def test_profile_ranks_discriminative_feature(self):
        # gems ont une grosse montée, dead une faible -> la montée doit arriver en tête (lift max)
        for i, (label, montee) in enumerate([("gem", 9.0), ("gem", 8.0), ("dead", 1.0), ("dead", 0.5)]):
            self._coin(f"M{i}", label, 1000.0 + i, montee, top10=0.2)
        rep = gem_profile(self.conn)
        self.assertEqual(rep["total"], 4)
        self.assertEqual(rep["winners"], 2)
        self.assertAlmostEqual(rep["baseline"], 0.5)
        self.assertTrue(rep["features"])
        self.assertEqual(rep["features"][0]["name"], "sig:montée_$min")
        self.assertGreaterEqual(rep["features"][0]["lift"], 2.0)
        text = format_profile(rep)
        self.assertIn("Profil des gems", text)
        self.assertIn("sig:montée_$min", text)
        self.assertIn("Critère le plus discriminant", text)

    def test_profile_sans_label(self):
        rep = gem_profile(self.conn)
        self.assertIn("error", rep)
        self.assertIn("aucune étiquette", format_profile(rep))

    def test_signal_hors_t0_ignored(self):
        # un signal à un autre as_of ne doit pas polluer le profil
        self._coin("M0", "gem", 1000.0, 9.0, 0.2)
        db.insert_signal(self.conn, "M0", as_of=9999.0, name="montée_$min", value=0.0)
        rep = gem_profile(self.conn)
        for f in rep.get("features", []):
            self.assertEqual(f["mean_gem"], 9.0)  # seule la valeur à t0 compte


if __name__ == "__main__":
    unittest.main()
