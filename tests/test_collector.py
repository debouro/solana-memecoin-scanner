import unittest

from memebot.collector import next_backoff, route_event


class TestBackoff(unittest.TestCase):
    def test_backoff_grows_and_is_capped(self):
        self.assertEqual(next_backoff(1.0), 2.0)
        self.assertEqual(next_backoff(2.0), 4.0)
        self.assertEqual(next_backoff(45.0), 60.0)
        self.assertEqual(next_backoff(100.0), 60.0)


class TestRouteEvent(unittest.TestCase):
    def test_create_event_is_new_token_not_trade(self):
        # un événement de création contient signature + mint : il ne doit pas être pris pour un trade
        event = {
            "signature": "5abc...",
            "mint": "PumpMint111",
            "txType": "create",
            "name": "MyCoin",
            "symbol": "MYC",
            "traderPublicKey": "Creator",
        }
        self.assertEqual(route_event(event), "new_token")

    def test_migration_event(self):
        self.assertEqual(route_event({"txType": "migrate", "mint": "M"}), "migration")

    def test_trade_event(self):
        event = {"signature": "9xyz", "mint": "PumpMint111", "txType": "buy", "isBuy": True}
        self.assertEqual(route_event(event), "trade")

    def test_create_without_txtype_but_with_name(self):
        self.assertEqual(route_event({"mint": "M", "name": "Coin"}), "new_token")

    def test_unknown_event(self):
        self.assertIsNone(route_event({}))
        self.assertIsNone(route_event({"hello": "world"}))


if __name__ == "__main__":
    unittest.main()
