import struct
import unittest

from memebot import bonding, price


def make_account(vtr, vsr, supply, complete=0):
    # courbe standard prouvée : écarts virtuels exacts (73e12 tokens / 30 SOL)
    if supply == bonding.STANDARD_SUPPLY_RAW:
        rtr, rsr = vtr - 73_000_000_000_000, vsr - 30_000_000_000
    else:
        rtr, rsr = 0, 0
    return struct.pack("<8s5QB", b"\x00" * 8, vtr, vsr, rtr, rsr, supply, complete)


class FakeRpc:
    def __init__(self, data):
        self.data = data

    def get_bonding_curve(self, mint):
        return self.data


class FakeDex:
    def __init__(self, market_cap):
        self.market_cap = market_cap

    def token_prices(self, addresses):
        return {addresses[0]: {"marketCap": self.market_cap}} if self.market_cap else {}


class FakeGecko:
    def __init__(self, price):
        self.price = price

    def sol_price_usd(self):
        return self.price


class TestCurrentMarketCap(unittest.TestCase):
    def test_from_bonding_curve(self):
        vtr = 1_073_000_000_000_000
        vsr = 30_000_000_000  # 30 SOL
        rpc = FakeRpc(make_account(vtr, vsr, bonding.STANDARD_SUPPLY_RAW))
        mcap = price.current_market_cap_usd("M", rpc, FakeDex(None), FakeGecko(100.0))
        expected = vsr / vtr * bonding.STANDARD_SUPPLY_RAW / 1e9 * 100.0
        self.assertAlmostEqual(mcap, expected, places=3)

    def test_dexscreener_fallback_when_no_bonding_curve(self):
        rpc = FakeRpc(None)  # compte fermé (coin migré)
        mcap = price.current_market_cap_usd("M", rpc, FakeDex(54321.0), FakeGecko(100.0))
        self.assertEqual(mcap, 54321.0)

    def test_dexscreener_fallback_when_curve_complete(self):
        rpc = FakeRpc(make_account(10**15, 30_000_000_000, bonding.STANDARD_SUPPLY_RAW, complete=1))
        mcap = price.current_market_cap_usd("M", rpc, FakeDex(777.0), FakeGecko(100.0))
        self.assertEqual(mcap, 777.0)

    def test_dexscreener_fallback_when_curve_not_standard(self):
        # compte présent mais écarts impossibles (mayhem / hors SOL) : mcap courbe = NULL -> DexScreener
        raw = struct.pack("<8s5QB", b"\x00" * 8, 1_072_664_765_013_643, 159_695_752_586_648,
                          792_764_765_013_643, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW, 0)
        rpc = FakeRpc(raw)
        mcap = price.current_market_cap_usd("M", rpc, FakeDex(3260.0), FakeGecko(100.0))
        self.assertEqual(mcap, 3260.0)

    def test_with_source_curve_standard(self):
        vtr = 1_073_000_000_000_000
        vsr = 30_000_000_000
        rpc = FakeRpc(make_account(vtr, vsr, bonding.STANDARD_SUPPLY_RAW))
        mcap, src = price.current_market_cap_usd_with_source("M", rpc, FakeDex(None), FakeGecko(100.0))
        self.assertEqual(src, "courbe standard")
        expected = vsr / vtr * bonding.STANDARD_SUPPLY_RAW / 1e9 * 100.0
        self.assertAlmostEqual(mcap, expected, places=3)

    def test_with_source_dexscreener_when_curve_not_standard(self):
        raw = struct.pack("<8s5QB", b"\x00" * 8, 1_072_664_765_013_643, 159_695_752_586_648,
                          792_764_765_013_643, 49_893_386_247, bonding.STANDARD_SUPPLY_RAW, 0)
        mcap, src = price.current_market_cap_usd_with_source("M", FakeRpc(raw), FakeDex(3260.0), FakeGecko(100.0))
        self.assertEqual((mcap, src), (3260.0, "dexscreener"))

    def test_none_when_everything_fails(self):
        class BadRpc:
            def get_bonding_curve(self, mint):
                raise ConnectionError("rpc down")

        class BadDex:
            def token_prices(self, addresses):
                raise ConnectionError("dex down")

        self.assertIsNone(price.current_market_cap_usd("M", BadRpc(), BadDex(), FakeGecko(100.0)))


if __name__ == "__main__":
    unittest.main()
