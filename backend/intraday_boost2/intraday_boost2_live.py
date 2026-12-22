"""Intraday Boost 2 — Causal Top-Movers + Slot-RF + RVOL + Channel + PDH/PDL + OB Engine for VM2 (ocelot.service).

Strictly read-only on `/home/ubuntu/ocelot/rusty_pullback_data/v2_*.json`, `rusty_rfac`, and `rusty_rvol` stores.
NEVER touches live `ocelot.duckdb`.

Row tuple schema (compact 17-element array matching Intraday Boost 2 UI):
  [0]  sym       : str          Symbol (uppercase)
  [1]  close     : float        Bar close / LTP
  [2]  mv_pdc    : float        PDC Move % = (close - pdc) / pdc * 100
  [3]  mv_0915   : float        (retained slot for backward schema compat; not displayed in UI)
  [4]  mv_0920   : float        09:20 Open Move % = (close - open_0920) / open_0920 * 100
  [5]  slot_rf   : float        Causal Slot-RF = |close - open_0920| / median_prior(|close_hm - open_0920|)
  [6]  old_curr  : float        Old Curr RF = |close - open_0920| / denom
  [7]  old_peak  : float        Old Peak RF = max_{09:20..hm}(|close_t - open_0920|) / denom
  [8]  fade      : float        Fade = disp / peak_disp  (1.0 = at peak)
  [9]  mfe       : float | None Hindsight post-cut MFE % until 15:20 (ONLY on completed/EOD cuts; None on live/forming)
  [10] eod       : float | None Hindsight post-cut EOD % to 15:20 (ONLY on completed/EOD cuts; None on live/forming)
  [11] band      : str          Channel band: "G" (close >= EMA9) or "R" (close < EMA9) or ""
  [12] ch_pos    : str          Channel position: "IN" / "HALF" / "OUT" / "NA" (EMA9 +/- 1.25 * ATR14 RMA)
  [13] pd_st     : str          PDH/PDL state: "PDH" / "PDL" / "IN" / "NA"
  [14] pd_tip    : str          Tooltip: "PDH 1234.50 / PDL 1200.00"
  [15] ob_cnt    : int | None   Unmitigated causal L=15 swing pivots + 3-bar OB (>= 0.20%) count in trade direction
  [16] rvol      : float | None Causal same-slot 5m RVOL = bar_vol / mean_prior_20d(bar_vol_hm)
                                (primary: rusty_rvol 20d prior-session history; fallback: prior v2_*.json sessions)

Zero external dependencies beyond stdlib + ocelot's existing httpx AsyncClient.
Fail-open, bounded atomic JSON cache in intraday_boost2_data/YYYY-MM-DD.json.
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import math
import os
import statistics
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(os.environ.get("INTRADAY_BOOST2_DATA_DIR", str(Path(__file__).with_name("intraday_boost2_data"))))
PB_DIR = Path(os.environ.get("RUSTY_PB_DATA_DIR", "/home/ubuntu/ocelot/rusty_pullback_data"))
VM1_ACTIVE_BARS_URL = os.environ.get("VM1_ACTIVE_BARS_URL", "https://140.238.241.210.sslip.io/active-bars")

CHECK_HMS = [
    "09:25", "09:30", "09:35", "09:40", "09:45", "09:50", "09:55",
    "10:00", "10:05", "10:10", "10:15", "10:20", "10:25", "10:30",
    "10:45", "11:00", "11:15", "11:30", "11:45", "12:00", "12:30",
    "13:00", "13:30", "14:00", "14:30", "15:00", "15:20",
]

SWING_L = 15
OB_GAP_MIN = 0.20  # percent
MAX_LEVELS = 30
MAX_ZONES = 10
TOP_PDC_KEEP = 40
TOP_SLOT_KEEP = 15
TOP_RVOL_KEEP = 15

FORMING_THROTTLE_S = 20.0
FORMING_START = "09:25"
FORMING_END = "15:25"

BarTuple = tuple[float, float, float, float, float]

# Cached prior-day state for fast live 5m cuts & forming ticks (invalidated on day change)
_day_cache: dict[str, Any] = {
    "day": None,
    "prev_day": None,
    "pdc_map": {},
    "pdhl_map": {},
    "slot_disps": {},
    "slot_vols": {},
    "prior_series_state": {},  # sym -> pre-day EMA/ATR/pivots/OB snapshot
    "live_bars": {},           # sym -> {hm: (o, h, l, c, v)} merged from v2_*.json + live candles
    "pb_mtime": 0.0,
    "denoms": {},
    "rvol_hist": {},
    "last_forming_pub": 0.0,
    "eod_published_day": None,
}


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _unpack_bar(bar: tuple[float, ...]) -> BarTuple:
    if len(bar) >= 5:
        return float(bar[0]), float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
    return float(bar[0]), float(bar[1]), float(bar[2]), float(bar[3]), 0.0


def parse_bars(raw_b: Any) -> dict[str, BarTuple]:
    """Parse v2_*.json per-symbol bar map into {hm: (o, h, l, c, v)}."""
    out: dict[str, BarTuple] = {}
    if not isinstance(raw_b, dict):
        return out
    for hm_k, vals in raw_b.items():
        if isinstance(vals, (list, tuple)) and len(vals) >= 4:
            off = 1 if isinstance(vals[0], str) else 0
            try:
                o = float(vals[off])
                h = float(vals[off + 1])
                l = float(vals[off + 2])
                c = float(vals[off + 3])
                v = float(vals[off + 4]) if len(vals) > off + 4 and _finite(vals[off + 4]) else 0.0
            except (TypeError, ValueError, IndexError):
                continue
            if o > 0 and c > 0:
                out[str(hm_k)[:5]] = (o, h, l, c, max(0.0, v))
    return out


def load_pb_sessions(pb_dir: Path = PB_DIR) -> dict[str, dict[str, dict[str, BarTuple]]]:
    """Load all v2_YYYY-MM-DD.json bar files in chronological order (read-only)."""
    day_data: dict[str, dict[str, dict[str, BarTuple]]] = {}
    if not pb_dir.exists():
        return day_data
    for fp in sorted(pb_dir.glob("v2_*.json")):
        d = fp.name[3:13]
        if len(d) != 10 or d[4] != "-" or d[7] != "-":
            continue
        try:
            raw = json.loads(fp.read_text(encoding="utf-8")).get("bars") or {}
        except Exception:
            continue
        day_data[d] = {str(s).upper(): parse_bars(v) for s, v in raw.items()}
    return day_data


def _compute_slot_rvol(
    sym: str,
    hm: str,
    bar_vol: float,
    rvol_hist: dict[str, dict[str, dict[str, float]]] | None,
    fallback_slot_vols: dict[str, dict[str, list[float]]] | None,
) -> float | None:
    """Strictly causal same-slot 5m RVOL = bar_vol / mean_prior(slot_vol).

    Primary source: rusty_rvol 20-session prior history (`rvol_hist[sym]`, strictly days < day).
    Fallback source: prior `v2_*.json` session volumes for the same 5m slot (`fallback_slot_vols[sym][hm]`).
    """
    if not _finite(bar_vol) or bar_vol < 0:
        return None
    samples: list[float] = []
    if rvol_hist:
        sym_days = rvol_hist.get(sym)
        if isinstance(sym_days, dict):
            for bars in sym_days.values():
                if isinstance(bars, dict):
                    v = bars.get(hm)
                    if _finite(v) and v >= 0:
                        samples.append(float(v))
    if not samples and fallback_slot_vols:
        hist_v = fallback_slot_vols.get(sym, {}).get(hm) or []
        samples = [float(v) for v in hist_v if _finite(v) and v >= 0]
    if not samples:
        return None
    avg_v = sum(samples) / len(samples)
    if avg_v <= 0:
        return None
    return round(bar_vol / avg_v, 2)


def _step_indicator_state(
    state: dict[str, Any],
    day: str,
    o: float,
    h: float,
    l: float,
    c: float,
) -> tuple[tuple[str, str, str] | None, tuple[int, int]]:
    """Advance one bar of continuous EMA9/ATR14 RMA + L=15 swing pivots + 3-bar OB state strictly causally."""
    ema_a = 2.0 / 10.0
    atr_a = 1.0 / 14.0

    if day != state["cur_day"]:
        state["cur_day"] = day
        state["day_h"] = h
        state["day_l"] = l
    else:
        if h > state["day_h"]:
            state["day_h"] = h
        if l < state["day_l"]:
            state["day_l"] = l

    ema = state["ema"]
    ema = c if ema is None else (ema_a * c + (1.0 - ema_a) * ema)
    state["ema"] = ema

    prev_c = state["prev_c"]
    tr = (h - l) if prev_c is None else max(h - l, abs(h - prev_c), abs(l - prev_c))
    atr = state["atr"]
    if atr is None:
        state["tr_seed"].append(tr)
        if len(state["tr_seed"]) == 14:
            atr = sum(state["tr_seed"]) / 14.0
            state["atr"] = atr
    else:
        atr = atr_a * tr + (1.0 - atr_a) * atr
        state["atr"] = atr
    state["prev_c"] = c

    highs: list[float] = state["highs"]
    lows: list[float] = state["lows"]
    r_levels: list[float] = state["r_levels"]
    s_levels: list[float] = state["s_levels"]
    bear_boxes: list[list[float]] = state["bear_boxes"]
    bull_boxes: list[list[float]] = state["bull_boxes"]

    highs.append(h)
    lows.append(l)
    i = len(highs) - 1

    if i >= 2 * SWING_L:
        p = i - SWING_L
        ph_v = highs[p]
        if all(ph_v > highs[j] for j in range(p - SWING_L, i + 1) if j != p):
            r_levels.append(ph_v)
            if len(r_levels) > MAX_LEVELS:
                r_levels.pop(0)
        pl_v = lows[p]
        if all(pl_v < lows[j] for j in range(p - SWING_L, i + 1) if j != p):
            s_levels.append(pl_v)
            if len(s_levels) > MAX_LEVELS:
                s_levels.pop(0)

    if r_levels:
        state["r_levels"] = r_levels = [px for px in r_levels if h <= px]
    if s_levels:
        state["s_levels"] = s_levels = [px for px in s_levels if l >= px]

    if i >= 2:
        if lows[i - 2] > h and h > 0 and ((lows[i - 2] - h) / h * 100.0) >= OB_GAP_MIN:
            bear_boxes.append([lows[i - 2], h])
            if len(bear_boxes) > MAX_ZONES:
                bear_boxes.pop(0)
        if l > highs[i - 2] and highs[i - 2] > 0 and ((l - highs[i - 2]) / highs[i - 2] * 100.0) >= OB_GAP_MIN:
            bull_boxes.append([l, highs[i - 2]])
            if len(bull_boxes) > MAX_ZONES:
                bull_boxes.pop(0)

    if bear_boxes:
        state["bear_boxes"] = bear_boxes = [[t, max(b, h)] for t, b in bear_boxes if h < t]
    if bull_boxes:
        state["bull_boxes"] = bull_boxes = [[min(t, l), b] for t, b in bull_boxes if l > b]

    max_keep = 2 * SWING_L + 4
    if len(highs) > max_keep * 4:
        del highs[:-max_keep]
        del lows[:-max_keep]

    ch_info: tuple[str, str, str] | None = None
    if atr is not None and atr > 0:
        up = ema + 1.25 * atr
        lo = ema - 1.25 * atr
        band = "G" if c >= ema else "R"
        pb = "IN" if h <= up else ("HALF" if l <= up else "OUT")
        pr = "IN" if l >= lo else ("HALF" if h >= lo else "OUT")
        ch_info = (band, pb, pr)

    ref_bull = max(c, state["day_h"])
    ref_bear = min(c, state["day_l"])
    ov_r = sum(1 for px in r_levels if px > ref_bull) + sum(1 for t, b in bear_boxes if b > ref_bull)
    ov_s = sum(1 for px in s_levels if px < ref_bear) + sum(1 for t, b in bull_boxes if t < ref_bear)
    return ch_info, (ov_r, ov_s)


def _new_indicator_state() -> dict[str, Any]:
    return {
        "ema": None,
        "atr": None,
        "prev_c": None,
        "tr_seed": [],
        "r_levels": [],
        "s_levels": [],
        "bear_boxes": [],
        "bull_boxes": [],
        "highs": [],
        "lows": [],
        "cur_day": None,
        "day_h": 0.0,
        "day_l": 1e18,
    }


def _clone_indicator_state(st: dict[str, Any]) -> dict[str, Any]:
    return {
        "ema": st["ema"],
        "atr": st["atr"],
        "prev_c": st["prev_c"],
        "tr_seed": list(st["tr_seed"]),
        "r_levels": list(st["r_levels"]),
        "s_levels": list(st["s_levels"]),
        "bear_boxes": [list(z) for z in st["bear_boxes"]],
        "bull_boxes": [list(z) for z in st["bull_boxes"]],
        "highs": list(st["highs"][-(2 * SWING_L + 4):]),
        "lows": list(st["lows"][-(2 * SWING_L + 4):]),
        "cur_day": st["cur_day"],
        "day_h": st["day_h"],
        "day_l": st["day_l"],
    }


def compute_channel_and_ob(
    day_data: dict[str, dict[str, dict[str, tuple[float, ...]]]],
    target_days: set[str],
    target_hms: set[str] | None = None,
) -> tuple[dict[str, dict[str, dict[str, tuple[str, str, str]]]], dict[str, dict[str, dict[str, tuple[int, int]]]]]:
    """Compute strictly causal multi-day Channel and OB maps for target_days / target_hms."""
    all_days = sorted(day_data.keys())
    series: dict[str, list[tuple[str, str, float, float, float, float]]] = defaultdict(list)
    for d in all_days:
        for sym, bmap in day_data[d].items():
            for hm in sorted(bmap.keys()):
                o, h, l, c, _ = _unpack_bar(bmap[hm])
                series[sym].append((d, hm, o, h, l, c))

    ch_map: dict[str, dict[str, dict[str, tuple[str, str, str]]]] = defaultdict(lambda: defaultdict(dict))
    ob_map: dict[str, dict[str, dict[str, tuple[int, int]]]] = defaultdict(lambda: defaultdict(dict))

    for sym, blist in series.items():
        st = _new_indicator_state()
        for day, hm, o, h, l, c in blist:
            ch_info, ob_pair = _step_indicator_state(st, day, o, h, l, c)
            if day in target_days and (target_hms is None or hm in target_hms):
                if ch_info is not None:
                    ch_map[day][hm][sym] = ch_info
                ob_map[day][hm][sym] = ob_pair

    return ch_map, ob_map


def _select_compact_rows(rows: list[list[Any]]) -> list[list[Any]]:
    """Keep Top 40 by |PDC Move %| union Top 15 by Slot-RF union Top 15 by RVOL."""
    if not rows:
        return []
    top_pdc = {r[0] for r in sorted(rows, key=lambda x: abs(x[2]), reverse=True)[:TOP_PDC_KEEP]}
    top_slot = {r[0] for r in sorted(rows, key=lambda x: x[5], reverse=True)[:TOP_SLOT_KEEP]}
    top_rvol = {
        r[0]
        for r in sorted(rows, key=lambda x: float(x[16]) if len(x) > 16 and _finite(x[16]) else -1.0, reverse=True)[:TOP_RVOL_KEEP]
        if len(r) > 16 and _finite(r[16]) and float(r[16]) > 0
    }
    keep = top_pdc | top_slot | top_rvol
    return [r for r in rows if r[0] in keep]


def compute_day_cuts(
    day: str,
    day_data: dict[str, dict[str, dict[str, tuple[float, ...]]]],
    denoms: dict[str, float],
    check_hms: list[str] | None = None,
    include_hindsight: bool = False,
    only_hm: str | None = None,
    ch_map: dict[str, dict[str, dict[str, tuple[str, str, str]]]] | None = None,
    ob_map: dict[str, dict[str, dict[str, tuple[int, int]]]] | None = None,
    rvol_hist: dict[str, dict[str, dict[str, float]]] | None = None,
    rvol_today: dict[str, dict[str, float]] | None = None,
) -> dict[str, list[list[Any]]]:
    """Compute strictly causal cuts for `day`.

    If `include_hindsight` is False (live / forming mode), `mfe` and `eod` are ALWAYS None.
    If `include_hindsight` is True (historical / EOD completed session), computes post-cut MFE and EOD up to 15:20.
    """
    all_days = sorted(day_data.keys())
    if day not in day_data:
        return {}
    di = all_days.index(day)
    if di < 1:
        return {}
    prev_day = all_days[di - 1]
    prior_days = all_days[:di]

    today_syms = day_data[day]
    if only_hm is not None:
        hms_to_run = [only_hm]
    elif check_hms is not None:
        hms_to_run = list(check_hms)
    else:
        seen_hms = sorted({hm for bmap in today_syms.values() for hm in bmap.keys() if "09:25" <= hm <= "15:20"})
        hms_to_run = seen_hms

    if not hms_to_run:
        return {}

    if ch_map is None or ob_map is None:
        causal_data: dict[str, dict[str, dict[str, tuple[float, ...]]]] = {}
        for pd in prior_days:
            causal_data[pd] = day_data[pd]
        if only_hm is not None and not include_hindsight:
            causal_data[day] = {
                s: {k: v for k, v in bmap.items() if k <= only_hm}
                for s, bmap in today_syms.items()
            }
        else:
            causal_data[day] = today_syms
        ch_map, ob_map = compute_channel_and_ob(causal_data, {day}, set(hms_to_run))

    # Causal median same-slot displacement & fallback same-slot volumes strictly from prior_days (< day)
    slot_disps: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    slot_vols: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    hm_set = set(hms_to_run)
    for pd in prior_days:
        for sym, bmap in day_data[pd].items():
            o20 = _unpack_bar(bmap["09:20"])[0] if "09:20" in bmap else 0.0
            for hm in hm_set:
                if hm in bmap:
                    _, _, _, bc, bv = _unpack_bar(bmap[hm])
                    if o20 > 0:
                        slot_disps[sym][hm].append(abs(bc - o20))
                    if bv > 0:
                        slot_vols[sym][hm].append(bv)

    # Prior day PDC + PDH/PDL strictly from prev_day
    pdc_map: dict[str, float] = {}
    pdhl_map: dict[str, tuple[float, float]] = {}
    for sym, bmap in day_data[prev_day].items():
        if bmap:
            last_hm = max(bmap.keys())
            pdc_map[sym] = _unpack_bar(bmap[last_hm])[3]
            highs_d = [_unpack_bar(v)[1] for v in bmap.values()]
            lows_d = [_unpack_bar(v)[2] for v in bmap.values()]
            pdhl_map[sym] = (round(max(highs_d), 2), round(min(lows_d), 2))

    sym_hms = {sym: sorted(bmap.keys()) for sym, bmap in today_syms.items()}
    by_hm: dict[str, list[list[Any]]] = {}

    for hm in hms_to_run:
        rows: list[list[Any]] = []
        for sym, bmap in today_syms.items():
            if hm not in bmap or "09:15" not in bmap or "09:20" not in bmap:
                continue
            pdc = pdc_map.get(sym, 0.0)
            o15 = _unpack_bar(bmap["09:15"])[0]
            o20 = _unpack_bar(bmap["09:20"])[0]
            if pdc <= 0 or o15 <= 0 or o20 <= 0:
                continue

            _, _, _, c, bar_vol = _unpack_bar(bmap[hm])
            if bar_vol <= 0 and rvol_today:
                tv = rvol_today.get(sym, {}).get(hm)
                if _finite(tv) and float(tv) > 0:
                    bar_vol = float(tv)

            mv_pdc = (c - pdc) / pdc * 100.0
            mv_0915 = (c - o15) / o15 * 100.0
            mv_0920 = (c - o20) / o20 * 100.0

            disp = abs(c - o20)
            hist = slot_disps[sym].get(hm) or []
            med = statistics.median(hist) if hist else 0.0
            slot_rf = (disp / med) if med > 1e-6 else 0.0

            den = float(denoms.get(sym) or 0.0)
            old_curr = (disp / den) if den > 1e-6 else 0.0

            hms_s = sym_hms[sym]
            peak_disp = max((abs(_unpack_bar(bmap[k])[3] - o20) for k in hms_s if "09:20" <= k <= hm), default=disp)
            old_peak = (peak_disp / den) if den > 1e-6 else 0.0
            fade = (disp / peak_disp) if peak_disp > 1e-6 else 1.0

            rvol_val = _compute_slot_rvol(sym, hm, bar_vol, rvol_hist, slot_vols) if bar_vol > 0 else None

            is_bull = mv_pdc >= 0
            if include_hindsight:
                sgn = 1.0 if is_bull else -1.0
                after_keys = [k for k in hms_s if hm < k <= "15:20"]
                if after_keys:
                    if is_bull:
                        peak_after = max(_unpack_bar(bmap[k])[1] for k in after_keys)
                        mfe: float | None = round((peak_after - c) / c * 100.0, 2)
                    else:
                        trough_after = min(_unpack_bar(bmap[k])[2] for k in after_keys)
                        mfe = round((c - trough_after) / c * 100.0, 2)
                    c_eod = _unpack_bar(bmap[after_keys[-1]])[3]
                    eod: float | None = round(sgn * (c_eod - c) / c * 100.0, 2)
                else:
                    mfe, eod = 0.0, 0.0
            else:
                mfe, eod = None, None

            ci = ch_map[day][hm].get(sym)
            if ci:
                band, pb, pr = ci
                ch_pos = pb if is_bull else pr
            else:
                band, ch_pos = "", "NA"

            hl = pdhl_map.get(sym)
            if hl:
                pdh, pdl = hl
                pd_st = "PDH" if c > pdh else ("PDL" if c < pdl else "IN")
                pd_tip = f"PDH {pdh:.2f} / PDL {pdl:.2f}"
            else:
                pd_st, pd_tip = "NA", ""

            oi_pair = ob_map[day][hm].get(sym)
            ob_cnt = int(oi_pair[0] if is_bull else oi_pair[1]) if oi_pair is not None else None

            rows.append([
                sym,
                round(c, 2),
                round(mv_pdc, 2),
                round(mv_0915, 2),
                round(mv_0920, 2),
                round(slot_rf, 2),
                round(old_curr, 2),
                round(old_peak, 2),
                round(fade, 2),
                mfe,
                eod,
                band,
                ch_pos,
                pd_st,
                pd_tip,
                ob_cnt,
                rvol_val,
            ])

        by_hm[hm] = _select_compact_rows(rows)

    return by_hm


def compute_hindsight_map(
    day: str,
    day_data: dict[str, dict[str, dict[str, tuple[float, ...]]]],
    cuts: dict[str, list[list[Any]]],
) -> dict[str, dict[str, list[float]]]:
    """Compute post-cut [mfe, eod] hindsight overlay for all cuts of a completed session."""
    today_syms = day_data.get(day) or {}
    sym_hms = {sym: sorted(bmap.keys()) for sym, bmap in today_syms.items()}
    out: dict[str, dict[str, list[float]]] = {}
    for hm, rows in cuts.items():
        hm_map: dict[str, list[float]] = {}
        for r in rows:
            sym = r[0]
            c = float(r[1])
            is_bull = float(r[2]) >= 0
            bmap = today_syms.get(sym)
            if not bmap or c <= 0:
                continue
            after_keys = [k for k in sym_hms[sym] if hm < k <= "15:20"]
            if after_keys:
                sgn = 1.0 if is_bull else -1.0
                if is_bull:
                    peak_after = max(_unpack_bar(bmap[k])[1] for k in after_keys)
                    mfe = (peak_after - c) / c * 100.0
                else:
                    trough_after = min(_unpack_bar(bmap[k])[2] for k in after_keys)
                    mfe = (c - trough_after) / c * 100.0
                c_eod = _unpack_bar(bmap[after_keys[-1]])[3]
                eod = sgn * (c_eod - c) / c * 100.0
            else:
                mfe, eod = 0.0, 0.0
            hm_map[sym] = [round(mfe, 2), round(eod, 2)]
        out[hm] = hm_map
    return out


def _ensure_prior_day_cache(day: str, pb_dir: Path = PB_DIR) -> None:
    """Warm prior-day indicator states, PDC/PDH/PDL, prior slot_disps, and prior slot_vols once per session."""
    if _day_cache["day"] == day:
        return

    all_sessions = load_pb_sessions(pb_dir)
    prior_days = sorted(d for d in all_sessions.keys() if d < day)
    if not prior_days:
        _day_cache.update({
            "day": day, "prev_day": None, "pdc_map": {}, "pdhl_map": {},
            "slot_disps": {}, "slot_vols": {}, "prior_series_state": {}, "eod_published_day": None,
        })
        return

    prev_day = prior_days[-1]
    pdc_map: dict[str, float] = {}
    pdhl_map: dict[str, tuple[float, float]] = {}
    for sym, bmap in all_sessions[prev_day].items():
        if bmap:
            last_hm = max(bmap.keys())
            pdc_map[sym] = _unpack_bar(bmap[last_hm])[3]
            pdhl_map[sym] = (
                round(max(_unpack_bar(v)[1] for v in bmap.values()), 2),
                round(min(_unpack_bar(v)[2] for v in bmap.values()), 2),
            )

    slot_disps: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    slot_vols: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    series: dict[str, list[tuple[str, str, float, float, float, float]]] = defaultdict(list)
    for pd in prior_days:
        for sym, bmap in all_sessions[pd].items():
            o20 = _unpack_bar(bmap["09:20"])[0] if "09:20" in bmap else 0.0
            for hm in sorted(bmap.keys()):
                o, h, l, c, bv = _unpack_bar(bmap[hm])
                series[sym].append((pd, hm, o, h, l, c))
                if "09:25" <= hm <= "15:20":
                    if o20 > 0:
                        slot_disps[sym][hm].append(abs(c - o20))
                    if bv > 0:
                        slot_vols[sym][hm].append(bv)

    prior_states: dict[str, dict[str, Any]] = {}
    for sym, blist in series.items():
        st = _new_indicator_state()
        for pd, _, o, h, l, c in blist:
            _step_indicator_state(st, pd, o, h, l, c)
        prior_states[sym] = st

    _day_cache.update({
        "day": day,
        "prev_day": prev_day,
        "pdc_map": pdc_map,
        "pdhl_map": pdhl_map,
        "slot_disps": slot_disps,
        "slot_vols": slot_vols,
        "prior_series_state": prior_states,
        "eod_published_day": None,
    })


def compute_live_single_cut(
    day: str,
    target_hm: str,
    today_bars: dict[str, dict[str, tuple[float, ...]]],
    denoms: dict[str, float],
    active_bars: dict[str, dict[str, Any]] | None = None,
    pb_dir: Path = PB_DIR,
    rvol_hist: dict[str, dict[str, dict[str, float]]] | None = None,
    rvol_today: dict[str, dict[str, float]] | None = None,
    forming_elapsed_s: float | None = None,
) -> list[list[Any]]:
    """Fast (<30ms) strictly causal computation for a single cut (confirmed or live forming).

    Always returns mfe=None, eod=None (never hindsight on live/forming bar).
    """
    _ensure_prior_day_cache(day, pb_dir=pb_dir)
    pdc_map = _day_cache["pdc_map"]
    pdhl_map = _day_cache["pdhl_map"]
    slot_disps = _day_cache["slot_disps"]
    slot_vols = _day_cache["slot_vols"]
    prior_states = _day_cache["prior_series_state"]

    pace = 300.0 / max(float(forming_elapsed_s), 30.0) if forming_elapsed_s and forming_elapsed_s > 0 else 1.0

    rows: list[list[Any]] = []
    syms = set(today_bars.keys())
    if active_bars:
        syms |= {str(s).upper() for s in active_bars.keys()}

    for sym in syms:
        bmap: dict[str, BarTuple] = {k: _unpack_bar(v) for k, v in (today_bars.get(sym) or {}).items()}
        if active_bars is not None:
            ab = active_bars.get(sym)
            if isinstance(ab, dict):
                ao = float(ab.get("o") or ab.get("open") or 0)
                ah = float(ab.get("h") or ab.get("high") or 0)
                al = float(ab.get("l") or ab.get("low") or 0)
                ac = float(ab.get("c") or ab.get("close") or ab.get("ltp") or 0)
                av = float(ab.get("v") or ab.get("volume") or 0)
                if ao > 0 and ac > 0:
                    v_eff = max(0.0, av) * pace
                    bmap[target_hm] = (ao, max(ah, ao, ac), min(al, ao, ac) if al > 0 else min(ao, ac), ac, v_eff)

        if target_hm not in bmap or "09:15" not in bmap or "09:20" not in bmap:
            continue
        pdc = pdc_map.get(sym, 0.0)
        o15 = bmap["09:15"][0]
        o20 = bmap["09:20"][0]
        if pdc <= 0 or o15 <= 0 or o20 <= 0:
            continue

        st = _clone_indicator_state(prior_states[sym]) if sym in prior_states else _new_indicator_state()
        ch_info = None
        ob_pair = (0, 0)
        hms_le = [k for k in sorted(bmap.keys()) if k <= target_hm]
        for k in hms_le:
            bo, bh, bl, bc, _ = bmap[k]
            ch_info, ob_pair = _step_indicator_state(st, day, bo, bh, bl, bc)

        _, _, _, c, bar_vol = bmap[target_hm]
        if bar_vol <= 0 and active_bars is None and rvol_today:
            tv = rvol_today.get(sym, {}).get(target_hm)
            if _finite(tv) and float(tv) > 0:
                bar_vol = float(tv)

        mv_pdc = (c - pdc) / pdc * 100.0
        mv_0915 = (c - o15) / o15 * 100.0
        mv_0920 = (c - o20) / o20 * 100.0

        disp = abs(c - o20)
        hist = slot_disps.get(sym, {}).get(target_hm) or []
        med = statistics.median(hist) if hist else 0.0
        slot_rf = (disp / med) if med > 1e-6 else 0.0

        den = float(denoms.get(sym) or 0.0)
        old_curr = (disp / den) if den > 1e-6 else 0.0
        peak_disp = max((abs(bmap[k][3] - o20) for k in hms_le if "09:20" <= k <= target_hm), default=disp)
        old_peak = (peak_disp / den) if den > 1e-6 else 0.0
        fade = (disp / peak_disp) if peak_disp > 1e-6 else 1.0

        rvol_val = _compute_slot_rvol(sym, target_hm, bar_vol, rvol_hist, slot_vols) if bar_vol > 0 else None

        is_bull = mv_pdc >= 0
        if ch_info is not None:
            band, pb, pr = ch_info
            ch_pos = pb if is_bull else pr
        else:
            band, ch_pos = "", "NA"

        hl = pdhl_map.get(sym)
        if hl:
            pdh, pdl = hl
            pd_st = "PDH" if c > pdh else ("PDL" if c < pdl else "IN")
            pd_tip = f"PDH {pdh:.2f} / PDL {pdl:.2f}"
        else:
            pd_st, pd_tip = "NA", ""

        ob_cnt = int(ob_pair[0] if is_bull else ob_pair[1])

        rows.append([
            sym,
            round(c, 2),
            round(mv_pdc, 2),
            round(mv_0915, 2),
            round(mv_0920, 2),
            round(slot_rf, 2),
            round(old_curr, 2),
            round(old_peak, 2),
            round(fade, 2),
            None,
            None,
            band,
            ch_pos,
            pd_st,
            pd_tip,
            ob_cnt,
            rvol_val,
        ])

    return _select_compact_rows(rows)


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def _load_local_day(day: str) -> dict[str, Any]:
    fp = ROOT / f"{day}.json"
    if fp.exists():
        try:
            doc = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and doc.get("date") == day:
                return doc
        except Exception:
            pass
    return {"date": day, "cuts": {}, "hindsight": {}, "ts": 0.0}


def _build_cut_ords_payload(
    day: str,
    hm: str,
    rows: list[list[Any]],
    source: str,
    hindsight: bool = False,
    forming: bool = False,
) -> dict[str, Any]:
    return {
        "source": source,
        "cap": source.upper(),
        "name": hm,
        "side": "NEUTRAL",
        "date": day,
        "sig_date": day.replace("-", ""),
        "cut": hm,
        "hindsight": bool(hindsight),
        "forming": bool(forming),
        "ts": round(time.time(), 2),
        "rows": rows,
    }


async def _publish_ords(client: Any, cfg: dict[str, Any] | None, ords_token: Any, payload: dict[str, Any]) -> bool:
    if not cfg or client is None or ords_token is None:
        return False
    body = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    for attempt in range(2):
        try:
            tok = await ords_token(client, cfg)
            r = await client.post(
                cfg["base"] + cfg["path"],
                content=body,
                headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"},
                timeout=8,
            )
            if r.status_code in (200, 201):
                return True
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.3)
    return False


def _ingest_candles_into_live_bars(day: str, bar_hm: str, candles: Any) -> int:
    """Merge live 5m candles from ocelot.py into in-memory _day_cache['live_bars'].
    Ensures 09:15..09:25 and 14:50..15:25 cuts always have full bars even when v2_*.json stops at 14:45.
    """
    if _day_cache.get("day") != day:
        _day_cache["live_bars"] = {}
        _day_cache["pb_mtime"] = 0.0
    live_bars: dict[str, dict[str, BarTuple]] = _day_cache.setdefault("live_bars", {})
    if not isinstance(candles, dict):
        return 0
    added = 0
    for sym_raw, cobj in candles.items():
        sym = str(sym_raw).strip().upper()
        if not sym or not isinstance(cobj, dict):
            continue
        hm = str(cobj.get("time") or cobj.get("hm") or bar_hm).strip()[:5]
        if not ("09:15" <= hm <= "15:25"):
            continue
        o, h, l, c = cobj.get("open"), cobj.get("high"), cobj.get("low"), cobj.get("close")
        v = cobj.get("volume", 0.0)
        if not (_finite(o) and _finite(h) and _finite(l) and _finite(c)):
            continue
        of, hf, lf, cf = float(o), float(h), float(l), float(c)
        vf = float(v) if (_finite(v) and float(v) >= 0) else 0.0
        if of > 0 and hf > 0 and lf > 0 and cf > 0:
            live_bars.setdefault(sym, {})[hm] = (of, hf, lf, cf, vf)
            added += 1
    return added


def _sync_today_bars_from_disk(day: str, pb_dir: Path = PB_DIR) -> dict[str, dict[str, BarTuple]]:
    """Sync v2_{day}.json into _day_cache['live_bars'] ONLY if file mtime changed (zero redundant disk reads)."""
    live_bars: dict[str, dict[str, BarTuple]] = _day_cache.setdefault("live_bars", {})
    pb_path = pb_dir / f"v2_{day}.json"
    if pb_path.exists():
        try:
            mt = pb_path.stat().st_mtime
            if mt != float(_day_cache.get("pb_mtime") or 0.0):
                raw_bars = json.loads(pb_path.read_text(encoding="utf-8")).get("bars") or {}
                for s, v in raw_bars.items():
                    su = str(s).upper()
                    parsed = parse_bars(v)
                    if parsed:
                        dst = live_bars.setdefault(su, {})
                        for hm_k, bt in parsed.items():
                            # Prefer existing live_bars if volume present, else fill from disk
                            if hm_k not in dst or (dst[hm_k][4] <= 0 and bt[4] > 0):
                                dst[hm_k] = bt
                _day_cache["pb_mtime"] = mt
        except Exception:
            pass
    return live_bars


def _load_rfac_denoms(day: str) -> dict[str, float]:
    if _day_cache.get("day") == day and _day_cache.get("denoms"):
        return _day_cache["denoms"]
    try:
        import rusty_rfac
        rfac_s = rusty_rfac._store if hasattr(rusty_rfac, "_store") and rusty_rfac._store else rusty_rfac.Store()
        if getattr(rfac_s, "day", None) != day:
            rfac_s.start(day)
        out = dict(getattr(rfac_s, "denoms", {}) or {})
        if _day_cache.get("day") == day and out:
            _day_cache["denoms"] = out
        return out
    except Exception:
        return {}


def _load_rvol_store(day: str) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, dict[str, float]]]:
    try:
        import rusty_rvol
        rvol_s = rusty_rvol._store if hasattr(rusty_rvol, "_store") and rusty_rvol._store else rusty_rvol.Store()
        if getattr(rvol_s, "day", None) != day:
            rvol_s.start(day)
        hist = _day_cache.get("rvol_hist") if (_day_cache.get("day") == day and _day_cache.get("rvol_hist")) else None
        if not hist:
            hist = dict(getattr(rvol_s, "history", {}) or {})
            if _day_cache.get("day") == day and hist:
                _day_cache["rvol_hist"] = hist
        today = dict(getattr(rvol_s, "today", {}) or {})
        return hist, today
    except Exception:
        return {}, {}


async def on_cut(
    client: Any,
    cut_ts: datetime,
    doc: dict[str, Any],
    candles: dict[str, Any],
    cfg: dict[str, Any] | None,
    ords_token: Any,
) -> str:
    """5m confirmed hook called from ocelot.py right after rusty_pullback & intraday_blast."""
    day = cut_ts.strftime("%Y-%m-%d")
    bar_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")

    # Warm prior-day cache off the event loop (even on 09:15/09:20 cuts so 09:25/09:30 never times out!)
    if _day_cache.get("day") != day:
        await asyncio.to_thread(_ensure_prior_day_cache, day, PB_DIR)
        _day_cache["live_bars"] = {}
        _day_cache["pb_mtime"] = 0.0
        _day_cache["denoms"] = {}
        _day_cache["rvol_hist"] = {}

    # Always ingest live candles (including 09:15, 09:20, and 14:50..15:20 after rusty_pullback stops!)
    _ingest_candles_into_live_bars(day, bar_hm, candles)
    today_bars = _sync_today_bars_from_disk(day, PB_DIR)

    if not ("09:25" <= bar_hm <= "15:25"):
        return f"warm={bar_hm} syms={len(today_bars)}"

    if not today_bars:
        return "no_bars"

    denoms = _load_rfac_denoms(day)
    rvol_hist, rvol_today = _load_rvol_store(day)

    published_hm = bar_hm if bar_hm <= "15:20" else "15:20"
    rows = compute_live_single_cut(
        day, published_hm, today_bars, denoms,
        active_bars=None, rvol_hist=rvol_hist, rvol_today=rvol_today,
    )
    local_doc = _load_local_day(day)

    ok = False
    if rows:
        local_doc.setdefault("cuts", {})[published_hm] = rows
        local_doc["ts"] = round(time.time(), 2)
        payload = _build_cut_ords_payload(day, published_hm, rows, source="intraday_boost_2", hindsight=False, forming=False)
        ok = await _publish_ords(client, cfg, ords_token, payload)

    # Publish full-session EOD hindsight overlay at 15:20+ (once session closes)
    eod_ok = False
    if bar_hm >= "15:20" and local_doc.get("cuts") and _day_cache.get("eod_published_day") != day:
        hindsight_map = compute_hindsight_map(day, {day: today_bars}, local_doc["cuts"])
        local_doc["hindsight"] = hindsight_map
        eod_payload = {
            "source": "intraday_boost_2_eod",
            "cap": "INTRADAY_BOOST_2_EOD",
            "name": "EOD",
            "side": "NEUTRAL",
            "date": day,
            "sig_date": day.replace("-", ""),
            "cut": max(local_doc["cuts"].keys()),
            "hindsight": True,
            "ts": round(time.time(), 2),
            "hindsight_map": hindsight_map,
        }
        eod_ok = await _publish_ords(client, cfg, ords_token, eod_payload)
        if eod_ok:
            _day_cache["eod_published_day"] = day

    if rows or eod_ok:
        _atomic_write(ROOT / f"{day}.json", local_doc)
    if not rows and not eod_ok:
        return f"hm={published_hm} rows=0"
    return f"hm={published_hm} rows={len(rows)} ords={ok}" + (f" eod={eod_ok}" if bar_hm >= "15:20" else "")


async def tick_forming(client: Any, cfg: dict[str, Any] | None, ords_token: Any) -> str | None:
    """Live forming bar publisher called inside ocelot's 15s idle loop (09:25..15:25 IST)."""
    now_dt = datetime.now(IST)
    if now_dt.weekday() >= 5:
        return None
    hm_now = now_dt.strftime("%H:%M")
    if not (FORMING_START <= hm_now <= FORMING_END):
        return None

    now_ts = time.time()
    if now_ts - float(_day_cache.get("last_forming_pub") or 0.0) < FORMING_THROTTLE_S:
        return None

    day = now_dt.strftime("%Y-%m-%d")
    if _day_cache.get("day") != day:
        await asyncio.to_thread(_ensure_prior_day_cache, day, PB_DIR)
        _day_cache["live_bars"] = {}
        _day_cache["pb_mtime"] = 0.0
        _day_cache["denoms"] = {}
        _day_cache["rvol_hist"] = {}

    today_bars = _sync_today_bars_from_disk(day, PB_DIR)
    if not today_bars:
        return None

    try:
        r = await client.get(VM1_ACTIVE_BARS_URL, timeout=4)
        if r.status_code != 200:
            return None
        ab_doc = r.json()
    except Exception:
        return None

    active_bars = ab_doc.get("bars") if isinstance(ab_doc, dict) else None
    if not isinstance(active_bars, dict) or not active_bars:
        return None

    bkt_min = (now_dt.minute // 5) * 5
    cur_hm = f"{now_dt.hour:02d}:{bkt_min:02d}"
    bkt_str = f"{now_dt.hour:02d}{bkt_min:02d}"
    elapsed_s = (now_dt.minute - bkt_min) * 60 + now_dt.second

    denoms = _load_rfac_denoms(day)
    rvol_hist, rvol_today = _load_rvol_store(day)

    rows = compute_live_single_cut(
        day, cur_hm, today_bars, denoms,
        active_bars=active_bars, rvol_hist=rvol_hist, rvol_today=rvol_today,
        forming_elapsed_s=float(elapsed_s),
    )
    if not rows:
        return None

    _day_cache["last_forming_pub"] = now_ts
    payload = _build_cut_ords_payload(
        day, cur_hm, rows, source=f"intraday_boost_2_live_{bkt_str}", hindsight=False, forming=True,
    )
    ok = await _publish_ords(client, cfg, ords_token, payload)
    return f"bkt={bkt_str} rows={len(rows)} ords={ok}"


async def _run_backfill(days_filter: list[str] | None, publish_ords: bool, export_seed: str | None) -> None:
    all_sessions = load_pb_sessions(PB_DIR)
    all_days = sorted(all_sessions.keys())
    if days_filter:
        target_days = [d for d in all_days if d in set(days_filter) and all_days.index(d) >= 1]
    else:
        target_days = [d for d in all_days if all_days.index(d) >= 1]

    print(f"Loaded {len(all_days)} sessions ({all_days[0]}..{all_days[-1]}), backfilling {len(target_days)} sessions")
    ch_map, ob_map = compute_channel_and_ob(all_sessions, set(target_days), set(CHECK_HMS))

    client = None
    cfg = None
    ords_token_fn = None
    if publish_ords:
        import httpx
        import ocelot
        cfg = ocelot.ords_cfg()
        ords_token_fn = ocelot.ords_token
        client = httpx.AsyncClient()

    seed_out: dict[str, Any] = {"days": [], "hms": CHECK_HMS, "data": {}}
    try:
        total_posted = 0
        for day in target_days:
            denoms = _load_rfac_denoms(day)
            rvol_hist, rvol_today = _load_rvol_store(day)
            by_hm = compute_day_cuts(
                day, all_sessions, denoms, check_hms=CHECK_HMS,
                include_hindsight=True, ch_map=ch_map, ob_map=ob_map,
                rvol_hist=rvol_hist, rvol_today=rvol_today,
            )
            local_doc = {
                "date": day,
                "cuts": by_hm,
                "hindsight": {hm: {r[0]: [r[9], r[10]] for r in rows} for hm, rows in by_hm.items()},
                "ts": round(time.time(), 2),
            }
            _atomic_write(ROOT / f"{day}.json", local_doc)
            seed_out["days"].append(day)
            seed_out["data"][day] = {hm: rows for hm, rows in by_hm.items() if rows}

            if publish_ords and client is not None and cfg is not None and ords_token_fn is not None:
                ok_cnt = 0
                for hm in CHECK_HMS:
                    rows = by_hm.get(hm) or []
                    if not rows:
                        continue
                    payload = _build_cut_ords_payload(day, hm, rows, source="intraday_boost_2", hindsight=True, forming=False)
                    if await _publish_ords(client, cfg, ords_token_fn, payload):
                        ok_cnt += 1
                total_posted += ok_cnt
                print(f"  {day}: cuts={len(seed_out['data'][day])} ords_posted={ok_cnt}")
            else:
                print(f"  {day}: cuts={len(seed_out['data'][day])} (local cache only)")
        if publish_ords:
            print(f"Backfill complete: total ORDS cut docs posted = {total_posted}")
        if export_seed:
            seed_path = Path(export_seed)
            raw_bytes = json.dumps(seed_out, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if seed_path.suffix == ".gz":
                seed_path.write_bytes(gzip.compress(raw_bytes, compresslevel=9))
            else:
                seed_path.write_bytes(raw_bytes)
            print(f"Exported seed {seed_path} ({seed_path.stat().st_size / 1024:.1f} KB, days={len(seed_out['days'])})")
    finally:
        if client is not None:
            await client.aclose()


def main() -> None:
    ap = argparse.ArgumentParser(description="Intraday Boost 2 engine CLI")
    ap.add_argument("--backfill", action="store_true", help="Compute and cache all historical sessions")
    ap.add_argument("--publish-ords", action="store_true", help="Also publish backfilled cuts to Oracle ORDS")
    ap.add_argument("--export-seed", help="Write compressed seed JSON (.json.gz) during backfill")
    ap.add_argument("--days", nargs="*", help="Optional subset of YYYY-MM-DD days to backfill")
    ap.add_argument("--day", help="Inspect single day YYYY-MM-DD")
    ap.add_argument("--hm", default="10:00", help="Inspect single cut HH:MM (default 10:00)")
    args = ap.parse_args()

    if args.backfill:
        asyncio.run(_run_backfill(args.days, args.publish_ords, args.export_seed))
        return

    if args.day:
        all_sessions = load_pb_sessions(PB_DIR)
        denoms = _load_rfac_denoms(args.day)
        rvol_hist, rvol_today = _load_rvol_store(args.day)
        cuts = compute_day_cuts(
            args.day, all_sessions, denoms, include_hindsight=True, only_hm=args.hm,
            rvol_hist=rvol_hist, rvol_today=rvol_today,
        )
        rows = cuts.get(args.hm) or []
        rows_sorted = sorted(rows, key=lambda r: abs(r[2]), reverse=True)
        print(json.dumps({
            "day": args.day,
            "hm": args.hm,
            "count": len(rows_sorted),
            "top5": rows_sorted[:5],
        }, indent=2))
        return

    ap.print_help()


if __name__ == "__main__":
    main()
