import json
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

    def test_nearest_atm_and_dte_roll(self):
        cands = [
            # Near expiry with DTE=3 (< 5) -> MUST be skipped!
            {"expiry": "2026-12-26", "strike": 1550.0, "lot_size": 425, "instrument_key": "NEAR", "trading_symbol": "NEAR"},
            # Next monthly expiry with DTE=34 (>= 5) -> MUST be picked using argmin(|k - spot|)
            {"expiry": "2027-01-26", "strike": 1540.0, "lot_size": 425, "instrument_key": "K1540", "trading_symbol": "T1540"},
            {"expiry": "2027-01-26", "strike": 1550.0, "lot_size": 425, "instrument_key": "K1550", "trading_symbol": "T1550"},
            {"expiry": "2027-01-26", "strike": 1560.0, "lot_size": 425, "instrument_key": "K1560", "trading_symbol": "T1560"},
        ]
        # Spot 1551.6 -> 1550 is closest (diff 1.6)
        picked = kn.select_nearest_atm_contract(cands, 1551.6, "2026-12-23", min_dte=5)
        self.assertIsNotNone(picked)
        self.assertEqual(picked["instrument_key"], "K1550")
        self.assertEqual(picked["expiry"], "2027-01-26")
        self.assertEqual(picked["dte"], 34)

    def test_entry_liquidity_gates(self):
        # Invalid book
        ok, rsn, _, _ = kn.check_entry_liquidity_gates(0.0, 10.0, 5000, 100)
        self.assertFalse(ok)
        self.assertIn("INVALID_BOOK", rsn)
        # Wide spread > 2.5%
        ok, rsn, _, sp = kn.check_entry_liquidity_gates(9.5, 10.0, 5000, 100)
        self.assertFalse(ok)
        self.assertIn("SPREAD", rsn)
        self.assertGreater(sp, 2.5)
        # Hard ask floor < 2.0
        ok, rsn, _, _ = kn.check_entry_liquidity_gates(1.85, 1.88, 5000, 100)
        self.assertFalse(ok)
        self.assertIn("ASK_", rsn)
        # Cheap warning 2.0 <= ask < 3.0
        ok, rsn, warns, _ = kn.check_entry_liquidity_gates(2.50, 2.55, 5000, 100)
        self.assertTrue(ok)
        self.assertIsNone(rsn)
        self.assertIn("WARN_CHEAP", warns)
        # Low volume (< 5 * lot_size)
        ok, rsn, _, _ = kn.check_entry_liquidity_gates(15.0, 15.2, 400, 100)
        self.assertFalse(ok)
        self.assertIn("VOL_", rsn)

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
        self.assertEqual(clipped[0][0][11:16], "09:15")
        self.assertEqual(clipped[-1][0][11:16], "15:29")

    def test_zero_volume_ema_carry_forward_and_stale_guard(self):
        bars = [
            {"hm": "09:15", "o": 100, "h": 102, "l": 99, "c": 100, "v": 1000},
            {"hm": "09:20", "o": 100, "h": 105, "l": 100, "c": 104, "v": 1000},
            {"hm": "09:25", "o": 90, "h": 90, "l": 90, "c": 90, "v": 0},  # phantom stale print!
        ]
        emas, stales = kn.compute_ema_series(bars, 9, live_mid=106.0)
        self.assertEqual(stales, [False, False, True])
        # Carried with live_mid=106, NOT phantom 90!
        self.assertGreater(emas[-1], 101.0)

        tr = {"entry_bar_hm": "09:15", "last_eval_hm": "", "bars_held": 1, "armed_above_ema": True}
        # Stale bar while live bid >= ema -> MUST hold!
        self.assertIsNone(kn.evaluate_ema_exit_on_bar(tr, bars[-1], emas[-1], True, live_bid=105.0))
        # Stale bar while live bid < ema -> MUST exit!
        tr2 = {"entry_bar_hm": "09:15", "last_eval_hm": "", "bars_held": 1, "armed_above_ema": True}
        self.assertEqual(kn.evaluate_ema_exit_on_bar(tr2, bars[-1], emas[-1], True, live_bid=95.0), "EMA_STALE_BID_BRK")

    def test_siemens_overhead_ema_guard(self):
        tr = {"entry_bar_hm": "09:50", "last_eval_hm": "", "bars_held": 0, "armed_above_ema": False}
        # Bar 0 (entry bar): always skip even if close < overhead ema
        b0 = {"hm": "09:50", "o": 88.0, "h": 90.0, "l": 87.5, "c": 88.5, "v": 5000}
        self.assertIsNone(kn.evaluate_ema_exit_on_bar(tr, b0, ema_val=104.0, is_stale=False, live_bid=88.5))
        # Bar 1: strong green rally still reclaiming overhead EMA (96.3 < 102.65) -> HOLD!
        b1 = {"hm": "09:55", "o": 89.3, "h": 97.0, "l": 89.0, "c": 96.3, "v": 8000}
        self.assertIsNone(kn.evaluate_ema_exit_on_bar(tr, b1, ema_val=102.65, is_stale=False, live_bid=96.0))
        # Bar 2: red reversal below EMA -> EXIT!
        b2 = {"hm": "10:00", "o": 96.0, "h": 96.5, "l": 92.0, "c": 93.0, "v": 6000}
        self.assertEqual(kn.evaluate_ema_exit_on_bar(tr, b2, ema_val=101.0, is_stale=False, live_bid=93.0), "OPT_EMA_BRK")

    def test_disaster_sl_2_poll_confirmation_and_flash_crash(self):
        tr = {"sl_streak": 0, "peak_bid": 100.0}
        # Poll 1 at -22% -> hold (1/2)
        self.assertIsNone(kn.evaluate_disaster_sl_tick(tr, 100.0, 78.0, "10:15"))
        # Bounce to -18% -> streak resets!
        self.assertIsNone(kn.evaluate_disaster_sl_tick(tr, 100.0, 82.0, "10:15"))
        self.assertEqual(tr["sl_streak"], 0)
        # 2 consecutive polls <= -20% -> EXIT!
        self.assertIsNone(kn.evaluate_disaster_sl_tick(tr, 100.0, 79.5, "10:16"))
        self.assertEqual(kn.evaluate_disaster_sl_tick(tr, 100.0, 79.0, "10:16"), "DISASTER_SL_20")
        # Flash crash <= -25% -> immediate 1-poll EXIT!
        tr_f = {"sl_streak": 0, "peak_bid": 100.0}
        self.assertEqual(kn.evaluate_disaster_sl_tick(tr_f, 100.0, 74.0, "10:17"), "FLASH_SL_25")

    def test_true_post_charge_net_pct_and_separate_mae(self):
        pos = kn._open_position_record(
            "2026-12-23", "14:05",
            {"id": "neo:1", "sym": "CIPLA", "side": "BULL", "hm": "14:00", "entry": 1551.6},
            {"expiry": "2026-12-29", "dte": 6, "strike": 1550.0, "lot_size": 425, "instrument_key": "K", "trading_symbol": "CIPLA 1550 CE"},
            bid=15.5, ask=15.7, spread_pct=1.28, warnings=[],
        )
        kn._update_mae_mfe(pos, 14.13)  # -10% while in trade
        kn._finalize_tracker(pos["primary"], 15.7, 425, 18.84, 19.0, "14:45", "OPT_EMA_BRK")
        # Verify net_pct is TRUE post-charge % (strictly lower than gross +20.0%)
        self.assertLess(pos["primary"]["net_pct"], 20.0)
        self.assertAlmostEqual(pos["primary"]["net_pct"], round(pos["primary"]["net_inr"] / pos["cap_inr"] * 100.0, 2), places=2)
        # Post-exit drop updates eod_mae_pct ONLY, never in_trade_mae_pct!
        kn._update_mae_mfe(pos, 10.99)  # -30% post-exit
        self.assertAlmostEqual(pos["in_trade_mae_pct"], -10.0, places=2)
        self.assertAlmostEqual(pos["eod_mae_pct"], -30.0, places=2)

    def test_shadow_c_spike_lock_50_20(self):
        tr = {"entry_bar_hm": "10:00", "last_eval_hm": "", "bars_held": 0, "armed_above_ema": True, "peak_bid": 100.0}
        # Bar 0 hits 160 (+60% peak)
        b0 = {"hm": "10:00", "o": 100.0, "h": 160.0, "l": 99.0, "c": 155.0, "v": 5000}
        self.assertIsNone(kn.evaluate_ema_exit_on_bar(tr, b0, 110.0, False, 155.0, enable_spike_lock=True, entry_fill=100.0))
        # Bar 1 pulls back to 125 (below 160 * 0.80 = 128) -> SPIKE_LOCK_50_20!
        b1 = {"hm": "10:05", "o": 155.0, "h": 156.0, "l": 124.0, "c": 125.0, "v": 5000}
        self.assertEqual(kn.evaluate_ema_exit_on_bar(tr, b1, 110.0, False, 125.0, enable_spike_lock=True, entry_fill=100.0), "SPIKE_LOCK_50_20")


if __name__ == "__main__":
    unittest.main()
