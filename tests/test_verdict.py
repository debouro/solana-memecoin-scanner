import unittest

from memebot.verdict import Verdict, compute_verdict


def make_labels(n_coins, n_winners):
    labels = {}
    for i in range(n_coins):
        win = i < n_winners
        labels[f"mint{i}"] = {"label": "gem" if win else "dead", "pnl_pct": 0.9 if win else -0.6}
    return labels


class TestComputeVerdict(unittest.TestCase):
    def test_insufficient_when_too_few_coins(self):
        labels = make_labels(5, 2)
        signals = {m: {"s": 1.0} for m in labels}
        res = compute_verdict(labels, signals, min_coins=10, min_winners=3, min_alerts=5, lift_min=2.0)
        self.assertEqual(res.verdict, Verdict.INSUFFICIENT)

    def test_insufficient_when_too_few_winners(self):
        labels = make_labels(20, 2)
        signals = {m: {"s": 1.0} for m in labels}
        res = compute_verdict(labels, signals, min_coins=10, min_winners=5, min_alerts=5, lift_min=2.0)
        self.assertEqual(res.verdict, Verdict.INSUFFICIENT)

    def test_confirmed_when_signal_beats_random(self):
        labels = make_labels(20, 5)  # baseline 25 %
        signals = {m: {"s": 1.0 if labels[m]["label"] == "gem" else 0.0} for m in labels}
        res = compute_verdict(labels, signals, min_coins=10, min_winners=5, min_alerts=5, lift_min=2.0)
        self.assertEqual(res.verdict, Verdict.CONFIRMED)
        self.assertEqual(res.best_signal, "s")
        self.assertAlmostEqual(res.baseline_precision, 0.25)
        self.assertAlmostEqual(res.best_lift, 4.0)
        self.assertGreater(res.net_paper_gain_pct, 0)

    def test_not_confirmed_when_signal_is_noise(self):
        labels = make_labels(20, 5)
        # signal inversé : alerte sur les perdants
        signals = {m: {"s": 0.0 if labels[m]["label"] == "gem" else 1.0} for m in labels}
        res = compute_verdict(labels, signals, min_coins=10, min_winners=5, min_alerts=5, lift_min=2.0)
        self.assertEqual(res.verdict, Verdict.NOT_CONFIRMED)
        self.assertLessEqual(res.best_lift, 1.0)


if __name__ == "__main__":
    unittest.main()
