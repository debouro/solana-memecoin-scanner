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

    def test_launch_curve_is_consistent(self):
        self.assertTrue(bonding.curve_consistent(self.bc))

    def test_late_curve_stays_consistent(self):
        # fin de courbe standard : supply/vtr ~ 3.7 donc mcap_sol ~ 3.7x vsr, toujours sous 4x
        bc = bonding.parse_bonding_curve(
            make_account(273_000_000_000_000, 115_000_000_000,
                         200_000_000_000_000, 85_000_000_000, bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertTrue(bonding.curve_consistent(bc))
        self.assertIsNotNone(bonding.market_cap(bc, 100.0)[0])

    def test_inconsistent_when_virtual_below_real(self):
        bc = bonding.parse_bonding_curve(
            make_account(self.vtr, self.vsr, self.vtr + 1, 0, bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertFalse(bonding.curve_consistent(bc))
        self.assertEqual(bonding.market_cap(bc, 100.0), (None, None))
        self.assertIsNone(bonding.price_usd_per_token(bc, 100.0))

    def test_inconsistent_when_mcap_exceeds_virtual_sol(self):
        # vtr absurde -> mcap_sol >> vsr (cas observé : alerte à 10455.1K $ pour un vrai max ~3.26K)
        bc = bonding.parse_bonding_curve(
            make_account(3_300_000_000_000, self.vsr, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertFalse(bonding.curve_consistent(bc))
        self.assertEqual(bonding.market_cap(bc, 100.0), (None, None))
        self.assertIsNone(bonding.price_usd_per_token(bc, 100.0))

    def test_inconsistent_when_virtual_sol_zero(self):
        bc = bonding.parse_bonding_curve(
            make_account(self.vtr, 0, 0, 0, bonding.STANDARD_SUPPLY_RAW)
        )
        self.assertFalse(bonding.curve_consistent(bc))


if __name__ == "__main__":
    unittest.main()
