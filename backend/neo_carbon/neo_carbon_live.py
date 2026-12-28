"""Neo Carbon — Live 09:25 Flow-Armed Asymmetric Pullback Engine for VM2 (ocelot.service).

Pure Python stdlib (zero numpy/pandas/duckdb). Reuses ocelot.py's existing
5m cash candles, front-expiry chain_rows, v2_*.json prior history, and ORDS token.

Exact live rules (validated across 112 sessions Jul–Dec 2026, ATS% 60%–250% sweet spot):
  1. Arm Watchlist at bar_hm == '09:25' (09:30:00 IST):
     - Boost 2 09:25 mover universe: Top 40 |PDC%| union Top 15 Slot-RF union Top 15 RVOL.
     - Compute live directional OI vs 09:15 (oi0 >= 5000): ATS% (attacker basket OI Δ%) and
       VOI% (5m ATM option vol / OI %).
     - Filter VOI% >= 6.0% and ATS% > 0%, sort by ATS% descending, arm Top 5 stocks.
  2. Scan bars 09:30 .. 11:15 for Asymmetric Pullback + Reclaim (disarm if stock closes
     past min(o_915, vwap*0.993) for BULL or max(o_915, vwap*1.007) for BEAR):
     - BULL ('EMA9 Wick-Brk'):
         >= 0.35% pullback from morning high + dipped within EMA9 + 0.65 ATR ->
         green candle closing > prev bar High & >= VWAP, CLV >= 0.55, ema_atr <= 1.15,
         Bull Breadth >= 45%, live ATS% in [60%, 250%].
     - BEAR ('VWAP OI-Flip'):
         bounce up to Session VWAP (high >= VWAP * 0.997) ->
         red candle closing <= VWAP & <= EMA9, CLV >= 0.55, ema_atr <= 1.15,
         live Neo OI Flip active (Basket PE<=-5%&CE>=+10% OR ±2% SS PE<=-15%&CE>=+15%),
         live ATS% in [60%, 250%].
  3. Peak-Window Tag:
     - entry_hm (= next 5m bar after trig_hm) in ['09:45' .. '10:30'] tagged `is_peak = True`
       (6M: 1.98% MFE, -0.86% MAE, Cash PF 3.44, 5m Opt WR 71.4%, PF 6.65).
     - Full morning ('09:35' .. '11:20'): 6M 5/6 months green, 1.57% MFE, Opt PF 2.59.

Fail-open, bounded atomic JSON state in neo_carbon_data/YYYY-MM-DD.json, publishes to ORDS
under source='neo_carbon_signals'.
"""
from __future__ import annotations

import argparse
import asyncio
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
ROOT = Path(os.environ.get("NEO_CARBON_DATA_DIR", str(Path(__file__).with_name("neo_carbon_data"))))
PB_DIR = Path(os.environ.get("RUSTY_PB_DATA_DIR", "/home/ubuntu/ocelot/rusty_pullback_data"))
PALLAS_DIR = Path(os.environ.get("PALLAS_INPUT_DIR", "/home/ubuntu/pallas/input"))

ARM_CUT = "09:25"
SCAN_START = "09:30"
SCAN_END = "11:15"
PEAK_ENTRY_START = "09:45"
PEAK_ENTRY_END = "10:30"

TOP_PDC_KEEP = 40
TOP_SLOT_KEEP = 15
TOP_RVOL_KEEP = 15
ARM_TOP_K = 5

MIN_BASE_OI = 5000.0
MIN_ARM_VOI = 6.0
ATS_MIN_PCT = 60.0
ATS_MAX_PCT = 250.0
BULL_MIN_BREADTH = 45.0
BULL_PB_DIP_PCT = 0.35
EMA_TOUCH_MAX_ATR = 0.65
RECLAIM_MAX_ATR = 1.15
RECLAIM_MIN_CLV = 0.55

BarTuple = tuple[float, float, float, float, float]


def _fresh_state(day: str | None = None) -> dict[str, Any]:
    return {
        "day": day,
        "ready": False,
        "pdc": {},                 # sym -> prior-day close
        "slot_disps": {},          # sym -> {hm: median(|c - o20|)}
        "slot_vols": {},           # sym -> {hm: mean(vol)}
        "ema_seed": {},            # sym -> (ema9, atr14, prev_c) from prior sessions
        "oi_0915": {},             # sym -> (exp, {(k, leg): oi})
        "prev_chain_vol": {},      # sym -> {(k, leg): cum_vol}
        "bars": {},                # sym -> {hm: (o, h, l, c, v)}
        "armed": [],               # list[dict] Top-5 armed at 09:25
        "armed_state": {},         # sym -> tracking dict (imp_ext, dipped_ema, dipped_pct, dipped_vwap, pb_ext, status)
        "signals": [],             # list[dict] confirmed pullback signals
        "signal_keys": set(),      # set[(sym, side)]
        "last_cut": None,
        "last_bar": None,
        "bull_breadth": 50.0,
        "bear_breadth": 50.0,
        "oi_syms": 0,
    }


_state = _fresh_state()


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _next_hm(hm: str, mins: int = 5) -> str:
    h, m = int(hm[:2]), int(hm[3:5])
    tot = h * 60 + m + mins
    return f"{tot // 60:02d}:{tot % 60:02d}"


def _prev_hm(hm: str, mins: int = 5) -> str:
    h, m = int(hm[:2]), int(hm[3:5])
    tot = max(0, h * 60 + m - mins)
    return f"{tot // 60:02d}:{tot % 60:02d}"


