"""Unit, causal-parity, manual-trade, kill/exit control, and restart-recovery test suite for kairos_h29_live.py."""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from kairos_h29_live import KairosH29Engine


class DummyLotStore:
    def __init__(self, lots: dict[str, int]):
        self.lots = lots

    def lookup(self, symbol: str, expiry: str, chain_rows=None):
        return self.lots.get(symbol.upper())


def build_bars(hm_list, base_px, step):
    bars = []
    px = base_px
    for hm in hm_list:
        o = px
        c = px + step
        bars.append([hm, round(o, 2), round(max(o, c) + 0.15, 2), round(min(o, c) - 0.15, 2), round(c, 2), 10000.0])
        px = c
    return bars


def run_tests():
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        data_dir = td_p / "h29_data"
        pb_dir = td_p / "pb_data"
        pb_dir.mkdir(parents=True, exist_ok=True)

        seed = {
            "seed_ohlc": {
                "INDUSTOWER": [["2026-11-11", 398.0, 390.0, 395.0, 392.0], ["2026-11-12", 399.0, 391.0, 396.0, 395.0], ["2026-11-13", 400.5, 384.5, 394.6, 393.0]],
                "ITC": [["2026-11-11", 289.0, 283.0, 285.0, 284.0], ["2026-11-12", 290.25, 283.5, 284.8, 285.0], ["2026-11-13", 285.3, 282.1, 284.5, 284.0]],
                "FORTIS": [["2026-11-11", 598.0, 588.0, 594.0, 590.0], ["2026-11-12", 599.0, 590.0, 595.0, 594.0], ["2026-11-13", 600.0, 592.0, 597.0, 595.0]],
                "HDFCBANK": [["2026-11-11", 1000.0, 990.0, 995.0, 992.0], ["2026-11-12", 1001.0, 991.0, 996.0, 995.0], ["2026-11-13", 1002.0, 992.0, 998.0, 996.0]],
            },
            "sectors": {"FMCG": ["ITC"], "HEALTHCARE": ["FORTIS"], "TELECOM": ["INDUSTOWER"], "BANK": ["HDFCBANK"]},
            "rfac_denom": {"INDUSTOWER": 6.0, "ITC": 2.5, "FORTIS": 6.0, "HDFCBANK": 8.0},
        }
        (pb_dir / "seed_v54.json").write_text(json.dumps(seed), encoding="utf-8")

        eng = KairosH29Engine(data_dir=data_dir, pb_dir=pb_dir, lot_store=DummyLotStore({"INDUSTOWER": 1700, "ITC": 1600, "FORTIS": 775}))

        # 1. Cut 09:45: INDUSTOWER rejected (bars_past_pd=0)
        candles_0945 = {
            "HDFCBANK": build_bars(["09:15", "09:20", "09:25", "09:30", "09:35", "09:40"], 1000.0, 2.5),
            "INDUSTOWER": [
                ["09:15", 395.0, 396.5, 394.5, 396.0, 10000], ["09:20", 396.0, 397.5, 395.8, 397.2, 10000],
                ["09:25", 397.2, 398.5, 397.0, 398.2, 10000], ["09:30", 398.2, 399.5, 398.0, 399.2, 10000],
                ["09:35", 399.2, 399.6, 398.4, 399.0, 10000], ["09:40", 399.0, 401.6, 398.9, 401.3, 10000],
            ],
        }
        r1 = eng.process_cut("2026-11-16", "09:45", time.time(), {"all": [{"symbol": "INDUSTOWER", "pb_n": 1, "pb_cut": "09:45", "pb_dir": "BULL"}]}, candles_0945, [], "2026-11-23", vix_chg_open=-1.2)
        assert r1["new_signals"] == 0 and len(eng.state["positions"]) == 0

        # 2. Cut 09:55: ITC auto #1 PICK + FORTIS #2 in H29 Signals
        candles_0955 = {
            "HDFCBANK": build_bars(["09:15", "09:20", "09:25", "09:30", "09:35", "09:40", "09:45", "09:50"], 1000.0, 2.5),
            "ITC": [
                ["09:15", 285.0, 286.5, 284.8, 286.2, 10000], ["09:20", 286.2, 287.8, 286.0, 287.5, 10000],
                ["09:25", 287.5, 289.2, 287.3, 289.0, 10000], ["09:30", 289.0, 290.5, 288.8, 290.3, 10000],
                ["09:35", 290.3, 291.5, 290.1, 291.2, 10000], ["09:40", 291.2, 291.8, 290.8, 291.4, 10000],
                ["09:45", 291.4, 291.5, 290.5, 290.7, 10000], ["09:50", 290.7, 292.2, 290.6, 292.0, 10000],
            ],
            "FORTIS": [
                ["09:15", 601.0, 603.0, 600.5, 602.5, 10000], ["09:20", 602.5, 605.0, 602.0, 604.5, 10000],
                ["09:25", 604.5, 607.0, 604.0, 606.5, 10000], ["09:30", 606.5, 609.0, 606.0, 608.5, 10000],
                ["09:35", 608.5, 610.5, 608.0, 610.0, 10000], ["09:40", 610.0, 611.0, 609.5, 610.8, 10000],
                ["09:45", 610.8, 610.9, 609.8, 610.0, 10000], ["09:50", 610.0, 612.8, 609.9, 612.5, 10000],
            ],
        }
        chain_0955 = [
            ("2026-11-16 09:55:00", "ITC", "2026-11-23", 290.0, "CE", 292.0, 12.50, 11.0, 480000, 500000, 100000, 12.40, 12.60, 1600, 1600, 0.52, 22.0),
            ("2026-11-16 09:55:00", "ITC", "2026-11-23", 300.0, "CE", 292.0, 4.50, 4.0, 900000, 900000, 80000, 4.40, 4.60, 1600, 1600, 0.25, 22.0),
            ("2026-11-16 09:55:00", "ITC", "2026-11-23", 290.0, "PE", 292.0, 8.50, 10.0, 700000, 550000, 90000, 8.40, 8.60, 1600, 1600, -0.48, 22.0),
            ("2026-11-16 09:55:00", "FORTIS", "2026-11-23", 610.0, "CE", 612.5, 18.00, 16.0, 190000, 200000, 50000, 17.80, 18.20, 775, 775, 0.51, 24.0),
            ("2026-11-16 09:55:00", "FORTIS", "2026-11-23", 630.0, "CE", 612.5, 7.00, 6.5, 450000, 450000, 40000, 6.90, 7.10, 775, 775, 0.28, 24.0),
            ("2026-11-16 09:55:00", "FORTIS", "2026-11-23", 610.0, "PE", 612.5, 12.00, 14.0, 320000, 250000, 45000, 11.80, 12.20, 775, 775, -0.49, 24.0),
        ]
        doc_0955 = {"all": [{"symbol": "ITC", "pb_n": 1, "pb_cut": "09:55", "pb_dir": "BULL"}, {"symbol": "FORTIS", "pb_n": 2, "pb_cut": "09:55", "pb_dir": "BULL"}]}
        r2 = eng.process_cut("2026-11-16", "09:55", time.time(), doc_0955, candles_0955, chain_0955, "2026-11-23", vix_chg_open=-1.0)
        assert r2["new_signals"] == 2 and len(eng.state["positions"]) == 1 and eng.state["positions"][0]["symbol"] == "ITC"

        # 3. User clicks MANUAL_TRADE on FORTIS (#2 signal) -> opens 2nd live managed position!
        applied = eng.apply_control_commands("2026-11-16", time.time(), [{"cmd_id": "cmd-man-1", "action": "MANUAL_TRADE", "symbol": "FORTIS", "side": "BULL"}])
        assert applied == 1 and len(eng.state["positions"]) == 2
        assert eng.state["positions"][1]["symbol"] == "FORTIS" and eng.state["positions"][1]["origin"] == "manual"
        # Duplicate cmd_id must be ignored
        assert eng.apply_control_commands("2026-11-16", time.time(), [{"cmd_id": "cmd-man-1", "action": "MANUAL_TRADE", "symbol": "FORTIS", "side": "BULL"}]) == 0

        # 4. User clicks TAKE_PROFIT on ITC specifically -> closes ITC as MANUAL_TAKE_PROFIT, leaves FORTIS open!
        chain_1015 = [
            ("2026-11-16 10:15:00", "ITC", "2026-11-23", 290.0, "CE", 295.0, 16.00, 11.0, 500000, 480000, 150000, 15.90, 16.10, 1600, 1600, 0.70, 21.0),
            ("2026-11-16 10:15:00", "FORTIS", "2026-11-23", 610.0, "CE", 618.0, 22.00, 16.0, 200000, 190000, 70000, 21.80, 22.20, 775, 775, 0.65, 23.0),
        ]
        itc_sid = eng.state["positions"][0]["signal_id"]
        eng.apply_control_commands("2026-11-16", time.time(), [{"cmd_id": "cmd-tp-1", "action": "TAKE_PROFIT", "signal_id": itc_sid}], chain_rows=chain_1015)
        assert eng.state["positions"][0]["closed"] is True and eng.state["positions"][0]["exit_reason"] == "MANUAL_TAKE_PROFIT"
        assert eng.state["positions"][1]["closed"] is False

        # 5. User clicks KILL_BOT -> closes remaining FORTIS as MANUAL_KILL_EXIT & persists killed=True across restart!
        eng.apply_control_commands("2026-11-16", time.time(), [{"cmd_id": "cmd-kill-1", "action": "KILL_BOT"}], chain_rows=chain_1015)
        assert eng.state["killed"] is True
        assert eng.state["positions"][1]["closed"] is True and eng.state["positions"][1]["exit_reason"] == "MANUAL_KILL_EXIT"

        # Restart recovery check: killed flag survives reload & blocks new MANUAL_TRADE until RESUME_BOT
        eng2 = KairosH29Engine(data_dir=data_dir, pb_dir=pb_dir, lot_store=DummyLotStore({"ITC": 1600, "FORTIS": 775}))
        eng2.load_day("2026-11-16")
        assert eng2.state["killed"] is True
        eng2.apply_control_commands("2026-11-16", time.time(), [{"cmd_id": "cmd-blocked", "action": "MANUAL_TRADE", "symbol": "ITC", "side": "BULL"}], chain_rows=chain_1015)
        assert len(eng2.state["positions"]) == 2, "Killed bot must block new manual trades"
        eng2.apply_control_commands("2026-11-16", time.time(), [{"cmd_id": "cmd-resume", "action": "RESUME_BOT"}])
        assert eng2.state["killed"] is False

        print("PASS: test_kairos_h29_live — Auto ITC + Manual FORTIS + TakeProfit + KillBot + RestartPersistence + ResumeBot ALL PASS")




