import asyncio
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import neo_live as neo


class TestNeoLive(unittest.TestCase):
    def setUp(self):
        self._orig_pb = neo.PB_DIR
        self._orig_root = neo.ROOT
        self._td = tempfile.TemporaryDirectory()
        td_p = Path(self._td.name)
        neo.PB_DIR = td_p / "pb"
        neo.ROOT = td_p / "neo_data"
        neo.PB_DIR.mkdir()
        neo.ROOT.mkdir()
        neo._state["day"] = None

        # Seed 2 prior sessions so PDH=105, PDL=95, Slot-RF baseline, and RVOL baseline exist
        for d in ("2026-12-18", "2026-12-21"):
            bars = {
                "ALPHA": {
                    "09:15": [100, 105, 95, 100, 1000],
                    "09:20": [100, 102, 99, 100.5, 1000],
                    "09:30": [100.5, 101.5, 99.5, 101.0, 1000],
                    "09:35": [101.0, 102.0, 100.0, 101.2, 1000],
                    "15:00": [101.0, 102.0, 100.0, 101.5, 1000],
                },
                "BETA": {
                    "09:15": [200, 205, 195, 200, 1000],
                    "09:20": [200, 202, 198, 199.5, 1000],
                    "09:30": [199.5, 200.5, 198.5, 199.0, 1000],
                    "09:35": [199.0, 200.0, 198.0, 198.8, 1000],
                },
            }
            (neo.PB_DIR / f"v2_{d}.json").write_text(json.dumps({"bars": bars}), encoding="utf-8")

    def tearDown(self):
        neo.PB_DIR = self._orig_pb
        neo.ROOT = self._orig_root
        neo._state["day"] = None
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
            # 09:20 cut captures 09:15 OI anchor & 09:15 bar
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
            # 09:25 cut ingests 09:20 bar
            await neo.on_cut(
                c, datetime(2026, 12, 22, 9, 25), {},
                {
                    "ALPHA": {"time": "09:20", "open": 102.0, "high": 104.5, "low": 101.8, "close": 104.0, "volume": 1500},
                    "BETA": {"time": "09:20", "open": 198.0, "high": 198.5, "low": 195.5, "close": 196.0, "volume": 1500},
                },
                cfg, fake_tok, chain_rows=chain_0915,
            )
            # 09:35 cut (bar 09:30): ALPHA breaks PDH 105 with CE unwind -15% & PE surge +40%;
            # BETA breaks PDL 95? No, BETA PDL=195 with PE unwind -12% & CE surge +35%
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
            # 15:05 cut (bar 15:00) updates MFE/MAE post-entry even without v2_2026-12-22.json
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
        self.assertGreaterEqual(len(posted), 2)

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
        """Ensure D2 strictly enforces <= -10% unwind and >= +20% surge."""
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
            # Only -7% unwind and +18% surge (would pass E1, MUST fail D2)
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


if __name__ == "__main__":
    unittest.main()
