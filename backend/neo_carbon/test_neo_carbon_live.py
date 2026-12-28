"""Unit tests for neo_carbon_live.py (09:25 Flow-Armed Asymmetric Pullback, ATS% 60%-250%)."""
from __future__ import annotations

import unittest
import neo_carbon_live as nc


def make_chain(spot: float, ce_oi: float, pe_oi: float, ce_vol: float = 0.0, pe_vol: float = 0.0):
    k0 = round(spot / 10.0) * 10.0
    return (
        "2026-12-29",
        {
            (k0 - 10, "CE"): (ce_oi, ce_vol),
            (k0, "CE"): (ce_oi, ce_vol),
            (k0 + 10, "CE"): (ce_oi, ce_vol),
            (k0 - 10, "PE"): (pe_oi, pe_vol),
            (k0, "PE"): (pe_oi, pe_vol),
            (k0 + 10, "PE"): (pe_oi, pe_vol),
        },
    )


class TestNeoCarbonLive(unittest.TestCase):
    def setUp(self) -> None:
        nc._state.clear()
        nc._state.update(nc._fresh_state("2026-12-18"))
        nc._state["ready"] = True
        nc._state["pdc"] = {"BULLX": 1000.0, "BEARX": 1000.0, "LOWATS": 1000.0, "HIATS": 1000.0}
        nc._state["ema_seed"] = {
            "BULLX": (1012.0, 8.0, 1012.0),
            "BEARX": (988.0, 8.0, 988.0),
            "LOWATS": (1012.0, 8.0, 1012.0),
            "HIATS": (1012.0, 8.0, 1012.0),
        }

    def test_bull_and_bear_pullback_with_ats_60_250_band(self) -> None:
        bars = {
            "BULLX": {
                "09:15": (1002, 1012, 1001, 1010, 50000),
                "09:20": (1010, 1018, 1009, 1016, 40000),
                "09:25": (1016, 1022, 1015, 1020, 45000),
            },
            "LOWATS": {
                "09:15": (1002, 1012, 1001, 1010, 50000),
                "09:20": (1010, 1018, 1009, 1016, 40000),
                "09:25": (1016, 1022, 1015, 1020, 45000),
            },
            "HIATS": {
                "09:15": (1002, 1012, 1001, 1010, 50000),
                "09:20": (1010, 1018, 1009, 1016, 40000),
                "09:25": (1016, 1022, 1015, 1020, 45000),
            },
            "BEARX": {
                "09:15": (998, 999, 988, 990, 50000),
                "09:20": (990, 991, 982, 984, 40000),
                "09:25": (984, 985, 978, 980, 45000),
            },
        }
        # 09:15 baseline OI
        ch15 = {
            "BULLX": make_chain(1010, 10000, 10000, 1000, 1000),
            "LOWATS": make_chain(1010, 10000, 10000, 1000, 1000),
            "HIATS": make_chain(1010, 10000, 10000, 1000, 1000),
            "BEARX": make_chain(990, 10000, 10000, 1000, 1000),
        }
        nc.evaluate_cut_bars("2026-12-18", "09:15", bars, ch15)
        nc.evaluate_cut_bars("2026-12-18", "09:20", bars, ch15)

        # 09:25 arming: same strikes as 09:15, all 4 have VOI >= 6% & ATS > 0
        ch25 = {
            "BULLX": make_chain(1010, 9000, 18000, 3000, 1000),   # ATS +80%, VOI ~22%
            "LOWATS": make_chain(1010, 9000, 13000, 3000, 1000),  # ATS +30%, VOI ~22%
            "HIATS": make_chain(1010, 9000, 40000, 3000, 1000),   # ATS +300%, VOI ~22%
            "BEARX": make_chain(990, 18000, 8000, 1000, 3000),    # ATS +80%, PE -20% (FLIP=1), VOI ~25%
        }
        nc.evaluate_cut_bars("2026-12-18", "09:25", bars, ch25)
        self.assertEqual(len(nc._state["armed"]), 4)

        # 09:50 pullback bar (dip >= 0.35% into EMA9 for bulls, bounce to VWAP for bear)
        for s in ("BULLX", "LOWATS", "HIATS"):
            bars[s]["09:50"] = (1019, 1019, 1010, 1012, 20000)
        bars["BEARX"]["09:50"] = (981, 991, 981, 989, 20000)
        nc.evaluate_cut_bars("2026-12-18", "09:50", bars, ch25)

        # 09:55 reclaim bar (entry_hm = 10:00 -> Peak window!)
        for s in ("BULLX", "LOWATS", "HIATS"):
            bars[s]["09:55"] = (1012, 1020, 1012, 1019.5, 30000)  # breaks prev high 1019, >= VWAP, CLV ~0.94
        bars["BEARX"]["09:55"] = (989, 989, 980, 980.5, 30000)    # red reclaim <= VWAP & EMA9
        new_s = nc.evaluate_cut_bars("2026-12-18", "09:55", bars, ch25)
        syms = {s["sym"] for s in new_s}

        # BULLX (+80% ATS) & BEARX (+80% ATS, FLIP=1) MUST trigger; LOWATS (+30%) & HIATS (+300%) MUST be rejected!
        self.assertEqual(syms, {"BULLX", "BEARX"})
        for s in new_s:
            self.assertEqual(s["entry_hm"], "10:00")
            self.assertTrue(s["is_peak"])

        # 10:00 bar fills exact open and updates MFE/MAE
        bars["BULLX"]["10:00"] = (1020.0, 1035.0, 1019.0, 1032.0, 25000)
        bars["BEARX"]["10:00"] = (980.0, 981.0, 965.0, 968.0, 25000)
        nc.evaluate_cut_bars("2026-12-18", "10:00", bars, ch25)
        by_sym = {s["sym"]: s for s in nc._state["signals"]}
        self.assertTrue(by_sym["BULLX"]["entry_filled"])
        self.assertAlmostEqual(by_sym["BULLX"]["mfe"], 1.47, places=2)
        self.assertAlmostEqual(by_sym["BEARX"]["mfe"], 1.53, places=2)

    def test_disarm_on_0915_break(self) -> None:
        bars = {
            "BULLX": {
                "09:15": (1002, 1012, 1001, 1010, 50000),
                "09:20": (1010, 1018, 1009, 1016, 40000),
                "09:25": (1016, 1022, 1015, 1020, 45000),
            },
        }
        ch15 = {"BULLX": make_chain(1010, 10000, 10000, 1000, 1000)}
        ch25 = {"BULLX": make_chain(1010, 9000, 18000, 3000, 1000)}
        nc.evaluate_cut_bars("2026-12-18", "09:15", bars, ch15)
        nc.evaluate_cut_bars("2026-12-18", "09:20", bars, ch15)
        nc.evaluate_cut_bars("2026-12-18", "09:25", bars, ch25)
        self.assertEqual(nc._state["armed"][0]["status"], "WATCHING")

        # Crashes below 09:15 open (1002) and VWAP*0.993 -> must DISARM
        bars["BULLX"]["09:35"] = (1010, 1010, 995, 996, 30000)
        nc.evaluate_cut_bars("2026-12-18", "09:35", bars, ch25)
        self.assertEqual(nc._state["armed"][0]["status"], "DISARMED")
        self.assertEqual(len(nc._state["signals"]), 0)

    def test_post_peak_window_tag(self) -> None:
        bars = {
            "BULLX": {
                "09:15": (1002, 1012, 1001, 1010, 50000),
                "09:20": (1010, 1018, 1009, 1016, 40000),
                "09:25": (1016, 1022, 1015, 1020, 45000),
                "10:30": (1019, 1019, 1010, 1012, 20000),
                "10:35": (1012, 1020, 1012, 1019.5, 30000),  # entry_hm = 10:40 -> is_peak False
            },
        }
        ch15 = {"BULLX": make_chain(1010, 10000, 10000, 1000, 1000)}
        ch25 = {"BULLX": make_chain(1010, 9000, 18000, 3000, 1000)}
        for hm in ("09:15", "09:20", "09:25", "10:30", "10:35"):
            ch = ch15 if hm <= "09:20" else ch25
            nc.evaluate_cut_bars("2026-12-18", hm, bars, ch)
        self.assertEqual(len(nc._state["signals"]), 1)
        self.assertEqual(nc._state["signals"][0]["entry_hm"], "10:40")
        self.assertFalse(nc._state["signals"][0]["is_peak"])

    def test_ocelot_17col_chain_rows_and_live_candle_dict_and_ords_envelope(self) -> None:
        # Exact 17-col ocelot tuple: (cut_ts, symbol, expiry, strike, leg, spot, ltp, close, oi, prev_oi, volume, ...)
        rows_17 = [
            ("2026-12-28 09:30:00", "BULLX", "2026-12-29", 1010.0, "CE", 1020.0, 25.0, 24.0, 9000, 10000, 3000, 0, 0, 0, 0, 0, 0),
            ("2026-12-28 09:30:00", "BULLX", "2026-12-29", 1010.0, "PE", 1020.0, 18.0, 19.0, 18000, 10000, 1000, 0, 0, 0, 0, 0, 0),
            # Next-month expiry must be ignored in favor of front expiry 2026-12-29
            ("2026-12-28 09:30:00", "BULLX", "2027-01-29", 1010.0, "CE", 1020.0, 45.0, 44.0, 99999, 99999, 500, 0, 0, 0, 0, 0, 0),
            # Malformed row must not raise ValueError
            ("2026-12-28 09:30:00", "BULLX", "2026-12-29", "BAD_STRIKE", "CE", 0, 0, 0, 0, 0, 0),
        ]
        cmap = nc._extract_chain_map(rows_17)
        self.assertIn("BULLX", cmap)
        self.assertEqual(cmap["BULLX"][0], "2026-12-29")
        self.assertEqual(cmap["BULLX"][1][(1010.0, "CE")], (9000.0, 3000.0))
        self.assertEqual(cmap["BULLX"][1][(1010.0, "PE")], (18000.0, 1000.0))

        # Single live completed candle dict from ocelot.py
        parsed_c = nc._parse_pb_bars(
            {"time": "09:25", "open": 1016.0, "high": 1022.0, "low": 1015.0, "close": 1020.0, "volume": 45000}
        )
        self.assertEqual(parsed_c, {"09:25": (1016.0, 1022.0, 1015.0, 1020.0, 45000.0)})

        # ORDS envelope must include sig_date & date so /api/neo-carbon ?sig_date=YYYYMMDD finds it
        payload = nc._build_payload("2026-12-28", "09:30")
        self.assertEqual(payload["source"], "neo_carbon_signals")
        self.assertEqual(payload["sig_date"], "20261228")
        self.assertEqual(payload["date"], "2026-12-28")
        self.assertEqual(payload["day"], "2026-12-28")


if __name__ == "__main__":
    unittest.main()