def _parse_pb_bars(raw_b: Any, default_hm: str | None = None) -> dict[str, BarTuple]:
    out: dict[str, BarTuple] = {}
    if isinstance(raw_b, dict):
        # Single live completed candle dict from ocelot.py: {"time": "09:15", "open": ..., "high": ..., "low": ..., "close": ..., "volume": ...}
        if any(k in raw_b for k in ("open", "close", "o", "c")):
            hm = str(raw_b.get("time") or raw_b.get("hm") or default_hm or "").strip()[:5]
            if len(hm) == 5 and hm[2] == ":":
                o_r = raw_b.get("open", raw_b.get("o"))
                h_r = raw_b.get("high", raw_b.get("h"))
                l_r = raw_b.get("low", raw_b.get("l"))
                c_r = raw_b.get("close", raw_b.get("c"))
                v_r = raw_b.get("volume", raw_b.get("vol", raw_b.get("v", 0.0)))
                if all(_finite(x) and float(x) > 0 for x in (o_r, h_r, l_r, c_r)):
                    vf = float(v_r) if (_finite(v_r) and float(v_r) >= 0) else 0.0
                    out[hm] = (float(o_r), float(h_r), float(l_r), float(c_r), vf)
            return out
        for hm_k, vals in raw_b.items():
            if isinstance(vals, (list, tuple)) and len(vals) >= 4:
                off = 1 if isinstance(vals[0], str) else 0
                try:
                    o, h, l, c = float(vals[off]), float(vals[off + 1]), float(vals[off + 2]), float(vals[off + 3])
                    v = float(vals[off + 4]) if len(vals) > off + 4 and _finite(vals[off + 4]) else 0.0
                except (TypeError, ValueError, IndexError):
                    continue
                if o > 0 and c > 0:
                    out[str(hm_k)[:5]] = (o, h, l, c, max(0.0, v))
    return out


def _seed_prior_context(day: str, pb_dir: Path = PB_DIR) -> None:
    """Load prior-day close, 20d slot disps/vols, and continuous EMA9/ATR14 seed strictly from days < day."""
    if not pb_dir.exists():
        _state["ready"] = True
        return
    files = sorted(p for p in pb_dir.glob("v2_????-??-??.json") if p.stem[3:13] < day)[-20:]
    if not files:
        _state["ready"] = True
        return

    disp_lists: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    vol_lists: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    ema_state: dict[str, list[Any]] = {}  # sym -> [ema, atr, prev_c, tr_seed]
    pdc: dict[str, float] = {}

    for idx_f, fp in enumerate(files):
        is_last = idx_f == len(files) - 1
        try:
            raw = json.loads(fp.read_text(encoding="utf-8")).get("bars") or {}
        except Exception:
            continue
        for sym_raw, b_raw in raw.items():
            sym = str(sym_raw).upper()
            bmap = _parse_pb_bars(b_raw)
            if not bmap:
                continue
            hms = sorted(hm for hm in bmap if hm <= "15:25")
            if not hms:
                continue
            if is_last:
                pdc[sym] = bmap[hms[-1]][3]
            o20 = bmap["09:20"][0] if "09:20" in bmap else 0.0
            st = ema_state.setdefault(sym, [None, None, None, []])
            for hm in hms:
                o, h, l, c, v = bmap[hm]
                if o20 > 0 and hm >= "09:25":
                    disp_lists[sym][hm].append(abs(c - o20))
                if v > 0:
                    vol_lists[sym][hm].append(v)
                st[0] = c if st[0] is None else (0.2 * c + 0.8 * st[0])
                tr = (h - l) if st[2] is None else max(h - l, abs(h - st[2]), abs(l - st[2]))
                if st[1] is None:
                    st[3].append(tr)
                    if len(st[3]) == 14:
                        st[1] = sum(st[3]) / 14.0
                else:
                    st[1] = (st[1] * 13.0 + tr) / 14.0
                st[2] = c

    _state["pdc"] = pdc
    _state["slot_disps"] = {s: {hm: statistics.median(v) for hm, v in hm_m.items() if v} for s, hm_m in disp_lists.items()}
    _state["slot_vols"] = {s: {hm: sum(v) / len(v) for hm, v in hm_m.items() if v} for s, hm_m in vol_lists.items()}
    _state["ema_seed"] = {
        s: (float(st[0]), max(float(st[1] or (sum(st[3]) / len(st[3]) if st[3] else 1.0)), 1e-6), float(st[2]))
        for s, st in ema_state.items()
        if st[0] is not None and st[2] is not None
    }
    _state["ready"] = True


def _compute_ema_atr_vwap(sym: str, bmap: dict[str, BarTuple], up_to_hm: str) -> tuple[float, float, float]:
    """Strictly causal EMA9, ATR14, Session VWAP at up_to_hm using prior-day seed + today's bars <= up_to_hm."""
    seed = _state["ema_seed"].get(sym)
    ema = seed[0] if seed else None
    atr = seed[1] if seed else None
    prev_c = seed[2] if seed else None
    cum_pv = cum_v = 0.0
    last_c = 0.0
    for hm in sorted(k for k in bmap if k <= up_to_hm):
        o, h, l, c, v = bmap[hm]
        last_c = c
        ema = c if ema is None else (0.2 * c + 0.8 * ema)
        tr = (h - l) if prev_c is None else max(h - l, abs(h - prev_c), abs(l - prev_c))
        atr = tr if atr is None else ((atr * 13.0 + tr) / 14.0)
        prev_c = c
        vv = v if v > 0 else 1.0
        cum_pv += ((h + l + c) / 3.0) * vv
        cum_v += vv
    vwap = (cum_pv / cum_v) if cum_v > 0 else last_c
    return (ema if ema is not None else last_c), max(atr or 1.0, 1e-6), vwap


