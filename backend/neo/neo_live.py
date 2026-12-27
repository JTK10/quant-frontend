"""Neo live scanner engine — Neo-Carbon V2 Dynamic (72-Session Battle-Tested Asymmetric Engine).

Runs fail-open inside ocelot.py on every 5m cut using in-memory `candles` and `chain_rows`:
  - Preloads prior-day PDH/PDL, 20-day Average Daily Range (ADR%), Slot-RF medians, and 20d same-slot RVOL once per session.
  - Anchors fixed-strike front-expiry OI at 09:15 (persisted to disk for mid-day restart resilience) and tracks 5m option volume deltas.
  - Computes strictly causal session VWAP, EMA(9), Wilder ATR(14) (`ema_atr <= 1.25` Inside-Shadow gate), 3-bar run (`run3 <= 2.0%`),
    Slot-RF Top 25, and live F&O directional market breadth (`% stocks > 09:15 open` / `< 09:15 open`).
  - Asymmetric BULL vs BEAR execution:
      * BULL (09:30–14:30, skip 10:35–11:00): First PDH volume breakout (`RVOL >= 2.0`, `Turn >= 3Cr`, `0.30 <= BarRet <= 1.50%`),
        `Slot-RF <= 25`, `run3 <= 2.0%`, Inside Shadow (`ema_atr <= 1.25`), Breadth-Adaptive ADR Cap (`pd_dist <= 1.0 * ADR20` when
        bullish breadth `< 50%`), Multi-Strike Call Unwind (`>= 2` CE strikes in ±3% `<= -10%` vs 09:15) + PE Hold (`±3% PE sum >= 0%`),
        and [Morning `<= 10:30` w/ Breadth `>= 35%` OR Post-11:00 `>= 11:05` w/ Call Vol/OI `>= 6%` & Breadth `>= 55%`].
      * BEAR (lock 09:25+, emit 09:40–11:30, RVOL-Free Fresh Inside-Shadow B7+): First fresh PDL close break (`c < pdl`, `c < vwap`, `c < o`,
        `0.25 <= BarRet <= 1.50%`, `Body >= 0.60`, `Turn >= 1.5Cr`, NO `RVOL >= 2.0` gate), `Slot-RF <= 25`, `run3 <= 2.0%`,
        Inside Shadow (`ema_atr <= 1.25`), Bearish Breadth `55% <= brd <= 95%`, and Unified BEAR OI Flip (`±3%` challenged Basket
        `PE <= -5% & CE >= +10%` OR `±2%` Single-Strike `PE <= -15% & CE >= +15%`). Early 09:25–09:35 panic dumps lock out without emitting.
  - Updates post-entry MFE/MAE on subsequent cuts and publishes to ORDS `neo_signals`.
  - Zero live DuckDB access.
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
ENGINE_VERSION = "neo-carbon-v2-dynamic"

OCELOT_DIR = Path(os.environ.get("OCELOT_DIR", "/home/ubuntu/ocelot"))
PB_DIR = OCELOT_DIR / "rusty_pullback_data"
PALLAS_DIR = Path(os.environ.get("PALLAS_DIR", "/home/ubuntu/pallas/input"))
ROOT = OCELOT_DIR / "neo_data"

# --- Neo-Carbon V2 Dynamic Constants ---
BULL_START = "09:30"
BULL_MORN_END = "10:30"
BULL_AFT_START = "11:05"
BULL_END = "14:30"

BEAR_START = "09:25"
BEAR_EMIT_START = "09:40"
BEAR_END = "11:30"

BULL_MIN_RVOL = 2.0
BULL_MIN_BODY = 0.60
BULL_MIN_TURN_CR = 3.0
BULL_MIN_BAR_RET = 0.30
MAX_BAR_RET = 1.50

BEAR_MIN_BAR_RET = 0.25
BEAR_MIN_BODY = 0.60
BEAR_MIN_TURN_CR = 1.5

MAX_SRF_RANK = 25
MAX_RUN3_PCT = 2.0
MAX_EMA_ATR = 1.25
MIN_BASE_OI = 5000

BULL_DEF_STRIKE_DROP = -10.0
BULL_MIN_DEF_STRIKES = 2
BULL_MIN_BRD_MORN = 35.0
BULL_MIN_BRD_AFT = 55.0
BULL_DYN_ADR_BRD_CUTOFF = 50.0
BULL_MAX_PD_ADR_WEAK_TAPE = 1.00
BULL_MIN_SWEEP_VOL_OI_PCT = 6.0

BEAR_MIN_BREADTH = 55.0
BEAR_MAX_BREADTH = 95.0
BEAR_BASKET_PE_MAX = -5.0
BEAR_BASKET_CE_MIN = 10.0
BEAR_SS_PE_MAX = -15.0
BEAR_SS_CE_MIN = 15.0

BarTuple = tuple[float, float, float, float, float]
# ChainMap: sym -> (front_exp, {(strike, leg): (oi, cum_vol)})
ChainMap = dict[str, tuple[str, dict[tuple[float, str], tuple[float, float]]]]

_state: dict[str, Any] = {
    "day": None,
    "pdhl": {},             # sym -> (pdh, pdl)
    "adr20": {},            # sym -> 20-day mean daily range %
    "slot_disps": {},       # sym -> {hm: median_disp}
    "slot_vols": {},        # sym -> {hm: mean_vol}
    "rvol_hist": {},        # sym -> {day: {hm: vol}}
    "live_bars": {},        # sym -> {hm: (o, h, l, c, v)}
    "o15": {},              # sym -> 09:15 open (persisted for breadth on mid-day restart)
    "o20": {},              # sym -> 09:20 open (persisted for Slot-RF on mid-day restart)
    "oi_0915": {},          # sym -> (exp, {(k, leg): oi})
    "prev_chain_vol": {},   # sym -> {(k, leg): prev_cum_vol}
    "last_chain_hm": "",
    "checked_keys": set(),  # (sym, side) first-qualifying-break lockout
    "signal_keys": set(),   # (sym, side) emitted signals
    "signals": [],
}


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _atomic_write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def _prev_hm(hm: str, step_min: int = 5) -> str:
    m = int(hm[:2]) * 60 + int(hm[3:5]) - step_min
    return f"{m // 60:02d}:{m % 60:02d}"


def parse_bars(raw_b: Any) -> dict[str, BarTuple]:
    out: dict[str, BarTuple] = {}
    if not isinstance(raw_b, dict):
        return out
    for hm_k, vals in raw_b.items():
        if isinstance(vals, (list, tuple)) and len(vals) >= 4:
            off = 1 if isinstance(vals[0], str) else 0
            if len(vals) < off + 4:
                continue
            o, h, l, c = vals[off], vals[off + 1], vals[off + 2], vals[off + 3]
            v = vals[off + 4] if len(vals) > off + 4 else 0.0
            if all(_finite(x) and float(x) > 0 for x in (o, h, l, c)):
                vf = float(v) if (_finite(v) and float(v) >= 0) else 0.0
                hm = str(hm_k)[:5]
                if "09:15" <= hm <= "15:25":
                    out[hm] = (float(o), float(h), float(l), float(c), vf)
    return out


def extract_front_chain_map(chain_rows: list | None) -> ChainMap:
    """Filter ocelot chain_rows strictly to front expiry per symbol: sym -> (front_exp, {(k, leg): (oi, vol)})."""
    if not chain_rows:
        return {}
    by_sym_exp: dict[str, dict[str, dict[tuple[float, str], tuple[float, float]]]] = {}
    for r in chain_rows:
        try:
            sym = str(r[1]).strip().upper()
            exp = str(r[2])[:10]
            strike = float(r[3])
            leg = str(r[4]).strip().upper()
            oi = float(r[8] or 0.0)
            vol = float(r[10] or 0.0) if len(r) > 10 and r[10] is not None else 0.0
        except (IndexError, TypeError, ValueError):
            continue
        if not sym or leg not in ("CE", "PE") or not math.isfinite(strike) or not math.isfinite(oi) or oi < 0:
            continue
        vf = vol if (math.isfinite(vol) and vol >= 0) else 0.0
        by_sym_exp.setdefault(sym, {}).setdefault(exp, {})[(strike, leg)] = (oi, vf)
    out: ChainMap = {}
    for sym, emap in by_sym_exp.items():
        fexp = min(emap)
        out[sym] = (fexp, emap[fexp])
    return out


def _chain_to_oi_only(cmap: ChainMap) -> dict[str, tuple[str, dict[tuple[float, str], float]]]:
    return {sym: (exp, {kl: ov[0] for kl, ov in smap.items()}) for sym, (exp, smap) in cmap.items()}


def _serialize_oi_0915(oi_map: dict[str, tuple[str, dict[tuple[float, str], float]]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for sym, (exp, smap) in oi_map.items():
        out[sym] = {"exp": exp, "s": [[k, leg, oi] for (k, leg), oi in smap.items()]}
    return out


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


def _load_pallas_snap(fp: Path) -> ChainMap:
    raw = json.loads(fp.read_text(encoding="utf-8")).get("quotes") or {}
    out: ChainMap = {}
    for sym, rows in raw.items():
        if not isinstance(rows, list):
            continue
        by_exp: dict[str, dict[tuple[float, str], tuple[float, float]]] = {}
        for r in rows:
            if not isinstance(r, dict):
                continue
            k = float(r.get("strike") or 0)
            leg = str(r.get("leg") or "").upper()
            oi = float(r.get("oi") or 0)
            vol = float(r.get("volume") or 0)
            exp = str(r.get("expiry") or "")[:10]
            if k > 0 and leg in ("CE", "PE") and oi >= 0:
                by_exp.setdefault(exp, {})[(k, leg)] = (oi, max(0.0, vol))
        if by_exp:
            fexp = min(by_exp)
            out[str(sym).upper()] = (fexp, by_exp[fexp])
    return out


def _warm_prior_state(day: str, pb_dir: Path = PB_DIR) -> None:
    """Load prior-day PDH/PDL, 20d ADR%, Slot-RF medians, fallback slot volumes, and 20d RVOL history once per day."""
    if _state["day"] == day:
        return

    skip_days = {"2026-10-02", "2026-11-08"}
    files = sorted(pb_dir.glob("v2_*.json")) if pb_dir.exists() else []
    prior_files: list[Path] = []
    for fp in files:
        d = fp.name[3:13]
        if len(d) == 10 and d[4] == "-" and d[7] == "-" and d < day and d not in skip_days:
            prior_files.append(fp)
    prior_files = prior_files[-20:]

    pdhl: dict[str, tuple[float, float]] = {}
    rng_lists: dict[str, list[float]] = defaultdict(list)
    disp_lists: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    vol_lists: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))

    prev_day = prior_files[-1].name[3:13] if prior_files else ""
    for fp in prior_files:
        fp_day = fp.name[3:13]
        try:
            raw = json.loads(fp.read_text(encoding="utf-8")).get("bars") or {}
        except Exception:
            continue
        for sym_r, raw_b in raw.items():
            sym = str(sym_r).upper()
            bmap = parse_bars(raw_b)
            if not bmap:
                continue
            if len(bmap) >= 10:
                dh = max(b[1] for b in bmap.values())
                dl = min(b[2] for b in bmap.values())
                first_hm = min(bmap)
                o_first = bmap[first_hm][0]
                if dh > dl and o_first > 0:
                    rng_lists[sym].append((dh - dl) / o_first * 100.0)
                if fp_day == prev_day:
                    pdhl[sym] = (dh, dl)
            o20 = bmap["09:20"][0] if "09:20" in bmap else 0.0
            for hm, b in bmap.items():
                if o20 > 0 and hm >= "09:25":
                    disp_lists[sym][hm].append(abs(b[3] - o20))
                if b[4] > 0:
                    vol_lists[sym][hm].append(b[4])

    # Overlay full-session PDH/PDL (including 14:50-15:25) from rusty_rfac_data if available
    if prev_day:
        rfac_prev = OCELOT_DIR / "rusty_rfac_data" / f"{prev_day}.json"
        if rfac_prev.exists():
            try:
                rfac_doc = json.loads(rfac_prev.read_text(encoding="utf-8"))
                sym_map = rfac_doc.get("symbols") or rfac_doc.get("bars") or rfac_doc
                if isinstance(sym_map, dict):
                    for sym_r, rec in sym_map.items():
                        sym = str(sym_r).upper()
                        if not isinstance(rec, dict):
                            continue
                        dh = rec.get("high") or rec.get("day_high") or rec.get("pdh")
                        dl = rec.get("low") or rec.get("day_low") or rec.get("pdl")
                        if _finite(dh) and _finite(dl) and float(dh) > 0 and float(dl) > 0:
                            if sym in pdhl:
                                pdhl[sym] = (max(pdhl[sym][0], float(dh)), min(pdhl[sym][1], float(dl)))
                            else:
                                pdhl[sym] = (float(dh), float(dl))
            except Exception:
                pass

    adr20 = {sym: (sum(vals) / len(vals)) for sym, vals in rng_lists.items() if vals}
    slot_disps = {
        sym: {hm: statistics.median(vals) for hm, vals in hmap.items() if vals}
        for sym, hmap in disp_lists.items()
    }
    slot_vols = {
        sym: {hm: (sum(vals) / len(vals)) for hm, vals in hmap.items() if vals}
        for sym, hmap in vol_lists.items()
    }

    rvol_hist: dict[str, dict[str, dict[str, float]]] = {}
    try:
        import rusty_rvol
        rvol_s = rusty_rvol._store if hasattr(rusty_rvol, "_store") and rusty_rvol._store else rusty_rvol.Store()
        if getattr(rvol_s, "day", None) != day:
            rvol_s.start(day)
        rvol_hist = dict(getattr(rvol_s, "history", {}) or {})
    except Exception:
        rvol_hist = {}

    # Restore persisted 09:15 OI baseline (or Pallas 0915 fallback) if restarting mid-day
    oi_0915: dict[str, tuple[str, dict[tuple[float, str], float]]] = {}
    oi_fp = ROOT / f"oi0915_{day}.json"
    if oi_fp.exists():
        try:
            oi_0915 = _deserialize_oi_0915(json.loads(oi_fp.read_text(encoding="utf-8")))
        except Exception:
            oi_0915 = {}
    if not oi_0915:
        pallas_0915 = PALLAS_DIR / f"{day.replace('-', '')}-0915.json"
        if pallas_0915.exists():
            try:
                oi_0915 = _chain_to_oi_only(_load_pallas_snap(pallas_0915))
            except Exception:
                oi_0915 = {}

    signals: list[dict[str, Any]] = []
    signal_keys: set[tuple[str, str]] = set()
    checked_keys: set[tuple[str, str]] = set()
    o15_map: dict[str, float] = {}
    o20_map: dict[str, float] = {}
    day_fp = ROOT / f"{day}.json"
    if day_fp.exists():
        try:
            saved = json.loads(day_fp.read_text(encoding="utf-8"))
            signals = list(saved.get("signals") or [])
            for s in signals:
                k = (str(s.get("sym") or "").upper(), str(s.get("side") or "").upper())
                signal_keys.add(k)
                checked_keys.add(k)
            for item in saved.get("checked_keys") or []:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    checked_keys.add((str(item[0]).upper(), str(item[1]).upper()))
            for sym_k, o_val in (saved.get("o15") or {}).items():
                if _finite(o_val) and float(o_val) > 0:
                    o15_map[str(sym_k).upper()] = float(o_val)
            for sym_k, o_val in (saved.get("o20") or {}).items():
                if _finite(o_val) and float(o_val) > 0:
                    o20_map[str(sym_k).upper()] = float(o_val)
        except Exception:
            pass

    # Seed today's live_bars from v2_{day}.json if restarting mid-day
    live_bars: dict[str, dict[str, BarTuple]] = {}
    today_pb = pb_dir / f"v2_{day}.json"
    if today_pb.exists():
        try:
            raw_t = json.loads(today_pb.read_text(encoding="utf-8")).get("bars") or {}
            for sym_r, raw_b in raw_t.items():
                parsed = parse_bars(raw_b)
                if parsed:
                    su = str(sym_r).upper()
                    live_bars[su] = parsed
                    if "09:15" in parsed and su not in o15_map:
                        o15_map[su] = parsed["09:15"][0]
                    if "09:20" in parsed and su not in o20_map:
                        o20_map[su] = parsed["09:20"][0]
        except Exception:
            pass

    _state.update({
        "day": day,
        "pdhl": pdhl,
        "adr20": adr20,
        "slot_disps": slot_disps,
        "slot_vols": slot_vols,
        "rvol_hist": rvol_hist,
        "live_bars": live_bars,
        "o15": o15_map,
        "o20": o20_map,
        "oi_0915": oi_0915,
        "prev_chain_vol": {},
        "last_chain_hm": "",
        "checked_keys": checked_keys,
        "signal_keys": signal_keys,
        "signals": signals,
    })


def _slot_rvol(sym: str, hm: str, vol: float) -> float:
    if not _finite(vol) or vol <= 0:
        return 0.0
    h_sym = (_state.get("rvol_hist") or {}).get(sym) or {}
    if isinstance(h_sym, dict) and h_sym:
        samples: list[float] = []
        for v_day in h_sym.values():
            if isinstance(v_day, dict):
                sv = v_day.get(hm)
                if _finite(sv) and float(sv) > 0:
                    samples.append(float(sv))
        if samples:
            return vol / (sum(samples) / len(samples))
        h_slot = h_sym.get(hm)
        if isinstance(h_slot, dict) and h_slot:
            vals = [float(x) for x in h_slot.values() if _finite(x) and float(x) > 0]
            if vals:
                return vol / (sum(vals) / len(vals))
        elif _finite(h_slot) and float(h_slot) > 0:
            return vol / float(h_slot)
    avg_fb = ((_state.get("slot_vols") or {}).get(sym) or {}).get(hm, 0.0)
    return (vol / avg_fb) if avg_fb > 0 else 0.0


def _compute_symbol_technicals(bmap: dict[str, BarTuple], bar_hm: str, o15_fallback: float) -> tuple[float, float, float, float, float]:
    """Compute strictly causal session (vwap, ema9, atr14, o_3b, c_prev3) across completed bars <= bar_hm."""
    ordered = [(hm, b) for hm, b in sorted(bmap.items()) if hm <= bar_hm]
    cum_pv = cum_v = 0.0
    ema9: float | None = None
    atr14: float | None = None
    prev_c: float | None = None
    for _, (_, h, l, c, v) in ordered:
        tp = (h + l + c) / 3.0
        cum_pv += tp * v
        cum_v += v
        ema9 = c if ema9 is None else (c * 0.2 + ema9 * 0.8)
        tr = (h - l) if prev_c is None else max(h - l, abs(h - prev_c), abs(l - prev_c))
        atr14 = tr if atr14 is None else ((atr14 * 13.0 + tr) / 14.0)
        prev_c = c
    last_c = ordered[-1][1][3]
    vwap = (cum_pv / cum_v) if cum_v > 0 else last_c
    o_3b = ordered[-3][1][0] if len(ordered) >= 3 else ordered[0][1][0]
    if len(ordered) >= 4:
        c_prev3 = ordered[-4][1][3]
    elif o15_fallback > 0:
        c_prev3 = o15_fallback
    else:
        c_prev3 = ordered[0][1][0]
    return vwap, (ema9 if ema9 is not None else last_c), max(atr14 or 0.0, 1e-6), o_3b, c_prev3


def _normalize_chain_entry(val: Any) -> tuple[float, float]:
    if isinstance(val, (tuple, list)) and len(val) >= 2:
        return float(val[0]), float(val[1])
    return float(val), 0.0


def evaluate_cut_bars(
    day: str,
    bar_hm: str,
    live_bars: dict[str, dict[str, BarTuple]],
    live_chain: dict[str, tuple[str, dict[tuple[float, str], Any]]],
) -> list[dict[str, Any]]:
    """Pure synchronous evaluation of one confirmed 5m bar_hm under Neo-Carbon V2 Dynamic."""
    # 1. Update MFE/MAE on already-emitted signals strictly from bars > signal.hm
    for sig in _state["signals"]:
        sym = sig["sym"]
        b = (live_bars.get(sym) or {}).get(bar_hm)
        if not b or bar_hm <= sig["hm"]:
            continue
        _, h, l, c, _ = b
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

    # Seed prev_chain_vol from prior Pallas snapshot if restarting mid-day
    prev_vol_map: dict[str, dict[tuple[float, str], float]] = _state.get("prev_chain_vol") or {}
    if not prev_vol_map and bar_hm >= "09:20":
        p_prev = PALLAS_DIR / f"{day.replace('-', '')}-{_prev_hm(bar_hm, 5).replace(':', '')}.json"
        if p_prev.exists():
            try:
                psnap = _load_pallas_snap(p_prev)
                prev_vol_map = {s: {kl: ov[1] for kl, ov in sm.items()} for s, (_, sm) in psnap.items()}
            except Exception:
                prev_vol_map = {}

    in_window = BEAR_START <= bar_hm <= BULL_END
    new_sigs: list[dict[str, Any]] = []

    if in_window:
        # 2. Cross-sectional Slot-RF rank & F&O Directional Market Breadth at bar_hm
        srf_scores: list[tuple[float, str]] = []
        mv15_list: list[float] = []
        o15_cache = _state.get("o15") or {}
        o20_cache = _state.get("o20") or {}

        for sym, bmap in live_bars.items():
            if bar_hm not in bmap:
                continue
            c = bmap[bar_hm][3]
            o15 = bmap["09:15"][0] if "09:15" in bmap else float(o15_cache.get(sym, 0.0))
            if o15 > 0:
                mv15_list.append((c - o15) / o15 * 100.0)
            o20 = bmap["09:20"][0] if "09:20" in bmap else float(o20_cache.get(sym, 0.0))
            if o20 <= 0:
                continue
            med = ((_state.get("slot_disps") or {}).get(sym) or {}).get(bar_hm, 0.0)
            srf = (abs(c - o20) / med) if med > 1e-6 else 0.0
            srf_scores.append((srf, sym))

        srf_scores.sort(key=lambda x: -x[0])
        srf_rank = {sym: idx + 1 for idx, (_, sym) in enumerate(srf_scores)}
        srf_val = {sym: val for val, sym in srf_scores}

        if mv15_list:
            bull_brd = sum(1 for x in mv15_list if x > 0) / len(mv15_list) * 100.0
            bear_brd = sum(1 for x in mv15_list if x < 0) / len(mv15_list) * 100.0
        else:
            bull_brd = bear_brd = 50.0

        pdhl = _state["pdhl"]
        adr20_map = _state.get("adr20") or {}
        oi_0915 = _state["oi_0915"]

        for sym, bmap in sorted(live_bars.items()):
            if bar_hm not in bmap or sym not in pdhl or sym not in oi_0915 or sym not in live_chain:
                continue
            o, h, l, c, v = bmap[bar_hm]
            rng = h - l
            if rng <= 0 or o <= 0 or c <= 0:
                continue

            exp0, smap0 = oi_0915[sym]
            exp_n, raw_smap_n = live_chain[sym]
            if exp0 and exp_n and exp0 != exp_n:
                continue

            smap_n = {kl: _normalize_chain_entry(val) for kl, val in raw_smap_n.items()}
            o15 = bmap["09:15"][0] if "09:15" in bmap else float(o15_cache.get(sym, 0.0))
            vwap, ema9_v, atr14_v, o_3b, c_prev3 = _compute_symbol_technicals(bmap, bar_hm, o15)
            pdh, pdl = pdhl[sym]
            adr = float(adr20_map.get(sym) or 2.5)
            rk = srf_rank.get(sym, 999)
            rv = _slot_rvol(sym, bar_hm, v)
            turn_cr = c * v / 1e7
            body = abs(c - o) / rng
            bar_ret = abs(c - o) / o * 100.0

            # Pre-extract ±3% and ±2% strike subsets vs 09:15 anchor (oi_0915 >= MIN_BASE_OI)
            ce0 = {k: oi for (k, leg), oi in smap0.items() if leg == "CE" and oi >= MIN_BASE_OI}
            pe0 = {k: oi for (k, leg), oi in smap0.items() if leg == "PE" and oi >= MIN_BASE_OI}
            ce_n = {k: ov[0] for (k, leg), ov in smap_n.items() if leg == "CE"}
            pe_n = {k: ov[0] for (k, leg), ov in smap_n.items() if leg == "PE"}

            bull_b3_ce = [k for k in ce0 if k in ce_n and 0.97 * c <= k <= 1.005 * c]
            bull_b3_pe = [k for k in pe0 if k in pe_n and 0.97 * c <= k <= 1.005 * c]
            bear_b3_pe = [k for k in pe0 if k in pe_n and 0.995 * c <= k <= 1.03 * c]
            bear_b3_ce = [k for k in ce0 if k in ce_n and 0.995 * c <= k <= 1.03 * c]

            # -----------------------------------------------------------------
            # PATH A: BULL — Neo-Carbon V2 Dynamic (B-1)
            # -----------------------------------------------------------------
            if BULL_START <= bar_hm <= BULL_END and c > o and c > pdh:
                key_b = (sym, "BULL")
                if key_b not in _state["checked_keys"] and key_b not in _state["signal_keys"]:
                    # Neo BULL base cash lockout trigger (1:1 with research is_neo_first)
                    if (
                        rv >= BULL_MIN_RVOL
                        and body >= BULL_MIN_BODY
                        and turn_cr >= BULL_MIN_TURN_CR
                        and BULL_MIN_BAR_RET <= bar_ret <= MAX_BAR_RET
                        and bull_b3_ce
                    ):
                        _state["checked_keys"].add(key_b)
                        ema_atr = (c - ema9_v) / atr14_v
                        run3 = (c - o_3b) / o_3b * 100.0 if o_3b > 0 else 0.0
                        pd_dist = (c - pdh) / pdh * 100.0 if pdh > 0 else 0.0
                        pd_adr = pd_dist / max(adr, 0.5)

                        # Dynamic Breadth-Adaptive ADR Cap (B-1)
                        adr_ok = (pd_adr <= BULL_MAX_PD_ADR_WEAK_TAPE) if (bull_brd < BULL_DYN_ADR_BRD_CUTOFF) else True

                        def_chgs_b3 = [(ce_n[k] - ce0[k]) / ce0[k] * 100.0 for k in bull_b3_ce]
                        def_n10 = sum(1 for x in def_chgs_b3 if x <= BULL_DEF_STRIKE_DROP)
                        pe0_sum = sum(pe0[k] for k in bull_b3_pe)
                        atk_sum_pct = ((sum(pe_n[k] for k in bull_b3_pe) - pe0_sum) / pe0_sum * 100.0) if pe0_sum > 0 else -999.0

                        # 5m Call buying sweep intensity (5m CE vol in ±3% / 09:15 CE OI in ±3%)
                        pvol_sym = prev_vol_map.get(sym) or {}
                        ce_5m_vol = 0.0
                        ce_b3_oi0 = 0.0
                        for (k, leg), ( _, v_now) in smap_n.items():
                            if leg == "CE" and 0.97 * c <= k <= 1.03 * c:
                                v_prev = float(pvol_sym.get((k, "CE"), 0.0))
                                ce_5m_vol += max(0.0, v_now - v_prev)
                        for (k, leg), oi_v in smap0.items():
                            if leg == "CE" and 0.97 * c <= k <= 1.03 * c and oi_v > 0:
                                ce_b3_oi0 += oi_v
                        vol_oi_pct = (ce_5m_vol / ce_b3_oi0 * 100.0) if ce_b3_oi0 > 0 else 0.0

                        time_flow_ok = (
                            (bar_hm <= BULL_MORN_END and bull_brd >= BULL_MIN_BRD_MORN)
                            or (bar_hm >= BULL_AFT_START and bull_brd >= BULL_MIN_BRD_AFT and vol_oi_pct >= BULL_MIN_SWEEP_VOL_OI_PCT)
                        )

                        if (
                            c > vwap
                            and rk <= MAX_SRF_RANK
                            and run3 <= MAX_RUN3_PCT
                            and ema_atr <= MAX_EMA_ATR
                            and adr_ok
                            and def_n10 >= BULL_MIN_DEF_STRIKES
                            and atk_sum_pct >= 0.0
                            and time_flow_ok
                        ):
                            _state["signal_keys"].add(key_b)
                            sig = {
                                "id": f"neo:{day}:{sym}:BULL",
                                "date": day,
                                "hm": bar_hm,
                                "sym": sym,
                                "side": "BULL",
                                "entry": round(c, 2),
                                "last_px": round(c, 2),
                                "ret_pct": 0.0,
                                "rvol": round(rv, 1),
                                "slot_rf": round(srf_val.get(sym, 0.0), 2),
                                "slot_rf_rank": int(rk),
                                "turn_cr": round(turn_cr, 1),
                                "ema_atr": round(ema_atr, 2),
                                "breadth_pct": round(bull_brd, 1),
                                "pd_adr": round(pd_adr, 2),
                                "opt_vol_oi_pct": round(vol_oi_pct, 1),
                                "def_n10": int(def_n10),
                                "atk_sum_pct": round(atk_sum_pct, 1),
                                "mfe": 0.0,
                                "mae": 0.0,
                            }
                            _state["signals"].append(sig)
                            new_sigs.append(sig)

            # -----------------------------------------------------------------
            # PATH B: BEAR — RVOL-Free Fresh Inside-Shadow (B7 <= 11:30)
            # -----------------------------------------------------------------
            if BEAR_START <= bar_hm <= BEAR_END and c < o and c < pdl and c < vwap:
                key_s = (sym, "BEAR")
                if key_s not in _state["checked_keys"] and key_s not in _state["signal_keys"]:
                    run3_s = (c_prev3 - c) / c_prev3 * 100.0 if c_prev3 > 0 else 0.0
                    ema_atr = abs(c - ema9_v) / atr14_v
                    if (
                        BEAR_MIN_BAR_RET <= bar_ret <= MAX_BAR_RET
                        and body >= BEAR_MIN_BODY
                        and turn_cr >= BEAR_MIN_TURN_CR
                        and rk <= MAX_SRF_RANK
                        and run3_s <= MAX_RUN3_PCT
                        and ema_atr <= MAX_EMA_ATR
                        and bear_b3_pe
                    ):
                        # Lock first fresh Inside-Shadow breakdown (anti-chase)
                        _state["checked_keys"].add(key_s)

                        pe0_sum = sum(pe0[k] for k in bear_b3_pe)
                        ce0_sum = sum(ce0[k] for k in bear_b3_ce)
                        pe_sum_pct = ((sum(pe_n[k] for k in bear_b3_pe) - pe0_sum) / pe0_sum * 100.0) if pe0_sum > 0 else 999.0
                        ce_sum_pct = ((sum(ce_n[k] for k in bear_b3_ce) - ce0_sum) / ce0_sum * 100.0) if ce0_sum > 0 else -999.0
                        basket_ok = (pe_sum_pct <= BEAR_BASKET_PE_MAX) and (ce_sum_pct >= BEAR_BASKET_CE_MIN)

                        b2_pe = [(pe_n[k] - pe0[k]) / pe0[k] * 100.0 for k in bear_b3_pe if k <= 1.02 * c]
                        b2_ce = [(ce_n[k] - ce0[k]) / ce0[k] * 100.0 for k in bear_b3_ce if k <= 1.02 * c]
                        ss_ok = bool(b2_pe and b2_ce and min(b2_pe) <= BEAR_SS_PE_MAX and max(b2_ce) >= BEAR_SS_CE_MIN)

                        if (
                            bar_hm >= BEAR_EMIT_START
                            and BEAR_MIN_BREADTH <= bear_brd <= BEAR_MAX_BREADTH
                            and (basket_ok or ss_ok)
                        ):
                            pd_dist_s = (pdl - c) / pdl * 100.0 if pdl > 0 else 0.0
                            def_n10_s = sum(1 for k in bear_b3_pe if (pe_n[k] - pe0[k]) / pe0[k] * 100.0 <= -10.0)
                            pvol_sym_s = prev_vol_map.get(sym) or {}
                            pe_5m_vol = 0.0
                            pe_b3_oi0 = 0.0
                            for (k, leg), (_, v_now) in smap_n.items():
                                if leg == "PE" and 0.97 * c <= k <= 1.03 * c:
                                    v_prev = float(pvol_sym_s.get((k, "PE"), 0.0))
                                    pe_5m_vol += max(0.0, v_now - v_prev)
                            for (k, leg), oi_v in smap0.items():
                                if leg == "PE" and 0.97 * c <= k <= 1.03 * c and oi_v > 0:
                                    pe_b3_oi0 += oi_v
                            vol_oi_pct_s = (pe_5m_vol / pe_b3_oi0 * 100.0) if pe_b3_oi0 > 0 else 0.0
                            _state["signal_keys"].add(key_s)
                            sig = {
                                "id": f"neo:{day}:{sym}:BEAR",
                                "date": day,
                                "hm": bar_hm,
                                "sym": sym,
                                "side": "BEAR",
                                "entry": round(c, 2),
                                "last_px": round(c, 2),
                                "ret_pct": 0.0,
                                "rvol": round(rv, 1),
                                "slot_rf": round(srf_val.get(sym, 0.0), 2),
                                "slot_rf_rank": int(rk),
                                "turn_cr": round(turn_cr, 1),
                                "ema_atr": round(ema_atr, 2),
                                "breadth_pct": round(bear_brd, 1),
                                "pd_adr": round(pd_dist_s / max(adr, 0.5), 2),
                                "opt_vol_oi_pct": round(vol_oi_pct_s, 1),
                                "def_n10": int(def_n10_s),
                                "atk_sum_pct": round(ce_sum_pct, 1),
                                "mfe": 0.0,
                                "mae": 0.0,
                            }
                            _state["signals"].append(sig)
                            new_sigs.append(sig)

    # Advance prev_chain_vol snapshot for next 5m bar's volume delta
    if live_chain and bar_hm != _state.get("last_chain_hm"):
        _state["prev_chain_vol"] = {
            sym: {kl: _normalize_chain_entry(val)[1] for kl, val in smap.items()}
            for sym, (_, smap) in live_chain.items()
        }
        _state["last_chain_hm"] = bar_hm

    return new_sigs


def _build_payload(day: str, cut_hm: str, bar_hm: str) -> dict[str, Any]:
    sigs = list(_state["signals"])
    bulls = sum(1 for s in sigs if s["side"] == "BULL")
    bears = sum(1 for s in sigs if s["side"] == "BEAR")
    return {
        "source": "neo_signals",
        "cap": "NEO",
        "name": "NEO",
        "version": ENGINE_VERSION,
        "side": "BULL" if bulls > bears else ("BEAR" if bears > bulls else "NEUTRAL"),
        "date": day,
        "sig_date": day.replace("-", ""),
        "cut": cut_hm,
        "last_bar": bar_hm,
        "ts": round(time.time(), 2),
        "summary": {
            "total": len(sigs),
            "bulls": bulls,
            "bears": bears,
            "oi_syms": len(_state["oi_0915"]),
        },
        "signals": sigs,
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


async def on_cut(
    client: Any,
    cut_ts: datetime,
    doc: dict[str, Any],
    candles: dict[str, Any],
    cfg: dict[str, Any] | None,
    ords_token: Any,
    chain_rows: list | None = None,
) -> str:
    """Fail-open 5m confirmed hook called from ocelot.py inside publish_rusty()."""
    day = cut_ts.strftime("%Y-%m-%d")
    cut_hm = cut_ts.strftime("%H:%M")
    bar_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")

    if _state["day"] != day:
        await asyncio.to_thread(_warm_prior_state, day, PB_DIR)

    # Ingest completed live candles directly into memory (strictly <= bar_hm, no forming bars)
    if isinstance(candles, dict):
        lb = _state["live_bars"]
        o15_cache = _state["o15"]
        o20_cache = _state["o20"]
        for sym_r, cobj in candles.items():
            sym = str(sym_r).strip().upper()
            if not sym or not isinstance(cobj, dict):
                continue
            hm = str(cobj.get("time") or cobj.get("hm") or bar_hm).strip()[:5]
            if not ("09:15" <= hm <= bar_hm and hm <= "15:25"):
                continue
            o, h, l, c = cobj.get("open"), cobj.get("high"), cobj.get("low"), cobj.get("close")
            v = cobj.get("volume", 0.0)
            if all(_finite(x) and float(x) > 0 for x in (o, h, l, c)):
                vf = float(v) if (_finite(v) and float(v) >= 0) else 0.0
                lb.setdefault(sym, {})[hm] = (float(o), float(h), float(l), float(c), vf)
                if hm == "09:15":
                    o15_cache[sym] = float(o)
                elif hm == "09:20":
                    o20_cache[sym] = float(o)

    live_chain = extract_front_chain_map(chain_rows)

    # Anchor 09:15 fixed-strike OI baseline; backfill delayed symbols (<=09:30) and strikes (<=09:25)
    if live_chain and cut_hm <= "09:30":
        oi_dirty = False
        for sym, (fexp, smap) in live_chain.items():
            if sym not in _state["oi_0915"]:
                _state["oi_0915"][sym] = (fexp, {kl: ov[0] for kl, ov in smap.items()})
                oi_dirty = True
            elif cut_hm <= "09:25" and _state["oi_0915"][sym][0] == fexp:
                smap0 = _state["oi_0915"][sym][1]
                for k_leg, ov in smap.items():
                    if k_leg not in smap0:
                        smap0[k_leg] = ov[0]
                        oi_dirty = True
        if oi_dirty:
            _atomic_write(ROOT / f"oi0915_{day}.json", _serialize_oi_0915(_state["oi_0915"]))

    new_sigs = evaluate_cut_bars(day, bar_hm, _state["live_bars"], live_chain)
    payload = _build_payload(day, cut_hm, bar_hm)
    save_doc = dict(payload)
    save_doc["checked_keys"] = [list(k) for k in sorted(_state["checked_keys"])]
    save_doc["o15"] = dict(_state["o15"])
    save_doc["o20"] = dict(_state["o20"])
    _atomic_write(ROOT / f"{day}.json", save_doc)

    # Publish to ORDS on every live cut (09:20..15:25) so the UI live badge stays fresh
    pub = False
    if new_sigs or _state["signals"] or ("09:20" <= cut_hm <= "15:25"):
        pub = await _publish_ords(client, cfg, ords_token, payload)

    return f"cut={cut_hm} bar={bar_hm} new={len(new_sigs)} tot={len(_state['signals'])} oi={len(_state['oi_0915'])} ords={pub}"


async def _run_backfill(publish_ords: bool, export_seed: str | None) -> None:
    p_days = sorted({fp.name[:8] for fp in PALLAS_DIR.glob("2026*.json")})
    pb_days = {fp.name[3:13] for fp in PB_DIR.glob("v2_*.json")}
    eval_days = [
        (f"{y[:4]}-{y[4:6]}-{y[6:8]}", y)
        for y in p_days
        if f"{y[:4]}-{y[4:6]}-{y[6:8]}" in pb_days and (PALLAS_DIR / f"{y}-0915.json").exists()
    ]
    print(f"Backfilling Neo-Carbon V2 across {len(eval_days)} Pallas sessions: {[d for d, _ in eval_days]}")

    client = cfg = ords_token_fn = None
    if publish_ords:
        import httpx
        import ocelot
        cfg = ocelot.ords_cfg()
        ords_token_fn = ocelot.ords_token
        client = httpx.AsyncClient()

    seed: dict[str, Any] = {"days": [], "by_day": {}}
    try:
        for day, ymd in eval_days:
            _state["day"] = None
            _warm_prior_state(day, PB_DIR)
            _state["checked_keys"] = set()
            _state["signal_keys"] = set()
            _state["signals"] = []
            _state["prev_chain_vol"] = {}
            _state["last_chain_hm"] = ""
            snap0 = _load_pallas_snap(PALLAS_DIR / f"{ymd}-0915.json")
            _state["oi_0915"] = _chain_to_oi_only(snap0)
            raw_t = json.loads((PB_DIR / f"v2_{day}.json").read_text(encoding="utf-8")).get("bars") or {}
            full_day_bars = {str(s).upper(): parse_bars(v) for s, v in raw_t.items()}
            _state["live_bars"] = {}
            _state["o15"] = {s: bm["09:15"][0] for s, bm in full_day_bars.items() if "09:15" in bm}
            _state["o20"] = {s: bm["09:20"][0] for s, bm in full_day_bars.items() if "09:20" in bm}

            snaps_hm: dict[str, ChainMap] = {}
            for fp in sorted(PALLAS_DIR.glob(f"{ymd}-*.json")):
                hhmm = fp.stem.split("-")[1]
                hm = f"{hhmm[:2]}:{hhmm[2:]}"
                if "09:15" <= hm <= "15:25":
                    snaps_hm[hm] = _load_pallas_snap(fp)

            all_hms = sorted({hm for bm in full_day_bars.values() for hm in bm.keys()})
            for hm in all_hms:
                for sym, bm in full_day_bars.items():
                    if hm in bm:
                        _state["live_bars"].setdefault(sym, {})[hm] = bm[hm]
                evaluate_cut_bars(day, hm, _state["live_bars"], snaps_hm.get(hm) or {})

            payload = _build_payload(day, "15:25", all_hms[-1] if all_hms else "15:20")
            save_doc = dict(payload)
            save_doc["checked_keys"] = [list(k) for k in sorted(_state["checked_keys"])]
            save_doc["o15"] = dict(_state["o15"])
            save_doc["o20"] = dict(_state["o20"])
            _atomic_write(ROOT / f"{day}.json", save_doc)
            seed["days"].append(day)
            seed["by_day"][day] = payload
            ok = False
            if publish_ords:
                ok = await _publish_ords(client, cfg, ords_token_fn, payload)
            print(f"  {day}: signals={len(payload['signals'])} (B={payload['summary']['bulls']}/S={payload['summary']['bears']}) ords={ok}")

        if export_seed:
            sp = Path(export_seed)
            raw_b = json.dumps(seed, separators=(",", ":"), allow_nan=False).encode("utf-8")
            sp.write_bytes(gzip.compress(raw_b, compresslevel=9) if sp.suffix == ".gz" else raw_b)
            print(f"Exported seed {sp} ({sp.stat().st_size / 1024:.1f} KB)")
    finally:
        if client is not None:
            await client.aclose()


def main() -> None:
    ap = argparse.ArgumentParser(description="Neo-Carbon V2 Live Scanner CLI")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--publish-ords", action="store_true")
    ap.add_argument("--export-seed")
    args = ap.parse_args()
    if args.backfill:
        asyncio.run(_run_backfill(args.publish_ords, args.export_seed))


if __name__ == "__main__":
    main()
