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
    def test_message_format_up(self):
        text, buttons = watch.format_watch_alert("Gemwave", "GEM", 25000.0, "MintABC", direction="up")
        self.assertIn("Gemwave (GEM)", text)
        self.assertIn("💰 <b>Gemwave (GEM)</b> est monté à 25.0K $ de MarketCap !", text)
        self.assertIn("CA : <code>MintABC</code>", text)
        self.assertIn("pas un conseil financier", text)
        self.assertEqual(buttons, [[("📈 Chart", "https://dexscreener.com/solana/MintABC")]])

    def test_message_format_down(self):
        text, _ = watch.format_watch_alert("Gemwave", "GEM", 18000.0, "MintABC", direction="down")
        self.assertIn("a chuté à 18.0K $ de MarketCap !", text)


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
        self.assertIn("est monté à 20.0K $ de MarketCap !", text)
        # déjà déclenchée : ne repart pas
        fired2 = watch.fire_due(self.conn, "MintABC", 30000.0, 3000.0, lambda *a: sent.append(a))
        self.assertEqual(fired2, [])
        self.assertEqual(len(sent), 1)

    def test_none_mcap_fires_nothing(self):
        db.add_watch_alert(self.conn, 42, "MintABC", 20000.0, 1000.0)
        self.assertEqual(watch.fire_due(self.conn, "MintABC", None, 2000.0, lambda *a: None), [])

    def test_up_alert_fires_on_jump_over_threshold(self):
        # cas 1 : coin à 11k, alerte à 12k, saut direct à 13k -> l'alerte part quand même
        db.add_watch_alert(self.conn, 42, "MintABC", 12000.0, 1000.0, direction="up")
        sent = []
        fired = watch.fire_due(self.conn, "MintABC", 13000.0, 2000.0, lambda *a: sent.append(a))
        self.assertEqual(len(fired), 1)
        self.assertIn("est monté à 12.0K $ de MarketCap !", sent[0][1])

    def test_down_alert_fires_only_when_mcap_drops(self):
        # cas 2 : coin à 16k, alerte baisse à 14k -> rien à 16k, notif à 13.5k
        db.add_watch_alert(self.conn, 42, "MintABC", 14000.0, 1000.0, direction="down")
        sent = []
        self.assertEqual(watch.fire_due(self.conn, "MintABC", 16000.0, 2000.0, lambda *a: sent.append(a)), [])
        self.assertEqual(sent, [])
        fired = watch.fire_due(self.conn, "MintABC", 13500.0, 3000.0, lambda *a: sent.append(a))
        self.assertEqual(len(fired), 1)
        self.assertIn("a chuté à 14.0K $ de MarketCap !", sent[0][1])

    def test_up_alert_does_not_fire_on_drop(self):
        db.add_watch_alert(self.conn, 42, "MintABC", 12000.0, 1000.0, direction="up")
        self.assertEqual(watch.fire_due(self.conn, "MintABC", 9000.0, 2000.0, lambda *a: None), [])

    def test_is_due_directions(self):
        up = {"threshold_usd": 12000.0, "direction": "up"}
        down = {"threshold_usd": 14000.0, "direction": "down"}
        self.assertTrue(watch.is_due(up, 12000.0))
        self.assertTrue(watch.is_due(up, 13000.0))
        self.assertFalse(watch.is_due(up, 11999.0))
        self.assertTrue(watch.is_due(down, 14000.0))
        self.assertTrue(watch.is_due(down, 10000.0))
        self.assertFalse(watch.is_due(down, 15000.0))
        self.assertFalse(watch.is_due(up, None))
        self.assertFalse(watch.is_due(down, None))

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


class TestWatchAlertMigration(unittest.TestCase):
    def test_direction_column_added_on_old_db(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            conn = sqlite3.connect(str(path))
            conn.execute(
                "CREATE TABLE watch_alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL, "
                "mint TEXT NOT NULL, threshold_usd REAL NOT NULL, created_at REAL NOT NULL, "
                "fired_at REAL, active INTEGER NOT NULL DEFAULT 1)"
            )
            conn.commit()
            db._migrate(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(watch_alerts)").fetchall()}
            self.assertIn("direction", cols)
            # add_watch_alert fonctionne avec la valeur par défaut 'up'
            db.init_db(conn)  # ne doit pas planter
            alert_id = db.add_watch_alert(conn, 1, "M", 100.0, 1.0)
            rows = db.due_watch_alerts(conn, "M")
            self.assertEqual(rows[0]["direction"], "up")
            conn.close()


if __name__ == "__main__":
    unittest.main()
