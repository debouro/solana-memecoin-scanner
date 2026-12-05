import tempfile
import unittest
from pathlib import Path

from memebot import db
from memebot.fiche import build_fiche


class TestFiche(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_fiche_coin_suivi(self):
        db.insert_coin(self.conn, "MintA", "Pork Pork", "PORK", "CreatorAAA", 1000.0,
                       curve_type="standard", social={"uri": "https://x.com/pork"})
        db.insert_trade(self.conn, signature="s1", mint="MintA", ts=1100.0, side="buy",
                        sol_amount=1.0, token_amount=1000.0, trader="B1", is_bundle=1)
        db.insert_snapshot(self.conn, mint="MintA", ts=2000.0, trigger="mcap_12000",
                           mcap_usd=15200.0, price_usd=0.000015, holders=156,
                           top10_weight=0.269, creator_share=0.0346, curve_progress=0.12)
        db.insert_label(self.conn, mint="MintA", t_decision=2000.0, label="gem",
                        entry_price_usd=0.000015, exit_price_usd=0.00004, exit_ts=2100.0, pnl_pct=152.3)
        db.add_watch_alert(self.conn, 42, "MintA", 25000.0, 1000.0, direction="up")
        text, buttons = build_fiche(self.conn, "MintA", mcap_now=18000.0,
                                    mcap_source="courbe standard", now=3000.0)
        self.assertIn("Pork Pork (PORK)", text)
        self.assertIn("<code>MintA</code>", text)
        self.assertIn("actif 🟢", text)
        self.assertIn("standard ✅ (prouvée)", text)
        self.assertIn("âge : 33m", text)
        self.assertIn("Marketcap actuel : 18.0K $ (source : courbe standard prouvée)", text)
        self.assertIn("mcap_12000", text)
        self.assertIn("Marketcap : 15.2K $", text)
        self.assertIn("Holders : 156", text)
        self.assertIn("Top 10 : 26,90 %", text)
        self.assertIn("Dev : 3,46 %", text)
        self.assertIn("Progression courbe : 12,00 %", text)
        self.assertIn("Trades lus : 1 (dont bundles : 1)", text)
        self.assertIn("gem (152,30 %)", text)
        self.assertIn("#1 📈 25.0K $ · en attente ⏳", text)
        self.assertIn("https://x.com/pork", text)
        self.assertIn("pas un conseil financier", text)
        self.assertEqual(buttons[0][0][0], "📈 Chart")
        self.assertEqual(buttons[0][1][0], "🐸 pump.fun")

    def test_fiche_mint_inconnu(self):
        text, _ = build_fiche(self.conn, "MintInconnu", mcap_now=None, mcap_source=None, now=3000.0)
        self.assertIn("<code>MintInconnu</code>", text)
        self.assertIn("pas encore suivi", text)
        self.assertIn("Marketcap actuel : — (source : inconnue)", text)
        self.assertIn("Étiquette : aucune (pas encore d'analyse)", text)
        self.assertIn("└ aucune", text)

    def test_fiche_mayhem_warns(self):
        db.insert_coin(self.conn, "MintM", "May", "MAY", "C", 1000.0, curve_type="mayhem")
        text, _ = build_fiche(self.conn, "MintM", mcap_now=None, mcap_source=None, now=3000.0)
        self.assertIn("mayhem ⚠️ (mcap non fiable)", text)

    def test_fiche_donnees_absentes_en_tiret(self):
        db.insert_coin(self.conn, "MintB", None, None, None, None, curve_type="unknown")
        text, _ = build_fiche(self.conn, "MintB", mcap_now=None, mcap_source=None, now=3000.0)
        self.assertIn("Type de courbe : inconnue ⚠️", text)
        self.assertIn("Créé le : —", text)
        self.assertIn("Créateur : <code>—</code>", text)
        self.assertIn("Dernier instantané : —", text)
        self.assertNotIn("Holders :", text)  # pas de section instantané si aucun snapshot
        self.assertIn("Social : —", text)


if __name__ == "__main__":
    unittest.main()
