import tempfile
import unittest
from pathlib import Path

from memebot import db, watch


class TestParseThreshold(unittest.TestCase):
    def test_plain_numbers(self):
        self.assertEqual(watch.parse_threshold("25000"), 25000.0)
        self.assertEqual(watch.parse_threshold(" 12000 "), 12000.0)
        self.assertEqual(watch.parse_threshold("15.5"), 15.5)

    def test_shortcuts(self):
        self.assertEqual(watch.parse_threshold("25k"), 25000.0)
        self.assertEqual(watch.parse_threshold("25K $"), 25000.0)
        self.assertEqual(watch.parse_threshold("1.5m"), 1_500_000.0)
        self.assertEqual(watch.parse_threshold("20 000"), 20000.0)

    def test_invalid(self):
        for bad in ("", "abc", "-5", "0", "k", None):
            self.assertIsNone(watch.parse_threshold(bad))


class TestFormatWatchAlert(unittest.TestCase):
    def test_message_format(self):
        text, buttons = watch.format_watch_alert("Gemwave", "GEM", 25000.0, "MintABC")
        self.assertIn("Gemwave GEM", text)
        self.assertIn("a atteint 25.0K $ de MarketCap !", text)
        self.assertIn("CA : <code>MintABC</code>", text)
        self.assertIn("pas un conseil financier", text)
        self.assertEqual(buttons, [[("📈 Chart", "https://dexscreener.com/solana/MintABC")]])


class TestFireDue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "t.db")
        db.insert_coin(self.conn, "MintABC", "Gemwave", "GEM", "Creator", 1000.0)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_no_fire_below_threshold(self):
        db.add_watch_alert(self.conn, 42, "MintABC", 20000.0, 1000.0)
        sent = []
        fired = watch.fire_due(self.conn, "MintABC", 15000.0, 2000.0, lambda *a: sent.append(a))
        self.assertEqual(fired, [])
        self.assertEqual(sent, [])

    def test_fires_once_at_threshold(self):
        db.add_watch_alert(self.conn, 42, "MintABC", 20000.0, 1000.0)
        sent = []
        fired = watch.fire_due(self.conn, "MintABC", 25000.0, 2000.0, lambda *a: sent.append(a))
        self.assertEqual(fired, [1])
        self.assertEqual(len(sent), 1)
        chat_id, text, buttons = sent[0]
        self.assertEqual(chat_id, 42)
        self.assertIn("a atteint 20.0K $ de MarketCap !", text)
        # déjà déclenchée : ne repart pas
        fired2 = watch.fire_due(self.conn, "MintABC", 30000.0, 3000.0, lambda *a: sent.append(a))
        self.assertEqual(fired2, [])
        self.assertEqual(len(sent), 1)

    def test_none_mcap_fires_nothing(self):
        db.add_watch_alert(self.conn, 42, "MintABC", 20000.0, 1000.0)
        self.assertEqual(watch.fire_due(self.conn, "MintABC", None, 2000.0, lambda *a: None), [])

    def test_works_for_mint_not_tracked_by_collector(self):
        # /alerte accepte n'importe quel mint : pas besoin de ligne dans coins
        db.add_watch_alert(self.conn, 42, "UnknownMint999", 100.0, 1000.0)
        sent = []
        fired = watch.fire_due(self.conn, "UnknownMint999", 150.0, 2000.0, lambda *a: sent.append(a))
        self.assertEqual(len(fired), 1)
        self.assertIn("UnknownMint999", sent[0][1])

    def test_multiple_thresholds_same_coin(self):
        db.add_watch_alert(self.conn, 42, "MintABC", 15000.0, 1000.0)
        db.add_watch_alert(self.conn, 42, "MintABC", 30000.0, 1000.0)
        sent = []
        fired = watch.fire_due(self.conn, "MintABC", 32000.0, 2000.0, lambda *a: sent.append(a))
        self.assertEqual(sorted(fired), [1, 2])  # les deux seuils atteints -> les deux partent
        self.assertEqual(len(sent), 2)


if __name__ == "__main__":
    unittest.main()
