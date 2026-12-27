import tempfile
import unittest
from pathlib import Path

import kairos_neo_live as kn


class TestKairosNeoLive(unittest.TestCase):
    def setUp(self):
        self._orig_dir = kn.DATA_DIR
        self._td = tempfile.TemporaryDirectory()
        kn.DATA_DIR = Path(self._td.name)
        kn._state["day"] = None
        kn._state["positions"] = []
        kn._state["skipped"] = []
        kn._state["seen_sig_ids"] = set()

    def tearDown(self):
        kn.DATA_DIR = self._orig_dir
        kn._state["day"] = None
        self._td.cleanup()

    def test_nearest_atm_front_only_min_dte_2_no_roll(self):
        cands = [
            {"expiry": "2026-12-29", "strike": 1540.0, "lot_size": 425, "instrument_key": "F1540", "trading_symbol": "F1540"},
            {"expiry": "2026-12-29", "strike": 1550.0, "lot_size": 425, "instrument_key": "F1550", "trading_symbol": "F1550"},
            {"expiry": "2026-12-29", "strike": 1560.0, "lot_size": 425, "instrument_key": "F1560", "trading_symbol": "F1560"},
            {"expiry": "2027-01-26", "strike": 1550.0, "lot_size": 425, "instrument_key": "N1550", "trading_symbol": "N1550"},
        ]
        # DTE = 4 (Fri Dec 25 -> Tue Dec 29): trades front-month ATM (NOT next-month)
        picked = kn.select_nearest_atm_contract(cands, 1551.6, "2026-12-25")
        self.assertIsNotNone(picked)
        self.assertEqual(picked["instrument_key"], "F1550")
        self.assertEqual(picked["expiry"], "2026-12-29")
        self.assertEqual(picked["dte"], 4)

        # DTE = 1 (Mon Dec 28 -> Tue Dec 29): skips completely (no next-month roll!)
        skipped_e1 = kn.select_nearest_atm_contract(cands, 1551.6, "2026-12-28")
        self.assertIsNone(skipped_e1)

        # DTE = 0 (Expiry day Tue Dec 29): skips completely!
        skipped_e0 = kn.select_nearest_atm_contract(cands, 1551.6, "2026-12-29")
        self.assertIsNone(skipped_e0)

    def test_entry_liquidity_gates_tight_2pct_spread(self):
        # Invalid book
        ok, rsn, _, _ = kn.check_entry_liquidity_gates(0.0, 10.0, 5000, 100)
        self.assertFalse(ok)
        self.assertIn("INVALID_BOOK", rsn)
        # Spread 2.22% > 2.0% MUST now be rejected!
        ok, rsn, _, sp = kn.check_entry_liquidity_gates(9.78, 10.0, 5000, 100)
        self.assertFalse(ok)
        self.assertIn("SPREAD", rsn)
        self.assertGreater(sp, 2.0)
        # Hard ask floor < 2.0
        ok, rsn, _, _ = kn.check_entry_liquidity_gates(1.85, 1.88, 5000, 100)
        self.assertFalse(ok)
        self.assertIn("ASK_", rsn)
        # Cheap warning 2.0 <= ask < 3.0 with tight 1.59% spread
        ok, rsn, warns, _ = kn.check_entry_liquidity_gates(2.50, 2.54, 5000, 100)
        self.assertTrue(ok)
        self.assertIsNone(rsn)
        self.assertIn("WARN_CHEAP", warns)
        # Low volume (< 5 * lot_size)
        ok, rsn, _, _ = kn.check_entry_liquidity_gates(15.0, 15.2, 400, 100)
        self.assertFalse(ok)
        self.assertIn("VOL_", rsn)

    def test_portfolio_risk_gates_max_open_and_daily_circuit_breaker(self):
        # 1. MaxConcurrent = 3 blocks 4th open position
        open3 = [{"cap_inr": 50000, "primary": {"status": "OPEN"}} for _ in range(3)]
        ok, rsn = kn.check_portfolio_risk_gates(open3)
        self.assertFalse(ok)
        self.assertEqual(rsn, "SKIP_RISK:MAX_OPEN_3")

        # 2. 2 full stops (DISASTER_SL_20 or <= -18%) trips Daily Circuit Breaker
        stops2 = [
            {"cap_inr": 50000, "primary": {"status": "CLOSED", "net_pct": -19.5, "net_inr": -9750, "exit_reason": "OPT_EMA_BRK"}},
            {"cap_inr": 50000, "primary": {"status": "CLOSED", "net_pct": -20.4, "net_inr": -10200, "exit_reason": "DISASTER_SL_20"}},
        ]
        ok2, rsn2 = kn.check_portfolio_risk_gates(stops2)
        self.assertFalse(ok2)
        self.assertIn("DAILY_CB_2_STOPS", rsn2)

        # 3. Cumulative loss <= -35% of avg slot cap (e.g. 3 medium -12% stops = -36%) trips Daily Circuit Breaker
        loss36 = [
            {"cap_inr": 50000, "primary": {"status": "CLOSED", "net_pct": -12.0, "net_inr": -6000, "exit_reason": "OPT_EMA_BRK"}},
            {"cap_inr": 50000, "primary": {"status": "CLOSED", "net_pct": -12.0, "net_inr": -6000, "exit_reason": "OPT_EMA_BRK"}},
            {"cap_inr": 50000, "primary": {"status": "CLOSED", "net_pct": -12.0, "net_inr": -6000, "exit_reason": "OPT_EMA_BRK"}},
        ]
        ok3, rsn3 = kn.check_portfolio_risk_gates(loss36)
        self.assertFalse(ok3)
        self.assertEqual(rsn3, "SKIP_RISK:DAILY_CB_LOSS_35PCT")

    def test_primary_is_asymmetric_bull_ema13_bear_ema9_spikelock(self):
        pos_bear = kn._open_position_record(
            "2026-12-23", "10:00",
            {"id": "neo:1", "sym": "COFORGE", "side": "BEAR", "hm": "09:55", "entry": 2240.0},
            {"expiry": "2026-12-29", "dte": 6, "strike": 2240.0, "lot_size": 150, "instrument_key": "K", "trading_symbol": "COFORGE 2240 PE"},
            bid=27.0, ask=27.2, spread_pct=0.74, warnings=[],
        )
        self.assertEqual(pos_bear["primary"]["name"], "OPT_EMA9_SPIKELOCK_50_20")
        self.assertEqual(pos_bear["shadow_c"]["name"], "OPT_EMA9_SL20_5M")

        pos_bull = kn._open_position_record(
            "2026-12-23", "10:00",
            {"id": "neo:2", "sym": "HCLTECH", "side": "BULL", "hm": "09:55", "entry": 1280.0},
            {"expiry": "2026-12-29", "dte": 6, "strike": 1280.0, "lot_size": 350, "instrument_key": "K2", "trading_symbol": "HCLTECH 1280 CE"},
            bid=22.5, ask=22.7, spread_pct=0.88, warnings=[],
        )
        self.assertEqual(pos_bull["primary"]["name"], "OPT_EMA13_SPIKELOCK_50_20")
        self.assertEqual(pos_bull["shadow_c"]["name"], "OPT_EMA9_SL20_5M")

    def test_clips_post_close_1530_to_1544_candles(self):
        raw = [
            ["2026-12-23T09:14:00+05:30", 10, 10, 10, 10, 100],
            ["2026-12-23T09:15:00+05:30", 10, 11, 9, 10.5, 100],
            ["2026-12-23T15:29:00+05:30", 12, 12.5, 11.8, 12.1, 100],
            ["2026-12-23T15:30:00+05:30", 99, 99, 99, 99, 100],
            ["2026-12-23T15:44:00+05:30", 99, 99, 99, 99, 100],
        ]
        clipped = kn.clip_session_1m_candles(raw)
        self.assertEqual(len(clipped), 2)

    def test_zero_volume_ema_carry_forward_and_stale_guard(self):
        bars = [
            {"hm": "09:15", "o": 100, "h": 102, "l": 99, "c": 100, "v": 1000},
            {"hm": "09:20", "o": 100, "h": 105, "l": 100, "c": 104, "v": 1000},
            {"hm": "09:25", "o": 90, "h": 90, "l": 90, "c": 90, "v": 0},
        ]
        emas, stales = kn.compute_ema_series(bars, 9, live_mid=106.0)
        self.assertEqual(stales, [False, False, True])
        self.assertGreater(emas[-1], 101.0)
        tr = {"entry_bar_hm": "09:15", "last_eval_hm": "", "bars_held": 1, "armed_above_ema": True}
        self.assertIsNone(kn.evaluate_ema_exit_on_bar(tr, bars[-1], emas[-1], True, live_bid=105.0))

    def test_disaster_sl_2_poll_confirmation_and_flash_crash(self):
        tr = {"sl_streak": 0, "peak_bid": 100.0}
        self.assertIsNone(kn.evaluate_disaster_sl_tick(tr, 100.0, 79.5, "10:16"))
        self.assertEqual(kn.evaluate_disaster_sl_tick(tr, 100.0, 79.0, "10:16"), "DISASTER_SL_20")
        tr_f = {"sl_streak": 0, "peak_bid": 100.0}
        self.assertEqual(kn.evaluate_disaster_sl_tick(tr_f, 100.0, 74.0, "10:17"), "FLASH_SL_25")


if __name__ == "__main__":
    unittest.main()
