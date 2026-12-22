import asyncio
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path

import neo_live as neo


def _make_prior_bars(base_px: float, high_px: float, low_px: float, vol: float = 1000.0) -> dict[str, list[float]]:
    """Build 12 valid prior-day bars (>= 10 required for PDH/PDL)."""
    hms = [
        "09:15", "09:20", "09:25", "09:30", "09:35", "09:40",
        "09:45", "09:50", "09:55", "10:00", "10:05", "15:00",
    ]
    out = {}
    for i, hm in enumerate(hms):
        h = high_px if i == 0 else base_px + 1.0
        l = low_px if i == 0 else base_px - 1.0
        c = base_px + (0.5 if i >= 2 else 0.0)
        out[hm] = [base_px, h, l, c, vol]
    return out


class TestNeoLive(unittest.TestCase):
    def setUp(self):
        self._orig_ocelot = neo.OCELOT_DIR
        self._orig_pb = neo.PB_DIR
        self._orig_root = neo.ROOT
        self._orig_pallas = neo.PALLAS_DIR
        self._td = tempfile.TemporaryDirectory()
        td_p = Path(self._td.name)
        neo.OCELOT_DIR = td_p
        neo.PB_DIR = td_p / "pb"
        neo.ROOT = td_p / "neo_data"
        neo.PALLAS_DIR = td_p / "pallas"
        neo.PB_DIR.mkdir()
        neo.ROOT.mkdir()
        neo.PALLAS_DIR.mkdir()
        neo._state["day"] = None

        # Seed 2 prior sessions with >= 10 bars so PDH=105, PDL=95 (ALPHA) & PDH=205, PDL=195 (BETA)
        for d in ("2026-12-18", "2026-12-21"):
            bars = {
                "ALPHA": _make_prior_bars(100.0, 105.0, 95.0, 1000.0),
                "BETA": _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
            }
            (neo.PB_DIR / f"v2_{d}.json").write_text(json.dumps({"bars": bars}), encoding="utf-8")

    def tearDown(self):
        neo.OCELOT_DIR = self._orig_ocelot
        neo.PB_DIR = self._orig_pb
        neo.ROOT = self._orig_root
        neo.PALLAS_DIR = self._orig_pallas
        neo._state["day"] = None
        sys.modules.pop("rusty_rvol", None)
        self._td.cleanup()

    def test_bull_and_bear_strike_flip_with_fixed_0915_anchor_and_mfe_update(self):
        class FakeClient:
            def __init__(self):
                self.posted = []

            async def post(self, url, content=None, headers=None, timeout=None):
                self.posted.append(json.loads(content))
                class R:
                    status_code = 200
                return R()

        async def fake_tok(client, cfg):
            return "tok"

        async def run():
            c = FakeClient()
            cfg = {"base": "http://x", "path": "/p"}
            chain_0915 = [
                ("09:20", "ALPHA", "2026-12-29", 105.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 105.0, "PE", 100.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "BETA", "2026-12-29", 195.0, "CE", 200.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "BETA", "2026-12-29", 195.0, "PE", 200.0, 5.0, 5.0, 20000, 20000, 100),
            ]
            await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 20), {},
                {
                    "ALPHA": {"time": "09:15", "open": 101.0, "high": 103.0, "low": 100.5, "close": 102.0, "volume": 1200},
                    "BETA": {"time": "09:15", "open": 199.0, "high": 200.0, "low": 197.0, "close": 198.0, "volume": 1200},
                },
                cfg, fake_tok, chain_rows=chain_0915,
            )
            await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 25), {},
                {
                    "ALPHA": {"time": "09:20", "open": 102.0, "high": 104.5, "low": 101.8, "close": 104.0, "volume": 1500},
                    "BETA": {"time": "09:20", "open": 198.0, "high": 198.5, "low": 195.5, "close": 196.0, "volume": 1500},
                },
                cfg, fake_tok, chain_rows=chain_0915,
            )
            chain_0935 = [
                ("09:35", "ALPHA", "2026-12-29", 105.0, "CE", 106.0, 6.0, 5.0, 17000, 20000, 500),
                ("09:35", "ALPHA", "2026-12-29", 105.0, "PE", 106.0, 3.0, 5.0, 28000, 20000, 500),
                ("09:35", "BETA", "2026-12-29", 195.0, "PE", 193.5, 7.0, 5.0, 17600, 20000, 500),
                ("09:35", "BETA", "2026-12-29", 195.0, "CE", 193.5, 2.5, 5.0, 27000, 20000, 500),
            ]
            res = await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 35), {},
                {
                    "ALPHA": {"time": "09:30", "open": 104.8, "high": 106.1, "low": 104.7, "close": 106.0, "volume": 400000},
                    "BETA": {"time": "09:30", "open": 195.4, "high": 195.5, "low": 193.4, "close": 193.5, "volume": 300000},
                },
                cfg, fake_tok, chain_rows=chain_0935,
            )
            await neo.on_cut(
                c, datetime(2026, 12, 22, 15, 5), {},
                {
                    "ALPHA": {"time": "15:00", "open": 106.0, "high": 108.12, "low": 105.8, "close": 108.0, "volume": 50000},
                    "BETA": {"time": "15:00", "open": 193.5, "high": 193.8, "low": 190.0, "close": 190.5, "volume": 50000},
                },
                cfg, fake_tok, chain_rows=chain_0935,
            )
            return res, c.posted

        res, posted = asyncio.run(run())
        self.assertIn("new=2 tot=2", res)
        sigs = {s["sym"]: s for s in neo._state["signals"]}
        self.assertEqual(sigs["ALPHA"]["side"], "BULL")
        self.assertEqual(sigs["BETA"]["side"], "BEAR")
        self.assertGreaterEqual(sigs["ALPHA"]["mfe"], 2.0)
        self.assertGreaterEqual(sigs["BETA"]["mfe"], 1.8)
        self.assertGreaterEqual(len(posted), 4)

    def test_ords_timeout_handled_gracefully(self):
        class TimeoutClient:
            async def post(self, *a, **kw):
                raise TimeoutError("simulated timeout")

        async def fake_tok(client, cfg):
            return "tok"

        res = asyncio.run(
            neo.on_cut(
                TimeoutClient(), datetime(2026, 12, 22, 9, 20), {},
                {"ALPHA": {"time": "09:15", "open": 101.0, "high": 102.0, "low": 100.5, "close": 101.5, "volume": 1000}},
                {"base": "http://x", "path": "/p"}, fake_tok, chain_rows=[],
            )
        )
        self.assertIn("ords=False", res)

    def test_d2_rejects_loose_flip_between_5_and_10_pct(self):
        async def run():
            chain_0915 = [
                ("09:20", "ALPHA", "2026-12-29", 105.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 105.0, "PE", 100.0, 5.0, 5.0, 20000, 20000, 100),
            ]
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 20), {},
                {"ALPHA": {"time": "09:15", "open": 101.0, "high": 103.0, "low": 100.5, "close": 102.0, "volume": 1200}},
                None, None, chain_rows=chain_0915,
            )
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 25), {},
                {"ALPHA": {"time": "09:20", "open": 102.0, "high": 104.5, "low": 101.8, "close": 104.0, "volume": 1500}},
                None, None, chain_rows=chain_0915,
            )
            chain_0935 = [
                ("09:35", "ALPHA", "2026-12-29", 105.0, "CE", 106.0, 6.0, 5.0, 18600, 20000, 500),
                ("09:35", "ALPHA", "2026-12-29", 105.0, "PE", 106.0, 3.0, 5.0, 23600, 20000, 500),
            ]
            return await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 35), {},
                {"ALPHA": {"time": "09:30", "open": 104.8, "high": 106.1, "low": 104.7, "close": 106.0, "volume": 400000}},
                None, None, chain_rows=chain_0935,
            )

        res = asyncio.run(run())
        self.assertIn("new=0 tot=0", res)

    def test_slot_rvol_reads_real_rusty_rvol_history_shape(self):
        """Verify _slot_rvol reads rusty_rvol.Store.history shape {sym: {day: {hm: vol}}}."""
        fake_mod = types.ModuleType("rusty_rvol")
        class FakeStore:
            day = "2026-12-22"
            history = {
                "ALPHA": {
                    "2026-12-18": {"09:30": 10000.0},
                    "2026-12-21": {"09:30": 20000.0},
                }
            }
            def start(self, d):
                self.day = d
        fake_mod._store = FakeStore()
        fake_mod.Store = FakeStore
        sys.modules["rusty_rvol"] = fake_mod

        neo._warm_prior_state("2026-12-22", neo.PB_DIR)
        # Mean from rusty_rvol is 15000 (not 1000 from v2_*.json), so vol=30000 -> RVOL = 2.0
        rv = neo._slot_rvol("ALPHA", "09:30", 30000.0)
        self.assertAlmostEqual(rv, 2.0, places=4)

    def test_oi_0915_backfills_delayed_symbols_and_strikes_above_50_syms(self):
        """Even after 60 symbols arrive at 09:15, delayed symbols & strikes at 09:20 must still anchor."""
        async def run():
            c1 = [("09:15", f"SYM{i:02d}", "2026-12-29", 100.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100) for i in range(60)]
            await neo.on_cut(None, datetime(2026, 12, 22, 9, 15), {}, {}, None, None, chain_rows=c1)
            self.assertEqual(len(neo._state["oi_0915"]), 60)

            # Delayed 20 symbols + delayed PE strike on SYM00 arrive at 09:20
            c2 = [("09:20", f"SYM{i:02d}", "2026-12-29", 100.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100) for i in range(60, 80)]
            c2.append(("09:20", "SYM00", "2026-12-29", 100.0, "PE", 100.0, 5.0, 5.0, 25000, 25000, 100))
            # Existing CE strike on SYM00 changed to 99999 must NOT overwrite original 20000
            c2.append(("09:20", "SYM00", "2026-12-29", 100.0, "CE", 100.0, 5.0, 5.0, 99999, 20000, 100))
            await neo.on_cut(None, datetime(2026, 12, 22, 9, 20), {}, {}, None, None, chain_rows=c2)

        asyncio.run(run())
        self.assertEqual(len(neo._state["oi_0915"]), 80)
        self.assertEqual(neo._state["oi_0915"]["SYM00"][1][(100.0, "CE")], 20000.0)
        self.assertEqual(neo._state["oi_0915"]["SYM00"][1][(100.0, "PE")], 25000.0)

    def test_first_pd_break_lockout_and_o20_survive_midmorning_restart(self):
        """After restart (without v2_{day}.json), o20 + oi_0915 + checked_keys must persist."""
        async def run():
            ch0 = [
                ("09:20", "ALPHA", "2026-12-29", 105.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 105.0, "PE", 100.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "BETA", "2026-12-29", 195.0, "CE", 200.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "BETA", "2026-12-29", 195.0, "PE", 200.0, 5.0, 5.0, 20000, 20000, 100),
            ]
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 25), {},
                {
                    "ALPHA": {"time": "09:20", "open": 102.0, "high": 104.5, "low": 101.8, "close": 104.0, "volume": 1500},
                    "BETA": {"time": "09:20", "open": 198.0, "high": 198.5, "low": 195.5, "close": 196.0, "volume": 1500},
                },
                None, None, chain_rows=ch0,
            )
            # 09:35 cut (bar 09:30): ALPHA breaks PDH with weak OI (-3%/+5%) -> rejected & locked
            ch_weak = [
                ("09:35", "ALPHA", "2026-12-29", 105.0, "CE", 106.0, 6.0, 5.0, 19400, 20000, 500),
                ("09:35", "ALPHA", "2026-12-29", 105.0, "PE", 106.0, 3.0, 5.0, 21000, 20000, 500),
            ]
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 35), {},
                {"ALPHA": {"time": "09:30", "open": 104.8, "high": 106.1, "low": 104.7, "close": 106.0, "volume": 400000}},
                None, None, chain_rows=ch_weak,
            )
            self.assertIn(("ALPHA", "BULL"), neo._state["checked_keys"])

            # Simulate process restart (no v2_2026-12-22.json exists!)
            neo._state["day"] = None
            neo._state["live_bars"] = {}
            neo._state["o20"] = {}
            neo._state["oi_0915"] = {}
            neo._state["checked_keys"] = set()

            # 09:40 cut (bar 09:35): ALPHA prints huge flip (must stay locked!), BETA breaks PDL (must fire using persisted o20!)
            ch_strong = [
                ("09:40", "ALPHA", "2026-12-29", 105.0, "CE", 106.5, 6.0, 5.0, 14000, 20000, 500),
                ("09:40", "ALPHA", "2026-12-29", 105.0, "PE", 106.5, 3.0, 5.0, 32000, 20000, 500),
                ("09:40", "BETA", "2026-12-29", 195.0, "PE", 193.5, 7.0, 5.0, 16000, 20000, 500),
                ("09:40", "BETA", "2026-12-29", 195.0, "CE", 193.5, 2.5, 5.0, 30000, 20000, 500),
            ]
            return await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 40), {},
                {
                    "ALPHA": {"time": "09:35", "open": 105.2, "high": 106.6, "low": 105.1, "close": 106.5, "volume": 400000},
                    "BETA": {"time": "09:35", "open": 195.4, "high": 195.5, "low": 193.4, "close": 193.5, "volume": 300000},
                },
                None, None, chain_rows=ch_strong,
            )

        res = asyncio.run(run())
        self.assertIn("new=1 tot=1", res)
        self.assertEqual(neo._state["signals"][0]["sym"], "BETA")

    def test_slot_rf_top50_cutoff_and_front_expiry_isolation(self):
        """Rank #50 fires, rank #51 rejected, and far-expiry fake OI flip is ignored."""
        bars_prior = {f"S{i:02d}": _make_prior_bars(100.0, 105.0, 95.0, 1000.0) for i in range(55)}
        (neo.PB_DIR / "v2_2026-12-21.json").write_text(json.dumps({"bars": bars_prior}), encoding="utf-8")
        neo._state["day"] = None

        async def run():
            ch0 = []
            c_0920 = {}
            c_0930 = {}
            ch_now = []
            for i in range(55):
                sym = f"S{i:02d}"
                # Higher index -> smaller displacement from 09:20 open (S00 is rank #1, S49 is #50, S50 is #51)
                o20 = 100.0 + i * 0.05
                c_now = 106.0
                c_0920[sym] = {"time": "09:20", "open": o20, "high": 104.0, "low": 100.0, "close": 103.0, "volume": 1500}
                c_0930[sym] = {"time": "09:30", "open": 104.8, "high": 106.1, "low": 104.7, "close": c_now, "volume": 400000}
                ch0.append(("09:20", sym, "2026-12-29", 105.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100))
                ch0.append(("09:20", sym, "2026-12-29", 105.0, "PE", 100.0, 5.0, 5.0, 20000, 20000, 100))
                if sym in ("S49", "S50"):
                    # Front expiry passes D2
                    ch_now.append(("09:35", sym, "2026-12-29", 105.0, "CE", 106.0, 6.0, 5.0, 16000, 20000, 500))
                    ch_now.append(("09:35", sym, "2026-12-29", 105.0, "PE", 106.0, 3.0, 5.0, 30000, 20000, 500))
                elif sym == "S00":
                    # Front expiry flat, far expiry fake huge flip -> must NOT fire
                    ch_now.append(("09:35", sym, "2026-12-29", 105.0, "CE", 106.0, 6.0, 5.0, 20000, 20000, 500))
                    ch_now.append(("09:35", sym, "2026-12-29", 105.0, "PE", 106.0, 3.0, 5.0, 20000, 20000, 500))
                    ch_now.append(("09:35", sym, "2027-01-27", 105.0, "CE", 106.0, 6.0, 5.0, 5000, 20000, 500))
                    ch_now.append(("09:35", sym, "2027-01-27", 105.0, "PE", 106.0, 3.0, 5.0, 90000, 20000, 500))
                else:
                    ch_now.append(("09:35", sym, "2026-12-29", 105.0, "CE", 106.0, 6.0, 5.0, 20000, 20000, 500))
                    ch_now.append(("09:35", sym, "2026-12-29", 105.0, "PE", 106.0, 3.0, 5.0, 20000, 20000, 500))

            await neo.on_cut(None, datetime(2026, 12, 22, 9, 25), {}, c_0920, None, None, chain_rows=ch0)
            return await neo.on_cut(None, datetime(2026, 12, 22, 9, 35), {}, c_0930, None, None, chain_rows=ch_now)

        res = asyncio.run(run())
        self.assertIn("new=1 tot=1", res)
        self.assertEqual(neo._state["signals"][0]["sym"], "S49")
        self.assertEqual(neo._state["signals"][0]["slot_rf_rank"], 50)

    def test_prior_day_late_session_pdh_overlay_and_20d_cap(self):
        """Overlay full-session PDH from rusty_rfac_data so 14:50-15:25 highs block false breakouts."""
        rfac_dir = neo.OCELOT_DIR / "rusty_rfac_data"
        rfac_dir.mkdir()
        # Yesterday actually printed a 15:15 high of 107.0 (above v2_2026-12-21.json's 105.0)
        (rfac_dir / "2026-12-21.json").write_text(
            json.dumps({"symbols": {"ALPHA": {"high": 107.0, "low": 94.0}}}), encoding="utf-8"
        )
        neo._warm_prior_state("2026-12-22", neo.PB_DIR)
        self.assertEqual(neo._state["pdhl"]["ALPHA"], (107.0, 94.0))


if __name__ == "__main__":
    unittest.main()