def _compute_oi_metrics(
    sym: str,
    c: float,
    side: str,
    snap_now: dict[tuple[float, str], tuple[float, float]],
    snap_prev_vol: dict[tuple[float, str], float],
) -> dict[str, Any]:
    """Exact directional challenged-strike OI metrics vs 09:15 baseline (neo_live.py parity)."""
    empty = {"unw": 0, "ats": None, "voi": None, "flip": 0, "d_sum": None}
    base_entry = _state["oi_0915"].get(sym)
    if not base_entry or not snap_now or c <= 0:
        return empty
    _, base0 = base_entry

    def_leg = "CE" if side == "BULL" else "PE"
    atk_leg = "PE" if side == "BULL" else "CE"
    def_lo, def_hi = (c * 0.97, c * 1.005) if side == "BULL" else (c * 0.995, c * 1.03)
    atk_lo, atk_hi = c * 0.97, c * 1.03

    def_oi0 = def_oi1 = atk_oi0 = atk_oi1 = 0.0
    d_n10 = 0
    b2_dmin = b2_amax = None
    voi_vals: list[float] = []

    for (k, leg), oi0 in base0.items():
        if oi0 < MIN_BASE_OI:
            continue
        cur = snap_now.get((k, leg))
        if cur is None:
            continue
        oi1, vol1 = cur
        pct = (oi1 - oi0) / oi0 * 100.0

        if leg == def_leg and def_lo <= k <= def_hi:
            def_oi0 += oi0
            def_oi1 += oi1
            if pct <= -10.0:
                d_n10 += 1
            if abs(k - c) / c <= 0.02 and (b2_dmin is None or pct < b2_dmin):
                b2_dmin = pct

        if leg == atk_leg and atk_lo <= k <= atk_hi:
            atk_oi0 += oi0
            atk_oi1 += oi1
            if abs(k - c) / c <= 0.02 and (b2_amax is None or pct > b2_amax):
                b2_amax = pct

        if leg == def_leg and abs(k - c) / c <= 0.02 and oi1 >= MIN_BASE_OI:
            vol0 = snap_prev_vol.get((k, leg), vol1)
            dv = max(0.0, vol1 - vol0)
            voi_vals.append(dv / oi1 * 100.0)

    d_sum = round((def_oi1 - def_oi0) / def_oi0 * 100.0, 1) if def_oi0 > 0 else None
    ats = round((atk_oi1 - atk_oi0) / atk_oi0 * 100.0, 1) if atk_oi0 > 0 else None
    voi = round(max(voi_vals), 1) if voi_vals else None

    if side == "BULL":
        flip = 1 if (d_n10 >= 2 and ats is not None and ats >= 0.0) else 0
    else:
        bask = d_sum is not None and d_sum <= -5.0 and ats is not None and ats >= 10.0
        ss = b2_dmin is not None and b2_dmin <= -15.0 and b2_amax is not None and b2_amax >= 15.0
        flip = 1 if (bask or ss) else 0

    return {"unw": d_n10, "ats": ats, "voi": voi, "flip": flip, "d_sum": d_sum}


def _extract_chain_map(chain_rows: list[Any] | None) -> dict[str, tuple[str, dict[tuple[float, str], tuple[float, float]]]]:
    """Group ocelot chain_rows into front-expiry sym -> (exp, {(strike, leg): (oi, vol)})."""
    by_sym_exp: dict[str, dict[str, dict[tuple[float, str], tuple[float, float]]]] = defaultdict(lambda: defaultdict(dict))
    for row in chain_rows or []:
        try:
            if isinstance(row, dict):
                sym = str(row.get("symbol") or row.get("sym") or "").strip().upper()
                exp = str(row.get("expiry") or "")[:10]
                k = float(row.get("strike") or 0)
                leg = str(row.get("leg") or row.get("instrument_type") or "").strip().upper()
                oi = float(row.get("oi") or 0)
                vol = float(row.get("volume") or row.get("vol") or 0)
            elif isinstance(row, (list, tuple)) and len(row) >= 11 and str(row[4] or "").strip().upper() in ("CE", "PE"):
                # 17-col ocelot tuple: (cut_ts, symbol, expiry, strike, leg, spot, ltp, close, oi, prev_oi, volume, ...)
                sym = str(row[1] or "").strip().upper()
                exp = str(row[2] or "")[:10]
                k = float(row[3] or 0)
                leg = str(row[4] or "").strip().upper()
                oi = float(row[8] or 0)
                vol = float(row[10] or 0)
            elif isinstance(row, (list, tuple)) and len(row) >= 6:
                sym = str(row[0] or "").strip().upper()
                exp = str(row[1] or "")[:10]
                k = float(row[2] or 0)
                leg = str(row[3] or "").strip().upper()
                oi = float(row[4] or 0)
                vol = float(row[5] or 0)
            else:
                continue
        except (IndexError, TypeError, ValueError):
            continue
        if sym and leg in ("CE", "PE") and math.isfinite(k) and k > 0 and math.isfinite(oi) and oi >= 0:
            vf = vol if (math.isfinite(vol) and vol >= 0) else 0.0
            by_sym_exp[sym][exp][(k, leg)] = (oi, vf)

    out: dict[str, tuple[str, dict[tuple[float, str], tuple[float, float]]]] = {}
    for sym, emap in by_sym_exp.items():
        non_empty = [e for e in emap if e]
        fexp = min(non_empty) if non_empty else ""
        if fexp in emap:
            out[sym] = (fexp, emap[fexp])
    return out


