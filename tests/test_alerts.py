import unittest

from memebot.alerts import (
    alert_badge, build_alert, fmt_age, fmt_sol, fmt_usd, fmt_x, format_alert, profile_checks,
)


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

    def test_fmt_sol(self):
        self.assertEqual(fmt_sol(12.345), "12.35 SOL")
        self.assertEqual(fmt_sol(4.0), "4.00 SOL")
        self.assertEqual(fmt_sol(None), "—")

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

    def test_full_sections_like_reference(self):
        info = {
            "name": "Gemwave", "symbol": "GEM", "created_at": 1000.0, "age_s": 190,
            "mcap_usd": 15200.0, "entry_x": 1.27, "trigger": "mcap_15000", "t0_offset_s": 30,
            "volume_usd": 16800.0, "signal": "RALLY", "profile": "Rally", "now": 1190.0,
            "zone_mcap_usd": 12100.0, "velocity_usd_min": 3700.0, "creator_share_pct": 3.46,
            "bundles_count": 0, "holders": 111, "top10_pct": 26.9,
        }
        text, _ = format_alert("MintABC123", info, status="non validé")
        self.assertIn("Holders = 111", text)
        self.assertIn("Profil A 6/6", text)
        self.assertIn("├ Zone ✅ 12.1K $", text)
        self.assertIn("├ Montée ✅ 3.7K $/min", text)
        self.assertIn("├ Dev ✅ 3,46 %", text)
        self.assertIn("├ Bundles ✅ 0", text)
        self.assertIn("├ Holders ✅ 111", text)
        self.assertIn("└ Zone décision ✅ 15.2K $", text)
        self.assertIn("Auditor (info, avant migration)", text)
        self.assertIn("Top 10 🚫 26,90 % (seuil &lt; 25 %, hors règle)", text)
        self.assertIn("n/a avant migration", text)
        self.assertIn("Aucun ordre passé par le bot", text)
        self.assertIn("pas un conseil financier", text)
        self.assertIn("décision à t0 + 30 s", text)

    def test_missing_data_is_dash_never_zero(self):
        text, _ = format_alert("M", {"name": "X"}, status="confirmé")
        self.assertIn("Holders = —", text)
        self.assertIn("Volume = —", text)
        self.assertNotIn("Holders = 0", text)
        checks = profile_checks({})
        self.assertTrue(all(c["detail"] == "—" for c in checks))
        # Top 10 inconnu -> "—", jamais ✅ (régression : affichait ✅ sur une donnée None)
        self.assertIn("Top 10 — —", text)
        self.assertNotIn("Top 10 ✅", text)

    def test_auditor_fees_dust_ok(self):
        info = {"name": "X", "fees_paid_sol": 12.345, "dust_wallet_pct": 32.0}
        text, _ = format_alert("M", info, status="confirmé")
        self.assertIn("├ Fees ✅ 12.35 SOL", text)
        self.assertIn("├ Dust wallets ✅ 32,00 %", text)

    def test_auditor_fees_dust_rug(self):
        info = {"name": "X", "fees_paid_sol": 1.2, "dust_wallet_pct": 68.0}
        text, _ = format_alert("M", info, status="confirmé")
        self.assertIn("├ Fees ❌ 1.20 SOL (rug si &lt; 2 SOL)", text)
        self.assertIn("├ Dust wallets ❌ 68,00 % (rug si ≥ 50 %)", text)

    def test_auditor_fees_dust_missing(self):
        text, _ = format_alert("M", {"name": "X"}, status="confirmé")
        self.assertIn("├ Fees — —", text)
        self.assertIn("├ Dust wallets — —", text)
        self.assertNotIn("Fees ✅ 0", text)
        self.assertNotIn("Dust wallets ✅ 0", text)

    def test_auditor_mint_freeze_revoked(self):
        info = {"name": "X", "mint_auth_revoked": True, "freeze_auth_revoked": True}
        text, _ = format_alert("M", info, status="confirmé")
        self.assertIn("└ Mint ✅ · Freeze ✅", text)

    def test_auditor_mint_freeze_active(self):
        info = {"name": "X", "mint_auth_revoked": False, "freeze_auth_revoked": False}
        text, _ = format_alert("M", info, status="confirmé")
        self.assertIn("└ Mint ❌ · Freeze ❌", text)

    def test_auditor_mint_freeze_unknown(self):
        text, _ = format_alert("M", {"name": "X"}, status="confirmé")
        self.assertIn("└ Mint — · Freeze —", text)


