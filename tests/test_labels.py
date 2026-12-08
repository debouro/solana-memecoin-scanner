import unittest

from memebot import labels

PARAMS = dict(delay_s=40.0, ticket_usd=47.50, slippage_pct=10.0, fee_pct_per_leg=1.25,
              win_pct=100.0, loss_pct=-50.0, window_s=3600.0)


class TestSimulateEntry(unittest.TestCase):
    def test_win_when_plus100_before_minus50(self):
        prices = [(1040.0, 1.0), (1100.0, 2.5), (1200.0, 0.1)]
        res = labels.simulate_entry(prices, 1000.0, **PARAMS)
        self.assertEqual(res.label, "gem")
        self.assertEqual(res.exit_ts, 1100.0)
        tokens = 47.50 * (1 - 0.0125) / 1.10
        expected_pnl = tokens * 2.5 * (1 - 0.0125) / 47.50 - 1.0
        self.assertAlmostEqual(res.pnl_pct, expected_pnl, places=12)

    def test_loss_when_minus50_first(self):
        prices = [(1040.0, 1.0), (1100.0, 0.4)]
        res = labels.simulate_entry(prices, 1000.0, **PARAMS)
        self.assertEqual(res.label, "dead")
        self.assertEqual(res.exit_ts, 1100.0)

    def test_timeout_is_dead(self):
        prices = [(1040.0, 1.0), (4000.0, 1.05)]
        res = labels.simulate_entry(prices, 1000.0, **PARAMS)
        self.assertEqual(res.label, "dead")
        self.assertEqual(res.exit_ts, 4000.0)

    def test_entry_price_is_first_at_or_after_t_entry(self):
        # RÉGRESSION 08/12 (avis externe) : l'achat a lieu à t_entry = t_decision+40 s ->
        # prix d'entrée = PREMIER prix connu à/après t_entry (1.05), PAS le prix à t_decision (1.0)
        prices = [(1000.0, 1.0), (1040.0, 1.05), (1100.0, 2.5)]
        res = labels.simulate_entry(prices, 1000.0, **PARAMS)
        self.assertEqual(res.entry_price_usd, 1.05)
        self.assertEqual(res.label, "gem")

    def test_entry_price_fallback_after_decision_when_no_prior_price(self):
        prices = [(1040.0, 1.0), (1100.0, 2.5)]
        res = labels.simulate_entry(prices, 1000.0, **PARAMS)
        self.assertEqual(res.entry_price_usd, 1.0)
        self.assertEqual(res.label, "gem")

    def test_no_price_after_entry_returns_none(self):
        prices = [(1000.0, 1.0)]
        self.assertIsNone(labels.simulate_entry(prices, 1000.0, **PARAMS))

    def test_window_limit_excludes_late_win(self):
        # +100% atteint après la fenêtre d'une heure : pas un gagnant
        prices = [(1040.0, 1.0), (1000.0 + 40.0 + 3600.0 + 10.0, 5.0)]
        res = labels.simulate_entry(prices, 1000.0, **PARAMS)
        self.assertEqual(res.label, "dead")


if __name__ == "__main__":
    unittest.main()