def evaluate_cut_bars(
    day: str,
    bar_hm: str,
    live_bars: dict[str, dict[str, BarTuple]],
    live_chain: dict[str, tuple[str, dict[tuple[float, str], tuple[float, float]]]],
) -> list[dict[str, Any]]:
    """Pure synchronous causal evaluation of one confirmed 5m bar_hm."""
    # 0. Seed 09:15 baseline OI on early cuts (09:15..09:25)
    if bar_hm <= "09:25":
        for sym, (exp, smap) in live_chain.items():
            if sym not in _state["oi_0915"]:
                _state["oi_0915"][sym] = (exp, {kl: ov[0] for kl, ov in smap.items()})
            elif bar_hm <= "09:25":
                _, b0 = _state["oi_0915"][sym]
                for kl, ov in smap.items():
                    if kl not in b0:
                        b0[kl] = ov[0]

    # 1. Update MFE/MAE/Ret% on already-emitted signals strictly from bars >= entry_hm
    for sig in _state["signals"]:
        sym = sig["sym"]
        b = (live_bars.get(sym) or {}).get(bar_hm)
        if not b or bar_hm < sig["entry_hm"]:
            continue
        o, h, l, c, _ = b
        if sig.get("entry_filled") is False:
            # Fill exact next-bar open on entry_hm
            sig["entry"] = round(o, 2)
            sig["entry_filled"] = True
            pb_ext = float(sig.get("pb_extreme") or o)
            if sig["side"] == "BULL":
                sig["sl_px"] = round(max(o * (1.0 - 0.0085), min(o * (1.0 - 0.0035), pb_ext)), 2)
            else:
                sig["sl_px"] = round(min(o * (1.0 + 0.0085), max(o * (1.0 + 0.0035), pb_ext)), 2)
        entry = float(sig["entry"])
        if entry <= 0:
            continue
        if sig["side"] == "BULL":
            fav = (h - entry) / entry * 100.0
            adv = (l - entry) / entry * 100.0
            cur = (c - entry) / entry * 100.0
        else:
            fav = (entry - l) / entry * 100.0
            adv = (entry - h) / entry * 100.0
            cur = (entry - c) / entry * 100.0
        sig["mfe"] = round(max(float(sig.get("mfe") or 0.0), max(0.0, fav)), 2)
        sig["mae"] = round(max(float(sig.get("mae") or 0.0), abs(min(0.0, adv))), 2)
        sig["last_px"] = round(c, 2)
        sig["ret_pct"] = round(cur, 2)

    # 2. Compute live F&O Market Breadth at bar_hm
    up = dn = tot = 0
    for sym, bmap in live_bars.items():
        b15, bc = bmap.get("09:15"), bmap.get(bar_hm)
        if b15 and bc and b15[0] > 0:
            tot += 1
            if bc[3] > b15[0]:
                up += 1
            elif bc[3] < b15[0]:
                dn += 1
    bull_brd = round(up / tot * 100.0, 1) if tot else 50.0
    bear_brd = round(dn / tot * 100.0, 1) if tot else 50.0
    _state["bull_breadth"] = bull_brd
    _state["bear_breadth"] = bear_brd
    _state["oi_syms"] = len(live_chain)

    prev_vol_map = _state.get("prev_chain_vol") or {}
    new_sigs: list[dict[str, Any]] = []

    # 3. At bar_hm == '09:25': Arm Top-5 Boost 2 movers by ATS% (VOI% >= 6% & ATS% > 0)
    if bar_hm == ARM_CUT and not _state["armed"]:
        pdc_map = _state["pdc"]
        sdisps = _state["slot_disps"]
        svols = _state["slot_vols"]
        rows_925 = []
        for sym, bmap in live_bars.items():
            if ARM_CUT not in bmap or "09:20" not in bmap or "09:15" not in bmap:
                continue
            pdc = pdc_map.get(sym, 0.0)
            o20 = bmap["09:20"][0]
            if pdc <= 0 or o20 <= 0:
                continue
            _, _, _, c, v = bmap[ARM_CUT]
            mv_pdc = (c - pdc) / pdc * 100.0
            med = (sdisps.get(sym) or {}).get(ARM_CUT, 0.0)
            srf = (abs(c - o20) / med) if med > 1e-6 else 0.0
            avg_v = (svols.get(sym) or {}).get(ARM_CUT, 0.0)
            rvol = (v / avg_v) if avg_v > 0 else 0.0
            rows_925.append((sym, c, mv_pdc, srf, rvol))

        if rows_925:
            top_pdc = {r[0] for r in sorted(rows_925, key=lambda x: abs(x[2]), reverse=True)[:TOP_PDC_KEEP]}
            top_srf = {r[0] for r in sorted(rows_925, key=lambda x: x[3], reverse=True)[:TOP_SLOT_KEEP]}
            top_rv = {r[0] for r in sorted(rows_925, key=lambda x: x[4], reverse=True)[:TOP_RVOL_KEEP] if r[4] > 0}
            keep = top_pdc | top_srf | top_rv

            cands = []
            for sym, c, mv_pdc, srf, rvol in rows_925:
                if sym not in keep:
                    continue
                side = "BULL" if mv_pdc >= 0 else "BEAR"
                snap = (live_chain.get(sym) or ("", {}))[1]
                oi = _compute_oi_metrics(sym, c, side, snap, prev_vol_map.get(sym) or {})
                if oi["ats"] is None or oi["voi"] is None:
                    continue
                if oi["ats"] <= 0.0 or oi["voi"] < MIN_ARM_VOI:
                    continue
                cands.append({
                    "sym": sym, "side": side, "c_925": round(c, 2),
                    "pdc_pct": round(mv_pdc, 2), "slot_rf": round(srf, 2), "rvol": round(rvol, 2),
                    "ats_925": oi["ats"], "voi_925": oi["voi"], "unw_925": oi["unw"], "flip_925": oi["flip"],
                    "status": "WATCHING", "status_hm": ARM_CUT,
                })
            cands.sort(key=lambda x: -x["ats_925"])
            for rk, arm in enumerate(cands[:ARM_TOP_K], 1):
                arm["rk"] = rk
                _state["armed"].append(arm)
                bmap = live_bars[arm["sym"]]
                pre = [bmap[k] for k in sorted(bmap) if k <= ARM_CUT]
                imp_ext = max(b[1] for b in pre) if arm["side"] == "BULL" else min(b[2] for b in pre)
                _state["armed_state"][arm["sym"]] = {
                    "imp_ext": imp_ext,
                    "o_915": bmap["09:15"][0],
                    "dipped_ema": False,
                    "dipped_pct": False,
                    "dipped_vwap": False,
                    "pb_extreme": arm["c_925"],
                    "status": "WATCHING",
                }

    # 4. Scan 09:30 .. 11:15 for Asymmetric Pullback + Reclaim on Armed Top-5
    if SCAN_START <= bar_hm <= SCAN_END and _state["armed"]:
        for arm in _state["armed"]:
            sym, side = arm["sym"], arm["side"]
            st = _state["armed_state"].get(sym)
            if not st or st["status"] != "WATCHING":
                continue
            bmap = live_bars.get(sym) or {}
            if bar_hm not in bmap:
                continue
            prev_hms = [k for k in sorted(bmap) if k < bar_hm]
            if not prev_hms:
                continue
            o, h, l, c, v = bmap[bar_hm]
            prev_b = bmap[prev_hms[-1]]
            e9, a14, vwap = _compute_ema_atr_vwap(sym, bmap, bar_hm)
            sgn = 1.0 if side == "BULL" else -1.0
            ea_close = sgn * (c - e9) / a14
            ea_touch = ((l - e9) / a14) if side == "BULL" else ((e9 - h) / a14)

            # Invalidation check (breaks 09:15 open / VWAP-0.7% against trend -> DISARM)
            if (side == "BULL" and c < min(st["o_915"], vwap * 0.993)) or (side == "BEAR" and c > max(st["o_915"], vwap * 1.007)):
                st["status"] = "DISARMED"
                arm["status"] = "DISARMED"
                arm["status_hm"] = bar_hm
                continue

            if side == "BULL":
                if ea_touch <= EMA_TOUCH_MAX_ATR:
                    st["dipped_ema"] = True
                if st["imp_ext"] > 0 and (st["imp_ext"] - l) / st["imp_ext"] * 100.0 >= BULL_PB_DIP_PCT:
                    st["dipped_pct"] = True
                if l <= vwap * 1.003:
                    st["dipped_vwap"] = True
                st["pb_extreme"] = min(st["pb_extreme"], l)
            else:
                if ea_touch <= EMA_TOUCH_MAX_ATR:
                    st["dipped_ema"] = True
                if st["imp_ext"] > 0 and (h - st["imp_ext"]) / st["imp_ext"] * 100.0 >= BULL_PB_DIP_PCT:
                    st["dipped_pct"] = True
                if h >= vwap * 0.997:
                    st["dipped_vwap"] = True
                st["pb_extreme"] = max(st["pb_extreme"], h)

            dir_candle = (c > o and c >= vwap and c >= e9) if side == "BULL" else (c < o and c <= vwap and c <= e9)
            wick_brk = (c > o and c > prev_b[1] and c >= vwap) if side == "BULL" else (c < o and c < prev_b[2] and c <= vwap)
            rng = h - l
            clv = (((c - l) if side == "BULL" else (h - c)) / rng) if rng > 0 else 0.0
            clean_reclaim = ea_close <= RECLAIM_MAX_ATR and clv >= RECLAIM_MIN_CLV

            snap = (live_chain.get(sym) or ("", {}))[1]
            oi_now = _compute_oi_metrics(sym, c, side, snap, prev_vol_map.get(sym) or {})
            ats_now = oi_now["ats"]
            ats_in_band = ats_now is not None and (ATS_MIN_PCT <= ats_now <= ATS_MAX_PCT)
            brd = bull_brd if side == "BULL" else bear_brd

            triggered = False
            if side == "BULL":
                if st["dipped_pct"] and st["dipped_ema"] and wick_brk and clean_reclaim and brd >= BULL_MIN_BREADTH and ats_in_band:
                    triggered = True
            else:
                if st["dipped_vwap"] and dir_candle and clean_reclaim and oi_now["flip"] == 1 and ats_in_band:
                    triggered = True

            if triggered and (sym, side) not in _state["signal_keys"]:
                entry_hm = _next_hm(bar_hm, 5)
                is_peak = PEAK_ENTRY_START <= entry_hm <= PEAK_ENTRY_END
                pb_ext = float(st["pb_extreme"])
                sl_px = (
                    round(max(c * (1.0 - 0.0085), min(c * (1.0 - 0.0035), pb_ext)), 2)
                    if side == "BULL"
                    else round(min(c * (1.0 + 0.0085), max(c * (1.0 + 0.0035), pb_ext)), 2)
                )
                sig = {
                    "id": f"{day}:{sym}:{side}",
                    "date": day,
                    "trig_hm": bar_hm,
                    "entry_hm": entry_hm,
                    "sym": sym,
                    "side": side,
                    "setup": "EMA9 Wick-Brk" if side == "BULL" else "VWAP OI-Flip",
                    "is_peak": is_peak,
                    "entry": round(c, 2),
                    "entry_filled": False,
                    "sl_px": sl_px,
                    "pb_extreme": round(pb_ext, 2),
                    "last_px": round(c, 2),
                    "ret_pct": 0.0,
                    "mfe": 0.0,
                    "mae": 0.0,
                    "rk_925": arm["rk"],
                    "ats_925": arm["ats_925"],
                    "voi_925": arm["voi_925"],
                    "ats_now": ats_now,
                    "unw_now": oi_now["unw"],
                    "voi_now": oi_now["voi"],
                    "flip_now": oi_now["flip"],
                    "ema_atr": round(ea_close, 2),
                    "breadth_pct": brd,
                }
                _state["signals"].append(sig)
                _state["signal_keys"].add((sym, side))
                st["status"] = "TRIGGERED"
                arm["status"] = "TRIGGERED"
                arm["status_hm"] = entry_hm
                new_sigs.append(sig)

            # Update running morning extreme AFTER trigger check
            if side == "BULL":
                st["imp_ext"] = max(st["imp_ext"], h)
            else:
                st["imp_ext"] = min(st["imp_ext"], l)

    # Save current cumulative option volumes for next cut's 5m VOI%
    _state["prev_chain_vol"] = {s: {kl: ov[1] for kl, ov in sm.items()} for s, (_, sm) in live_chain.items()}
    _state["last_bar"] = bar_hm
    return new_sigs


