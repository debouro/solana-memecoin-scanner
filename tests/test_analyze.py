import tempfile
import types
import unittest
from pathlib import Path

from memebot import analyze, db


def make_settings():
    return types.SimpleNamespace(
        mcap_thresholds_usd=(12000.0, 15000.0, 20000.0),
        entry_delay_s=40.0, ticket_usd=47.50, slippage_pct=10.0, fee_pct_per_leg=1.25,
        win_pct=100.0, loss_pct=-50.0, label_window_s=3600.0,
        min_coins_for_verdict=100, min_winners_for_verdict=10,
        min_alerts_for_verdict=10, lift_min=2.0,
    )


class TestAnalyzePipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")
        self.settings = make_settings()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_full_pipeline_labels_signals_verdict(self):
        # un coin standard qui franchit 12k$ à t=1000 puis atteint +100% -> étiquette 'gem'
        db.insert_coin(self.conn, "MintA", "Gem", "GEM", "Creator1", 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint="MintA", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        # prix à t_entry (t_decision+40 s = 1040) = 1.0, puis +150 % à 1100 -> gem
        db.insert_post_migration_price(self.conn, mint="MintA", ts=1040.0, offset_label="+40s",
                                        price_usd=1.0, liquidity_usd=None, volume_usd=None)
        db.insert_post_migration_price(self.conn, mint="MintA", ts=1100.0, offset_label="+60s",
                                        price_usd=2.5, liquidity_usd=None, volume_usd=None)
        # signaux calculés à t_decision=1000 : les trades doivent être AVANT (anti-fuite)
        db.insert_trade(self.conn, signature="s1", mint="MintA", ts=950.0, side="buy",
                        sol_amount=1.0, token_amount=1000.0, trader="Buyer1")
        db.insert_trade(self.conn, signature="s2", mint="MintA", ts=960.0, side="buy",
                        sol_amount=2.0, token_amount=2000.0, trader="Buyer2", is_bundle=1)

        n_labels = analyze.run_labels(self.conn, self.settings)
        self.assertEqual(n_labels, 1)
        label = self.conn.execute("SELECT label, pnl_pct FROM labels WHERE mint='MintA'").fetchone()
        self.assertEqual(label[0], "gem")
        self.assertGreater(label[1], 0)

        n_signals = analyze.run_signals(self.conn, self.settings)
        self.assertEqual(n_signals, 1)
        sig = dict(self.conn.execute(
            "SELECT name, value FROM signals WHERE mint='MintA'").fetchall())
        self.assertEqual(sig["unique_buyers"], 2.0)
        self.assertEqual(sig["bundles_count"], 1.0)
        self.assertEqual(sig["time_to_threshold_s"], 100.0)
        # holders/top10 calculés depuis les trades (holder_stats)
        self.assertEqual(sig["holders"], 2.0)
        self.assertAlmostEqual(sig["top_wallet_weight"], 2000.0 / 3000.0)

        result = analyze.run_verdict(self.conn, self.settings)
        self.assertEqual(result.verdict.value, "insuffisant")  # 1 coin < min 100
        latest = db.latest_verdict(self.conn)
        self.assertEqual(latest["verdict"], "insuffisant")

    def test_mayhem_coins_excluded_from_labels(self):
        db.insert_coin(self.conn, "MintM", "Mayhem", "MHM", "C", 900.0, curve_type="mayhem")
        db.insert_snapshot(self.conn, mint="MintM", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 0)
        self.assertEqual(analyze.run_signals(self.conn, self.settings), 0)

    def test_gapped_coin_excluded_from_labels_and_signals(self):
        # un trou pendant la fenêtre d'étiquette -> aucune étiquette (règle PDF : l'analyse exclut)
        db.insert_coin(self.conn, "MintG", "G", "G", "C", 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint="MintG", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_post_migration_price(self.conn, mint="MintG", ts=1100.0, offset_label="+60s",
                                        price_usd=2.5, liquidity_usd=None, volume_usd=None)
        db.add_gap(self.conn, mint="MintG", start_ts=950.0, end_ts=1120.0, kind="poll_gap")
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 0)
        self.assertEqual(analyze.run_signals(self.conn, self.settings), 0)

    def test_gap_after_label_window_keeps_coin(self):
        db.insert_coin(self.conn, "MintH", "H", "H", "C", 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint="MintH", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_post_migration_price(self.conn, mint="MintH", ts=1100.0, offset_label="+60s",
                                        price_usd=2.5, liquidity_usd=None, volume_usd=None)
        db.add_gap(self.conn, mint="MintH", start_ts=850.0, end_ts=880.0, kind="poll_gap")  # avant la création
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 1)

    def test_filtered_coins_dead_rug_get_no_label(self):
        # un coin filtré par le collecteur (vélocité -> 'dead', rug-check -> 'rug') ne doit
        # JAMAIS recevoir d'étiquette ni de signaux, même s'il a un snapshot de seuil
        for mint, status in (("MintD", "out"), ("MintR", "rug")):
            db.insert_coin(self.conn, mint, "X", "X", "C", 900.0, curve_type="standard")
            db.set_status(self.conn, mint, status)
            db.insert_snapshot(self.conn, mint=mint, ts=1000.0, trigger="mcap_12000",
                               mcap_usd=12000.0, price_usd=1.0, holders=None,
                               top10_weight=None, creator_share=None)
            db.insert_post_migration_price(self.conn, mint=mint, ts=1100.0, offset_label="+60s",
                                            price_usd=2.5, liquidity_usd=None, volume_usd=None)
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 0)
        self.assertEqual(analyze.run_signals(self.conn, self.settings), 0)

    def test_unclassified_coins_excluded_too(self):
        # curve_type NULL (courbe jamais lue) : exclus de l'analyse, seul 'standard' prouvé passe
        db.insert_coin(self.conn, "MintU", "Unk", "UNK", "C", 900.0)
        db.insert_snapshot(self.conn, mint="MintU", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 0)
        self.assertEqual(analyze.run_signals(self.conn, self.settings), 0)

    def test_enrich_incomplete_decision_excluded_from_labels(self):
        # enrich_ok=0 (erreur RPC fees/auth à la décision) -> PAS de label : un coin mal enrichi
        # n'est pas un coin "sain", son étiquette serait biaisée
        db.insert_coin(self.conn, "MintE", "E", "E", "C", 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint="MintE", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None, enrich_ok=0)
        db.insert_post_migration_price(self.conn, mint="MintE", ts=1100.0, offset_label="+60s",
                                        price_usd=2.5, liquidity_usd=None, volume_usd=None)
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 0)
        # contrôle : enrich_ok=1 (ou NULL, vieilles bases) -> label présent
        db.insert_coin(self.conn, "MintF", "F", "F", "C", 900.0, curve_type="standard")
        db.insert_snapshot(self.conn, mint="MintF", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None, enrich_ok=1)
        db.insert_post_migration_price(self.conn, mint="MintF", ts=1100.0, offset_label="+60s",
                                        price_usd=2.5, liquidity_usd=None, volume_usd=None)
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 1)

    def test_discovered_late_coin_gets_no_label(self):
        # coin découvert tard (backfill HTTP / boosts) : pas de label, même avec snapshot 12k$
        db.insert_coin(self.conn, "MintL", "L", "L", "C", 900.0, curve_type="standard",
                       source="http_backfill", discovered_late=1)
        db.insert_snapshot(self.conn, mint="MintL", ts=1000.0, trigger="mcap_12000",
                           mcap_usd=12000.0, price_usd=1.0, holders=None,
                           top10_weight=None, creator_share=None)
        db.insert_post_migration_price(self.conn, mint="MintL", ts=1100.0, offset_label="+60s",
                                        price_usd=2.5, liquidity_usd=None, volume_usd=None)
        self.assertEqual(analyze.run_labels(self.conn, self.settings), 0)


if __name__ == "__main__":
    unittest.main()