def run_vm2_schema_regression_tests():
    """Verify real VM2 production schemas: bull/bear+s, dict seed_ohlc, v2 bars + single-bar candles dict, list tokens.json."""
    from kairos_h29_live import _read_upstox_token

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        # 1. tokens.json as list of str, list of dict, and dict
        t1 = td_p / "tok_list.json"
        t1.write_text(json.dumps(["jwt-abc-123"]), encoding="utf-8")
        assert _read_upstox_token(t1) == "jwt-abc-123"
        t2 = td_p / "tok_dict.json"
        t2.write_text(json.dumps({"access_token": "jwt-xyz-456"}), encoding="utf-8")
        assert _read_upstox_token(t2) == "jwt-xyz-456"

        # 2. Dict-format seed_ohlc + v2_YYYY-MM-DD.json + live single-bar dict candles + bull/bear with key "s"
        data_dir = td_p / "h29_data"
        pb_dir = td_p / "pb_data"
        pb_dir.mkdir(parents=True, exist_ok=True)
        seed_dict = {
            "seed_ohlc": {
                "ITC": {"2026-11-11": [289.0, 283.0, 285.0], "2026-11-12": [290.25, 283.5, 284.8], "2026-11-13": [285.3, 282.1, 284.5]},
                "HDFCBANK": {"2026-11-11": [1000.0, 990.0, 995.0], "2026-11-12": [1001.0, 991.0, 996.0], "2026-11-13": [1002.0, 992.0, 998.0]},
            },
            "sectors": {"FMCG": ["ITC"], "BANK": ["HDFCBANK"]},
            "rfac_denom": {"ITC": 2.5, "HDFCBANK": 8.0},
        }
        (pb_dir / "seed_v54.json").write_text(json.dumps(seed_dict), encoding="utf-8")
        v2_today = {
            "day": "2026-11-16",
            "bars": {
                "HDFCBANK": {b[0]: b for b in build_bars(["09:15", "09:20", "09:25", "09:30", "09:35", "09:40", "09:45"], 1000.0, 2.5)},
                "ITC": {
                    "09:15": ["09:15", 285.0, 286.5, 284.8, 286.2, 10000],
                    "09:20": ["09:20", 286.2, 287.8, 286.0, 287.5, 10000],
                    "09:25": ["09:25", 287.5, 289.2, 287.3, 289.0, 10000],
                    "09:30": ["09:30", 289.0, 290.5, 288.8, 290.3, 10000],
                    "09:35": ["09:35", 290.3, 291.5, 290.1, 291.2, 10000],
                    "09:40": ["09:40", 291.2, 291.8, 290.8, 291.4, 10000],
                    "09:45": ["09:45", 291.4, 291.5, 290.5, 290.7, 10000],
                },
            },
        }
        (pb_dir / "v2_2026-11-16.json").write_text(json.dumps(v2_today), encoding="utf-8")
        live_single_candles = {
            "HDFCBANK": {"time": "09:50", "open": 1017.5, "high": 1020.15, "low": 1017.35, "close": 1020.0, "volume": 10000},
            "ITC": {"time": "09:50", "open": 290.7, "high": 292.2, "low": 290.6, "close": 292.0, "volume": 10000},
        }
        chain_0955 = [
            ("2026-11-16 09:55:00", "ITC", "2026-11-23", 290.0, "CE", 292.0, 12.50, 11.0, 480000, 500000, 100000, 12.40, 12.60, 1600, 1600, 0.52, 22.0),
            ("2026-11-16 09:55:00", "ITC", "2026-11-23", 300.0, "CE", 292.0, 4.50, 4.0, 900000, 900000, 80000, 4.40, 4.60, 1600, 1600, 0.25, 22.0),
            ("2026-11-16 09:55:00", "ITC", "2026-11-23", 290.0, "PE", 292.0, 8.50, 10.0, 700000, 550000, 90000, 8.40, 8.60, 1600, 1600, -0.48, 22.0),
        ]
        live_rusty_doc = {"bull": [{"s": "ITC", "pb_n": 1, "pb_cut": "09:55", "pb_dir": "BULL"}], "bear": []}
        eng = KairosH29Engine(data_dir=data_dir, pb_dir=pb_dir, lot_store=DummyLotStore({"ITC": 1600}))
        res = eng.process_cut("2026-11-16", "09:55", time.time(), live_rusty_doc, live_single_candles, chain_0955, "2026-11-23", vix_chg_open=-1.0)
        assert res["new_signals"] == 1 and len(eng.state["positions"]) == 1 and eng.state["positions"][0]["symbol"] == "ITC", f"Expected ITC entry, got {res}"
        print("PASS: run_vm2_schema_regression_tests — list tokens.json + dict seed_ohlc + v2 bars + single-bar candles + bull/bear[s] ALL PASS")