def _build_payload(day: str, cut_hm: str) -> dict[str, Any]:
    sigs = list(_state["signals"])
    peak_n = sum(1 for s in sigs if s.get("is_peak"))
    bulls = sum(1 for s in sigs if s["side"] == "BULL")
    bears = sum(1 for s in sigs if s["side"] == "BEAR")
    return {
        "source": "neo_carbon_signals",
        "cap": "NEO_CARBON",
        "name": "NEO_CARBON",
        "side": "BULL" if bulls > bears else ("BEAR" if bears > bulls else "NEUTRAL"),
        "date": day,
        "sig_date": day.replace("-", ""),
        "day": day,
        "cut": cut_hm,
        "last_bar": _state["last_bar"] or "",
        "ts": int(time.time()),
        "summary": {
            "total": len(sigs),
            "peak": peak_n,
            "bulls": bulls,
            "bears": bears,
            "armed": len(_state["armed"]),
            "bull_breadth": _state["bull_breadth"],
            "bear_breadth": _state["bear_breadth"],
            "oi_syms": _state["oi_syms"],
        },
        "armed": list(_state["armed"]),
        "signals": sigs,
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def _serialize_oi_0915(oi_map: dict[str, tuple[str, dict[tuple[float, str], float]]]) -> dict[str, Any]:
    return {
        sym: {"exp": exp, "s": [[k, leg, oi] for (k, leg), oi in smap.items()]}
        for sym, (exp, smap) in oi_map.items()
    }


def _deserialize_oi_0915(raw: dict[str, Any]) -> dict[str, tuple[str, dict[tuple[float, str], float]]]:
    out: dict[str, tuple[str, dict[tuple[float, str], float]]] = {}
    for sym, rec in (raw or {}).items():
        if not isinstance(rec, dict):
            continue
        exp = str(rec.get("exp") or "")
        smap: dict[tuple[float, str], float] = {}
        for item in rec.get("s") or []:
            if isinstance(item, (list, tuple)) and len(item) >= 3:
                smap[(float(item[0]), str(item[1]).upper())] = float(item[2])
        if smap:
            out[str(sym).upper()] = (exp, smap)
    return out


def _hydrate_today_bars_from_pb(day: str, max_hm: str, pb_dir: Path = PB_DIR) -> None:
    pb_fp = pb_dir / f"v2_{day}.json"
    if not pb_fp.exists():
        return
    try:
        raw = json.loads(pb_fp.read_text(encoding="utf-8")).get("bars") or {}
    except Exception:
        return
    for sym_raw, b_raw in raw.items():
        sym = str(sym_raw).upper()
        parsed = {hm: bt for hm, bt in _parse_pb_bars(b_raw).items() if "09:15" <= hm <= max_hm and hm <= "15:25"}
        if parsed:
            dest = _state["bars"].setdefault(sym, {})
            for hm, bt in parsed.items():
                dest.setdefault(hm, bt)


def _restore_today_state(day: str, max_hm: str = "15:25") -> None:
    _hydrate_today_bars_from_pb(day, max_hm)
    oi_fp = ROOT / f"oi0915_{day}.json"
    if oi_fp.exists():
        try:
            _state["oi_0915"] = _deserialize_oi_0915(json.loads(oi_fp.read_text(encoding="utf-8")))
        except Exception:
            pass
    fp = ROOT / f"{day}.json"
    if not fp.exists():
        return
    try:
        saved = json.loads(fp.read_text(encoding="utf-8"))
        if saved.get("day") != day:
            return
        _state["armed"] = list(saved.get("armed") or [])
        if isinstance(saved.get("armed_state"), dict):
            _state["armed_state"] = {str(k).upper(): dict(v) for k, v in saved["armed_state"].items() if isinstance(v, dict)}
        _state["signals"] = list(saved.get("signals") or [])
        _state["signal_keys"] = {(s["sym"], s["side"]) for s in _state["signals"]}
        _state["last_cut"] = saved.get("cut")
        _state["last_bar"] = saved.get("last_bar")
    except Exception:
        pass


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
                timeout=12,
            )
            if r.status_code in (200, 201):
                return True
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.3)
    return False


