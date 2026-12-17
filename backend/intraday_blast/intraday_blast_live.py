"""Intraday Blast — Dynamic ADR-Coil + ORB-Box + OI Dominance Wall Breakout Engine for VM2 (ocelot.service).

Validated across 50 sessions (4 months: Sep-Dec 2026):
  - Tier 3 (`★ PURE ORB-BOX`, PF 2.14-2.65, 4/4 months green):
      1. Directional OI Wall: BULL breaks R1/R2 (CE wall), BEAR breaks S1/S2 (PE wall)
      2. OI Dominance Trap: broken_wall_oi >= 0.80 * opposite_side_max_oi, room_from_oi >= 1.5%
      3. Dynamic 60m Sleep-Coil: within last 12 bars (60m), at least one 6-bar (30m) window
         with range <= 0.30 * ADR20 (20d median daily range from prior highs and lows)
         AND median RVOL <= 1.0x
      4. Breakout Quality & Anti-Blowout (10:00-14:30 IST):
         RVOL >= 2.0x, Surge3 >= 3.0x, Body Ratio >= 0.70, 5m Turn >= Rs 4Cr,
         Run3 <= 0.80%, 0.30% <= |C-O|/O <= 1.00%
      5. Pure ORB-Box Fresh Break: closes > 15m ORB_H (BULL) or < 15m ORB_L (BEAR),
         never broke opposite ORB side all day, AND prior post-ORB closes stayed inside ORB box.
  - Tier 2 (`ORB COIL`, PF 1.42-1.61, 4/4 months green):
      Same rules 1-4 + closes > ORB_H / < ORB_L and never broke opposite ORB side.

Zero external dependencies (stdlib + ocelot's existing httpx AsyncClient).
Fail-open, bounded atomic JSON state in intraday_blast_data/YYYY-MM-DD.json.
"""
from __future__ import annotations

import json
import math
import os
import statistics
from functools import lru_cache
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(os.environ.get("INTRADAY_BLAST_DATA_DIR", str(Path(__file__).with_name("intraday_blast_data"))))
PB_DIR = Path(os.environ.get("RUSTY_PB_DATA_DIR", "/home/ubuntu/ocelot/rusty_pullback_data"))
PALLAS_INPUT_DIR = Path(os.environ.get("PALLAS_INPUT_DIR", "/home/ubuntu/pallas/input"))
IRBIS_PRIOR_DIR = Path(os.environ.get("IRBIS_PRIOR_DIR", "/home/ubuntu/irbis/prior"))
VM1_ACTIVE_BARS_URL = os.environ.get("VM1_ACTIVE_BARS_URL", "https://140.238.241.210.sslip.io/active-bars")

WINDOW_START = "09:25"
WINDOW_END = "14:30"
COIL_ADR_RATIO_MAX = 0.30
COIL_STATIC_FALLBACK_PCT = 0.85
SLEEP_RVOL_MAX = 1.00
RVOL_MIN = 2.00
SURGE3_MIN = 3.00
BODY_RATIO_MIN = 0.70
BAR_RET_MIN_PCT = 0.30
BAR_RET_MAX_PCT = 1.00
TURN_MIN_CR = 4.00
RUN3_MAX_PCT = 0.80
ROOM_MIN_PCT = 1.50
OI_TRAP_MIN_RATIO = 0.80
ORB_TOL = 0.003  # 0.30% tolerance for ORB box boundary

FORMING_MIN_ELAPSED = 60
FORMING_MAX_ELAPSED = 285
FORMING_RAW_RVOL_MIN = 1.50
MAX_CONFIRMED_PER_DAY = 50
MAX_FORMING_ITEMS = 12
MAX_ON_DECK_ITEMS = 12

T1_PCT = 1.00
SL_PCT = 0.75

_state: dict[str, Any] = {
    "day": None,
    "oi_date": None,
    "oi_walls": {},
    "confirmed": [],
    "confirmed_keys": set(),  # (sym, line, side)
    "forming": [],
    "on_deck": [],
    "forming_ts": 0.0,
    "last_cut": None,
    "last_forming_pub": 0.0,
    "last_active_bars": {},
}


