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
    """Build 12 valid prior-day bars (>= 10 required for PDH/PDL & ADR20)."""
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


class TestNeoCarbonV2Live(unittest.TestCase):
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

        # Seed 2 prior sessions so PDH=105, PDL=95 (ADR=10.0%) for ALPHA & PDH=205, PDL=195 (ADR=5.0%) for BETA/GAMMA/DELTA
        for d in ("2026-12-18", "2026-12-21"):
            bars = {
                "ALPHA": _make_prior_bars(100.0, 105.0, 95.0, 1000.0),
                "BETA": _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
                "GAMMA": _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
                "DELTA": _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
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

    def test_bull_multistrike_and_rvol_free_bear_inside_shadow(self):
        """BULL fires with >=2 CE strikes <=-10% + PE>=0% + Shadow<=1.25; BEAR fires WITHOUT RVOL>=2.0 when BearBreadth>=55%."""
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
                # ALPHA: 2 CE strikes (105, 106) + 1 PE strike (105)
                ("09:20", "ALPHA", "2026-12-29", 105.0, "CE", 104.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 106.0, "CE", 104.0, 4.0, 4.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 105.0, "PE", 104.0, 5.0, 5.0, 20000, 20000, 100),
                # BETA: PE + CE strikes at 195, plus unchallenged OTM PE wall at 190
                ("09:20", "BETA", "2026-12-29", 195.0, "CE", 196.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "BETA", "2026-12-29", 195.0, "PE", 196.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "BETA", "2026-12-29", 190.0, "PE", 196.0, 2.0, 2.0, 50000, 50000, 100),
            ]
            # 09:15 opens: ALPHA=104.0 (will be up), BETA=196.0, GAMMA=196.0, DELTA=196.0 (3 down, 1 up -> BullBrd=25%? Wait: let's set 2 up / 2 down at 09:30 for BULL >=35%, then 3 down / 1 up at 09:35 for BEAR >=55%!)
            await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 20), {},
                {
                    "ALPHA": {"time": "09:15", "open": 104.0, "high": 104.8, "low": 103.8, "close": 104.5, "volume": 1200},
                    "BETA":  {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.5, "volume": 1200},
                    "GAMMA": {"time": "09:15", "open": 196.0, "high": 197.0, "low": 195.5, "close": 196.5, "volume": 1200},
                    "DELTA": {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.4, "volume": 1200},
                },
                cfg, fake_tok, chain_rows=chain_0915,
            )
            await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 25), {},
                {
                    "ALPHA": {"time": "09:20", "open": 104.5, "high": 105.0, "low": 104.2, "close": 104.8, "volume": 1500},
                    "BETA":  {"time": "09:20", "open": 195.5, "high": 195.8, "low": 195.0, "close": 195.2, "volume": 1500},
                    "GAMMA": {"time": "09:20", "open": 196.5, "high": 197.2, "low": 196.0, "close": 196.8, "volume": 1500},
                    "DELTA": {"time": "09:20", "open": 195.4, "high": 195.6, "low": 194.8, "close": 195.0, "volume": 1500},
                },
                cfg, fake_tok, chain_rows=chain_0915,
            )
            # 09:35 cut (bar 09:30): ALPHA breaks PDH=105 (BullBrd = 2/4 = 50% >= 35%), 2 CE strikes down -15%/-12%, PE +10%
            chain_0935 = [
                ("09:35", "ALPHA", "2026-12-29", 105.0, "CE", 105.6, 6.0, 5.0, 17000, 20000, 2500),
                ("09:35", "ALPHA", "2026-12-29", 106.0, "CE", 105.6, 4.8, 4.0, 17600, 20000, 1500),
                ("09:35", "ALPHA", "2026-12-29", 105.0, "PE", 105.6, 3.0, 5.0, 22000, 20000, 500),
                ("09:35", "BETA",  "2026-12-29", 195.0, "PE", 195.2, 5.0, 5.0, 20000, 20000, 500),
                ("09:35", "BETA",  "2026-12-29", 195.0, "CE", 195.2, 5.0, 5.0, 20000, 20000, 500),
            ]
            res1 = await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 35), {},
                {
                    "ALPHA": {"time": "09:30", "open": 104.9, "high": 105.8, "low": 104.8, "close": 105.6, "volume": 350000},
                    "BETA":  {"time": "09:30", "open": 195.2, "high": 195.4, "low": 195.0, "close": 195.1, "volume": 500},
                    "GAMMA": {"time": "09:30", "open": 196.8, "high": 197.2, "low": 196.5, "close": 197.0, "volume": 1000},
                    "DELTA": {"time": "09:30", "open": 195.0, "high": 195.2, "low": 194.5, "close": 194.6, "volume": 1000},
                },
                cfg, fake_tok, chain_rows=chain_0935,
            )
            # 09:45 cut (bar 09:40): BETA breaks PDL=195 on LOW RVOL (vol=85000 -> RVOL=0.85x, Turn=1.65Cr >= 1.5Cr!)
            # GAMMA turns negative too so 3/4 stocks < 09:15 open (BearBreadth = 75%, inside 55..95%)!
            chain_0945 = [
                ("09:45", "ALPHA", "2026-12-29", 105.0, "CE", 106.2, 6.5, 5.0, 16500, 20000, 3000),
                ("09:45", "ALPHA", "2026-12-29", 106.0, "CE", 106.2, 5.1, 4.0, 17200, 20000, 2000),
                ("09:45", "ALPHA", "2026-12-29", 105.0, "PE", 106.2, 2.8, 5.0, 22500, 20000, 600),
                ("09:45", "BETA",  "2026-12-29", 195.0, "PE", 194.2, 6.5, 5.0, 18000, 20000, 900),  # -10% basket PE
                ("09:45", "BETA",  "2026-12-29", 195.0, "CE", 194.2, 3.0, 5.0, 24000, 20000, 900),  # +20% basket CE
                # Unchallenged OTM strike 190 (-2.16% below 194.2) with +50% put writing must NOT dilute challenged 195 PE
                ("09:45", "BETA",  "2026-12-29", 190.0, "PE", 194.2, 2.5, 2.0, 75000, 50000, 900),
            ]
            res2 = await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 45), {},
                {
                    "ALPHA": {"time": "09:40", "open": 105.6, "high": 107.8, "low": 105.5, "close": 107.7, "volume": 100000},
                    "BETA":  {"time": "09:40", "open": 195.1, "high": 195.15, "low": 194.1, "close": 194.2, "volume": 85000},
                    "GAMMA": {"time": "09:40", "open": 197.0, "high": 197.0, "low": 195.2, "close": 195.4, "volume": 1000},
                    "DELTA": {"time": "09:40", "open": 194.6, "high": 194.8, "low": 194.0, "close": 194.2, "volume": 1000},
                },
                cfg, fake_tok, chain_rows=chain_0945,
            )
            return res1, res2

        # Note: make BETA prior slot vol = 100,000 so vol=85,000 is RVOL=0.85x (< 2.0!) while Turn=1.65Cr (>=1.5Cr)
        for d in ("2026-12-18", "2026-12-21"):
            bars = {
                "ALPHA": _make_prior_bars(100.0, 105.0, 95.0, 1000.0),
                "BETA":  _make_prior_bars(200.0, 205.0, 195.0, 100000.0),
                "GAMMA": _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
                "DELTA": _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
            }
            (neo.PB_DIR / f"v2_{d}.json").write_text(json.dumps({"bars": bars}), encoding="utf-8")
        neo._state["day"] = None

        res1, res2 = asyncio.run(run())
        self.assertIn("new=1 tot=1", res1)
        self.assertIn("new=1 tot=2", res2)
        sigs = {s["sym"]: s for s in neo._state["signals"]}
        self.assertEqual(sigs["ALPHA"]["side"], "BULL")
        self.assertLessEqual(sigs["ALPHA"]["ema_atr"], 1.25)
        self.assertGreaterEqual(sigs["ALPHA"]["mfe"], 1.9)
        # BETA fired on RVOL=0.85x (< 2.0)!
        self.assertEqual(sigs["BETA"]["side"], "BEAR")
        self.assertLess(sigs["BETA"]["rvol"], 1.0)
        self.assertLessEqual(sigs["BETA"]["ema_atr"], 1.25)

    def test_shadow_gate_blocks_exhaustion_spike_above_125_atr(self):
        """A late exhaustion spike with ema_atr > 1.25 MUST be blocked."""
        async def run():
            ch0 = [
                ("09:20", "ALPHA", "2026-12-29", 105.0, "CE", 104.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 106.0, "CE", 104.0, 4.0, 4.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 105.0, "PE", 104.0, 5.0, 5.0, 20000, 20000, 100),
            ]
            # Feed 6 super-tight 0.10-range bars around 104.5 so ATR14 ~ 0.12 and EMA9 ~ 104.5, then spike to 105.8 (ema_atr > 4.0!)
            tight_hms = ["09:15", "09:20", "09:25", "09:30", "09:35", "09:40"]
            for i, hm in enumerate(tight_hms):
                cut_m = 555 + (i + 1) * 5
                await neo.on_cut(
                    None, datetime(2026, 12, 22, cut_m // 60, cut_m % 60), {},
                    {"ALPHA": {"time": hm, "open": 104.45, "high": 104.55, "low": 104.40, "close": 104.50, "volume": 1200}},
                    None, None, chain_rows=ch0 if i == 0 else [],
                )
            ch_spike = [
                ("09:50", "ALPHA", "2026-12-29", 105.0, "CE", 105.8, 6.0, 5.0, 15000, 20000, 2500),
                ("09:50", "ALPHA", "2026-12-29", 106.0, "CE", 105.8, 5.0, 4.0, 15000, 20000, 2500),
                ("09:50", "ALPHA", "2026-12-29", 105.0, "PE", 105.8, 3.0, 5.0, 25000, 20000, 500),
            ]
            return await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 50), {},
                {"ALPHA": {"time": "09:45", "open": 104.55, "high": 105.85, "low": 104.50, "close": 105.80, "volume": 400000}},
                None, None, chain_rows=ch_spike,
            )

        res = asyncio.run(run())
        self.assertIn("new=0 tot=0", res)

    def test_breadth_adaptive_adr_cap_blocks_overextended_bull_in_weak_tape(self):
        """When BullBreadth < 50%, pd_dist > 1.0 * ADR20 MUST be rejected (PIDILITIND/COROMANDEL fix)."""
        # Set ALPHA tight prior range (PDH=101.0, PDL=100.0 -> ADR=1.0%)
        for d in ("2026-12-18", "2026-12-21"):
            bars = {
                "ALPHA": _make_prior_bars(100.0, 101.0, 100.0, 1000.0),
                "BETA":  _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
                "GAMMA": _make_prior_bars(200.0, 205.0, 195.0, 1000.0),
            }
            (neo.PB_DIR / f"v2_{d}.json").write_text(json.dumps({"bars": bars}), encoding="utf-8")
        neo._state["day"] = None

        async def run():
            ch0 = [
                ("09:20", "ALPHA", "2026-12-29", 103.0, "CE", 101.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 104.0, "CE", 101.0, 4.0, 4.0, 20000, 20000, 100),
                ("09:20", "ALPHA", "2026-12-29", 103.0, "PE", 101.0, 5.0, 5.0, 20000, 20000, 100),
            ]
            # 1 up (ALPHA), 2 down (BETA, GAMMA) -> BullBreadth = 33.3% (< 50%); wait: make 2 up / 3 down (40% >= 35% & < 50%!)
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 20), {},
                {
                    "ALPHA": {"time": "09:15", "open": 101.2, "high": 103.0, "low": 100.5, "close": 102.0, "volume": 1200},
                    "BETA":  {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.5, "volume": 1200},
                    "GAMMA": {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.5, "volume": 1200},
                    "DELTA": {"time": "09:15", "open": 196.0, "high": 197.0, "low": 195.5, "close": 196.5, "volume": 1200},
                    "EPS":   {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.5, "volume": 1200},
                },
                None, None, chain_rows=ch0,
            )
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 25), {},
                {
                    "ALPHA": {"time": "09:20", "open": 102.0, "high": 103.2, "low": 101.5, "close": 102.2, "volume": 1500},
                    "BETA":  {"time": "09:20", "open": 195.5, "high": 195.8, "low": 195.0, "close": 195.2, "volume": 1500},
                    "GAMMA": {"time": "09:20", "open": 195.5, "high": 195.8, "low": 195.0, "close": 195.2, "volume": 1500},
                    "DELTA": {"time": "09:20", "open": 196.5, "high": 197.0, "low": 196.0, "close": 196.8, "volume": 1500},
                    "EPS":   {"time": "09:20", "open": 195.5, "high": 195.8, "low": 195.0, "close": 195.2, "volume": 1500},
                },
                None, None, chain_rows=[],
            )
            # ALPHA prior ADR=2.0% (PDH=101.0, PDL=99.0). Closing at 103.5 is +2.48% above PDH (1.24x ADR > 1.0x ADR!)
            # With BullBreadth = 40% (< 50%), MUST be REJECTED!
            ch_now = [
                ("09:35", "ALPHA", "2026-12-29", 103.0, "CE", 103.5, 6.0, 5.0, 15000, 20000, 2500),
                ("09:35", "ALPHA", "2026-12-29", 104.0, "CE", 103.5, 5.0, 4.0, 15000, 20000, 2500),
                ("09:35", "ALPHA", "2026-12-29", 103.0, "PE", 103.5, 3.0, 5.0, 24000, 20000, 500),
            ]
            return await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 35), {},
                {
                    "ALPHA": {"time": "09:30", "open": 102.2, "high": 103.6, "low": 102.1, "close": 103.5, "volume": 400000},
                    "BETA":  {"time": "09:30", "open": 195.2, "high": 195.4, "low": 195.0, "close": 195.1, "volume": 1000},
                    "GAMMA": {"time": "09:30", "open": 195.2, "high": 195.4, "low": 195.0, "close": 195.1, "volume": 1000},
                    "DELTA": {"time": "09:30", "open": 196.8, "high": 197.2, "low": 196.5, "close": 197.0, "volume": 1000},
                    "EPS":   {"time": "09:30", "open": 195.2, "high": 195.4, "low": 195.0, "close": 195.1, "volume": 1000},
                },
                None, None, chain_rows=ch_now,
            )

        res = asyncio.run(run())
        self.assertIn("new=0 tot=0", res)

    def test_slot_rvol_reads_real_rusty_rvol_history_shape(self):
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
        rv = neo._slot_rvol("ALPHA", "09:30", 30000.0)
        self.assertAlmostEqual(rv, 2.0, places=4)

    def test_oi_0915_backfills_delayed_symbols_and_strikes(self):
        async def run():
            c1 = [("09:15", f"SYM{i:02d}", "2026-12-29", 100.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100) for i in range(60)]
            await neo.on_cut(None, datetime(2026, 12, 22, 9, 15), {}, {}, None, None, chain_rows=c1)
            self.assertEqual(len(neo._state["oi_0915"]), 60)

            c2 = [("09:20", f"SYM{i:02d}", "2026-12-29", 100.0, "CE", 100.0, 5.0, 5.0, 20000, 20000, 100) for i in range(60, 80)]
            c2.append(("09:20", "SYM00", "2026-12-29", 100.0, "PE", 100.0, 5.0, 5.0, 25000, 25000, 100))
            c2.append(("09:20", "SYM00", "2026-12-29", 100.0, "CE", 100.0, 5.0, 5.0, 99999, 20000, 100))
            await neo.on_cut(None, datetime(2026, 12, 22, 9, 20), {}, {}, None, None, chain_rows=c2)

        asyncio.run(run())
        self.assertEqual(len(neo._state["oi_0915"]), 80)
        self.assertEqual(neo._state["oi_0915"]["SYM00"][1][(100.0, "CE")], 20000.0)
        self.assertEqual(neo._state["oi_0915"]["SYM00"][1][(100.0, "PE")], 25000.0)

    def test_bear_locks_early_0925_0935_and_blocks_washout_above_95pct(self):
        """BEAR 09:25-09:35 panic dumps lock checked_keys without emitting; BearBreadth > 95% washouts are also blocked."""
        async def run():
            ch0 = [
                ("09:20", "BETA",  "2026-12-29", 195.0, "PE", 196.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "BETA",  "2026-12-29", 195.0, "CE", 196.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "GAMMA", "2026-12-29", 195.0, "PE", 196.0, 5.0, 5.0, 20000, 20000, 100),
                ("09:20", "GAMMA", "2026-12-29", 195.0, "CE", 196.0, 5.0, 5.0, 20000, 20000, 100),
            ]
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 20), {},
                {
                    "ALPHA": {"time": "09:15", "open": 104.0, "high": 104.5, "low": 103.5, "close": 104.2, "volume": 1200},
                    "BETA":  {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.5, "volume": 1200},
                    "GAMMA": {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.5, "volume": 1200},
                    "DELTA": {"time": "09:15", "open": 196.0, "high": 196.5, "low": 195.0, "close": 195.5, "volume": 1200},
                },
                None, None, chain_rows=ch0,
            )
            await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 25), {},
                {
                    "ALPHA": {"time": "09:20", "open": 104.2, "high": 104.5, "low": 104.0, "close": 104.3, "volume": 1200},
                    "BETA":  {"time": "09:20", "open": 195.5, "high": 195.8, "low": 195.0, "close": 195.2, "volume": 1200},
                    "GAMMA": {"time": "09:20", "open": 195.5, "high": 195.8, "low": 195.0, "close": 195.2, "volume": 1200},
                    "DELTA": {"time": "09:20", "open": 195.5, "high": 195.8, "low": 195.0, "close": 195.2, "volume": 1200},
                },
                None, None, chain_rows=[],
            )
            # 09:35 cut (bar 09:30): BETA breaks PDL with BearBreadth=75% and strong OI flip -> MUST lock without emitting!
            ch_30 = [
                ("09:35", "BETA",  "2026-12-29", 195.0, "PE", 194.2, 6.5, 5.0, 17000, 20000, 900),
                ("09:35", "BETA",  "2026-12-29", 195.0, "CE", 194.2, 3.0, 5.0, 25000, 20000, 900),
            ]
            r_early = await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 35), {},
                {
                    "ALPHA": {"time": "09:30", "open": 104.3, "high": 104.6, "low": 104.1, "close": 104.4, "volume": 1200},
                    "BETA":  {"time": "09:30", "open": 195.1, "high": 195.15, "low": 194.1, "close": 194.2, "volume": 85000},
                    "GAMMA": {"time": "09:30", "open": 195.2, "high": 195.4, "low": 195.0, "close": 195.1, "volume": 1200},
                    "DELTA": {"time": "09:30", "open": 195.2, "high": 195.4, "low": 195.0, "close": 195.1, "volume": 1200},
                },
                None, None, chain_rows=ch_30,
            )
            self.assertIn("new=0 tot=0", r_early)
            self.assertIn(("BETA", "BEAR"), neo._state["checked_keys"])

            # 09:45 cut (bar 09:40): ALL 4 stocks negative (BearBreadth=100% > 95% washout!); GAMMA breaks PDL -> MUST be blocked!
            ch_40 = [
                ("09:45", "BETA",  "2026-12-29", 195.0, "PE", 193.5, 7.0, 5.0, 16000, 20000, 1200),
                ("09:45", "BETA",  "2026-12-29", 195.0, "CE", 193.5, 2.5, 5.0, 26000, 20000, 1200),
                ("09:45", "GAMMA", "2026-12-29", 195.0, "PE", 194.2, 6.5, 5.0, 17000, 20000, 900),
                ("09:45", "GAMMA", "2026-12-29", 195.0, "CE", 194.2, 3.0, 5.0, 25000, 20000, 900),
            ]
            r_washout = await neo.on_cut(
                None, datetime(2026, 12, 22, 9, 45), {},
                {
                    "ALPHA": {"time": "09:40", "open": 104.0, "high": 104.1, "low": 103.5, "close": 103.6, "volume": 1200},
                    "BETA":  {"time": "09:40", "open": 194.2, "high": 194.25, "low": 193.4, "close": 193.5, "volume": 85000},
                    "GAMMA": {"time": "09:40", "open": 195.1, "high": 195.15, "low": 194.1, "close": 194.2, "volume": 85000},
                    "DELTA": {"time": "09:40", "open": 195.1, "high": 195.2, "low": 194.8, "close": 194.9, "volume": 1200},
                },
                None, None, chain_rows=ch_40,
            )
            self.assertIn("new=0 tot=0", r_washout)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
