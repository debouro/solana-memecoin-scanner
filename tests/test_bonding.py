import struct
import unittest

from memebot import bonding


def make_account(vtr, vsr, rtr, rsr, supply, complete=0):
    return struct.pack("<8s5QB", b"\x00" * 8, vtr, vsr, rtr, rsr, supply, complete)


class TestBonding(unittest.TestCase):
    def setUp(self):
        self.vtr = 1_073_000_000_000_000
        self.vsr = 30_000_000_000  # 30 SOL en lamports
        self.bc = bonding.parse_bonding_curve(
            make_account(self.vtr, self.vsr, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        )

    def test_parse_fields(self):
        self.assertEqual(self.bc.virtual_token_reserves, self.vtr)
        self.assertEqual(self.bc.virtual_sol_reserves, self.vsr)
        self.assertEqual(self.bc.token_total_supply, bonding.STANDARD_SUPPLY_RAW)
        self.assertFalse(self.bc.complete)

    def test_parse_too_short(self):
        with self.assertRaises(ValueError):
            bonding.parse_bonding_curve(b"\x00" * 10)

    def test_curve_type(self):
        self.assertEqual(bonding.curve_type(bonding.STANDARD_SUPPLY_RAW), "standard")
        self.assertEqual(bonding.curve_type(bonding.MAYHEM_SUPPLY_RAW), "mayhem")
        self.assertEqual(bonding.curve_type(123), "unknown")

    def test_market_cap_sol_and_usd(self):
        mcap_sol, mcap_usd = bonding.market_cap(self.bc, 100.0)
        expected_sol = self.vsr / self.vtr * bonding.STANDARD_SUPPLY_RAW / 1e9
        self.assertAlmostEqual(mcap_sol, expected_sol, places=9)
        self.assertAlmostEqual(mcap_usd, expected_sol * 100.0, places=6)

    def test_market_cap_unknown_type_is_none(self):
        bc = bonding.parse_bonding_curve(make_account(self.vtr, self.vsr, 0, 0, 999))
        self.assertEqual(bonding.market_cap(bc, 100.0), (None, None))

    def test_market_cap_without_sol_price(self):
        mcap_sol, mcap_usd = bonding.market_cap(self.bc, None)
        self.assertIsNotNone(mcap_sol)
        self.assertIsNone(mcap_usd)

    def test_simulate_buy_keeps_constant_product(self):
        out = bonding.simulate_buy_sol(self.bc, 1.0)
        k = self.vtr * self.vsr
        new_vsr = self.vsr + 1_000_000_000
        self.assertAlmostEqual((self.vtr - out) * new_vsr, k, delta=k * 1e-9)

    def test_simulate_buy_slippage_and_fee_reduce_tokens(self):
        plain = bonding.simulate_buy_sol(self.bc, 1.0)
        with_slip = bonding.simulate_buy_sol(self.bc, 1.0, fee_pct=1.25, slippage_pct=10.0)
        self.assertLess(with_slip, plain)
        self.assertGreater(with_slip, 0.0)

    def test_price_usd_per_token(self):
        p = bonding.price_usd_per_token(self.bc, 100.0)
        expected = (self.vsr / self.vtr) * 1e6 / 1e9 * 100.0
        self.assertAlmostEqual(p, expected, places=12)


if __name__ == "__main__":
    unittest.main()