async def on_cut(
    client: Any,
    cut_ts: datetime,
    doc: dict[str, Any],
    candles: dict[str, Any],
    cfg: dict[str, Any],
    ords_token: Any,
    chain_rows: list[Any] | None = None,
) -> dict[str, Any]:
    """Called by ocelot.py on every 5-minute cut (fail-open, bounded)."""
    day = cut_ts.strftime("%Y-%m-%d")
    cut_hm = cut_ts.strftime("%H:%M")
    bar_hm = _prev_hm(cut_hm, 5)

    if _state["day"] != day:
        _state.clear()
        _state.update(_fresh_state(day))
        await asyncio.to_thread(_seed_prior_context, day)
        await asyncio.to_thread(_restore_today_state, day, bar_hm)
    elif not _state["ready"]:
        await asyncio.to_thread(_seed_prior_context, day)

    # Merge incoming ocelot candles into _state["bars"] (strictly causal <= bar_hm)
    for sym_raw, b_raw in (candles or {}).items():
        sym = str(sym_raw).strip().upper()
        if not sym:
            continue
        parsed = _parse_pb_bars(b_raw, default_hm=bar_hm)
        if parsed:
            dest = _state["bars"].setdefault(sym, {})
            for hm, bt in parsed.items():
                if "09:15" <= hm <= bar_hm and hm <= "15:25":
                    dest[hm] = bt

    live_chain = _extract_chain_map(chain_rows)
    if bar_hm < "09:15" and cut_hm == "09:15" and live_chain:
        for sym, (exp, smap) in live_chain.items():
            if sym not in _state["oi_0915"]:
                _state["oi_0915"][sym] = (exp, {kl: ov[0] for kl, ov in smap.items()})
        _state["prev_chain_vol"] = {s: {kl: ov[1] for kl, ov in sm.items()} for s, (_, sm) in live_chain.items()}
        _state["oi_syms"] = len(live_chain)
        if _state["oi_0915"]:
            _atomic_write_json(ROOT / f"oi0915_{day}.json", _serialize_oi_0915(_state["oi_0915"]))
    elif bar_hm >= "09:15":
        evaluate_cut_bars(day, bar_hm, _state["bars"], live_chain)
        if bar_hm <= "09:25" and _state["oi_0915"]:
            _atomic_write_json(ROOT / f"oi0915_{day}.json", _serialize_oi_0915(_state["oi_0915"]))

    _state["last_cut"] = cut_hm
    payload = _build_payload(day, cut_hm)
    save_doc = dict(payload)
    save_doc["armed_state"] = _state["armed_state"]
    _atomic_write_json(ROOT / f"{day}.json", save_doc)

    pub_ok = await _publish_ords(client, cfg, ords_token, payload)

    return {
        "day": day, "cut": cut_hm, "bar": bar_hm,
        "armed": len(_state["armed"]), "signals": len(_state["signals"]),
        "pub": pub_ok,
    }