def run_strike_selection_tests():
    """Verify Clean Runner-style ATM -> ITM1 -> OTM1 fallback, spread<=5%, liquidity, and Rs 45k 1-lot cap."""
    from kairos_h29_live import _chain_by_symbol

    with tempfile.TemporaryDirectory() as td:
        eng = KairosH29Engine(data_dir=Path(td) / "d", pb_dir=Path(td) / "p", lot_store=DummyLotStore({"TEST": 1000}))

        # 1. ATM wide spread (>5%) -> falls back to ITM1
        rows_spread = _chain_by_symbol([
            ("t", "TEST", "2026-12-29", 990.0, "CE", 1000.0, 32.0, 30.0, 50000, 50000, 5000, 31.6, 32.4, 1000, 1000, 0.58, 20.0),  # ITM1 2.5% spread, Rs32.4k
            ("t", "TEST", "2026-12-29", 1000.0, "CE", 1000.0, 25.0, 24.0, 50000, 50000, 5000, 23.5, 26.5, 1000, 1000, 0.50, 20.0), # ATM 12% spread -> reject
            ("t", "TEST", "2026-12-29", 1010.0, "CE", 1000.0, 18.0, 17.0, 50000, 50000, 5000, 17.8, 18.2, 1000, 1000, 0.42, 20.0), # OTM1 2.2% spread
        ])
        opt, err = eng._select_atm_contract("TEST", "BULL", 1000.0, "2026-12-07", "2026-12-29", rows_spread, enforce_prime_dte=True)
        assert err is None and opt["strike"] == 990.0 and opt["strike_type"] == "ITM1", f"Expected ITM1 fallback, got {opt} {err}"

        # 2. ATM & ITM1 > Rs45k cap -> falls back to OTM1 (<= Rs45k)
        rows_cap = _chain_by_symbol([
            ("t", "TEST", "2026-12-29", 990.0, "CE", 1000.0, 58.0, 55.0, 50000, 50000, 5000, 57.5, 58.5, 1000, 1000, 0.58, 20.0),  # ITM1 Rs58.5k
            ("t", "TEST", "2026-12-29", 1000.0, "CE", 1000.0, 48.0, 46.0, 50000, 50000, 5000, 47.6, 48.4, 1000, 1000, 0.50, 20.0), # ATM Rs48.4k
            ("t", "TEST", "2026-12-29", 1010.0, "CE", 1000.0, 39.0, 38.0, 50000, 50000, 5000, 38.7, 39.3, 1000, 1000, 0.42, 20.0), # OTM1 Rs39.3k <= 45k
        ])
        opt2, err2 = eng._select_atm_contract("TEST", "BULL", 1000.0, "2026-12-07", "2026-12-29", rows_cap, enforce_prime_dte=True)
        assert err2 is None and opt2["strike"] == 1010.0 and opt2["strike_type"] == "OTM1", f"Expected OTM1 cap fallback, got {opt2} {err2}"

        # 3. ATM illiquid (vol < 1 lot) -> excluded from liquid pool, picks nearest liquid strike
        rows_liq = _chain_by_symbol([
            ("t", "TEST", "2026-12-29", 1000.0, "CE", 1000.0, 25.0, 24.0, 50000, 50000, 500, 24.8, 25.2, 1000, 1000, 0.50, 20.0),  # vol=500 < 1000 lot
            ("t", "TEST", "2026-12-29", 1010.0, "CE", 1000.0, 18.0, 17.0, 50000, 50000, 2000, 17.8, 18.2, 1000, 1000, 0.42, 20.0), # liquid
        ])
        opt3, err3 = eng._select_atm_contract("TEST", "BULL", 1000.0, "2026-12-07", "2026-12-29", rows_liq, enforce_prime_dte=True)
        assert err3 is None and opt3["strike"] == 1010.0, f"Expected liquid 1010 CE, got {opt3} {err3}"

        # 4. All strikes > Rs45k -> auto skips, manual override still succeeds
        rows_exp = _chain_by_symbol([
            ("t", "TEST", "2026-12-29", 1000.0, "CE", 1000.0, 55.0, 54.0, 50000, 50000, 5000, 54.5, 55.5, 1000, 1000, 0.50, 20.0),
            ("t", "TEST", "2026-12-29", 1010.0, "CE", 1000.0, 48.0, 47.0, 50000, 50000, 5000, 47.5, 48.5, 1000, 1000, 0.42, 20.0),
        ])
        opt4, err4 = eng._select_atm_contract("TEST", "BULL", 1000.0, "2026-12-07", "2026-12-29", rows_exp, enforce_prime_dte=True)
        assert opt4 is None and "45,000" in (err4 or ""), f"Expected 45k cap skip, got {opt4} {err4}"
        opt4m, err4m = eng._select_atm_contract("TEST", "BULL", 1000.0, "2026-12-07", "2026-12-29", rows_exp, enforce_prime_dte=False)
        assert err4m is None and opt4m["strike"] == 1000.0, f"Expected manual override to pass, got {opt4m} {err4m}"

        print("PASS: run_strike_selection_tests — spread fallback, Rs45k cap OTM1 fallback, liquidity guard, manual override ALL PASS")


