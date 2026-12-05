import unittest

from memebot.tracker import CoinTracker, GapDetector


class TestCoinTracker(unittest.TestCase):
    def setUp(self):
        self.tracker = CoinTracker((12000.0, 15000.0, 20000.0), (60.0, 120.0), 12000.0)

    def test_threshold_crossings(self):
        self.assertEqual(self.tracker.update(0, 5000.0), [])
        triggers = self.tracker.update(10, 13000.0)
        self.assertEqual([t.label for t in triggers], ["mcap_12000"])
        self.assertEqual(self.tracker.t_decision, 10)
        triggers = self.tracker.update(20, 16000.0)
        self.assertEqual([t.label for t in triggers], ["mcap_15000"])

    def test_offsets_after_decision(self):
        self.tracker.update(10, 13000.0)
        triggers = self.tracker.update(70, 16000.0)
        labels = sorted(t.label for t in triggers)
        self.assertIn("mcap_15000", labels)
        self.assertIn("+60s", labels)
        triggers = self.tracker.update(131, 21000.0)
        labels = sorted(t.label for t in triggers)
        self.assertIn("mcap_20000", labels)
        self.assertIn("+120s", labels)

    def test_no_duplicate_triggers(self):
        triggers = self.tracker.update(10, 25000.0)
        self.assertEqual(
            sorted(t.label for t in triggers), ["mcap_12000", "mcap_15000", "mcap_20000"]
        )
        self.assertEqual(self.tracker.update(11, 26000.0), [])
        late = self.tracker.update(200, 27000.0)
        self.assertEqual(sorted(t.label for t in late), ["+120s", "+60s"])
        self.assertEqual(self.tracker.update(300, 28000.0), [])

    def test_none_mcap_does_not_trigger(self):
        self.assertEqual(self.tracker.update(0, None), [])
        self.assertIsNone(self.tracker.t_decision)
        triggers = self.tracker.update(10, 13000.0)
        self.assertEqual([t.label for t in triggers], ["mcap_12000"])


class TestGapDetector(unittest.TestCase):
    def test_gap_detected_over_threshold(self):
        det = GapDetector(60.0)
        self.assertIsNone(det.mark(1000.0))
        self.assertIsNone(det.mark(1030.0))
        gap = det.mark(1200.0)
        self.assertEqual(gap, (1030.0, 1200.0))

    def test_no_gap_under_threshold(self):
        det = GapDetector(60.0)
        det.mark(1000.0)
        self.assertIsNone(det.mark(1060.0))

    def test_seed_detects_restart_gap(self):
        # redémarrage du process : le détecteur est amorcé avec le dernier ts en base
        det = GapDetector(60.0)
        det.seed(1000.0)
        self.assertIsNone(det.mark(1030.0))  # reprise rapide : pas de trou
        det2 = GapDetector(60.0)
        det2.seed(1000.0)
        gap = det2.mark(1200.0)  # arrêt de 200 s entre deux runs : trou détecté
        self.assertEqual(gap, (1000.0, 1200.0))

    def test_seed_ignored_once_started(self):
        det = GapDetector(60.0)
        det.mark(1000.0)
        det.seed(500.0)  # ne doit pas écraser l'état interne
        self.assertEqual(det.mark(1100.0), (1000.0, 1100.0))


if __name__ == "__main__":
    unittest.main()