def _load_pallas_snap(fp: Path) -> tuple[dict[str, tuple[str, dict[tuple[float, str], tuple[float, float]]]], dict[str, Any]]:
    doc = json.loads(fp.read_text(encoding="utf-8"))
    top_exp = str(doc.get("expiry") or "")[:10]
    p_candles = doc.get("candles") if isinstance(doc.get("candles"), dict) else {}
    out: dict[str, tuple[str, dict[tuple[float, str], tuple[float, float]]]] = {}
    quotes = doc.get("quotes")
    if isinstance(quotes, dict) and quotes:
        for sym, rows in quotes.items():
            if not isinstance(rows, list):
                continue
            by_exp: dict[str, dict[tuple[float, str], tuple[float, float]]] = {}
            for r in rows:
                if not isinstance(r, dict):
                    continue
                try:
                    k = float(r.get("strike") or 0)
                    leg = str(r.get("leg") or "").strip().upper()
                    oi = float(r.get("oi") or 0)
                    vol = float(r.get("volume") or r.get("vol") or 0)
                    exp = str(r.get("expiry") or top_exp or "")[:10]
                except (TypeError, ValueError):
                    continue
                if k > 0 and leg in ("CE", "PE") and oi >= 0:
                    by_exp.setdefault(exp, {})[(k, leg)] = (oi, max(0.0, vol))
            if by_exp:
                fexp = min(by_exp)
                out[str(sym).upper()] = (fexp, by_exp[fexp])
        if out:
            return out, p_candles

    chains = doc.get("chains")
    if isinstance(chains, dict) and chains:
        for sym, rows in chains.items():
            if not isinstance(rows, list):
                continue
            smap: dict[tuple[float, str], tuple[float, float]] = {}
            for r in rows:
                if isinstance(r, (list, tuple)) and len(r) >= 4:
                    try:
                        k = float(r[0] or 0)
                        leg = str(r[1] or "").strip().upper()
                        oi = float(r[3] or 0)
                        vol = float(r[5] if len(r) > 5 else (r[4] if len(r) > 4 else 0)) or 0.0
                    except (TypeError, ValueError):
                        continue
                    if k > 0 and leg in ("CE", "PE") and oi >= 0:
                        smap[(k, leg)] = (oi, max(0.0, vol))
            if smap:
                out[str(sym).upper()] = (top_exp, smap)
    return out, p_candles


