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


class TestVerdictLiftCI(unittest.TestCase):
    def test_lift_ci_in_details_and_gate(self):
        # signal parfait sur 20 coins (10 gems) : lift ponctuel élevé mais petit échantillon
        # -> le verdict doit exposer lift_ci et ne confirmer que si borne basse > 1
        from memebot.verdict import compute_verdict, Verdict
        labels = {f"m{i}": {"label": "gem" if i % 2 == 0 else "dead", "pnl_pct": 1.0 if i % 2 == 0 else -0.5}
                  for i in range(20)}
        signals = {f"m{i}": {"sig": 10.0 if i % 2 == 0 else 0.0} for i in range(20)}
        res = compute_verdict(labels, signals, min_coins=10, min_winners=5, min_alerts=5, lift_min=2.0)
        self.assertIn("lift_ci", res.details)
        self.assertEqual(len(res.details["lift_ci"]), 2)
        self.assertLessEqual(res.details["lift_ci"][0], res.best_lift)
        # avec 20 coins le CI inclut souvent <= 1 -> pas confirmé malgré lift 2
        if res.details["lift_ci"][0] <= 1.0:
            self.assertEqual(res.verdict, Verdict.NOT_CONFIRMED)
