import unittest

from memebot.holders import compute_holder_stats


class TestHolderStats(unittest.TestCase):
    def test_empty(self):
        stats = compute_holder_stats([])
        self.assertIsNone(stats["holders"])
        self.assertIsNone(stats["top10_weight"])

    def test_basic(self):
        trades = [
            {"trader": "A", "side": "buy", "token_amount": 100.0},
            {"trader": "B", "side": "buy", "token_amount": 300.0},
            {"trader": "C", "side": "buy", "token_amount": 600.0},
            {"trader": "A", "side": "sell", "token_amount": 40.0},
        ]
        stats = compute_holder_stats(trades, creator="C")
        self.assertEqual(stats["holders"], 3)
        # A a vendu 40 -> solde net 60 ; total = 60 + 300 + 600 = 960
        self.assertAlmostEqual(stats["top_wallet_weight"], 600 / 960)
        self.assertAlmostEqual(stats["top10_weight"], 1.0)  # 3 holders < 10
        self.assertAlmostEqual(stats["creator_share"], 600 / 960)

    def test_seller_fully_out(self):
        trades = [
            {"trader": "A", "side": "buy", "token_amount": 100.0},
            {"trader": "A", "side": "sell", "token_amount": 100.0},
            {"trader": "B", "side": "buy", "token_amount": 50.0},
        ]
        stats = compute_holder_stats(trades)
        self.assertEqual(stats["holders"], 1)  # A est à zéro
        self.assertAlmostEqual(stats["top_wallet_weight"], 1.0)


if __name__ == "__main__":
    unittest.main()
