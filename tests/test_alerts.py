import unittest

from memebot.alerts import alert_badge, build_alert, fmt_age, fmt_usd, fmt_x, format_alert


class TestBuildAlert(unittest.TestCase):
    def test_locked_without_confirmed_verdict(self):
        msg = build_alert("mintA", {"s": 1.0}, verdict=None, allow_unvalidated=False)
        self.assertIsNone(msg)
        msg = build_alert("mintA", {"s": 1.0}, verdict="insuffisant", allow_unvalidated=False)
        self.assertIsNone(msg)

    def test_unvalidated_alert_is_marked(self):
        msg = build_alert("mintA", {"s": 1.0}, verdict=None, allow_unvalidated=True)
        self.assertIn("NON VALIDÉ", msg)
        self.assertIn("mintA", msg)
        self.assertIn("pas un conseil financier", msg)

    def test_confirmed_verdict_has_no_warning(self):
        msg = build_alert("mintA", {"s": 1.0, "noise": None}, verdict="confirmé", allow_unvalidated=False)
        self.assertNotIn("NON VALIDÉ", msg)
        self.assertNotIn("noise", msg)  # signaux vides exclus
        self.assertIn("- s: 1.0", msg)


class TestFormatHelpers(unittest.TestCase):
    def test_fmt_usd(self):
        self.assertEqual(fmt_usd(15200.0), "15.2K $")
        self.assertEqual(fmt_usd(950.0), "950 $")
        self.assertEqual(fmt_usd(None), "—")

    def test_fmt_age(self):
        self.assertEqual(fmt_age(45), "45s")
        self.assertEqual(fmt_age(190), "3m")
        self.assertEqual(fmt_age(3600), "1h")
        self.assertEqual(fmt_age(None), "—")

    def test_fmt_x(self):
        self.assertEqual(fmt_x(1.04), "1.0x")
        self.assertEqual(fmt_x(None), "—")

    def test_badge(self):
        self.assertEqual(alert_badge("confirmé"), "PAPER")
        self.assertEqual(alert_badge("non validé"), "PAPER - non validé")


class TestFormatAlert(unittest.TestCase):
    def test_design_and_safety(self):
        info = {
            "name": "Gem<script>", "symbol": "GEM", "created_at": 1000.0, "age_s": 190,
            "mcap_usd": 15200.0, "entry_x": 1.27, "trigger": "mcap_15000",
            "t0_offset_s": 30, "volume_usd": 16800.0, "signal": "RALLY", "profile": "Rally",
            "now": 1190.0,
        }
        text, buttons = format_alert("MintABC123", info, status="non validé")
        self.assertIn("🚨 <b>Banger Alert</b> 🚨", text)
        self.assertIn("PAPER - non validé", text)
        self.assertIn("⚡ <b>RALLY</b> · Rally", text)
        self.assertIn("├ Age: 3m", text)
        self.assertIn("└ Bot @ 15.2K $ [1.3x] (30s)", text)
        self.assertIn("<code>MintABC123</code>", text)
        self.assertIn("Marketcap = 15.2K $", text)
        self.assertIn("Volume = 16.8K $", text)
        self.assertIn("pas un conseil financier", text)
        self.assertIn("Gem&lt;script&gt;", text)  # contenu échappé (HTML)
        self.assertNotIn("<script>", text)
        self.assertEqual(buttons, [[("📈 Chart", "https://dexscreener.com/solana/MintABC123")]])

    def test_confirmed_status_has_no_warning_badge(self):
        text, _ = format_alert("M", {"name": "X"}, status="confirmé")
        self.assertIn("<b>PAPER</b>", text)
        self.assertNotIn("non validé", text)


if __name__ == "__main__":
    unittest.main()
