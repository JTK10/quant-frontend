"""Unit tests for Kairos R29 (1-Auto-Trade/Day PRIME Rs 10Cr+ & Real-Money 15s Safeguards)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kairos_r29_live as kr

IST = timezone(timedelta(hours=5, minutes=30))


class DummyLotStore:
    def __init__(self, mapping):
        self.mapping = mapping

    def get(self, sym):
        return self.mapping.get(sym.upper(), 0)


def _chain_rows(sym, spot, ce_bid, ce_ask, pe_bid=50.0, pe_ask=50.8, expiry="2026-12-29", strike=None):
    k = float(strike if strike is not None else round(spot / 10.0) * 10.0)
    return [
        ("2026-12-08 10:15:00", sym, expiry, k, "CE", spot, round((ce_bid + ce_ask) / 2, 2), ce_bid, 100000, 95000, 5000, ce_bid, ce_ask, 50, 50, 0.5, 22.0),
        ("2026-12-08 10:15:00", sym, expiry, k, "PE", spot, round((pe_bid + pe_ask) / 2, 2), pe_bid, 120000, 100000, 5000, pe_bid, pe_ask, 50, 50, -0.5, 22.0),
    ]


def test_auto_prime_10cr_fcfs_and_1pct_target(tmp_path):
    eng = kr.KairosR29Engine(data_dir=tmp_path / "r29", rvol_dir=tmp_path / "rvol", lot_store=DummyLotStore({"BOSCHLTD": 25, "SRF": 100, "BHARATFORG": 500}))
    day = "2026-12-08"
    ts0 = datetime(2026, 12, 8, 10, 15, tzinfo=IST).timestamp()

    # Cut 10:15: BHARATFORG is APLUS_10CR (NOT prime_10cr) -> must NOT auto-enter
    rvol_doc1 = {
        "date": day,
        "confirmed": [{
            "sym": "BHARATFORG", "side": "BULL", "bar_hm": "10:10", "cut": "10:15",
            "entry": 1400.0, "rvol": 9.5, "z": 2.9, "rfac": 1.4, "rfac_rank": 8,
            "turn_cr": 14.5, "prime_10cr": False, "aplus_10cr": True, "tier": "APLUS_10CR",
        }],
    }
    res1 = eng.process_cut(day, "10:15", ts0, {"BHARATFORG": {"time": "10:10", "open": 1390, "high": 1401, "low": 1389, "close": 1400}}, _chain_rows("BHARATFORG", 1400.0, 40.0, 40.6), "2026-12-29", rvol_doc=rvol_doc1)
    assert res1["open_positions"] == 0
    assert res1["auto_taken"] is False

    # Cut 10:20: BOSCHLTD is PRIME_10CR -> auto-enters 1 lot ATM CE at Ask
    rvol_doc2 = {
        "date": day,
        "confirmed": rvol_doc1["confirmed"] + [{
            "sym": "BOSCHLTD", "side": "BULL", "bar_hm": "10:15", "cut": "10:20",
            "entry": 3000.0, "rvol": 11.0, "z": 3.2, "rfac": 1.6, "rfac_rank": 3,
            "turn_cr": 18.2, "sec_name": "AUTO", "sec_score": 0.72,
            "prime_10cr": True, "aplus_10cr": True, "tier": "PRIME_10CR",
        }],
    }
    res2 = eng.process_cut(day, "10:20", ts0 + 300, {"BOSCHLTD": {"time": "10:15", "open": 2985, "high": 3001, "low": 2985, "close": 3000}}, _chain_rows("BOSCHLTD", 3000.0, 100.0, 101.0), "2026-12-29", rvol_doc=rvol_doc2)
    assert res2["open_positions"] == 1
    assert res2["auto_taken"] is True
    pos = eng.state["positions"][0]
    assert pos["symbol"] == "BOSCHLTD"
    assert pos["entry_fill"] == 101.0
    assert pos["lots"] == 1
    assert pos["quantity"] == 25
    assert pos["exch_sl_px"] == round(101.0 * 0.72, 2)
    assert pos["opt_guard_px"] == round(101.0 * 0.75, 2)

    # Cut 10:25: Second PRIME_10CR (SRF) fires -> ignored for auto (Max 1/day FCFS), AND BOSCHLTD hits +1.0% target -> exits!
    rvol_doc3 = {
        "date": day,
        "confirmed": rvol_doc2["confirmed"] + [{
            "sym": "SRF", "side": "BULL", "bar_hm": "10:20", "cut": "10:25",
            "entry": 2700.0, "rvol": 12.0, "z": 3.5, "rfac": 1.8, "rfac_rank": 2,
            "turn_cr": 22.0, "prime_10cr": True, "aplus_10cr": True, "tier": "PRIME_10CR",
        }],
    }
    candles3 = {
        "BOSCHLTD": {"time": "10:20", "open": 3000.0, "high": 3033.0, "low": 2999.0, "close": 3028.0},
        "SRF": {"time": "10:20", "open": 2690.0, "high": 2701.0, "low": 2690.0, "close": 2700.0},
    }
    chains3 = _chain_rows("BOSCHLTD", 3028.0, 118.0, 119.0, strike=3000.0) + _chain_rows("SRF", 2700.0, 80.0, 80.8)
    res3 = eng.process_cut(day, "10:25", ts0 + 600, candles3, chains3, "2026-12-29", rvol_doc=rvol_doc3)
    assert len(eng.state["positions"]) == 1  # SRF NOT auto-entered
    assert res3["open_positions"] == 0
    assert eng.state["positions"][0]["closed"] is True
    assert eng.state["positions"][0]["exit_reason"] == "SPOT_TARGET_1PCT"
    assert eng.state["positions"][0]["net_pnl"] > 0


def test_real_money_15s_safeguards_and_manual_controls(tmp_path):
    eng = kr.KairosR29Engine(data_dir=tmp_path / "r29", rvol_dir=tmp_path / "rvol", lot_store=DummyLotStore({"UPL": 1300, "DMART": 150}))
    day = "2026-12-08"
    ts0 = datetime(2026, 12, 8, 10, 30, tzinfo=IST).timestamp()

    # 1. Wide spread (> 2.5%) rejected on manual trade
    wide_chain = {"UPL": [{"symbol": "UPL", "expiry": "2026-12-29", "strike": 550.0, "leg": "CE", "spot": 550.0, "ltp": 20.0, "bid": 19.0, "ask": 21.0, "oi": 1000, "vol": 100}]}
    eng.apply_control_commands(day, ts0, [{"cmd_id": "c1", "action": "MANUAL_TRADE", "symbol": "UPL", "side": "BULL", "max_spread_pct": 2.5}], expiry="2026-12-29", live_chains_by_sym=wide_chain, live_spots={"UPL": 550.0})
    assert len(eng.state["positions"]) == 0
    assert any(d["kind"] == "SKIP" for d in eng.state["pending"])

    # 2. Tight spread opens manual position, then 15s OPT_MAX_LOSS_GUARD (-25%) closes it intrabar
    tight_chain = {"UPL": [{"symbol": "UPL", "expiry": "2026-12-29", "strike": 550.0, "leg": "CE", "spot": 550.0, "ltp": 20.0, "bid": 19.9, "ask": 20.1, "oi": 1000, "vol": 100}]}
    eng.apply_control_commands(day, ts0 + 5, [{"cmd_id": "c2", "action": "MANUAL_TRADE", "symbol": "UPL", "side": "BULL"}], expiry="2026-12-29", live_chains_by_sym=tight_chain, live_spots={"UPL": 550.0})
    assert len(eng._open_positions()) == 1
    # IV crush drops option bid to 14.9 (-25.9% vs 20.1) while spot barely moved
    crush_chain = {"UPL": [{"symbol": "UPL", "expiry": "2026-12-29", "strike": 550.0, "leg": "CE", "spot": 549.5, "ltp": 15.0, "bid": 14.9, "ask": 15.1, "oi": 1000, "vol": 100}]}
    ev = eng.tick_live_positions(day, ts0 + 20, crush_chain, {"UPL": 549.5})
    assert ev == 1
    assert eng.state["positions"][0]["closed"] is True
    assert eng.state["positions"][0]["exit_reason"] == "OPT_MAX_LOSS_GUARD"

    # 3. Live Option Profit-Lock (+25% peak -> -10% pullback)
    dmart_open = {"DMART": [{"symbol": "DMART", "expiry": "2026-12-29", "strike": 3500.0, "leg": "CE", "spot": 3500.0, "ltp": 100.0, "bid": 99.5, "ask": 100.5, "oi": 1000, "vol": 100}]}
    eng.apply_control_commands(day, ts0 + 40, [{"cmd_id": "c3", "action": "MANUAL_TRADE", "symbol": "DMART", "side": "BULL"}], expiry="2026-12-29", live_chains_by_sym=dmart_open, live_spots={"DMART": 3500.0})
    # Rally to 132 (+31.3% opt) while spot is +0.8% (below 1.0% target) -> arms profit lock
    dmart_pk = {"DMART": [{"symbol": "DMART", "expiry": "2026-12-29", "strike": 3500.0, "leg": "CE", "spot": 3528.0, "ltp": 132.5, "bid": 132.0, "ask": 133.0, "oi": 1000, "vol": 100}]}
    eng.tick_live_positions(day, ts0 + 55, dmart_pk, {"DMART": 3528.0})
    assert not eng.state["positions"][1]["closed"]
    # Pullback to 118 (< 132 * 0.90 = 118.8) -> LIVE_OPT_PROFIT_LOCK!
    dmart_pb = {"DMART": [{"symbol": "DMART", "expiry": "2026-12-29", "strike": 3500.0, "leg": "CE", "spot": 3518.0, "ltp": 118.5, "bid": 118.0, "ask": 119.0, "oi": 1000, "vol": 100}]}
    eng.tick_live_positions(day, ts0 + 70, dmart_pb, {"DMART": 3518.0})
    assert eng.state["positions"][1]["closed"] is True
    assert eng.state["positions"][1]["exit_reason"] == "LIVE_OPT_PROFIT_LOCK"

    # 4. KILL_BOT persists across restart and blocks new trades until RESUME_BOT
    eng.apply_control_commands(day, ts0 + 90, [{"cmd_id": "c4", "action": "KILL_BOT"}], expiry="2026-12-29")
    assert eng.state["killed"] is True
    eng2 = kr.KairosR29Engine(data_dir=tmp_path / "r29", rvol_dir=tmp_path / "rvol", lot_store=DummyLotStore({"UPL": 1300}))
    eng2.load_day(day)
    assert eng2.state["killed"] is True
    eng2.apply_control_commands(day, ts0 + 100, [{"cmd_id": "c5", "action": "MANUAL_TRADE", "symbol": "UPL", "side": "BULL"}], expiry="2026-12-29", live_chains_by_sym=tight_chain, live_spots={"UPL": 550.0})
    assert len(eng2.state["positions"]) == 2  # blocked!
    eng2.apply_control_commands(day, ts0 + 110, [{"cmd_id": "c6", "action": "RESUME_BOT"}], expiry="2026-12-29")
    assert eng2.state["killed"] is False


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        test_auto_prime_10cr_fcfs_and_1pct_target(p / "t1")
        test_real_money_15s_safeguards_and_manual_controls(p / "t2")
    print("PASS: test_kairos_r29_live.py (all Kairos R29 auto + 15s safeguard + control tests passed)")
