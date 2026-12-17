"""Unit tests for dynamic P>=97 RVOL Surge + R29 Signals (5m confirmed & per-tick forming)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "intraday_blast"))
import rvol_surge_live as rs

IST = timezone(timedelta(hours=5, minutes=30))


class DummyRvolStore:
    def __init__(self, history, today):
        self.history = history
        self.today = today


class DummyRfacStore:
    def __init__(self, denoms, today, supply_r=None, supply_s=None, pdhl=None):
        self.denoms = denoms
        self.today = today
        self.supply_r = supply_r or {}
        self.supply_s = supply_s or {}
        self.pdhl = pdhl or {}


def _make_universe(
    n=40,
    target_sym="BOSCHLTD",
    target_vol=18000.0,
    target_avg=1500.0,
    base_vol=1000.0,
    target_price=2702.0,
    pdh=2690.0,
    pdl=2620.0,
    boost_auto_sector=True,
):
    """Create a 40-stock universe with realistic quiet bars and one explosive breakout."""
    rvol_hist = {}
    rvol_today = {}
    denoms = {}
    rfac_today = {}
    candles = {}
    supply_r = {}
    pdhl = {}

    # Seed a few real AUTO peers so thematic sector mean R.Fac >= 0.40 can be tested
    auto_peers = ["MARUTI", "M&M", "EICHERMOT", "TVSMOTOR", "BHARATFORG"]
    for i in range(n):
        if i == 0:
            sym = target_sym
        elif boost_auto_sector and i <= len(auto_peers):
            sym = auto_peers[i - 1]
        else:
            sym = f"STK{i:02d}"
        avg = target_avg if i == 0 else (50000.0 if (boost_auto_sector and i <= len(auto_peers)) else 1000.0)
        rvol_hist[sym] = {
            "2026-12-04": {"10:25": avg, "10:30": avg, "10:35": avg, "10:40": avg},
            "2026-12-07": {"10:25": avg, "10:30": avg, "10:35": avg, "10:40": avg},
        }
        rvol_today[sym] = {
            "10:25": avg * 1.2,
            "10:30": avg * 1.5,
            "10:35": avg * 1.4,
            "10:40": target_vol if i == 0 else (avg * (0.9 + (i % 3) * 0.1) if (boost_auto_sector and i <= len(auto_peers)) else base_vol * (0.5 + (i % 5) * 0.25)),
        }
        denoms[sym] = 20.0
        if i == 0:
            o_px = round(target_price - 8.3, 2)
            rfac_today[sym] = {"o20": round(target_price - 27.0, 2), "pk": 27.0, "day_h": target_price, "day_l": round(target_price - 32.0, 2), "last_c": target_price}
            candles[sym] = {"time": "10:40", "open": o_px, "high": target_price, "low": o_px, "close": target_price, "volume": target_vol}
            supply_r[sym] = [round(target_price - 12.0, 2)]  # cleared -> 0-OB
            pdhl[sym] = (pdh, pdl)
        elif boost_auto_sector and i <= len(auto_peers):
            rfac_today[sym] = {"o20": 1000.0, "pk": 22.0, "day_h": 1022.0, "day_l": 998.0, "last_c": 1020.0}
            candles[sym] = {"time": "10:40", "open": 1018.0, "high": 1022.0, "low": 1017.0, "close": 1020.0, "volume": rvol_today[sym]["10:40"]}
            supply_r[sym] = [1010.0]  # 0-OB -> on_deck eligible!
            pdhl[sym] = (1015.0, 980.0)
        else:
            rfac_today[sym] = {"o20": 100.0, "pk": 5.0, "day_h": 105.0, "day_l": 98.0, "last_c": 101.0}
            candles[sym] = {"time": "10:40", "open": 100.5, "high": 101.2, "low": 100.3, "close": 100.8, "volume": rvol_today[sym]["10:40"]}
            supply_r[sym] = [110.0, 115.0]
            pdhl[sym] = (108.0, 95.0)
    return DummyRvolStore(rvol_hist, rvol_today), DummyRfacStore(denoms, rfac_today, supply_r=supply_r, pdhl=pdhl), candles


def _reset_rs():
    rs._state["day"] = None
    rs._state["bar_hist"] = {}
    rs._state["opt_cache"] = {}
    rs._state["iv_open"] = {}


def test_5m_confirmed_detects_prime_10cr_and_stamps_doc(tmp_path):
    _reset_rs()
    # 45,000 shares * Rs 2702 = Rs 12.16 Cr (>= 10 Cr), PDH broken, AUTO sector mean >= 0.40
    rvol_s, rfac_s, candles = _make_universe(target_sym="BOSCHLTD", target_vol=45000.0, target_avg=3750.0, target_price=2702.0, pdh=2690.0)
    # 17-column Ocelot chain_rows with tight ATM spread (1.0%), positive OI flow, and expanding IV
    chain_rows = [
        ("2026-12-08 10:45:00", "BOSCHLTD", "2026-12-29", 2700.0, "CE", 2702.0, 100.0, 95.0, 100000, 100000, 5000, 99.5, 100.5, 50, 50, 0.52, 24.0),
        ("2026-12-08 10:45:00", "BOSCHLTD", "2026-12-29", 2700.0, "PE", 2702.0, 88.0, 92.0, 120000, 100000, 4000, 87.5, 88.5, 50, 50, -0.48, 23.0),
    ]
    doc = {"bull": [{"s": "BOSCHLTD", "c_close": 2702.0}, {"s": "STK10", "c_close": 100.8}], "bear": []}
    cut_ts = datetime(2026, 12, 8, 10, 45, tzinfo=IST)

    sdoc, new_cnt = rs.enrich_and_record(cut_ts, doc, candles, rvol_s, rfac_s, root=tmp_path, chain_rows=chain_rows)
    assert new_cnt == 1
    assert len(sdoc["confirmed"]) == 1
    sig = sdoc["confirmed"][0]
    assert sig["sym"] == "BOSCHLTD"
    assert sig["side"] == "BULL"
    assert sig["bar_hm"] == "10:40"
    assert sig["ob_cnt"] == 0
    assert sig["a_plus"] is True
    assert sig["pd_broken"] is True
    assert sig["anti_top"] is True
    assert sig["gc_in"] is True
    assert sig["turn_cr"] >= 10.0
    assert sig["sec_name"] == "AUTO"
    assert sig["sec_score"] >= 0.40
    assert sig["prime_10cr"] is True
    assert sig["aplus_10cr"] is True
    assert sig["tier"] == "PRIME_10CR"
    assert sig["atm_strike"] == 2700.0
    assert sig["atm_spread_pct"] <= 1.5
    assert sig["oi_flow"] > 0
    assert sig["opt_ok"] is True
    # Inline badge stamped onto Rusty doc
    assert doc["rs_v"] == 1
    assert doc["bull"][0]["rs_t"] == "10:40"
    assert doc["bull"][0]["rs_ap"] == 1
    assert doc["bull"][0]["rs_pr"] == 1
    assert "rs_t" not in doc["bull"][1]
    # Sectors leaderboard & On-Deck watchboard populated
    assert len(sdoc["sectors"]) >= 1
    assert len(sdoc["on_deck"]) >= 1
    # State persisted atomically
    saved = json.loads((tmp_path / "2026-12-08.json").read_text())
    assert saved["confirmed"][0]["tier"] == "PRIME_10CR"


def test_anti_top_and_low_turnover_prevent_prime_10cr(tmp_path):
    _reset_rs()
    # Low turnover (< 10 Cr): 1800 * 2702 = Rs 0.49 Cr -> NOT PRIME_10CR
    rvol_s, rfac_s, candles = _make_universe(target_sym="BOSCHLTD", target_vol=1800.0, target_avg=150.0, target_price=2702.0, pdh=2690.0)
    doc = {"bull": [{"s": "BOSCHLTD"}], "bear": []}
    sdoc, new_cnt = rs.enrich_and_record(datetime(2026, 12, 8, 10, 45, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)
    assert new_cnt == 1
    sig = sdoc["confirmed"][0]
    assert sig["turn_cr"] < 10.0
    assert sig["prime_10cr"] is False
    assert sig["aplus_10cr"] is False
    assert sig["tier"] == "A_PLUS"

    # Now test Anti-Top Chase (prior 3-bar run +1.5% > 0.80%) -> flagged CHASE, NOT PRIME_10CR
    _reset_rs()
    rvol_s, rfac_s, candles = _make_universe(target_sym="BOSCHLTD", target_vol=45000.0, target_avg=3750.0, target_price=2702.0, pdh=2690.0)
    rs._load_day_state("2026-12-08", root=tmp_path)
    # Inject prior 3 bars starting at 2640 -> open of 10:40 bar is 2693.7 -> +2.03% run3!
    rs._state["bar_hist"]["BOSCHLTD"] = {
        "10:25": (2640.0, 2660.0, 2639.0, 2658.0, 5000.0),
        "10:30": (2658.0, 2678.0, 2657.0, 2676.0, 5000.0),
        "10:35": (2676.0, 2694.0, 2675.0, 2693.7, 5000.0),
    }
    rs._state["confirmed"] = []
    rs._state["confirmed_syms"] = {}
    sdoc2, _ = rs.enrich_and_record(datetime(2026, 12, 8, 10, 45, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)
    sig2 = sdoc2["confirmed"][0]
    assert sig2["run3"] > 0.80
    assert sig2["anti_top"] is False
    assert sig2["is_chase"] is True
    assert sig2["prime_10cr"] is False
    assert sig2["tier"] == "CHASE"


def test_quiet_day_dynamic_p97_adapts_below_5x(tmp_path):
    _reset_rs()
    rvol_s, rfac_s, candles = _make_universe(target_sym="SRF", target_vol=5400.0, target_avg=1500.0, base_vol=450.0)
    doc = {"bull": [{"s": "SRF"}], "bear": []}
    sdoc, new_cnt = rs.enrich_and_record(datetime(2026, 12, 2, 10, 45, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)
    assert new_cnt == 1
    assert sdoc["confirmed"][0]["rvol"] == 3.6
    assert sdoc["regime"]["live_p97"] < 5.0


def test_dedup_and_mtm_tracking(tmp_path):
    _reset_rs()
    rvol_s, rfac_s, candles = _make_universe(target_sym="SRF")
    doc = {"bull": [{"s": "SRF"}], "bear": []}
    rs.enrich_and_record(datetime(2026, 12, 8, 10, 45, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)

    candles["SRF"] = {"time": "10:45", "open": 2702.0, "high": 2778.0, "low": 2701.0, "close": 2750.0, "volume": 50000.0}
    sdoc, new_cnt = rs.enrich_and_record(datetime(2026, 12, 8, 10, 50, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)
    assert new_cnt == 0
    assert len(sdoc["confirmed"]) == 1
    assert sdoc["confirmed"][0]["mfe_pct"] > 2.8
    assert sdoc["confirmed"][0]["mfe_hm"] == "10:45"
    assert sdoc["confirmed"][0]["ltp"] == 2750.0


def test_forming_pace_projection_and_raw_2_5x_guard(tmp_path):
    _reset_rs()
    rvol_s, rfac_s, candles = _make_universe(target_sym="SRF", target_vol=6000.0, target_avg=1500.0)
    bar_epoch = int(datetime(2026, 12, 8, 10, 40, tzinfo=IST).timestamp())
    vm1_bars = [
        [sym, bar_epoch, c["open"], c["high"], c["low"], c["close"], c["volume"]]
        for sym, c in candles.items()
    ]
    vm1_payload = {"ts": bar_epoch + 100, "recovering": False, "bars": vm1_bars}

    # Before 60s elapsed -> blocked
    m_early, _, dbg_early = rs.evaluate_forming_payload(
        datetime(2026, 12, 8, 10, 40, 35, tzinfo=IST), vm1_payload, rvol_s, rfac_s, root=tmp_path
    )
    assert m_early == []
    assert dbg_early["status"] == "elapsed_guard"

    # At 10:41:40 (100s elapsed -> 3x pace -> 4x raw projects to 12x!) -> detected!
    matches, meta, _ = rs.evaluate_forming_payload(
        datetime(2026, 12, 8, 10, 41, 40, tzinfo=IST), vm1_payload, rvol_s, rfac_s, root=tmp_path
    )
    assert len(matches) == 1
    assert matches[0]["sym"] == "SRF"
    assert matches[0]["status"] == "FORMING"
    assert matches[0]["rvol"] == 12.0
    assert matches[0]["raw_rvol"] == 4.0
    assert meta["secs_left"] == 200

    # Raw RVOL 2.0x (< 2.5x guard) must be blocked in FORMING even when pace projects >= P97
    _reset_rs()
    rvol_s2, rfac_s2, candles2 = _make_universe(target_sym="SRF", target_vol=3000.0, target_avg=1500.0, base_vol=400.0)
    vm1_bars2 = [[sym, bar_epoch, c["open"], c["high"], c["low"], c["close"], c["volume"]] for sym, c in candles2.items()]
    m_low, _, dbg_low = rs.evaluate_forming_payload(
        datetime(2026, 12, 8, 10, 41, 40, tzinfo=IST), {"ts": bar_epoch + 100, "recovering": False, "bars": vm1_bars2}, rvol_s2, rfac_s2, root=tmp_path
    )
    assert m_low == []
    assert any("raw_rvol<2.5" in r["reason"] for r in dbg_low.get("p97_rejects", []))


def test_dynamic_limits():
    symbols = [str(i) for i in range(11)]
    bars = {s: {"close": 100, "volume": int(s) * 100000 + 100000} for s in symbols}
    today = {s: {"o20": 99 - int(s)} for s in symbols}
    denoms = dict.fromkeys(symbols, 5)
    assert rs._dynamic_limits(bars, today, denoms, 1) == (9, 2)
    assert rs._dynamic_limits(bars, today, denoms, 2) == (18, 2)
    assert rs._dynamic_limits({}, {}, {}, 1) == (3, 0.65)


if __name__ == "__main__":
    test_dynamic_limits()
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        test_5m_confirmed_detects_prime_10cr_and_stamps_doc(p / "t1")
        test_anti_top_and_low_turnover_prevent_prime_10cr(p / "t2")
        test_quiet_day_dynamic_p97_adapts_below_5x(p / "t3")
        test_dedup_and_mtm_tracking(p / "t4")
        test_forming_pace_projection_and_raw_2_5x_guard(p / "t5")
    print("PASS: test_rvol_surge_live.py (all 6 R29 Signals + Forming tests passed)")
