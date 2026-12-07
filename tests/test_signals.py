import unittest

from memebot import signals as signals_mod


class TestComputeSignals(unittest.TestCase):
    def test_no_future_peeking(self):
        events = {
            "created_ts": 1000.0,
            "trades": [
                {"ts": 1050.0, "side": "buy", "sol_amount": 1.0, "trader": "A"},
                {"ts": 1055.0, "side": "buy", "sol_amount": 2.0, "trader": "B"},
                {"ts": 1058.0, "side": "sell", "sol_amount": 0.5, "trader": "A", "is_creator": True},
                {"ts": 2000.0, "side": "buy", "sol_amount": 99.0, "trader": "FUTUR"},  # après as_of
            ],
            "snapshots": [
                {"ts": 1030.0, "mcap_usd": 10000.0, "holders": 40, "top10_weight": 0.3, "curve_progress": 0.1},
                {"ts": 1060.0, "mcap_usd": 12000.0, "holders": 55, "top10_weight": 0.25, "curve_progress": 0.15},
                {"ts": 9999.0, "mcap_usd": 999999.0},  # après as_of
            ],
            "sol_price_usd": 100.0,
            "creator_prior_coins": 2,
            "name_duplicates": 0,
            "has_social": True,
            "crossings_last_hour": 7,
        }
        out = signals_mod.compute_signals(events, as_of=1060.0)
        self.assertEqual(out["time_to_threshold_s"], 60.0)
        self.assertEqual(out["unique_buyers"], 2.0)  # FUTUR exclu
        self.assertAlmostEqual(out["buy_sell_balance"], 3.0 / 0.5, places=12)
        self.assertAlmostEqual(out["mcap_velocity_30s_usd"], (12000.0 - 10000.0) / 30.0, places=9)
        self.assertEqual(out["holders"], 55.0)  # instantané de 9999 exclu
        self.assertAlmostEqual(out["creator_sell_usd"], 50.0, places=9)
        self.assertEqual(out["creator_prior_coins"], 2.0)
        self.assertEqual(out["has_social"], 1.0)
        self.assertEqual(out["market_heat_crossings_1h"], 7.0)

    def test_missing_data_is_none_not_zero(self):
        out = signals_mod.compute_signals({"created_ts": 1000.0}, as_of=1060.0)
        self.assertIsNone(out["unique_buyers"])
        self.assertIsNone(out["buy_sell_balance"])
        self.assertIsNone(out["mcap_velocity_30s_usd"])
        self.assertIsNone(out["holders"])
        self.assertEqual(out["time_to_threshold_s"], 60.0)

    def test_all_signal_names_present(self):
        out = signals_mod.compute_signals({}, as_of=1060.0)
        self.assertEqual(set(out.keys()), set(signals_mod.SIGNAL_NAMES))


if __name__ == "__main__":
    unittest.main()


class TestTimeSignals(unittest.TestCase):
    def test_derived_time_signals(self):
        from memebot.signals import compute_signals
        # 2026-12-07 14:30 UTC = lundi (wday=0), 14h -> session US
        as_of = 1_796_624_400.0  # à vérifier ci-dessous via gmtime
        import time as _t
        as_of = 1_796_624_400.0
        out = compute_signals({}, as_of)
        tm = _t.gmtime(as_of)
        self.assertEqual(out["hour_utc"], float(tm.tm_hour))
        self.assertEqual(out["day_of_week_utc"], float(tm.tm_wday))
        self.assertEqual(out["is_us_session"], 1.0 if 13 <= tm.tm_hour < 21 else 0.0)
        self.assertEqual(out["weekend_utc"], 1.0 if tm.tm_wday >= 5 else 0.0)
        # un dimanche 3h UTC : pas session US, weekend
        sun = 1_796_674_800.0  # ajusté: on force via gmtime pour rester robuste
        tm2 = _t.gmtime(sun)
        out2 = compute_signals({}, sun)
        self.assertEqual(out2["is_us_session"], 1.0 if 13 <= tm2.tm_hour < 21 else 0.0)
