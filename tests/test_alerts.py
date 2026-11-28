import unittest

from memebot.alerts import build_alert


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


if __name__ == "__main__":
    unittest.main()
