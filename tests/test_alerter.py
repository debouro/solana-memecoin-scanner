import tempfile
import types
import unittest
from pathlib import Path

from memebot import alerter, db


def make_settings(**kw):
    base = dict(allow_unvalidated_alerts=False)
    base.update(kw)
    return types.SimpleNamespace(**base)


class TestShouldAlert(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_locked_without_verdict(self):
        ok, status = alerter.should_alert(self.conn, make_settings())
        self.assertFalse(ok)
        self.assertIn("verrouillé", status)

    def test_locked_when_verdict_not_confirmed(self):
        db.insert_verdict(self.conn, 1.0, "insuffisant", {})
        ok, _ = alerter.should_alert(self.conn, make_settings())
        self.assertFalse(ok)

    def test_allowed_when_confirmed(self):
        db.insert_verdict(self.conn, 1.0, "confirmé", {})
        ok, status = alerter.should_alert(self.conn, make_settings())
        self.assertTrue(ok)
        self.assertEqual(status, "confirmé")

    def test_unvalidated_allowed_only_if_flag(self):
        ok, status = alerter.should_alert(self.conn, make_settings(allow_unvalidated_alerts=True))
        self.assertTrue(ok)
        self.assertEqual(status, "non validé")


class TestMaybeAlert(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_no_send_when_locked(self):
        sent = []
        status = alerter.maybe_alert(self.conn, make_settings(), "M", {"name": "X"}, lambda *a: sent.append(a))
        self.assertIsNone(status)
        self.assertEqual(sent, [])

    def test_sends_when_confirmed(self):
        db.insert_verdict(self.conn, 1.0, "confirmé", {})
        sent = []
        status = alerter.maybe_alert(
            self.conn, make_settings(), "MintXYZ", {"name": "X", "mcap_usd": 15200.0},
            lambda *a: sent.append(a),
        )
        self.assertEqual(status, "confirmé")
        self.assertEqual(len(sent), 1)
        mint, text, buttons = sent[0]
        self.assertEqual(mint, "MintXYZ")
        self.assertIn("Banger Alert", text)
        self.assertEqual(buttons[0][0][1], "https://dexscreener.com/solana/MintXYZ")


if __name__ == "__main__":
    unittest.main()
