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


class TestProfileLiftCI(unittest.TestCase):
    def test_lift_ci_present_and_displayed(self):
        # reutilise le pattern de TestProfile : 6 coins, feature discriminante
        import tempfile
        from pathlib import Path
        from memebot import db
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        conn = db.connect(Path(tmp.name) / "t.db")
        for i, (label, v) in enumerate([("gem", 9.0), ("gem", 8.0), ("gem", 8.5),
                                         ("dead", 1.0), ("dead", 0.5), ("dead", 1.5)]):
            db.insert_coin(conn, f"M{i}", "N", "S", "C", 900.0, curve_type="standard")
            db.insert_snapshot(conn, mint=f"M{i}", ts=1000.0 + i, trigger="mcap_12000",
                               mcap_usd=12000.0, price_usd=1.0, holders=10,
                               top10_weight=0.2, creator_share=0.05)
            db.insert_signal(conn, f"M{i}", 1000.0 + i, "ma_feat", v)
            db.insert_label(conn, mint=f"M{i}", t_decision=1000.0 + i, label=label,
                            entry_price_usd=1.0, exit_price_usd=2.0, exit_ts=1060.0 + i,
                            pnl_pct=1.0 if label == "gem" else -0.5)
        rep = gem_profile(conn)
        row = next(r for r in rep["features"] if r["name"] == "sig:ma_feat")
        self.assertIn("lift_ci", row)
        self.assertIsNotNone(row["lift_ci"][0])
        self.assertLessEqual(row["lift_ci"][0], row["lift"])
        text = format_profile(rep)
        self.assertIn("IC95", text)
        self.assertIn("IC95 du lift > 1", text)