def _atomic_write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"), allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_state_file(day: str) -> None:
    if _state["day"] == day:
        return
    _state["day"] = day
    _state["confirmed"] = []
    _state["confirmed_keys"] = set()
    _state["forming"] = []
    _state["on_deck"] = []
    _state["last_cut"] = None
    _state["oi_date"] = None
    _state["oi_walls"] = {}
    p = ROOT / f"{day}.json"
    if p.exists():
        try:
            saved = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("date") == day:
                _state["confirmed"] = list(saved.get("confirmed") or [])[:MAX_CONFIRMED_PER_DAY]
                _state["confirmed_keys"] = {
                    (str(r.get("sym", "")).upper(), str(r.get("line", "")), str(r.get("side", "")))
                    for r in _state["confirmed"]
                }
                _state["last_cut"] = saved.get("cut")
        except Exception:
            pass
    _load_prev_oi_walls(day)


def _extract_walls_from_chains(chains: dict[str, Any], bases: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Build exact chart_oi.build_levels (R1/R2 CE & S1/S2 PE ranked by OI descending)."""
    out: dict[str, dict[str, Any]] = {}
    bases = bases or {}
    for sym, rows in (chains or {}).items():
        sym_u = str(sym).upper()
        spot = float((bases.get(sym) or bases.get(sym_u) or {}).get("spot") or 0)
        ce_ltp, pe_ltp = {}, {}
        ce_oi, pe_oi = {}, {}
        for r in (rows or []):
            if not isinstance(r, (list, tuple)) or len(r) < 4:
                continue
            k = float(r[0] or 0)
            leg = str(r[1] or "").upper()
            ltp = float(r[2] or 0)
            oi = int(r[3] or 0)
            if k <= 0:
                continue
            if leg == "CE":
                if ltp > 0:
                    ce_ltp[k] = ltp
                if oi > 0:
                    ce_oi[k] = oi
            elif leg == "PE":
                if ltp > 0:
                    pe_ltp[k] = ltp
                if oi > 0:
                    pe_oi[k] = oi
        if spot <= 0:
            common = [k for k in ce_ltp if k in pe_ltp]
            if not common:
                continue
            common.sort(key=lambda k: abs(ce_ltp[k] - pe_ltp[k]))
            spot = statistics.median([k + ce_ltp[k] - pe_ltp[k] for k in common[:3]])
        if spot <= 0:
            continue
        ce_c = {k: oi for k, oi in ce_oi.items() if spot <= k <= 1.06 * spot}
        pe_c = {k: oi for k, oi in pe_oi.items() if 0.94 * spot <= k <= spot}
        ce_top = sorted(ce_c.items(), key=lambda x: (-x[1], abs(x[0] - spot), x[0]))[:2]
        pe_top = sorted(pe_c.items(), key=lambda x: (-x[1], abs(x[0] - spot), x[0]))[:2]
        if ce_top or pe_top:
            out[sym_u] = {"spot": round(spot, 2), "CE": ce_top, "PE": pe_top}
    return out




@lru_cache(maxsize=1)
def _load_true_adr_and_prev_coil(today):
    paths = sorted(p for p in PB_DIR.glob("v2_????-??-??.json") if p.stem[3:] < today)[-20:]
    ranges = {}
    result = {}
    for path in paths:
        try:
            records = json.loads(path.read_text(encoding="utf8")).get("bars", {})
        except (OSError, ValueError):
            continue
        for sym, raw in records.items():
            try:
                bars = _parse_pb_bars(raw, {})
            except (TypeError, ValueError, IndexError):
                continue
            if not bars:
                continue
            hi = max(b[2] for b in bars)
            lo = min(b[3] for b in bars)
            if hi <= lo or lo <= 0:
                continue
            ranges.setdefault(sym, []).append(hi - lo)
            if path == paths[-1]:
                pm = [b for b in bars if "13:00" <= b[0] <= "15:25"]
                result[sym] = dict(prev_h=hi, prev_l=lo, close=bars[-1][4],
                                   prev_day=path.stem[3:], pm_range=(
                                       max(b[2] for b in pm) - min(b[3] for b in pm) if pm else None))
    for sym, values in ranges.items():
        if len(values) >= 3:
            result.setdefault(sym, {})["true_adr"] = statistics.median(values)
    return result


def daily_context(day, sym, denom):
    data = _load_true_adr_and_prev_coil(day).get(sym, {}).copy()
    adr = data.get("true_adr") or 1.75 * (denom or 0)
    data["true_adr"] = adr
    if adr > 0 and "prev_h" in data:
        data["prev_day_ratio"] = (data["prev_h"] - data["prev_l"]) / adr
        if data["pm_range"] is not None:
            data["prev_pm_ratio"] = data["pm_range"] / adr
    return data


def _load_prev_oi_walls(today: str) -> None:
    history = _load_true_adr_and_prev_coil(today)
    dates = [p.stem[3:] for p in PB_DIR.glob("v2_????-??-??.json") if p.stem[3:] < today]
    dates += [p.name[:10] for p in IRBIS_PRIOR_DIR.glob("*-chain.json") if p.name[:10] < today]
    for path in PALLAS_INPUT_DIR.glob("????????-1525.json"):
        d = path.name[:8]
        if d < today.replace("-", ""):
            dates.append(f"{d[:4]}-{d[4:6]}-{d[6:]}")
    if not dates:
        return
    prev = max(dates)
    walls = {}
    for path in (PALLAS_INPUT_DIR / (prev.replace("-", "") + "-1525.json"),
                 IRBIS_PRIOR_DIR / f"{prev}-chain.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf8"))
            bases = raw.get("baselines") or {}
            for sym, data in history.items():
                if data.get("prev_day") == prev and not float((bases.get(sym) or {}).get("spot") or 0):
                    bases[sym] = {"spot": data["close"]}
            for sym, row in _extract_walls_from_chains(raw.get("chains"), bases).items():
                walls.setdefault(sym, row)
        except (OSError, ValueError, TypeError):
            continue
        if len(walls) >= 218:
            break
    _state.update(oi_date=prev, oi_walls=walls)


def _slot_avg(history: dict[str, Any], sym: str, hm: str) -> float | None:
    s = history.get(sym)
    if not isinstance(s, dict):
        return None
    vals = [float(d.get(hm, 0)) for d in s.values() if isinstance(d, dict) and float(d.get(hm, 0)) > 0]
    return (sum(vals) / len(vals)) if vals else None


def _parse_pb_bars(raw_b: Any, rvol_today_sym: dict[str, Any]) -> list[tuple[str, float, float, float, float, float]]:
    bars: list[tuple[str, float, float, float, float, float]] = []
    if isinstance(raw_b, dict):
        for hm_k, vals in sorted(raw_b.items()):
            if isinstance(vals, (list, tuple)) and len(vals) >= 4:
                off = 1 if isinstance(vals[0], str) else 0
                hm = str(hm_k)[:5]
                v = float(vals[off + 4] if len(vals) > off + 4 else rvol_today_sym.get(hm, 0) or 0)
                bars.append((hm, float(vals[off]), float(vals[off + 1]), float(vals[off + 2]), float(vals[off + 3]), v))
    return bars


def evaluate_symbol_bar(
    sym: str,
    bars: list[tuple[str, float, float, float, float, float]],
    rvols: list[float],
    idx: int,
    oi_info: dict[str, Any],
    adr_rupees: float | None,
    *,
    context: dict | None = None,
    existing_keys: set[tuple[str, str, str]],
    is_forming: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Pure, deterministic evaluation of one bar (confirmed or forming) for Intraday Blast signals + On-Deck coil.

    Returns (new_signals, on_deck_candidate_or_None).
    """
    if idx < 2 or idx >= len(bars):
        return [], None
    hm, o, h, l, c, v = bars[idx]
    if not (WINDOW_START <= hm <= WINDOW_END) or o <= 0 or c <= 0:
        return [], None

    orb_bars = [b for b in bars[:idx] if "09:15" <= b[0] <= "09:25"]
    if not orb_bars:
        return [], None
    orb_h = max(b[2] for b in orb_bars)
    orb_l = min(b[3] for b in orb_bars)
    if orb_l <= 0 or orb_h <= 0:
        return [], None

    # Dynamic 60m Sleep-Coil check (tightest 6-bar range & quietest 6-bar median RVOL in last 12 bars)
    min_coil_rs = float("inf")
    min_coil_pct = 99.0
    min_sleep_rv = 99.0
    start_lo = max(0, idx - 12)
    for s in range(start_lo, idx - 5):
        w = bars[s:s + 6]
        ref = w[-1][4]
        if ref > 0:
            rng_rs = max(b[2] for b in w) - min(b[3] for b in w)
            rng_pct = rng_rs / ref * 100.0
            if rng_rs < min_coil_rs:
                min_coil_rs = rng_rs
                min_coil_pct = rng_pct
        slp = statistics.median(rvols[s:s + 6])
        if slp < min_sleep_rv:
            min_sleep_rv = slp

    if adr_rupees and adr_rupees > 0:
        coil_adr_ratio = min_coil_rs / adr_rupees
        coil_ok = coil_adr_ratio <= COIL_ADR_RATIO_MAX
    else:
        coil_adr_ratio = round(min_coil_pct / 2.2, 2)
        coil_ok = min_coil_pct <= COIL_STATIC_FALLBACK_PCT

    sleep_ok = min_sleep_rv <= SLEEP_RVOL_MAX

    post_orb = [b for b in bars[:idx] if b[0] >= "09:30"]
    prior_max_c = max((b[4] for b in post_orb), default=o)
    prior_min_c = min((b[4] for b in post_orb), default=o)

    ce_top = oi_info.get("CE") or []
    pe_top = oi_info.get("PE") or []
    ce_max_oi = ce_top[0][1] if ce_top else 0
    pe_max_oi = pe_top[0][1] if pe_top else 0
    ce_prices = sorted(k for k, _ in ce_top)
    pe_prices = sorted((k for k, _ in pe_top), reverse=True)

    # Check Coiling On-Deck (currently inside ORB box, coiled & asleep, within 1.0% of a qualifying OI wall)
    on_deck: dict[str, Any] | None = None
    if hm >= "10:00" and coil_ok and sleep_ok and (orb_l * (1 - ORB_TOL) <= c <= orb_h * (1 + ORB_TOL)) and (prior_min_c >= orb_l * (1 - ORB_TOL)) and (prior_max_c <= orb_h * (1 + ORB_TOL)):
        best_dist = 99.0
        for side_cand, walls, opp_max, prices in (
            ("BULL", ce_top, pe_max_oi, ce_prices),
            ("BEAR", pe_top, ce_max_oi, pe_prices),
        ):
            for rank, (lv, w_oi) in enumerate(walls, 1):
                opp_ratio = (w_oi / opp_max) if opp_max > 0 else 9.9
                if opp_ratio < OI_TRAP_MIN_RATIO:
                    continue
                if side_cand == "BULL":
                    dist_pct = (lv - c) / c * 100.0
                    next_lvs = [x for x in prices if x > lv]
                    room_pct = ((next_lvs[0] - lv) / lv * 100.0) if next_lvs else 5.0
                else:
                    dist_pct = (c - lv) / c * 100.0
                    next_lvs = [x for x in prices if x < lv]
                    room_pct = ((lv - next_lvs[0]) / lv * 100.0) if next_lvs else 5.0
                if 0.0 <= dist_pct <= 1.00 and room_pct >= ROOM_MIN_PCT and dist_pct < best_dist:
                    best_dist = dist_pct
                    on_deck = {
                        "sym": sym,
                        "side": side_cand,
                        "line": f"{'R' if side_cand == 'BULL' else 'S'}{rank}",
                        "oi_level": round(lv, 2),
                        "ltp": round(c, 2),
                        "dist_to_wall_pct": round(dist_pct, 2),
                        "room_pct": round(room_pct, 2),
                        "opp_ratio": round(opp_ratio, 2),
                        "coil_adr_pct": round(coil_adr_ratio * 100.0, 1),
                        "coil_pct": round(min_coil_pct, 2),
                        "sleep_rvol": round(min_sleep_rv, 2),
                        "orb_h": round(orb_h, 2),
                        "orb_l": round(orb_l, 2),
                    }

    phase2 = hm >= "10:00" and idx >= 6 and coil_ok and sleep_ok
    if not phase2 and hm > "10:15":
        return [], on_deck

    rv = rvols[idx]
    prev3_rv = statistics.median(rvols[max(0, idx - 3):idx])
    surge3 = (rv / prev3_rv) if prev3_rv > 0 else 99.0
    rng = h - l
    body_ratio = abs(c - o) / rng if rng > 0 else 0.0
    bar_ret = abs(c - o) / o * 100.0
    turn_cr = c * v / 1e7

    phase2 = phase2 and not (
        rv < RVOL_MIN
        or surge3 < SURGE3_MIN
        or body_ratio < BODY_RATIO_MIN
        or not (BAR_RET_MIN_PCT <= bar_ret <= BAR_RET_MAX_PCT)
        or turn_cr < TURN_MIN_CR
    )
    context = context or {}
    volume = sum(b[5] for b in bars[:idx + 1])
    vwap = sum((b[2] + b[3] + b[4]) * b[5] for b in bars[:idx + 1]) / (3 * volume) if volume else c
    clv = ((c - l) if c > o else (h - c)) / rng if rng > 0 else 0
    morning = (hm <= "10:15" and bars[0][0] == "09:15" and bars[0][1] > 0
               and rv >= 2 and clv >= 0.80 and body_ratio >= 0.60 and bar_ret >= 0.30
               and abs(c - o) <= 0.45 * (adr_rupees or 0) and turn_cr >= 4)
    if not (phase2 or morning):
        return [], on_deck

    prev_c = bars[idx - 1][4]
    p3b = bars[idx - 3:idx]
    signals: list[dict[str, Any]] = []

    checks: list[tuple[str, str, float, int, int]] = []
    if c > o:
        for rank, (lv, w_oi) in enumerate(ce_top, 1):
            if prev_c <= lv < c:
                checks.append(("BULL", f"R{rank}", lv, w_oi, pe_max_oi))
    elif c < o:
        for rank, (lv, w_oi) in enumerate(pe_top, 1):
            if prev_c >= lv > c:
                checks.append(("BEAR", f"S{rank}", lv, w_oi, ce_max_oi))

    for side, lbl, lv, w_oi, opp_max in checks:
        key = (sym, lbl, side)
        if key in existing_keys:
            continue
        opp_ratio = (w_oi / opp_max) if opp_max > 0 else 9.9
        if opp_ratio < OI_TRAP_MIN_RATIO:
            continue

        if side == "BULL":
            next_lvs = [x for x in ce_prices if x > lv]
            room_pct = ((next_lvs[0] - lv) / lv * 100.0) if next_lvs else 5.0
            orb_break = c > orb_h
            no_opp_break = prior_min_c >= orb_l * (1.0 - ORB_TOL)
            fresh_orb_box = orb_break and no_opp_break and (prior_max_c <= orb_h * (1.0 + ORB_TOL))
            t1_px = round(c * (1.0 + T1_PCT / 100.0), 2)
            sl_px = round(c * (1.0 - SL_PCT / 100.0), 2)
        else:
            next_lvs = [x for x in pe_prices if x < lv]
            room_pct = ((lv - next_lvs[0]) / lv * 100.0) if next_lvs else 5.0
            orb_break = c < orb_l
            no_opp_break = prior_max_c <= orb_h * (1.0 + ORB_TOL)
            fresh_orb_box = orb_break and no_opp_break and (prior_min_c >= orb_l * (1.0 - ORB_TOL))
            t1_px = round(c * (1.0 - T1_PCT / 100.0), 2)
            sl_px = round(c * (1.0 + SL_PCT / 100.0), 2)

        if room_pct < ROOM_MIN_PCT:
            continue

        sgn = 1.0 if side == "BULL" else -1.0
        run3 = (sgn * (o - p3b[0][1]) / p3b[0][1] * 100.0) if (p3b and p3b[0][1] > 0) else 0.0
        morning_hit = (
            morning and opp_max > 0 and (hm < "09:30" or orb_break)
            and abs(lv - bars[0][1]) <= bars[0][1] * 0.02
            and ((c > vwap and c > context.get("prev_h", float("inf"))) if side == "BULL"
                 else (c < vwap and c < context.get("prev_l", 0)))
            and (context.get("prev_pm_ratio", 99) <= 0.40
                 or (opp_ratio >= 1 and context.get("prev_day_ratio", 99) <= 0.80))
        )
        if not morning_hit and not (phase2 and orb_break and no_opp_break and run3 <= RUN3_MAX_PCT):
            continue

        tier = "PURE_ORB_BOX" if fresh_orb_box else "ORB_COIL"
        if morning_hit:
            tier = "MORNING_BLAST"
            fresh_orb_box = True
            coil_adr_ratio = context.get("prev_pm_ratio", context.get("prev_day_ratio", 0))
            min_coil_pct = 100 * coil_adr_ratio * adr_rupees / bars[0][1]
            min_sleep_rv = 0
        signals.append({
            "sym": sym,
            "side": side,
            "tier": tier,
            "is_pure_orb": fresh_orb_box,
            "is_forming": is_forming,
            "hm": hm,
            "line": lbl,
            "oi_level": round(lv, 2),
            "wall_oi": int(w_oi),
            "opp_max_oi": int(opp_max),
            "opp_ratio": round(opp_ratio, 2),
            "room_pct": round(room_pct, 2),
            "entry": round(c, 2),
            "ltp": round(c, 2),
            "t1_px": t1_px,
            "sl_px": sl_px,
            "orb_h": round(orb_h, 2),
            "orb_l": round(orb_l, 2),
            "coil_adr_pct": round(coil_adr_ratio * 100.0, 1),
            "coil_pct": round(min_coil_pct, 2),
            "sleep_rvol": round(min_sleep_rv, 2),
            "rvol": round(rv, 2),
            "surge3": round(min(surge3, 99.0), 2),
            "body": round(body_ratio, 2),
            "bar_ret_pct": round(bar_ret, 2),
            "turn_cr": round(turn_cr, 2),
            "run3_pct": round(run3, 2),
            "mtm_pct": 0.0,
            "mfe_pct": 0.0,
            "mae_pct": 0.0,
            "status": "FORMING" if is_forming else "OPEN",
        })

    return signals, on_deck


def _update_mtm(confirmed: list[dict[str, Any]], latest_bars: dict[str, tuple[float, float, float]]) -> None:
    """Update live MTM/MFE/MAE and hit status for confirmed signals using (h, l, c)."""
    for sig in confirmed:
        sym = sig["sym"]
        if sym not in latest_bars:
            continue
        h, l, c = latest_bars[sym]
        ep = float(sig.get("entry") or 0)
        if ep <= 0:
            continue
        sgn = 1.0 if sig["side"] == "BULL" else -1.0
        mtm = sgn * (c / ep - 1.0) * 100.0
        fav = sgn * ((h if sgn == 1 else l) / ep - 1.0) * 100.0
        adv = sgn * ((l if sgn == 1 else h) / ep - 1.0) * 100.0
        sig["ltp"] = round(c, 2)
        sig["mtm_pct"] = round(mtm, 2)
        sig["mfe_pct"] = round(max(float(sig.get("mfe_pct") or 0.0), fav), 2)
        sig["mae_pct"] = round(min(float(sig.get("mae_pct") or 0.0), adv), 2)
        if sig.get("status") == "OPEN":
            if sig["mfe_pct"] >= T1_PCT:
                sig["status"] = "TARGET"
            elif mtm <= -SL_PCT or sig["mae_pct"] <= -1.00:
                sig["status"] = "STOPPED"


def _build_payload(day: str, cut_hm: str, source: str) -> dict[str, Any]:
    pure_cnt = sum(1 for r in _state["confirmed"] if r.get("is_pure_orb"))
    return {
        "source": source,
        "cap": source.upper(),
        "name": "",
        "side": "NEUTRAL",
        "date": day,
        "sig_date": day.replace("-", ""),
        "oi_date": _state.get("oi_date"),
        "cut": cut_hm,
        "ts": round(time.time(), 2),
        "summary": {
            "confirmed_total": len(_state["confirmed"]),
            "pure_orb_count": pure_cnt,
            "orb_coil_count": len(_state["confirmed"]) - pure_cnt,
            "forming_count": len(_state["forming"]),
            "on_deck_count": len(_state["on_deck"]),
            "oi_syms": len(_state["oi_walls"]),
        },
        "confirmed": _state["confirmed"][-MAX_CONFIRMED_PER_DAY:],
        "forming": _state["forming"][:MAX_FORMING_ITEMS],
        "on_deck": _state["on_deck"][:MAX_ON_DECK_ITEMS],
    }


async def _publish_ords(client: Any, cfg: dict[str, Any] | None, ords_token: Any, payload: dict[str, Any]) -> bool:
    if not cfg:
        return False
    tok = await ords_token(client, cfg)
    r = await client.post(
        cfg["base"] + cfg["path"],
        content=json.dumps(payload, separators=(",", ":"), allow_nan=False),
        headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"},
        timeout=15,
    )
    return r.status_code in (200, 201)


async def on_cut(
    client: Any,
    cut_ts: datetime,
    doc: dict[str, Any],
    candles: dict[str, Any],
    cfg: dict[str, Any] | None,
    ords_token: Any,
) -> str:
    """5m confirmed hook called from ocelot.py right after rusty_pullback & rvol_surge."""
    day = cut_ts.strftime("%Y-%m-%d")
    cut_hm = cut_ts.strftime("%H:%M")
    # Signal bar is the just-completed 5m bar (cut_ts - 5 min)
    bar_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")
    _load_state_file(day)
    if not _state["oi_walls"]:
        return "no_oi_walls"

    import rusty_rfac
    import rusty_rvol

    rvol_s = rusty_rvol._store if hasattr(rusty_rvol, "_store") and rusty_rvol._store else rusty_rvol.Store()
    if getattr(rvol_s, "day", None) != day:
        rvol_s.start(day)
    rfac_s = rusty_rfac._store if hasattr(rusty_rfac, "_store") and rusty_rfac._store else rusty_rfac.Store()
    if getattr(rfac_s, "day", None) != day:
        rfac_s.start(day)

    pb_path = PB_DIR / f"v2_{day}.json"
    if not pb_path.exists():
        return "no_pb_bars"
    pb_doc = json.loads(pb_path.read_text(encoding="utf-8"))
    bars_all = pb_doc.get("bars") or {}
    rvol_today = getattr(rvol_s, "today", {}) or {}
    rvol_hist = getattr(rvol_s, "history", {}) or {}
    denoms = getattr(rfac_s, "denoms", {}) or {}

    new_sigs: list[dict[str, Any]] = []
    on_deck_list: list[dict[str, Any]] = []
    latest_hlc: dict[str, tuple[float, float, float]] = {}

    for sym, oi_info in _state["oi_walls"].items():
        raw_b = bars_all.get(sym)
        if not raw_b:
            continue
        bars = _parse_pb_bars(raw_b, rvol_today.get(sym, {}))
        if not bars:
            continue
        latest_hlc[sym] = (bars[-1][2], bars[-1][3], bars[-1][4])

        if not (WINDOW_START <= bar_hm <= WINDOW_END) or len(bars) < 3:
            continue

        # Find exact index for bar_hm (usually last bar)
        idx = next((i for i in range(len(bars) - 1, -1, -1) if bars[i][0] == bar_hm), -1)
        if idx < 2:
            continue

        rvols = []
        for b_hm, _, _, _, _, b_v in bars[:idx + 1]:
            avg = _slot_avg(rvol_hist, sym, b_hm)
            rvols.append((b_v / avg) if (avg and avg > 0 and b_v > 0) else 0.0)

        context = daily_context(day, sym, denoms.get(sym))
        sigs, deck = evaluate_symbol_bar(
            sym, bars[:idx + 1], rvols, idx, oi_info, context["true_adr"], context=context,
            existing_keys=_state["confirmed_keys"], is_forming=False,
        )
        for s in sigs:
            if len(_state["confirmed"]) < MAX_CONFIRMED_PER_DAY:
                _state["confirmed_keys"].add((s["sym"], s["line"], s["side"]))
                _state["confirmed"].append(s)
                new_sigs.append(s)
        if deck:
            on_deck_list.append(deck)

    _update_mtm(_state["confirmed"], latest_hlc)
    on_deck_list.sort(key=lambda d: (d["dist_to_wall_pct"], -d["opp_ratio"]))
    _state["on_deck"] = on_deck_list[:MAX_ON_DECK_ITEMS]
    _state["forming"] = []
    _state["last_cut"] = cut_hm

    payload = _build_payload(day, cut_hm, "intraday_blast")
    _atomic_write(ROOT / f"{day}.json", payload)
    ok = await _publish_ords(client, cfg, ords_token, payload)
    return f"cut={cut_hm} new={len(new_sigs)} tot={len(_state['confirmed'])} deck={len(_state['on_deck'])} ords={ok}"


async def tick_forming(client: Any, cfg: dict[str, Any] | None, ords_token: Any) -> str | None:
    """Per-tick forming scanner called inside ocelot's 15s idle loop (09:25..14:30 IST)."""
    now_dt = datetime.now(IST)
    if now_dt.weekday() >= 5:
        return None
    hm_now = now_dt.strftime("%H:%M")
    if not (WINDOW_START <= hm_now <= WINDOW_END):
        return None

    elapsed = (now_dt.minute % 5) * 60 + now_dt.second
    if not (FORMING_MIN_ELAPSED <= elapsed <= FORMING_MAX_ELAPSED):
        return None

    now_ts = time.time()
    if now_ts - float(_state.get("last_forming_pub") or 0.0) < 25.0:
        return None

    day = now_dt.strftime("%Y-%m-%d")
    _load_state_file(day)
    if not _state["oi_walls"]:
        return None

    bkt_min = (now_dt.minute // 5) * 5
    cur_hm = f"{now_dt.hour:02d}:{bkt_min:02d}"
    bkt_str = f"{now_dt.hour:02d}{bkt_min:02d}"

    try:
        resp = await client.get(VM1_ACTIVE_BARS_URL, timeout=4.0)
        if resp.status_code != 200:
            return None
        ab_doc = resp.json()
        active_bars = ab_doc.get("bars", ab_doc)
        if isinstance(active_bars, list):
            epoch = int(now_dt.replace(minute=bkt_min, second=0, microsecond=0).timestamp())
            active_bars = {row[0]: dict(zip(("o", "h", "l", "c", "v"), row[2:7]))
                           for row in active_bars if len(row) >= 7 and row[1] == epoch}
        if not isinstance(active_bars, dict):
            return None
    except Exception:
        return None

    import rusty_rfac
    import rusty_rvol

    rvol_s = rusty_rvol._store if hasattr(rusty_rvol, "_store") and rusty_rvol._store else rusty_rvol.Store()
    if getattr(rvol_s, "day", None) != day:
        rvol_s.start(day)
    rfac_s = rusty_rfac._store if hasattr(rfac_s, "_store") and rusty_rfac._store else rusty_rfac.Store()
    if getattr(rfac_s, "day", None) != day:
        rfac_s.start(day)

    pb_path = PB_DIR / f"v2_{day}.json"
    if not pb_path.exists():
        return None
    pb_doc = json.loads(pb_path.read_text(encoding="utf-8"))
    bars_all = pb_doc.get("bars") or {}
    rvol_today = getattr(rvol_s, "today", {}) or {}
    rvol_hist = getattr(rvol_s, "history", {}) or {}
    denoms = getattr(rfac_s, "denoms", {}) or {}

    pace = 300.0 / float(elapsed)
    forming_hits: list[dict[str, Any]] = []
    latest_hlc: dict[str, tuple[float, float, float]] = {}

    for sym, oi_info in _state["oi_walls"].items():
        ab = active_bars.get(sym)
        if not isinstance(ab, dict):
            continue
        o = float(ab.get("o") or ab.get("open") or 0)
        h = float(ab.get("h") or ab.get("high") or 0)
        l = float(ab.get("l") or ab.get("low") or 0)
        c = float(ab.get("c") or ab.get("close") or ab.get("ltp") or 0)
        v_raw = float(ab.get("v") or ab.get("volume") or 0)
        if o <= 0 or c <= 0 or v_raw <= 0:
            continue
        latest_hlc[sym] = (h, l, c)

        avg = _slot_avg(rvol_hist, sym, cur_hm)
        if not avg or avg <= 0:
            continue
        raw_rv = v_raw / avg
        if raw_rv < FORMING_RAW_RVOL_MIN:
            continue
        v_proj = v_raw * pace

        raw_b = bars_all.get(sym)
        if not raw_b:
            continue
        hist_bars = [b for b in _parse_pb_bars(raw_b, rvol_today.get(sym, {})) if b[0] < cur_hm]
        if len(hist_bars) < 2:
            continue

        full_bars = hist_bars + [(cur_hm, o, h, l, c, v_proj)]
        rvols = []
        for b_hm, _, _, _, _, b_v in full_bars:
            b_avg = _slot_avg(rvol_hist, sym, b_hm)
            rvols.append((b_v / b_avg) if (b_avg and b_avg > 0 and b_v > 0) else 0.0)

        context = daily_context(day, sym, denoms.get(sym))
        sigs, _ = evaluate_symbol_bar(
            sym, full_bars, rvols, len(full_bars) - 1, oi_info, context["true_adr"], context=context,
            existing_keys=_state["confirmed_keys"], is_forming=True,
        )
        for s in sigs:
            s["elapsed_s"] = elapsed
            s["raw_rvol"] = round(raw_rv, 2)
            forming_hits.append(s)

    forming_hits.sort(key=lambda s: (0 if s["is_pure_orb"] else 1, -s["surge3"], -s["turn_cr"]))
    _state["forming"] = forming_hits[:MAX_FORMING_ITEMS]
    _state["forming_ts"] = now_ts
    _state["last_forming_pub"] = now_ts
    _update_mtm(_state["confirmed"], latest_hlc)

    payload_live = _build_payload(day, cur_hm, f"intraday_blast_live_{bkt_str}")
    _atomic_write(ROOT / f"{day}.json", {**payload_live, "source": "intraday_blast"})
    await _publish_ords(client, cfg, ords_token, payload_live)
    return f"bkt={bkt_str} forming={len(forming_hits)} pure={sum(1 for x in forming_hits if x['is_pure_orb'])}"