async def _run_backfill(days_filter: list[str] | None, publish_ords: bool) -> None:
    p_days = sorted({fp.name[:8] for fp in PALLAS_DIR.glob("2026*.json")})
    pb_days = {fp.name[3:13] for fp in PB_DIR.glob("v2_*.json")}
    eval_days = [
        (f"{y[:4]}-{y[4:6]}-{y[6:8]}", y)
        for y in p_days
        if f"{y[:4]}-{y[4:6]}-{y[6:8]}" in pb_days and (PALLAS_DIR / f"{y}-0915.json").exists()
    ]
    if days_filter:
        wanted = set(days_filter)
        eval_days = [(d, y) for d, y in eval_days if d in wanted]

    client = cfg = ords_token_fn = None
    if publish_ords:
        import httpx
        import ocelot
        cfg = ocelot.ords_cfg()
        ords_token_fn = ocelot.ords_token
        client = httpx.AsyncClient()

    try:
        for day, ymd in eval_days:
            _state.clear()
            _state.update(_fresh_state(day))
            _seed_prior_context(day, PB_DIR)
            raw_t = json.loads((PB_DIR / f"v2_{day}.json").read_text(encoding="utf-8")).get("bars") or {}
            full_day_bars = {str(s).upper(): _parse_pb_bars(v) for s, v in raw_t.items()}

            snaps_hm: dict[str, dict[str, tuple[str, dict[tuple[float, str], tuple[float, float]]]]] = {}
            for fp in sorted(PALLAS_DIR.glob(f"{ymd}-*.json")):
                hhmm = fp.stem.split("-")[1]
                cut_or_bar_hm = f"{hhmm[:2]}:{hhmm[2:]}"
                if "09:15" <= cut_or_bar_hm <= "15:30":
                    cmap, p_candles = _load_pallas_snap(fp)
                    snaps_hm[cut_or_bar_hm] = cmap
                    # Also merge any completed 5m bars from Pallas snapshot (fills 14:50..15:25 EOD bars)
                    bar_default = _prev_hm(cut_or_bar_hm, 5)
                    for sym_r, c_raw in p_candles.items():
                        sym_u = str(sym_r).strip().upper()
                        for hm_c, bt_c in _parse_pb_bars(c_raw, default_hm=bar_default).items():
                            if "09:15" <= hm_c <= "15:25":
                                full_day_bars.setdefault(sym_u, {}).setdefault(hm_c, bt_c)

            all_hms = sorted({hm for bm in full_day_bars.values() for hm in bm.keys() if "09:15" <= hm <= "15:25"})
            for hm in all_hms:
                for sym, bm in full_day_bars.items():
                    if hm in bm:
                        _state["bars"].setdefault(sym, {})[hm] = bm[hm]
                evaluate_cut_bars(day, hm, _state["bars"], snaps_hm.get(hm) or {})

            if _state["oi_0915"]:
                _atomic_write_json(ROOT / f"oi0915_{day}.json", _serialize_oi_0915(_state["oi_0915"]))

            cut_hm = _next_hm(all_hms[-1], 5) if all_hms else "15:25"
            payload = _build_payload(day, min(cut_hm, "15:25"))
            save_doc = dict(payload)
            save_doc["armed_state"] = _state["armed_state"]
            _atomic_write_json(ROOT / f"{day}.json", save_doc)
            ok = False
            if publish_ords:
                ok = await _publish_ords(client, cfg, ords_token_fn, payload)
            print(json.dumps({
                "day": day,
                "ords_published": ok,
                "summary": payload["summary"],
                "armed": payload["armed"],
                "signals": payload["signals"],
            }, indent=2))
    finally:
        if client is not None:
            await client.aclose()


def main() -> None:
    ap = argparse.ArgumentParser(description="Neo Carbon Live & Backfill CLI")
    ap.add_argument("--backfill", action="store_true", help="Replay session(s) from pallas/input + rusty_pullback_data")
    ap.add_argument("--days", nargs="*", help="Optional YYYY-MM-DD day(s) to backfill")
    ap.add_argument("--publish-ords", action="store_true", help="Publish backfilled payload to Oracle ORDS")
    args = ap.parse_args()
    if args.backfill:
        asyncio.run(_run_backfill(args.days, args.publish_ords))
        return
    ap.print_help()


if __name__ == "__main__":
    main()
