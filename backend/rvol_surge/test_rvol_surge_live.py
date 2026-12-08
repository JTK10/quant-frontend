"""Unit tests for dynamic P>=97 RVOL Surge 5m confirmed & per-tick forming engine."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rvol_surge_live as rs

IST = timezone(timedelta(hours=5, minutes=30))


class DummyRvolStore:
    def __init__(self, history, today):
        self.history = history
        self.today = today


class DummyRfacStore:
    def __init__(self, denoms, today, supply_r=None, supply_s=None):
        self.denoms = denoms
        self.today = today
        self.supply_r = supply_r or {}
        self.supply_s = supply_s or {}


def _make_universe(n=40, target_sym="SRF", target_vol=18000.0, target_avg=1500.0, base_vol=1000.0):
    """Create a 40-stock universe with realistic quiet bars and one explosive breakout."""
    rvol_hist = {}
    rvol_today = {}
    denoms = {}
    rfac_today = {}
    candles = {}
    supply_r = {}

    for i in range(n):
        sym = target_sym if i == 0 else f"STK{i:02d}"
        avg = target_avg if i == 0 else 1000.0
        rvol_hist[sym] = {
            "2026-12-04": {"10:25": avg, "10:30": avg, "10:35": avg, "10:40": avg},
            "2026-12-07": {"10:25": avg, "10:30": avg, "10:35": avg, "10:40": avg},
        }
        rvol_today[sym] = {
            "10:25": avg * 1.2,
            "10:30": avg * 1.5,
            "10:35": avg * 1.4,
            "10:40": target_vol if i == 0 else base_vol * (0.5 + (i % 5) * 0.25),
        }
        denoms[sym] = 20.0
        if i == 0:
            rfac_today[sym] = {"o20": 2675.0, "pk": 27.0, "day_h": 2702.0, "day_l": 2670.0, "last_c": 2702.0}
            candles[sym] = {"time": "10:40", "open": 2693.7, "high": 2702.0, "low": 2693.7, "close": 2702.0, "volume": target_vol}
            supply_r[sym] = [2690.0]  # already cleared -> 0-OB!
        else:
            rfac_today[sym] = {"o20": 100.0, "pk": 5.0, "day_h": 105.0, "day_l": 98.0, "last_c": 101.0}
            candles[sym] = {"time": "10:40", "open": 100.5, "high": 101.2, "low": 100.3, "close": 100.8, "volume": rvol_today[sym]["10:40"]}
            supply_r[sym] = [110.0, 115.0]
    return DummyRvolStore(rvol_hist, rvol_today), DummyRfacStore(denoms, rfac_today, supply_r=supply_r), candles


def test_5m_confirmed_detects_srf_and_stamps_doc(tmp_path):
    rs._state["day"] = None
    rvol_s, rfac_s, candles = _make_universe()
    doc = {"bull": [{"s": "SRF", "c_close": 2702.0}, {"s": "STK01", "c_close": 100.8}], "bear": []}
    cut_ts = datetime(2026, 12, 8, 10, 45, tzinfo=IST)

    sdoc, new_cnt = rs.enrich_and_record(cut_ts, doc, candles, rvol_s, rfac_s, root=tmp_path)
    assert new_cnt == 1
    assert len(sdoc["confirmed"]) == 1
    sig = sdoc["confirmed"][0]
    assert sig["sym"] == "SRF"
    assert sig["side"] == "BULL"
    assert sig["bar_hm"] == "10:40"
    assert sig["ob_cnt"] == 0
    assert sig["a_plus"] is True
    assert sig["z"] >= 3.0
    # Inline badge stamped onto Rusty doc
    assert doc["rs_v"] == 1
    assert doc["bull"][0]["rs_t"] == "10:40"
    assert doc["bull"][0]["rs_ap"] == 1
    assert "rs_t" not in doc["bull"][1]
    # State persisted atomically
    saved = json.loads((tmp_path / "2026-12-08.json").read_text())
    assert saved["confirmed"][0]["sym"] == "SRF"


def test_quiet_day_dynamic_p97_adapts_below_5x(tmp_path):
    rs._state["day"] = None
    # Quiet day where market is at ~0.5x and SRF prints 3.6x (above dynamic P97!)
    rvol_s, rfac_s, candles = _make_universe(target_vol=5400.0, target_avg=1500.0, base_vol=450.0)
    doc = {"bull": [{"s": "SRF"}], "bear": []}
    sdoc, new_cnt = rs.enrich_and_record(datetime(2026, 12, 2, 10, 45, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)
    assert new_cnt == 1
    assert sdoc["confirmed"][0]["rvol"] == 3.6
    assert sdoc["regime"]["live_p97"] < 5.0


def test_dedup_and_mtm_tracking(tmp_path):
    rs._state["day"] = None
    rvol_s, rfac_s, candles = _make_universe()
    doc = {"bull": [{"s": "SRF"}], "bear": []}
    rs.enrich_and_record(datetime(2026, 12, 8, 10, 45, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)

    # Next bar 10:45 rallies to 2778 high, 2750 close -> no duplicate signal, MFE updated!
    candles["SRF"] = {"time": "10:45", "open": 2702.0, "high": 2778.0, "low": 2701.0, "close": 2750.0, "volume": 50000.0}
    sdoc, new_cnt = rs.enrich_and_record(datetime(2026, 12, 8, 10, 50, tzinfo=IST), doc, candles, rvol_s, rfac_s, root=tmp_path)
    assert new_cnt == 0
    assert len(sdoc["confirmed"]) == 1
    assert sdoc["confirmed"][0]["mfe_pct"] > 2.8
    assert sdoc["confirmed"][0]["mfe_hm"] == "10:45"
    assert sdoc["confirmed"][0]["ltp"] == 2750.0


def test_forming_pace_projection_and_guards(tmp_path):
    rs._state["day"] = None
    rvol_s, rfac_s, candles = _make_universe(target_vol=6000.0, target_avg=1500.0)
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