class TestProfileChecks(unittest.TestCase):
    def test_all_pass(self):
        info = {"zone_mcap_usd": 12100.0, "velocity_usd_min": 3700.0, "creator_share_pct": 3.46,
                "bundles_count": 0, "holders": 111, "mcap_usd": 15200.0}
        checks = profile_checks(info)
        self.assertEqual(len(checks), 6)
        self.assertTrue(all(c["ok"] for c in checks))

    def test_failing_checks(self):
        checks = profile_checks({"zone_mcap_usd": 50000.0, "velocity_usd_min": -5.0,
                                 "creator_share_pct": 40.0, "bundles_count": 3,
                                 "holders": 10, "mcap_usd": 15200.0})
        self.assertEqual(sum(1 for c in checks if c["ok"]), 1)  # seule la zone décision passe

    def test_profile_three_states_unknown_is_dash(self):
        # affichage 3 états : ✅ ok, ❌ ko, — inconnu (jamais compté comme ok, jamais 0)
        from memebot import alerts
        info = {"name": "X", "symbol": "X", "now": 2000.0, "created_at": 1000.0,
                "zone_mcap_usd": 12000.0, "velocity_usd_min": None, "creator_share_pct": 5.0,
                "bundles_count": 0, "holders": None, "mcap_usd": 12500.0, "age_s": 1000.0,
                "entry_x": 1.04, "trigger": "mcap_12000", "t0_offset_s": 30}
        checks = alerts.profile_checks(info)
        oks = {c["label"]: c["ok"] for c in checks}
        self.assertIsNone(oks["Montée"])     # inconnu -> None (pas False)
        self.assertIsNone(oks["Holders"])
        self.assertIs(oks["Zone"], True)
        self.assertIs(oks["Dev"], True)
        text, _ = alerts.format_alert("mintX", info, status="non confirmé")
        self.assertIn("Profil A 4/6 (2 inconnus)", text)
        self.assertIn("├ Montée — —", text)
        self.assertIn("├ Holders — —", text)

    def test_dev_sold_affichage(self):
        from memebot import alerts
        info = {"name": "X", "symbol": "X", "now": 2000.0, "zone_mcap_usd": 12000.0,
                "velocity_usd_min": 10.0, "creator_share_pct": 5.0, "bundles_count": 0,
                "holders": 150, "mcap_usd": 12500.0, "dev_sold_pct": 0.75}
        checks = alerts.profile_checks(info)
        dev = next(c for c in checks if c["label"] == "Dev")
        self.assertIs(dev["ok"], False)  # 75 % > 50 % -> ❌
        self.assertIn("75 %", dev["detail"])
        text, _ = alerts.format_alert("mintX", info, status="non confirmé")
        self.assertIn("a vendu 75 %", text)
        # dev_sold inconnu -> repli sur creator_share, et None -> "—"
        info2 = dict(info, dev_sold_pct=None)
        dev2 = next(c for c in alerts.profile_checks(info2) if c["label"] == "Dev")
        self.assertIs(dev2["ok"], True)


if __name__ == "__main__":
    unittest.main()


class TestFreshWalletsLine(unittest.TestCase):
    def test_fresh_three_states(self):
        # ✅ < 15 %, ❌ >= 15 %, — inconnu (jamais ✅ sur None)
        text, _ = format_alert("M", {"name": "X", "fresh_holdings_pct": 8.0}, status="confirmé")
        self.assertIn("Fresh wallets ✅ 8,00 %", text)
        text, _ = format_alert("M", {"name": "X", "fresh_holdings_pct": 22.5}, status="confirmé")
        self.assertIn("Fresh wallets ❌ 22,50 % (rug si ≥ 15 %)", text)
        text, _ = format_alert("M", {"name": "X"}, status="confirmé")
        self.assertIn("Fresh wallets — —", text)
        self.assertNotIn("Fresh wallets ✅", text)
