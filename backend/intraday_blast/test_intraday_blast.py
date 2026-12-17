"""Unit tests for Intraday Blast engine (Dynamic ADR-Coil + ORB-Box + OI Dominance Trap)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import intraday_blast_live as ib


def _make_bars_coiled_break(
    break_o: float = 2992.0,
    break_h: float = 3014.0,
    break_l: float = 2990.0,
    break_c: float = 3012.0,
    break_v: float = 35000.0,
    orb_h: float = 2995.0,
    orb_l: float = 2965.0,
    dip_below_orb: bool = False,
):
    bars = [
        ("09:15", 2975.0, orb_h, orb_l, 2982.0, 10000.0),
        ("09:20", 2982.0, 2990.0, 2970.0, 2980.0, 9000.0),
        ("09:25", 2980.0, 2988.0, 2972.0, 2981.0, 8000.0),
        ("09:30", 2981.0, 2986.0, 2950.0 if dip_below_orb else 2976.0, 2952.0 if dip_below_orb else 2982.0, 6000.0),
        ("09:35", 2982.0, 2986.0, 2978.0, 2983.0, 5000.0),
        ("09:40", 2983.0, 2987.0, 2979.0, 2984.0, 4500.0),
        ("09:45", 2984.0, 2988.0, 2980.0, 2985.0, 4200.0),
        ("09:50", 2985.0, 2989.0, 2981.0, 2986.0, 4100.0),
        ("09:55", 2986.0, 2992.0, 2982.0, 2991.0, 4300.0),
        ("10:00", break_o, break_h, break_l, break_c, break_v),
    ]
    rvols = [1.2, 1.0, 0.9, 0.7, 0.6, 0.5, 0.55, 0.6, 0.65, 5.2]
    return bars, rvols


def test_pure_orb_box_passes():
    bars, rvols = _make_bars_coiled_break()
    oi = {"spot": 2950.0, "CE": [(3000.0, 645000), (3100.0, 530000)], "PE": [(2900.0, 291000)]}
    sigs, _ = ib.evaluate_symbol_bar("GLENMARK", bars, rvols, len(bars) - 1, oi, adr_rupees=75.0, existing_keys=set())
    assert len(sigs) == 1
    s = sigs[0]
    assert s["sym"] == "GLENMARK"
    assert s["side"] == "BULL"
    assert s["tier"] == "PURE_ORB_BOX"
    assert s["is_pure_orb"] is True
    assert s["line"] == "R1"
    assert s["opp_ratio"] >= 2.0
    assert 0.30 <= s["bar_ret_pct"] <= 1.00


def test_blowout_candle_over_1pct_rejected():
    # Candle moves +1.35% (> 1.00% cap) -> must be rejected
    bars, rvols = _make_bars_coiled_break(break_o=2985.0, break_h=3028.0, break_l=2984.0, break_c=3025.5)
    oi = {"spot": 2950.0, "CE": [(3000.0, 645000), (3100.0, 530000)], "PE": [(2900.0, 291000)]}
    sigs, _ = ib.evaluate_symbol_bar("GLENMARK", bars, rvols, len(bars) - 1, oi, adr_rupees=75.0, existing_keys=set())
    assert sigs == []


def test_weak_oi_wall_rejected():
    # Broken CE wall (200k) < 0.80 * PE max (500k) -> opp_ratio = 0.40 -> rejected
    bars, rvols = _make_bars_coiled_break()
    oi = {"spot": 2950.0, "CE": [(3000.0, 200000), (3100.0, 100000)], "PE": [(2900.0, 500000)]}
    sigs, _ = ib.evaluate_symbol_bar("SHREECEM", bars, rvols, len(bars) - 1, oi, adr_rupees=75.0, existing_keys=set())
    assert sigs == []


def test_opposite_orb_break_rejected():
    # Dipped cleanly below ORB_L earlier -> must be rejected
    bars, rvols = _make_bars_coiled_break(dip_below_orb=True)
    oi = {"spot": 2950.0, "CE": [(3000.0, 645000), (3100.0, 530000)], "PE": [(2900.0, 291000)]}
    sigs, _ = ib.evaluate_symbol_bar("GLENMARK", bars, rvols, len(bars) - 1, oi, adr_rupees=75.0, existing_keys=set())
    assert sigs == []


def test_on_deck_coil_detected():
    # Still inside ORB box (2991 vs R1=3000 -> 0.30% away), quiet volume -> detected as on_deck
    bars, rvols = _make_bars_coiled_break(break_o=2988.0, break_h=2993.0, break_l=2986.0, break_c=2991.0, break_v=4000.0)
    rvols[-1] = 0.7
    oi = {"spot": 2950.0, "CE": [(3000.0, 645000), (3100.0, 530000)], "PE": [(2900.0, 291000)]}
    sigs, deck = ib.evaluate_symbol_bar("GLENMARK", bars, rvols, len(bars) - 1, oi, adr_rupees=75.0, existing_keys=set())
    assert sigs == []
    assert deck is not None
    assert deck["sym"] == "GLENMARK"
    assert deck["side"] == "BULL"
    assert deck["dist_to_wall_pct"] <= 0.50


def test_mtm_target_and_stop():
    sig_win = {"sym": "A", "side": "BULL", "entry": 100.0, "ltp": 100.0, "mtm_pct": 0.0, "mfe_pct": 0.0, "mae_pct": 0.0, "status": "OPEN"}
    sig_los = {"sym": "B", "side": "BEAR", "entry": 100.0, "ltp": 100.0, "mtm_pct": 0.0, "mfe_pct": 0.0, "mae_pct": 0.0, "status": "OPEN"}
    ib._update_mtm([sig_win, sig_los], {"A": (101.2, 99.9, 100.9), "B": (100.9, 99.8, 100.8)})
    assert sig_win["status"] == "TARGET"
    assert sig_los["status"] == "STOPPED"


def test_morning_blast():
    bars, _ = _make_bars_coiled_break()
    bars = bars[:2] + [("09:25", 2992, 3014, 2990, 3012, 35000)]
    walls = {"CE": [(3000, 100)], "PE": [(2900, 110)]}
    context = {"prev_h": 3001, "prev_pm_ratio": 0.39, "prev_day_ratio": 1.1}
    for forming in (False, True):
        signals, _ = ib.evaluate_symbol_bar("ABC", bars, [1, 1, 2], 2, walls, 75,
                                            context=context, existing_keys=set(), is_forming=forming)
        assert signals[0]["tier"] == "MORNING_BLAST" and signals[0]["is_pure_orb"]
        assert signals[0]["is_forming"] == forming
    context["prev_pm_ratio"] = 0.41
    assert not ib.evaluate_symbol_bar("ABC", bars, [1, 1, 2], 2, walls, 75,
                                      context=context, existing_keys=set())[0]


def test_true_adr():
    import json
    import tempfile
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as temp, patch.object(ib, "PB_DIR", Path(temp)):
        ib._load_true_adr_and_prev_coil.cache_clear()
        for day, high in enumerate([110, 120, 130, 900], 1):
            bars = {"09:15": ["09:15", 100, high, 100, 102, 10],
                    "13:00": ["13:00", 102, 105, 101, 103, 10]}
            (Path(temp) / f"v2_2026-12-0{day}.json").write_text(json.dumps({"bars": {"ABC": bars}}))
        ctx = ib.daily_context("2026-12-04", "ABC", 5)
        assert ctx["true_adr"] == 20 and ctx["prev_h"] == 130
        assert ctx["prev_pm_ratio"] == 0.2 and ctx["prev_day_ratio"] == 1.5
        assert ib.daily_context("2026-12-03", "ABC", 4)["true_adr"] == 7
        ib._load_true_adr_and_prev_coil.cache_clear()
