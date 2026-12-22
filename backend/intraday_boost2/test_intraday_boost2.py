"""Unit tests for Intraday Boost 2 causal engine (including RVOL)."""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intraday_boost2_live as ib2


def _make_day_bars(
    base_price: float,
    drift: float = 0.0,
    spike_at: str | None = None,
    spike_pct: float = 0.0,
    base_vol: float = 1000.0,
    vol_at: dict[str, float] | None = None,
):
    """Generate a synthetic 5m session from 09:15 to 15:20 with volume."""
    bars = {}
    px = base_price
    cur_m = 9 * 60 + 15
    end_m = 15 * 60 + 20
    vol_at = vol_at or {}
    while cur_m <= end_m:
        hm = f"{cur_m // 60:02d}:{cur_m % 60:02d}"
        o = px
        c = o * (1.0 + drift)
        if spike_at and hm == spike_at:
            c = o * (1.0 + spike_pct)
        h = max(o, c) * 1.002
        l = min(o, c) * 0.998
        v = float(vol_at.get(hm, base_vol))
        bars[hm] = (round(o, 2), round(h, 2), round(l, 2), round(c, 2), v)
        px = c
        cur_m += 5
    return bars


class TestIntradayBoost2(unittest.TestCase):
    def _build_two_day_dataset(self):
        d1_a = _make_day_bars(100.0, drift=0.0002, base_vol=1000.0)
        d1_b = _make_day_bars(200.0, drift=-0.0002, base_vol=2000.0)
        pdc_a = d1_a["15:20"][3]
        pdc_b = d1_b["15:20"][3]
        d2_a = _make_day_bars(
            pdc_a * 1.02, drift=0.0005, spike_at="10:30", spike_pct=0.03,
            base_vol=1000.0, vol_at={"10:00": 3500.0},
        )
        d2_b = _make_day_bars(
            pdc_b * 0.975, drift=-0.0005, spike_at="10:30", spike_pct=-0.03,
            base_vol=2000.0, vol_at={"10:00": 1000.0},
        )
        return {
            "2026-12-18": {"ALPHA": d1_a, "BETA": d1_b},
            "2026-12-21": {"ALPHA": d2_a, "BETA": d2_b},
        }

    def test_strict_causality_no_future_leakage_including_rvol(self):
        ds_base = self._build_two_day_dataset()
        ds_mutated = copy.deepcopy(ds_base)
        # Wildly mutate all bars (OHLC + Volume) AFTER 10:00 on Day 2
        for sym in ("ALPHA", "BETA"):
            for hm in list(ds_mutated["2026-12-21"][sym].keys()):
                if hm > "10:00":
                    o, h, l, c, v = ds_mutated["2026-12-21"][sym][hm]
                    ds_mutated["2026-12-21"][sym][hm] = (o * 1.5, h * 1.8, l * 0.6, c * 1.7, v * 50.0)

        denoms = {"ALPHA": 2.0, "BETA": 4.0}
        res_base = ib2.compute_day_cuts("2026-12-21", ds_base, denoms, include_hindsight=False, only_hm="10:00")
        res_mut = ib2.compute_day_cuts("2026-12-21", ds_mutated, denoms, include_hindsight=False, only_hm="10:00")

        map_base = {r[0]: r for r in res_base["10:00"]}
        map_mut = {r[0]: r for r in res_mut["10:00"]}
        self.assertEqual(map_base, map_mut)

        # Fallback RVOL from prior v2 day: ALPHA 3500 / 1000 = 3.50, BETA 1000 / 2000 = 0.50
        self.assertEqual(map_base["ALPHA"][16], 3.5)
        self.assertEqual(map_base["BETA"][16], 0.5)

        for r in res_base["10:00"]:
            self.assertIsNone(r[9], "MFE must be None when include_hindsight=False")
            self.assertIsNone(r[10], "EOD must be None when include_hindsight=False")

    def test_rvol_primary_history_overrides_fallback_and_handles_missing(self):
        ds = self._build_two_day_dataset()
        denoms = {"ALPHA": 2.0, "BETA": 4.0}
        # 20d rvol_hist for ALPHA has prior 10:00 volumes [500, 1500] -> avg 1000; 3500 / 1000 = 3.5
        # For BETA, rvol_hist has prior 10:00 volumes [250, 250] -> avg 250; 1000 / 250 = 4.0
        rvol_hist = {
            "ALPHA": {"2026-12-17": {"10:00": 500.0}, "2026-12-18": {"10:00": 1500.0}},
            "BETA": {"2026-12-17": {"10:00": 250.0}, "2026-12-18": {"10:00": 250.0}},
        }
        res = ib2.compute_day_cuts(
            "2026-12-21", ds, denoms, include_hindsight=False, only_hm="10:00", rvol_hist=rvol_hist,
        )
        rows = {r[0]: r for r in res["10:00"]}
        self.assertEqual(rows["ALPHA"][16], 3.5)
        self.assertEqual(rows["BETA"][16], 4.0)

        # Zero volume bar should yield None gracefully
        ds_zero = copy.deepcopy(ds)
        o, h, l, c, _ = ds_zero["2026-12-21"]["ALPHA"]["10:00"]
        ds_zero["2026-12-21"]["ALPHA"]["10:00"] = (o, h, l, c, 0.0)
        res_zero = ib2.compute_day_cuts(
            "2026-12-21", ds_zero, denoms, include_hindsight=False, only_hm="10:00", rvol_hist=rvol_hist,
        )
        rows_zero = {r[0]: r for r in res_zero["10:00"]}
        self.assertIsNone(rows_zero["ALPHA"][16])

    def test_hindsight_mfe_and_eod_bull_and_bear(self):
        ds = self._build_two_day_dataset()
        denoms = {"ALPHA": 2.0, "BETA": 4.0}
        res = ib2.compute_day_cuts("2026-12-21", ds, denoms, include_hindsight=True, only_hm="10:00")
        rows = {r[0]: r for r in res["10:00"]}

        alpha = rows["ALPHA"]
        beta = rows["BETA"]

        self.assertGreater(alpha[2], 1.5)
        self.assertEqual(alpha[13], "PDH")
        self.assertIn("PDH ", alpha[14])
        self.assertIn("/ PDL ", alpha[14])
        self.assertIsNotNone(alpha[9])
        self.assertGreater(alpha[9], 2.5)
        self.assertGreater(alpha[10], 2.5)

        self.assertLess(beta[2], -1.5)
        self.assertEqual(beta[13], "PDL")
        self.assertIsNotNone(beta[9])
        self.assertGreater(beta[9], 2.5)
        self.assertGreater(beta[10], 2.5)

    def test_channel_and_ob_classification(self):
        ds = self._build_two_day_dataset()
        denoms = {"ALPHA": 2.0, "BETA": 4.0}
        res = ib2.compute_day_cuts("2026-12-21", ds, denoms, include_hindsight=False, only_hm="10:00")
        rows = {r[0]: r for r in res["10:00"]}
        for sym in ("ALPHA", "BETA"):
            r = rows[sym]
            self.assertIn(r[11], ("G", "R"))
            self.assertIn(r[12], ("IN", "HALF", "OUT"))
            self.assertIsInstance(r[15], int)
            self.assertGreaterEqual(r[15], 0)

    def test_live_single_cut_matches_batch_and_supports_forming_rvol(self):
        ds = self._build_two_day_dataset()
        denoms = {"ALPHA": 2.0, "BETA": 4.0}

        with tempfile.TemporaryDirectory() as td:
            pb_dir = Path(td)
            for d, syms in ds.items():
                payload = {
                    "day": d,
                    "bars": {
                        s: {hm: [hm, o, h, l, c, v] for hm, (o, h, l, c, v) in bmap.items()}
                        for s, bmap in syms.items()
                    },
                }
                (pb_dir / f"v2_{d}.json").write_text(json.dumps(payload), encoding="utf-8")

            ib2._day_cache["day"] = None
            batch = ib2.compute_day_cuts("2026-12-21", ds, denoms, include_hindsight=False, only_hm="10:00")["10:00"]
            live_confirmed = ib2.compute_live_single_cut(
                "2026-12-21", "10:00", ds["2026-12-21"], denoms, active_bars=None, pb_dir=pb_dir,
            )
            self.assertEqual({r[0]: r for r in batch}, {r[0]: r for r in live_confirmed})

            # Forming bar at 10:05 with elapsed=150s (pace=2.0x) and v=2000 -> projected v=4000 / 1000 = 4.0x RVOL
            today_up_to_1000 = {
                s: {hm: v for hm, v in bmap.items() if hm <= "10:00"}
                for s, bmap in ds["2026-12-21"].items()
            }
            active = {
                "ALPHA": {"o": 105.0, "h": 107.0, "l": 104.8, "c": 106.8, "v": 2000.0},
                "BETA": {"o": 190.0, "h": 190.2, "l": 186.0, "c": 186.5, "v": 1000.0},
            }
            forming = ib2.compute_live_single_cut(
                "2026-12-21", "10:05", today_up_to_1000, denoms,
                active_bars=active, pb_dir=pb_dir, forming_elapsed_s=150.0,
            )
            fmap = {r[0]: r for r in forming}
            self.assertEqual(fmap["ALPHA"][1], 106.8)
            self.assertEqual(fmap["ALPHA"][16], 4.0)
            self.assertEqual(fmap["BETA"][16], 1.0)
            self.assertIsNone(fmap["ALPHA"][9])
            self.assertIsNone(fmap["ALPHA"][10])

    def test_compact_selection_keeps_top_pdc_slot_rf_and_rvol(self):
        rows = []
        for i in range(70):
            pdc = 5.0 - i * 0.06
            slot = 1.0
            rvol = 1.0
            if i == 55:
                pdc = 0.05
                slot = 99.0
            if i == 62:
                pdc = 0.02
                rvol = 18.5
            rows.append([
                f"SYM{i}", 100.0, round(pdc, 2), 0.5, 0.5, slot, 0.5, 0.6, 0.8,
                None, None, "G", "IN", "IN", "", 0, rvol,
            ])
        kept = ib2._select_compact_rows(rows)
        kept_syms = {r[0] for r in kept}
        self.assertIn("SYM0", kept_syms)
        self.assertIn("SYM55", kept_syms)
        self.assertIn("SYM62", kept_syms)
        self.assertLessEqual(len(kept), 70)

    def test_on_cut_live_candles_after_1450_and_ords_timeout(self):
        import asyncio
        from datetime import datetime
        import tempfile
        from pathlib import Path
        import json

        orig_pb = ib2.PB_DIR
        orig_root = ib2.ROOT
        try:
            with tempfile.TemporaryDirectory() as td:
                td_p = Path(td)
                ib2.PB_DIR = td_p / "pb"
                ib2.ROOT = td_p / "out"
                ib2.PB_DIR.mkdir()
                ib2.ROOT.mkdir()
                ib2._day_cache["day"] = None
                ib2._day_cache["eod_published_day"] = None

                # Seed 2 prior days on disk so PDC/PDH/PDL and Slot-RF baselines exist
                for pd_day in ("2026-12-18", "2026-12-21"):
                    bars = {
                        "ALPHA": {
                            "09:15": [100, 101, 99, 100.5, 1000],
                            "09:20": [100.5, 101.5, 100, 101, 1100],
                            "09:25": [101, 102, 100.5, 101.5, 1200],
                            "14:50": [101, 102, 100, 101.8, 1000],
                            "15:20": [101.5, 102, 101, 102.0, 1500],
                        }
                    }
                    (ib2.PB_DIR / f"v2_{pd_day}.json").write_text(json.dumps({"bars": bars}), encoding="utf-8")

                # Simulate NO v2_2026-12-22.json on disk at all (only live candles passed to on_cut!)
                class FakeTimeoutClient:
                    async def post(self, *a, **kw):
                        raise TimeoutError("simulated ORDS timeout")

                async def fake_tok(client, cfg):
                    return "tok"

                async def run_sim():
                    cfg = {"base": "http://x", "path": "/p"}
                    c = FakeTimeoutClient()
                    # 09:20 cut (bar 09:15) warms cache + ingests 09:15
                    r1 = await ib2.on_cut(c, datetime(2026, 12, 22, 9, 20), {}, {"ALPHA": {"time": "09:15", "open": 102.0, "high": 103.0, "low": 101.5, "close": 102.5, "volume": 2000}}, cfg, fake_tok)
                    # 09:25 cut (bar 09:20) ingests 09:20
                    r2 = await ib2.on_cut(c, datetime(2026, 12, 22, 9, 25), {}, {"ALPHA": {"time": "09:20", "open": 102.5, "high": 103.5, "low": 102.0, "close": 103.0, "volume": 2200}}, cfg, fake_tok)
                    # 14:55 cut (bar 14:50) + 15:25 cut (bar 15:20) MUST produce rows=1 and handle ORDS timeout gracefully!
                    r3 = await ib2.on_cut(c, datetime(2026, 12, 22, 14, 55), {}, {"ALPHA": {"time": "14:50", "open": 103.0, "high": 104.5, "low": 102.8, "close": 104.2, "volume": 2500}}, cfg, fake_tok)
                    r4 = await ib2.on_cut(c, datetime(2026, 12, 22, 15, 25), {}, {"ALPHA": {"time": "15:20", "open": 104.2, "high": 105.0, "low": 104.0, "close": 104.8, "volume": 3000}}, cfg, fake_tok)
                    return r1, r2, r3, r4

                r1, r2, r3, r4 = asyncio.run(run_sim())
                self.assertIn("warm=09:15", r1)
                self.assertIn("warm=09:20", r2)
                self.assertIn("hm=14:50 rows=1 ords=False", r3)
                self.assertIn("hm=15:20 rows=1 ords=False", r4)
        finally:
            ib2.PB_DIR = orig_pb
            ib2.ROOT = orig_root
            ib2._day_cache["day"] = None


if __name__ == "__main__":
    unittest.main()