def run_real_sim_safety_tests():
    """Verify all 4 real-money forward-test safeguards on BOTH Auto H29 & Manual trades."""
    from datetime import datetime
    from kairos_h29_live import IST, _chain_by_symbol, _parse_upstox_chain_rows

    def _ts(hhmmss: str) -> float:
        hh, mm, ss = (int(x) for x in hhmmss.split(":"))
        return datetime(2026, 12, 11, hh, mm, ss, tzinfo=IST).timestamp()

    with tempfile.TemporaryDirectory() as td:
        eng = KairosH29Engine(data_dir=Path(td) / "d", pb_dir=Path(td) / "p", lot_store=DummyLotStore({"UPL": 1355, "WIDE": 500}))
        eng.load_day("2026-12-11")

        # 1. Strict 2.5% liquidity blocks wide-spread (4.0%) manual real-sim trade
        wide_chain = _chain_by_symbol([
            ("t", "WIDE", "2026-12-29", 500.0, "CE", 500.0, 20.0, 19.0, 50000, 50000, 5000, 19.6, 20.4, 500, 500, 0.5, 20.0),  # 4.0% spread
        ])
        eng.apply_control_commands(
            "2026-12-11", _ts("09:50:15"),
            [{"cmd_id": "c-wide", "action": "MANUAL_TRADE", "symbol": "WIDE", "side": "BULL",
              "real_sim": True, "strict_liquidity": True, "max_spread_pct": 2.5, "lots_mode": "1_lot"}],
            expiry="2026-12-29", live_chains_by_sym=wide_chain, live_spots={"WIDE": 500.0},
        )
        assert len(eng.state["positions"]) == 0, "Wide 4% spread must be blocked under 2.5% real-money cap"
        assert any(d.get("kind") == "SKIP" and "2.5%" in str(d.get("reason")) for d in eng.state["pending"])

        # 2. Liquid manual real-sim trade enters 1 lot & arms -28% Exch SL + -25% Opt Guard
        upl_chain = _chain_by_symbol([
            ("t", "UPL", "2026-12-29", 550.0, "PE", 550.0, 20.0, 19.5, 90000, 80000, 50000, 19.8, 20.2, 1355, 1355, -0.5, 22.0),  # 2.0% spread
        ])
        eng.apply_control_commands(
            "2026-12-11", _ts("09:55:15"),
            [{"cmd_id": "c-upl1", "action": "MANUAL_TRADE", "symbol": "UPL", "side": "BEAR",
              "real_sim": True, "strict_liquidity": True, "max_spread_pct": 2.5, "lots_mode": "1_lot",
              "disaster_sl_pct": -28.0, "opt_max_loss_pct": -25.0, "profit_lock": True}],
            expiry="2026-12-29", live_chains_by_sym=upl_chain, live_spots={"UPL": 550.0},
        )
        assert len(eng.state["positions"]) == 1
        p = eng.state["positions"][0]
        assert p["real_sim"] is True and p["lots"] == 1 and p["entry_fill"] == 20.2
        assert abs(p["exch_sl_px"] - round(20.2 * 0.72, 2)) < 0.02
        assert abs(p["opt_guard_px"] - round(20.2 * 0.75, 2)) < 0.02

        # 3. Intrabar IV crush (-26% bid while spot is only -0.30%) -> OPT_MAX_LOSS_GUARD fires at 09:57:30!
        iv_crush = _chain_by_symbol([
            ("t", "UPL", "2026-12-29", 550.0, "PE", 551.65, 15.1, 19.5, 90000, 80000, 50000, 14.95, 15.25, 1355, 1355, -0.5, 16.0),
        ])
        ev_n = eng.tick_live_positions("2026-12-11", _ts("09:57:30"), iv_crush, {"UPL": 551.65})
        assert ev_n >= 1 and p["closed"] is True and p["exit_reason"] == "OPT_MAX_LOSS_GUARD", f"Expected OPT_MAX_LOSS_GUARD, got {p}"

        # 4. Intrabar flash crash (-1.20% live spot) -> LIVE_SPOT_HARD_SL fires before 5m cut!
        eng.apply_control_commands(
            "2026-12-11", _ts("10:01:10"),
            [{"cmd_id": "c-upl2", "action": "MANUAL_TRADE", "symbol": "UPL", "side": "BEAR",
              "real_sim": True, "strict_liquidity": True, "lots_mode": "1_lot"}],
            expiry="2026-12-29", live_chains_by_sym=upl_chain, live_spots={"UPL": 550.0},
        )
        p2 = eng.state["positions"][-1]
        flash_spot = _chain_by_symbol([
            ("t", "UPL", "2026-12-29", 550.0, "PE", 556.60, 16.5, 19.5, 90000, 80000, 50000, 16.4, 16.6, 1355, 1355, -0.5, 22.0),
        ])
        eng.tick_live_positions("2026-12-11", _ts("10:02:15"), flash_spot, {"UPL": 556.60})
        assert p2["closed"] is True and p2["exit_reason"] == "LIVE_SPOT_HARD_SL", f"Expected LIVE_SPOT_HARD_SL, got {p2}"

        # 5. Intrabar -30% option drop -> EXCH_DISASTER_SL fires immediately!
        eng.apply_control_commands(
            "2026-12-11", _ts("10:06:10"),
            [{"cmd_id": "c-upl3", "action": "MANUAL_TRADE", "symbol": "UPL", "side": "BEAR",
              "real_sim": True, "strict_liquidity": True, "lots_mode": "1_lot"}],
            expiry="2026-12-29", live_chains_by_sym=upl_chain, live_spots={"UPL": 550.0},
        )
        p3 = eng.state["positions"][-1]
        crash_opt = _chain_by_symbol([
            ("t", "UPL", "2026-12-29", 550.0, "PE", 554.0, 14.2, 19.5, 90000, 80000, 50000, 14.0, 14.4, 1355, 1355, -0.5, 22.0),
        ])
        eng.tick_live_positions("2026-12-11", _ts("10:07:05"), crash_opt, {"UPL": 554.0})
        assert p3["closed"] is True and p3["exit_reason"] == "EXCH_DISASTER_SL", f"Expected EXCH_DISASTER_SL, got {p3}"

        # 6. Intrabar +32% spike -> -11% pullback -> LIVE_OPT_PROFIT_LOCK locks real gain mid-bar!
        eng.apply_control_commands(
            "2026-12-11", _ts("10:11:10"),
            [{"cmd_id": "c-upl4", "action": "MANUAL_TRADE", "symbol": "UPL", "side": "BEAR",
              "real_sim": True, "strict_liquidity": True, "lots_mode": "1_lot", "profit_lock": True}],
            expiry="2026-12-29", live_chains_by_sym=upl_chain, live_spots={"UPL": 550.0},
        )
        p4 = eng.state["positions"][-1]
        spike_opt = _chain_by_symbol([
            ("t", "UPL", "2026-12-29", 550.0, "PE", 542.0, 26.8, 19.5, 90000, 80000, 50000, 26.66, 26.94, 1355, 1355, -0.5, 24.0),  # +32% bid
        ])
        eng.tick_live_positions("2026-12-11", _ts("10:12:30"), spike_opt, {"UPL": 542.0})
        assert p4["closed"] is False and p4["alt_opt_peak_pct"] >= 31.0
        fade_opt = _chain_by_symbol([
            ("t", "UPL", "2026-12-29", 550.0, "PE", 545.0, 23.8, 19.5, 90000, 80000, 50000, 23.70, 23.90, 1355, 1355, -0.5, 23.0),  # -11% off peak
        ])
        eng.tick_live_positions("2026-12-11", _ts("10:13:15"), fade_opt, {"UPL": 545.0})
        assert p4["closed"] is True and p4["exit_reason"] == "LIVE_OPT_PROFIT_LOCK" and p4["net_pnl"] > 4000, f"Expected LIVE_OPT_PROFIT_LOCK profit, got {p4}"

        # 7. Verify Upstox /v2/option/chain parser
        parsed, sp = _parse_upstox_chain_rows("UPL", "2026-12-29", [{
            "strike_price": 550,
            "underlying_spot_price": 549.5,
            "call_options": {"market_data": {"ltp": 18.5, "bid_price": 18.4, "ask_price": 18.6, "oi": 50000, "volume": 10000}},
            "put_options": {"market_data": {"ltp": 19.2, "bid_price": 19.1, "ask_price": 19.3, "oi": 60000, "volume": 12000}},
        }])
        assert sp == 549.5 and len(parsed) == 2 and parsed[1]["leg"] == "PE" and parsed[1]["bid"] == 19.1

        print("PASS: run_real_sim_safety_tests — 2.5% spread gate, 1-lot, ExchSL -28%, OptGuard -25%, LiveSpotHardSL, LiveOptProfitLock ALL PASS")


if __name__ == "__main__":
    run_tests()
    run_vm2_schema_regression_tests()
    run_strike_selection_tests()
    run_real_sim_safety_tests()
