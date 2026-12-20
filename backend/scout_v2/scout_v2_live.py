"""Scout V2 Final — Live Unified Top-6 Runner Scanner for VM2 (ocelot.service).

Pure Python stdlib (zero numpy/pandas/duckdb). Reuses ocelot.py's existing
5m cash candles, front-expiry chain_rows, bars5.csv.gz, and rusty_rfac_data.

Exact live rules (validated across Sep 7 – Dec 18, 2026, 4/4 periods positive):
  1. PDH / PDL 5m body breakout (o <= PDH < c green BULL; o >= PDL > c red BEAR)
     Reset completely if any subsequent 5m candle closes back inside PDH / PDL.
  2. Pullback holding beyond PDH / PDL + trigger close past pullback High / Low
     (if breakout candle had opposite wick > 25%, trigger must also clear it).
  3. Opposite-wick confirmation wait: if trigger candle has opposite wick > 25%,
     wait for a later 5m candle to close strictly beyond that wick candle's
     High (BULL) / Low (BEAR) with opposite wick <= 25%.
  4. Entry window: 10:00 – 11:30 IST (conf_bar 09:55 – 11:25 IST).
     Zero afternoon entries after 11:30 IST.
  5. Confirming candle range <= 1.5 * ATR(14) (5m simple-mean TR).
  6. Session VWAP alignment (from Pine Script):
     BULL: Close >= VWAP on BOTH breakout bar and confirm bar.
     BEAR: Close <= VWAP on BOTH breakout bar and confirm bar.
  7. Unified Top-6 R.Fac 33d (Bulls + Bears combined into ONE leaderboard):
     R.Fac = peak(|Close[j] - Open_09:20|) / Mean_32d(|Close_d - Close_{d-1}|).
  8. 0 opposing 5m ICT displacement OB within +2.0% ahead (10d prior + intraday).
  9. Adaptive Asymmetric Live OI (front expiry, strictly causal cut <= conf_bar):
     - BULL: Call Runway >= 1.0x stock's normal daily move (33d denom%),
       where next significant Call strike has oi >= 0.40 * live #1 Call Wall OI.
     - BEAR: Live CE/PE OI Shift >= +15.0% within ±4% of trigger (09:15 -> conf_bar).

Chart overlay (sent ONLY for fired signals, <= 75 bars each):
  Pine Script EMA9 ± 1.25 * Wilder RMA_ATR14 shadow ribbon + Session VWAP.
Fail-open, bounded atomic JSON state in scout_v2_data/YYYY-MM-DD.json.
"""
from __future__ import annotations

import csv
import gc
import gzip
import json
import math
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(os.environ.get("SCOUT_V2_DATA_DIR", str(Path(__file__).with_name("scout_v2_data"))))
BARS5_PATH = Path(os.environ.get("SCOUT_V2_BARS5_PATH", str(Path(__file__).with_name("data") / "bars5.csv.gz")))
RFAC_DIR = Path(os.environ.get("SCOUT_V2_RFAC_DIR", str(Path(__file__).with_name("rusty_rfac_data"))))

EXCLUDED_DATES = {"2026-10-02", "2026-11-08"}
CONF_START = "09:55"   # entry_bar = 10:00 IST
CONF_END = "11:25"     # entry_bar = 11:30 IST
MAX_SIGNALS_PER_DAY = 15
SL_PCT = 0.75
T1_PCT = 1.00
T2_PCT = 2.00
OB_LOOKBACK_DAYS = 10
OB_WINDOW_PCT = 2.0
EMA_ALPHA = 2.0 / 10.0
RMA_ALPHA = 1.0 / 14.0
RIBBON_ATR_MULT = 1.25
WICK_MAX_FRAC = 0.25
TRIG_ATR_MAX = 1.50
BULL_NW_MULT_MIN = 1.00
BEAR_PCR_SHIFT_MIN = 15.0
WALL_BAND_PCT = 0.06
PCR_BAND_PCT = 0.04
SIG_WALL_FRAC = 0.40

def _fresh_state(day: str | None = None) -> dict[str, Any]:
    return {
        "day": day,
        "ready": False,
        "prior_obs": {},         # sym -> (bear_obs, bull_obs) precomputed from last 10d
        "prior_tail": {},        # sym -> [(day_iso, hm, o, h, l, c, v), ...] (last 20 bars of pday)
        "pd_levels": {},         # sym -> (pdh, pdl)
        "denom": {},             # sym -> float (33-close mean |dClose|)
        "pine_seed": {},         # sym -> (ema9, atr14, prev_close) from last 3 prior days
        "pine_live": {},         # sym -> [ema9, atr14, prev_close, cum_pv, cum_v]
        "tr_seed": {},           # sym -> [float, ...] (last 20 TRs of pday)
        "tr_live": {},           # sym -> [float, ...] (rolling last 14+ TRs)
        "bars_today": {},        # sym -> [[hm, o, h, l, c, v], ...]
        "bars_today_hms": {},    # sym -> set[hm]
        "chart_series": {},      # sym -> [[hm, o, h, l, c, ema, up, lo, vwap], ...]
        "rfac_state": {},        # sym -> [o20, pk, last_c, last_side]
        "pa_state": {},          # (sym, d) -> dict
        "oi_0915": {},           # sym -> {"exp": str, "s": {(strike, leg): oi}}
        "signals": [],           # list[dict]
        "signal_keys": set(),    # set[(sym, side)]
        "last_cut": None,
        "last_bar": None,
        "oi_syms": 0,
    }


_state = _fresh_state()


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _norm_day(raw: str) -> str:
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10]


def _opp_wick_frac(o: float, h: float, l: float, c: float, d: int) -> float:
    rng = h - l
    if rng <= 0:
        return 0.0
    if d == 1:
        return (h - max(o, c)) / rng
    return (min(o, c) - l) / rng


def _atomic_write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(doc, f, separators=(",", ":"), allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def compute_ict_obs_stdlib(
    bars_d: list[tuple[str, str, float, float, float, float, float]],
    atr_mult: float = 1.5,
    disp_bars: int = 3,
    body_mitigation: bool = False,
    require_fvg: bool = False,
) -> tuple[list[tuple[float, float, float, float, str, str]], list[tuple[float, float, float, float, str, str]]]:
    """Pure-stdlib exact port of chart-scout/dec-retest/ob_research.compute_ict_obs.

    bars_d: [(day, hm, o, h, l, c, v), ...]
    Returns (bear_obs, bull_obs) where each item is (low, high, body_low, body_high, day, hm).
    """
    n = len(bars_d)
    if n < 20:
        return [], []
    # Split guard matching ob_research.py
    sp = 0
    for i in range(1, n):
        pc = bars_d[i - 1][5]
        cc = bars_d[i][5]
        if pc > 0 and (cc / pc < 0.65 or cc / pc > 1.55):
            sp = i
    if sp > 0:
        bars_d = bars_d[sp:]
        n = len(bars_d)
        if n < 20:
            return [], []

    o = [b[2] for b in bars_d]
    h = [b[3] for b in bars_d]
    l = [b[4] for b in bars_d]
    c = [b[5] for b in bars_d]

    # Prefix sum of TR for exact rolling 14-bar mean ATR
    cs = [0.0] * (n + 1)
    prev_c = c[0]
    for i in range(n):
        tr = max(h[i] - l[i], abs(h[i] - prev_c), abs(l[i] - prev_c))
        cs[i + 1] = cs[i] + tr
        prev_c = c[i]

    # Suffix extremes for O(1) mitigation check
    suf_max_h = [0.0] * n
    suf_min_l = [0.0] * n
    suf_max_c = [0.0] * n
    suf_min_c = [0.0] * n
    mxh = h[-1]
    mnl = l[-1]
    mxc = c[-1]
    mnc = c[-1]
    for i in range(n - 1, -1, -1):
        if h[i] > mxh:
            mxh = h[i]
        if l[i] < mnl:
            mnl = l[i]
        if c[i] > mxc:
            mxc = c[i]
        if c[i] < mnc:
            mnc = c[i]
        suf_max_h[i] = mxh
        suf_min_l[i] = mnl
        suf_max_c[i] = mxc
        suf_min_c[i] = mnc

    bear_obs: list[tuple[float, float, float, float, str, str]] = []
    bull_obs: list[tuple[float, float, float, float, str, str]] = []

    for i in range(5, n - disp_bars):
        lo_idx = 0 if i < 13 else i - 13
        cnt = i - lo_idx + 1
        a = (cs[i + 1] - cs[lo_idx]) / cnt
        if a <= 0 or not math.isfinite(a):
            continue
        ci = c[i]
        oi = o[i]
        hi = h[i]
        li = l[i]
        if ci > oi:
            fut_min = min(l[i + 1 : i + 1 + disp_bars])
            fut_close = min(c[i + 1 : i + 1 + disp_bars])
            if (oi - fut_min) >= atr_mult * a and fut_close < li:
                if require_fvg:
                    has_fvg = any(
                        l[k - 2] > h[k] and (l[k - 2] - h[k]) > 0.0005 * h[k]
                        for k in range(i + 2, min(n, i + 2 + disp_bars))
                    )
                    if not has_fvg:
                        continue
                check_idx = i + disp_bars + 1
                if check_idx < n:
                    mit_val = suf_max_c[check_idx] if body_mitigation else suf_max_h[check_idx]
                    if mit_val > hi:
                        continue
                bear_obs.append((li, hi, oi, ci, bars_d[i][0], bars_d[i][1]))
        elif ci < oi:
            fut_max = max(h[i + 1 : i + 1 + disp_bars])
            fut_close = max(c[i + 1 : i + 1 + disp_bars])
            if (fut_max - oi) >= atr_mult * a and fut_close > hi:
                if require_fvg:
                    has_fvg = any(
                        l[k] > h[k - 2] and (l[k] - h[k - 2]) > 0.0005 * h[k - 2]
                        for k in range(i + 2, min(n, i + 2 + disp_bars))
                    )
                    if not has_fvg:
                        continue
                check_idx = i + disp_bars + 1
                if check_idx < n:
                    mit_val = suf_min_c[check_idx] if body_mitigation else suf_min_l[check_idx]
                    if mit_val < li:
                        continue
                bull_obs.append((li, hi, ci, oi, bars_d[i][0], bars_d[i][1]))

    return bear_obs, bull_obs


def _load_denoms(day: str, rfac_dir: Path) -> dict[str, float]:
    """Exact 33-close (32-diff) mean(|dClose|) matching VM2 rank.py / rusty_rfac.py."""
    hist: dict[str, dict[str, float]] = defaultdict(dict)
    seed_p = rfac_dir / "seed.json"
    if seed_p.exists() and seed_p.stat().st_size <= 2_000_000:
        try:
            seed = json.loads(seed_p.read_text(encoding="utf-8")).get("symbols", {})
            for sym, mp in seed.items():
                if not isinstance(mp, dict):
                    continue
                su = str(sym).strip().upper()
                for d, v in mp.items():
                    di = _norm_day(d)
                    if di < day and di not in EXCLUDED_DATES and _finite(v) and v > 0:
                        hist[su][di] = float(v)
        except Exception:
            pass
    if rfac_dir.exists():
        for p in sorted(rfac_dir.glob("2026-*.json")):
            di = p.stem
            if di >= day or di in EXCLUDED_DATES or p.stat().st_size > 1_000_000:
                continue
            try:
                recs = json.loads(p.read_text(encoding="utf-8")).get("symbols", {})
                for sym, r in recs.items():
                    if not isinstance(r, dict):
                        continue
                    if str(r.get("last_hm", "")) >= "15:00" and _finite(r.get("last_c")) and r["last_c"] > 0:
                        hist[str(sym).strip().upper()][di] = float(r["last_c"])
            except Exception:
                continue
    out: dict[str, float] = {}
    for sym, mp in hist.items():
        keys = sorted(mp)[-33:]
        if len(keys) >= 11:
            vals = [mp[k] for k in keys]
            den = sum(abs(a - b) for a, b in zip(vals, vals[1:])) / (len(vals) - 1)
            if den > 0 and math.isfinite(den):
                out[sym] = den
    return out


def _load_rfac_prev_hl(day: str, rfac_dir: Path) -> tuple[str | None, dict[str, tuple[float, float]]]:
    """Read most recent prior day's (day_h, day_l) from rusty_rfac_data to cover 15:10-15:25."""
    if not rfac_dir.exists():
        return None, {}
    cands = [p for p in sorted(rfac_dir.glob("2026-*.json")) if p.stem < day and p.stem not in EXCLUDED_DATES]
    if not cands:
        return None, {}
    p = cands[-1]
    out: dict[str, tuple[float, float]] = {}
    try:
        recs = json.loads(p.read_text(encoding="utf-8")).get("symbols", {})
        for sym, r in recs.items():
            if not isinstance(r, dict):
                continue
            dh = r.get("day_h")
            dl = r.get("day_l")
            if _finite(dh) and _finite(dl) and dh > 0 and dl > 0 and dh >= dl:
                out[str(sym).strip().upper()] = (float(dh), float(dl))
    except Exception:
        pass
    return p.stem, out


def merge_obs_with_today(
    prior_obs_pair: tuple[list, list] | None,
    prior_tail: list,
    today_d: list,
) -> tuple[list, list]:
    """Mitigate precomputed prior OBs against today's bars and union with tail+today OBs."""
    if today_d:
        max_h_today = max(b[3] for b in today_d)
        min_l_today = min(b[4] for b in today_d)
    else:
        max_h_today = -1.0
        min_l_today = float("inf")

    p_bear, p_bull = prior_obs_pair if prior_obs_pair else ([], [])
    bear_map: dict[tuple[str, str], tuple] = {}
    bull_map: dict[tuple[str, str], tuple] = {}

    for ob in p_bear:
        # ob = (low, high, body_low, body_high, day, hm)
        if not today_d or max_h_today <= ob[1]:
            bear_map[(ob[4], ob[5])] = ob
    for ob in p_bull:
        if not today_d or min_l_today >= ob[0]:
            bull_map[(ob[4], ob[5])] = ob

    new_bear, new_bull = compute_ict_obs_stdlib(
        list(prior_tail) + list(today_d),
        atr_mult=1.5,
        disp_bars=3,
        body_mitigation=False,
        require_fvg=False,
    )
    for ob in new_bear:
        bear_map[(ob[4], ob[5])] = ob
    for ob in new_bull:
        bull_map[(ob[4], ob[5])] = ob

    return list(bear_map.values()), list(bull_map.values())


def _bucket_of(sym: str) -> int:
    if not sym:
        return 3
    ch = sym[0]
    if ch in "0123456789ABCDE":
        return 0
    if ch in "FGHIJKL":
        return 1
    if ch in "MNOPQR":
        return 2
    return 3


def _load_bars5_prior(
    day: str,
    bars5_path: Path,
) -> tuple[
    dict[str, tuple[list, list]],
    dict[str, list],
    dict[str, tuple[float, float]],
    dict[str, tuple[float, float, float]],
    dict[str, list[float]],
]:
    """Stream bars5.csv.gz in 4 symbol buckets, precomputing prior OBs & keeping only a 20-bar tail.

    Keeps steady-state and peak RSS delta tiny (< 25 MiB on a 1 GB VM).
    Returns (prior_obs, prior_tail, pd_levels, pine_seed, tr_seed).
    """
    prior_obs: dict[str, tuple[list, list]] = {}
    prior_tail: dict[str, list] = {}
    pd_levels: dict[str, tuple[float, float]] = {}
    pine_seed: dict[str, tuple[float, float, float]] = {}
    tr_seed: dict[str, list[float]] = {}
    if not bars5_path.exists():
        return prior_obs, prior_tail, pd_levels, pine_seed, tr_seed

    for bkt in range(4):
        by_sym_day: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
        with gzip.open(bars5_path, "rt", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                sym = str(row.get("sym", "")).strip().upper()
                if not sym or _bucket_of(sym) != bkt:
                    continue
                di = _norm_day(row.get("day", ""))
                if not di or di >= day or di in EXCLUDED_DATES:
                    continue
                hm = str(row.get("hm", "")).strip()[:5]
                if not ("09:15" <= hm <= "15:25"):
                    continue
                try:
                    o = float(row["o"])
                    h = float(row["h"])
                    l = float(row["l"])
                    c = float(row["c"])
                    v = float(row.get("v") or 0.0)
                except (TypeError, ValueError, KeyError):
                    continue
                if o <= 0 or h <= 0 or l <= 0 or c <= 0:
                    continue
                by_sym_day[sym][di].append((di, hm, o, h, l, c, v))

        for sym, dmap in by_sym_day.items():
            ds = sorted(dmap)[-OB_LOOKBACK_DAYS:]
            if not ds:
                continue
            flat: list = []
            for di in ds:
                bars_d = sorted(dmap[di], key=lambda x: x[1])
                dedup: dict[str, tuple] = {}
                for b in bars_d:
                    dedup[b[1]] = b
                for hm in sorted(dedup):
                    flat.append(dedup[hm])

            # Precompute unmitigated prior OBs and discard raw 10-day bars immediately
            prior_obs[sym] = compute_ict_obs_stdlib(
                flat, atr_mult=1.5, disp_bars=3, body_mitigation=False, require_fvg=False
            )

            pday = ds[-1]
            p_bars = [b for b in flat if b[0] == pday]
            if p_bars:
                pd_levels[sym] = (max(b[3] for b in p_bars), min(b[4] for b in p_bars))
                p_sub = p_bars[-20:]
                prior_tail[sym] = list(p_sub)
                trs: list[float] = []
                prev_c = p_sub[0][5]
                for b in p_sub:
                    trs.append(max(b[3] - b[4], abs(b[3] - prev_c), abs(b[4] - prev_c)))
                    prev_c = b[5]
                tr_seed[sym] = trs

            p3_days = set(ds[-3:])
            p3 = [b for b in flat if b[0] in p3_days]
            if p3:
                ema = p3[0][5]
                prev_c = p3[0][5]
                atr = p3[0][3] - p3[0][4]
                for i in range(1, len(p3)):
                    _, _, _, hi, lo, cl, _ = p3[i]
                    ema = EMA_ALPHA * cl + (1.0 - EMA_ALPHA) * ema
                    tr = max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
                    atr = RMA_ALPHA * tr + (1.0 - RMA_ALPHA) * atr
                    prev_c = cl
                pine_seed[sym] = (ema, atr, prev_c)

        del by_sym_day
        gc.collect()

    return prior_obs, prior_tail, pd_levels, pine_seed, tr_seed


def _extract_front_chain_map(chain_rows: list | None) -> dict[str, tuple[str, dict[tuple[float, str], float]]]:
    """Filter chain_rows strictly to front expiry (min expiry str) per symbol.

    Returns sym -> (front_exp, {(strike, leg): oi}).
    """
    if not chain_rows:
        return {}
    by_sym_exp: dict[str, dict[str, dict[tuple[float, str], float]]] = {}
    for r in chain_rows:
        try:
            # r = (cut_ts, sym, expiry, strike, leg, spot, ltp, close_price, oi, prev_oi, vol, ...)
            sym = str(r[1]).strip().upper()
            exp = str(r[2])[:10]
            strike = float(r[3])
            leg = str(r[4]).strip().upper()
            oi = float(r[8] or 0.0)
        except (IndexError, TypeError, ValueError):
            continue
        if not sym or leg not in ("CE", "PE") or not math.isfinite(strike) or not math.isfinite(oi) or oi < 0:
            continue
        by_sym_exp.setdefault(sym, {}).setdefault(exp, {})[(strike, leg)] = oi
    out: dict[str, tuple[str, dict[tuple[float, str], float]]] = {}
    for sym, emap in by_sym_exp.items():
        fexp = min(emap)
        out[sym] = (fexp, emap[fexp])
    return out


def _eval_adaptive_oi(
    sym: str,
    d: int,
    trig_px: float,
    denom_val: float,
    g0: dict[tuple[float, str], float] | None,
    ge: dict[tuple[float, str], float] | None,
) -> tuple[bool, dict[str, Any]]:
    """Strict causal Asymmetric Adaptive Live OI check matching backtest."""
    if not ge or trig_px <= 0:
        return False, {}
    opp, sup = ("CE", "PE") if d == 1 else ("PE", "CE")

    # Find live #1 opposing OI wall within ±6% of trigger price
    wp = [(st, oi) for (st, lg), oi in ge.items() if lg == opp and abs(st - trig_px) / trig_px <= WALL_BAND_PCT]
    if not wp:
        return False, {}
    wp.sort(key=lambda x: (-x[1], x[0]))
    w_st, w_oi = wp[0]
    if w_oi <= 0:
        return False, {}

    # Nearest opposing strike strictly ahead with oi >= 40% of live #1 wall OI
    ahead = [
        (d * (st - trig_px) / trig_px * 100.0, st, oi)
        for (st, lg), oi in ge.items()
        if lg == opp and d * (st - trig_px) > 0 and oi >= SIG_WALL_FRAC * w_oi
    ]
    ahead.sort(key=lambda x: x[0])
    next_wall_dist = float(ahead[0][0]) if ahead else 6.0
    den_pct = (denom_val / trig_px * 100.0) if denom_val > 0 else 0.0
    nw_mult = (next_wall_dist / den_pct) if den_pct > 0 else 0.0

    # Live CE/PE ratio shift within ±4% from 09:15 baseline to current cut
    pcr_shift: float | None = None
    if g0:
        s0 = sum(oi for (st, lg), oi in g0.items() if lg == sup and abs(st - trig_px) / trig_px <= PCR_BAND_PCT)
        o0 = sum(oi for (st, lg), oi in g0.items() if lg == opp and abs(st - trig_px) / trig_px <= PCR_BAND_PCT)
        se = sum(oi for (st, lg), oi in ge.items() if lg == sup and abs(st - trig_px) / trig_px <= PCR_BAND_PCT)
        oe = sum(oi for (st, lg), oi in ge.items() if lg == opp and abs(st - trig_px) / trig_px <= PCR_BAND_PCT)
        if o0 > 0 and oe > 0 and s0 > 0:
            pcr_shift = ((se / oe) - (s0 / o0)) / (s0 / o0) * 100.0

    meta = {
        "wall_st": round(float(w_st), 2),
        "next_wall_dist": round(next_wall_dist, 2),
        "nw_mult": round(nw_mult, 2),
        "dir_pcr_shift": round(pcr_shift, 1) if (pcr_shift is not None and math.isfinite(pcr_shift)) else None,
    }
    if d == 1:
        return (nw_mult >= BULL_NW_MULT_MIN), meta
    return (pcr_shift is not None and math.isfinite(pcr_shift) and pcr_shift >= BEAR_PCR_SHIFT_MIN), meta


def _serialize_oi_0915(oi_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for sym, rec in oi_map.items():
        s_map = rec.get("s") or {}
        if not s_map:
            continue
        out[sym] = {
            "exp": rec.get("exp", ""),
            "s": [[st, lg, oi] for (st, lg), oi in s_map.items() if oi > 0],
        }
    return out


def _deserialize_oi_0915(raw: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out
    for sym, rec in raw.items():
        if not isinstance(rec, dict):
            continue
        s_list = rec.get("s")
        if not isinstance(s_list, list):
            continue
        mp: dict[tuple[float, str], float] = {}
        for item in s_list:
            if isinstance(item, list) and len(item) == 3:
                try:
                    mp[(float(item[0]), str(item[1]))] = float(item[2])
                except (TypeError, ValueError):
                    continue
        if mp:
            out[str(sym)] = {"exp": str(rec.get("exp", "")), "s": mp}
    return out


def _load_day(day: str, bars5_path: Path = BARS5_PATH, rfac_dir: Path = RFAC_DIR, root: Path = ROOT) -> None:
    if _state["day"] == day and _state["ready"]:
        return
    st = _fresh_state(day)
    prior_obs, prior_tail, pd_levels, pine_seed, tr_seed = _load_bars5_prior(day, bars5_path)
    pday_rfac, rfac_hl = _load_rfac_prev_hl(day, rfac_dir)
    # Merge late-session 15:10-15:25 high/low from rusty_rfac_data so PDH/PDL never misses late extremes
    for sym, (dh, dl) in rfac_hl.items():
        if sym in pd_levels:
            pd_levels[sym] = (max(pd_levels[sym][0], dh), min(pd_levels[sym][1], dl))
        else:
            pd_levels[sym] = (dh, dl)
    st["prior_obs"] = prior_obs
    st["prior_tail"] = prior_tail
    st["pd_levels"] = pd_levels
    st["denom"] = _load_denoms(day, rfac_dir)
    st["pine_seed"] = pine_seed
    st["tr_seed"] = tr_seed

    # Restore durable state on same-day restart so restarts never duplicate alerts or lose intraday history
    state_p = root / f"{day}.json"
    if state_p.exists() and state_p.stat().st_size <= 2_000_000:
        try:
            saved = json.loads(state_p.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("date") == day:
                st["signals"] = list(saved.get("signals") or [])[:MAX_SIGNALS_PER_DAY]
                st["signal_keys"] = {
                    (str(x.get("sym", "")).upper(), str(x.get("side", "")).upper())
                    for x in st["signals"]
                    if isinstance(x, dict)
                }
                st["last_cut"] = saved.get("cut")
                st["last_bar"] = saved.get("last_bar")
        except Exception:
            pass

    # Restore internal runtime snapshot if present
    rt_p = root / f"runtime_{day}.json"
    if rt_p.exists() and rt_p.stat().st_size <= 4_000_000:
        try:
            rt = json.loads(rt_p.read_text(encoding="utf-8"))
            if isinstance(rt, dict) and rt.get("date") == day:
                st["pine_live"] = {k: list(v) for k, v in (rt.get("pine_live") or {}).items()}
                st["tr_live"] = {k: list(v) for k, v in (rt.get("tr_live") or {}).items()}
                st["bars_today"] = {k: [list(b) for b in v] for k, v in (rt.get("bars_today") or {}).items()}
                st["bars_today_hms"] = {k: {b[0] for b in v} for k, v in st["bars_today"].items()}
                st["chart_series"] = {k: [list(b) for b in v] for k, v in (rt.get("chart_series") or {}).items()}
                st["rfac_state"] = {k: list(v) for k, v in (rt.get("rfac_state") or {}).items()}
                st["pa_state"] = {
                    (k.split("|")[0], int(k.split("|")[1])): dict(v)
                    for k, v in (rt.get("pa_state") or {}).items()
                    if "|" in k
                }
                st["oi_0915"] = _deserialize_oi_0915(rt.get("oi_0915") or {})
                st["oi_syms"] = len(st["oi_0915"])
        except Exception:
            pass

    st["ready"] = True
    globals()["_state"] = st


def _save_runtime(day: str, root: Path = ROOT) -> None:
    """Persist compact intraday runtime state only during 09:15..11:35 (or when signals exist)."""
    rt = {
        "date": day,
        "pine_live": _state["pine_live"],
        "tr_live": _state["tr_live"],
        "bars_today": _state["bars_today"],
        "chart_series": _state["chart_series"],
        "rfac_state": _state["rfac_state"],
        "pa_state": {f"{s}|{d}": v for (s, d), v in _state["pa_state"].items()},
        "oi_0915": _serialize_oi_0915(_state["oi_0915"]),
    }
    _atomic_write(root / f"runtime_{day}.json", rt)


def _update_mtm(cut_hm: str) -> None:
    """Update MTM / MFE / MAE / SL_HIT (conservative same-bar SL priority) + chart bars for fired signals."""
    for sig in _state["signals"]:
        sym = sig["sym"]
        d = 1 if sig["side"] == "BULL" else -1
        entry_px = float(sig["entry"])
        entry_bar = str(sig["entry_bar"])
        b_today = _state["bars_today"].get(sym) or []
        if entry_px <= 0 or not b_today:
            continue

        # Recompute strictly from entry_bar onward for restart safety & exact SL priority
        post = [b for b in b_today if b[0] >= entry_bar]
        if post:
            mfe = 0.0
            mae = 0.0
            clean1 = False
            clean2 = False
            sl_hit = False
            sl_bar = None
            adv_hit = False
            for b in post:
                hm, _o, hi, lo, cl, _v = b
                fav = (d * ((hi if d == 1 else lo) - entry_px)) / entry_px * 100.0
                adv = (d * (entry_px - (lo if d == 1 else hi))) / entry_px * 100.0
                if fav > mfe:
                    mfe = fav
                if adv > mae:
                    mae = adv
                # Conservative same-bar SL priority
                if not sl_hit and adv >= SL_PCT:
                    sl_hit = True
                    sl_bar = hm
                if not adv_hit and adv >= 0.50:
                    adv_hit = True
                if not adv_hit and not clean1 and fav >= T1_PCT:
                    clean1 = True
                if not adv_hit and not clean2 and fav >= T2_PCT:
                    clean2 = True
            last_c = float(post[-1][4])
            eod = d * (last_c - entry_px) / entry_px * 100.0
            ret = -SL_PCT if sl_hit else eod
            sig["ltp"] = round(last_c, 2)
            sig["mtm_pct"] = round(eod, 2)
            sig["mfe_pct"] = round(max(0.0, mfe), 2)
            sig["mae_pct"] = round(max(0.0, mae), 2)
            sig["r_075"] = round(ret, 2)
            sig["sl_hit"] = bool(sl_hit)
            sig["sl_bar"] = sl_bar
            sig["clean1"] = bool(clean1)
            sig["clean2"] = bool(clean2)
            if sl_hit:
                sig["status"] = "SL_HIT"
            elif mfe >= T2_PCT:
                sig["status"] = "T2_HIT"
            elif mfe >= T1_PCT:
                sig["status"] = "T1_HIT"
            elif cut_hm >= "15:25":
                sig["status"] = "EOD"
            else:
                sig["status"] = "OPEN"

        # Attach live Pine Script chart bars [hm, o, h, l, c, ema9, upper, lower, vwap]
        cs = _state["chart_series"].get(sym) or []
        sig["bars"] = cs[-75:]


def _build_payload(day: str, cut_hm: str, last_bar: str) -> dict[str, Any]:
    sigs = _state["signals"]
    n = len(sigs)
    bulls = sum(1 for s in sigs if s.get("side") == "BULL")
    bears = sum(1 for s in sigs if s.get("side") == "BEAR")
    c1 = sum(1 for s in sigs if s.get("clean1"))
    c2 = sum(1 for s in sigs if s.get("clean2"))
    avg_mfe = round(sum(float(s.get("mfe_pct", 0.0)) for s in sigs) / n, 2) if n else 0.0
    avg_mae = round(sum(float(s.get("mae_pct", 0.0)) for s in sigs) / n, 2) if n else 0.0
    sum_net = round(sum(float(s.get("r_075", 0.0)) - 0.10 for s in sigs), 2) if n else 0.0
    return {
        "source": "scout_v2",
        "cap": "SCOUT_V2",
        "name": "",
        "side": "NEUTRAL",
        "date": day,
        "sig_date": day.replace("-", ""),
        "cut": cut_hm,
        "last_bar": last_bar,
        "ts": int(time.time() * 1000),
        "summary": {
            "total": n,
            "bulls": bulls,
            "bears": bears,
            "clean1_count": c1,
            "clean2_count": c2,
            "avg_mfe": avg_mfe,
            "avg_mae": avg_mae,
            "sum_net": sum_net,
            "oi_syms": int(_state["oi_syms"]),
            "tracked_syms": len(_state["bars_today"]),
        },
        "signals": sigs,
    }


def process_cut(
    cut_ts: datetime,
    candles: dict[str, Any] | None,
    chain_rows: list | None = None,
    levels: dict[str, Any] | None = None,
    *,
    bars5_path: Path = BARS5_PATH,
    rfac_dir: Path = RFAC_DIR,
    root: Path = ROOT,
    persist: bool = True,
) -> tuple[dict[str, Any], int]:
    """Synchronous pure-logic core of Scout V2 for one completed 5m cut.

    Strictly causal: only uses bar_hm = cut_ts - 5min (never current forming bar).
    Returns (payload_dict, new_signals_count).
    """
    day = cut_ts.strftime("%Y-%m-%d")
    cut_hm = cut_ts.strftime("%H:%M")
    bar_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")
    _load_day(day, bars5_path=bars5_path, rfac_dir=rfac_dir, root=root)

    # Fallback PDH/PDL from ocelot `levels` dict only if missing from bars5/rfac
    if levels:
        for raw_sym, lv in levels.items():
            sym = str(raw_sym).strip().upper()
            if sym in _state["pd_levels"] or not isinstance(lv, dict):
                continue
            pdh = lv.get("pdh") or lv.get("prev_high")
            pdl = lv.get("pdl") or lv.get("prev_low")
            if _finite(pdh) and _finite(pdl) and pdh > 0 and pdl > 0:
                _state["pd_levels"][sym] = (float(pdh), float(pdl))

    # Front-expiry OI chain snapshot for current cut (in-memory only)
    live_chain = _extract_front_chain_map(chain_rows)
    if bar_hm <= "09:20" and live_chain:
        is_0915 = (bar_hm == "09:15")
        for sym, (fexp, smap) in live_chain.items():
            if is_0915 or sym not in _state["oi_0915"]:
                _state["oi_0915"][sym] = {"exp": fexp, "s": {k: v for k, v in smap.items() if v > 0}}
        _state["oi_syms"] = len(_state["oi_0915"])

    # Ingest completed 5m cash bars strictly matching bar_hm
    ingested_syms: list[str] = []
    if candles and "09:15" <= bar_hm <= "15:25":
        for raw_sym, candle in candles.items():
            if not isinstance(candle, dict):
                continue
            if str(candle.get("time", "")).strip()[:5] != bar_hm:
                continue
            sym = str(raw_sym).strip().upper()
            if bar_hm in _state["bars_today_hms"].get(sym, set()):
                continue
            o = candle.get("open")
            h = candle.get("high")
            l = candle.get("low")
            c = candle.get("close")
            v = candle.get("volume", candle.get("vol", 0.0))
            if not (_finite(o) and _finite(h) and _finite(l) and _finite(c) and o > 0 and h > 0 and l > 0 and c > 0):
                continue
            vf = float(v) if (_finite(v) and v >= 0) else 0.0
            of, hf, lf, cf = float(o), float(h), float(l), float(c)

            _state["bars_today"].setdefault(sym, []).append([bar_hm, of, hf, lf, cf, vf])
            _state["bars_today_hms"].setdefault(sym, set()).add(bar_hm)

            # Update Pine Script EMA9, Wilder RMA ATR14, and Session VWAP
            pl = _state["pine_live"].get(sym)
            if pl is None:
                seed = _state["pine_seed"].get(sym)
                if seed is not None:
                    ema_prev, atr_prev, prev_c = seed
                    ema_now = EMA_ALPHA * cf + (1.0 - EMA_ALPHA) * ema_prev
                    tr_now = max(hf - lf, abs(hf - prev_c), abs(lf - prev_c))
                    atr_now = RMA_ALPHA * tr_now + (1.0 - RMA_ALPHA) * atr_prev
                else:
                    ema_now = cf
                    atr_now = hf - lf
                cum_pv = ((hf + lf + cf) / 3.0) * vf
                cum_v = vf
            else:
                ema_prev, atr_prev, prev_c, cum_pv, cum_v = pl
                ema_now = EMA_ALPHA * cf + (1.0 - EMA_ALPHA) * ema_prev
                tr_now = max(hf - lf, abs(hf - prev_c), abs(lf - prev_c))
                atr_now = RMA_ALPHA * tr_now + (1.0 - RMA_ALPHA) * atr_prev
                cum_pv += ((hf + lf + cf) / 3.0) * vf
                cum_v += vf
            _state["pine_live"][sym] = [ema_now, atr_now, cf, cum_pv, cum_v]
            upper = ema_now + RIBBON_ATR_MULT * atr_now
            lower = ema_now - RIBBON_ATR_MULT * atr_now
            vwap = (cum_pv / cum_v) if cum_v > 0 else ((hf + lf + cf) / 3.0)
            _state["chart_series"].setdefault(sym, []).append([
                bar_hm,
                round(of, 2), round(hf, 2), round(lf, 2), round(cf, 2),
                round(ema_now, 2), round(upper, 2), round(lower, 2), round(vwap, 2),
            ])

            # Rolling TR deque for simple-mean 14-bar ATR check (trig_atr <= 1.5)
            trs = _state["tr_live"].get(sym)
            if trs is None:
                trs = list(_state["tr_seed"].get(sym) or [])
            prev_c_tr = (
                _state["bars_today"][sym][-2][4]
                if len(_state["bars_today"][sym]) >= 2
                else (_state["pine_seed"][sym][2] if sym in _state["pine_seed"] else cf)
            )
            trs.append(max(hf - lf, abs(hf - prev_c_tr), abs(lf - prev_c_tr)))
            if len(trs) > 25:
                trs = trs[-25:]
            _state["tr_live"][sym] = trs

            # Exact VM2 R.Fac 33d update (09:20 Open anchor, running peak)
            rf_rec = _state["rfac_state"].get(sym)
            if bar_hm == "09:20":
                _state["rfac_state"][sym] = [of, abs(cf - of), cf, 1 if cf >= of else -1]
            elif bar_hm > "09:20" and rf_rec is not None and rf_rec[0] > 0:
                diff = cf - rf_rec[0]
                pk = max(float(rf_rec[1]), abs(diff))
                _state["rfac_state"][sym] = [rf_rec[0], pk, cf, 1 if diff >= 0 else -1]

            ingested_syms.append(sym)

    # Compute Unified Top-6 R.Fac 33d (Bulls + Bears combined into ONE leaderboard)
    ranked_items: list[tuple[float, str, int]] = []
    for sym, rf_rec in _state["rfac_state"].items():
        den = _state["denom"].get(sym)
        if not den or den <= 0 or rf_rec[0] <= 0:
            continue
        rf_val = round(float(rf_rec[1]) / den, 2)
        ranked_items.append((rf_val, sym, int(rf_rec[3])))
    ranked_items.sort(key=lambda x: (-x[0], x[1]))
    u_ranks: dict[tuple[str, int], tuple[int, float]] = {}
    for idx_r, (rf_val, sym, side_rf) in enumerate(ranked_items[:6], 1):
        u_ranks[(sym, side_rf)] = (idx_r, rf_val)

    # Advance PDH/PDL -> Pullback -> Wick-Confirm state machine (09:15 .. 11:25)
    new_sigs = 0
    if "09:15" <= bar_hm <= CONF_END:
        for sym in ingested_syms:
            pd_lv = _state["pd_levels"].get(sym)
            if not pd_lv:
                continue
            pdh, pdl = pd_lv
            bt = _state["bars_today"][sym]
            _hm, o, h, l, c, _v = bt[-1]
            prev_c = bt[-2][4] if len(bt) >= 2 else o
            vwap = float(_state["chart_series"][sym][-1][8])

            for d, lvl in ((1, pdh), (-1, pdl)):
                side = "BULL" if d == 1 else "BEAR"
                if (sym, side) in _state["signal_keys"]:
                    continue
                ps = _state["pa_state"].get((sym, d))
                if ps is None:
                    ps = {
                        "done": False,
                        "cross_hm": None,
                        "body_hi": 0.0,
                        "body_lo": 0.0,
                        "body_wk": 0.0,
                        "body_vwap_ok": False,
                        "pb_hm": None,
                        "pb_hi": 0.0,
                        "pb_lo": 0.0,
                        "wick_lvl": None,
                        "orig_trig": None,
                    }
                    _state["pa_state"][(sym, d)] = ps
                if ps.get("done"):
                    continue

                # Reset completely if candle closes back inside PDH / PDL
                if d * (c - lvl) <= 0:
                    ps["cross_hm"] = None
                    ps["pb_hm"] = None
                    ps["wick_lvl"] = None
                    ps["orig_trig"] = None
                    ps["body_vwap_ok"] = False
                    continue

                # Fresh PDH/PDL body breakout
                if ps["cross_hm"] is None and d * (o - lvl) <= 0 and ((d == 1 and c > o) or (d == -1 and c < o)):
                    ps["cross_hm"] = bar_hm
                    ps["body_hi"] = h
                    ps["body_lo"] = l
                    ps["body_wk"] = _opp_wick_frac(o, h, l, c, d)
                    ps["body_vwap_ok"] = (c >= vwap) if d == 1 else (c <= vwap)

                if ps["cross_hm"] is None:
                    continue

                confirmed = False
                waited_wick = False
                trig_px = 0.0

                if ps["wick_lvl"] is not None:
                    w_lvl = float(ps["wick_lvl"])
                    if d * (c - w_lvl) > 0:
                        if _opp_wick_frac(o, h, l, c, d) > WICK_MAX_FRAC:
                            ps["wick_lvl"] = h if d == 1 else l
                        else:
                            confirmed = True
                            waited_wick = True
                            trig_px = w_lvl
                elif bar_hm > ps["cross_hm"] and ps["pb_hm"] is None:
                    if (d == 1 and (c < o or c < prev_c)) or (d == -1 and (c > o or c > prev_c)):
                        ps["pb_hm"] = bar_hm
                        ps["pb_hi"] = h
                        ps["pb_lo"] = l
                elif ps["pb_hm"] is not None and bar_hm > ps["pb_hm"]:
                    pb_lvl = float(ps["pb_hi"] if d == 1 else ps["pb_lo"])
                    brk_req = (float(ps["body_hi"] if d == 1 else ps["body_lo"])) if float(ps["body_wk"]) > WICK_MAX_FRAC else pb_lvl
                    req_lvl = max(pb_lvl, brk_req) if d == 1 else min(pb_lvl, brk_req)
                    if d * (c - req_lvl) > 0:
                        if _opp_wick_frac(o, h, l, c, d) > WICK_MAX_FRAC:
                            ps["wick_lvl"] = h if d == 1 else l
                            ps["orig_trig"] = bar_hm
                        else:
                            confirmed = True
                            waited_wick = False
                            trig_px = req_lvl
                            ps["orig_trig"] = bar_hm
                    if not confirmed and ((d == 1 and c < float(ps["pb_lo"])) or (d == -1 and c > float(ps["pb_hi"]))):
                        ps["pb_hm"] = bar_hm
                        ps["pb_hi"] = h
                        ps["pb_lo"] = l

                if not confirmed:
                    continue

                # Once confirmed, lock this side for the day (matches backtest `break`)
                ps["done"] = True
                if not (CONF_START <= bar_hm <= CONF_END):
                    continue
                if len(_state["signals"]) >= MAX_SIGNALS_PER_DAY:
                    continue

                # Gate 1: Pine Script Session VWAP alignment on BOTH breakout & confirm bars
                conf_vwap_ok = (c >= vwap) if d == 1 else (c <= vwap)
                if not (ps["body_vwap_ok"] and conf_vwap_ok):
                    continue

                # Gate 2: Confirming candle not climax (<= 1.5 * ATR14 simple mean TR)
                trs = _state["tr_live"].get(sym) or []
                atr14 = sum(trs[-14:]) / len(trs[-14:]) if trs else 0.0
                trig_atr = ((h - l) / atr14) if atr14 > 0 else 99.0
                if trig_atr > TRIG_ATR_MAX:
                    continue

                # Gate 3: Unified Top-6 R.Fac 33d
                rk_info = u_ranks.get((sym, d))
                if rk_info is None:
                    continue
                u_rank, u_rfac = rk_info

                # Gate 4: 0 opposing 5m ICT displacement OB within +2.0% ahead (precomputed 10d prior + intraday)
                entry_px = c
                if entry_px <= 0:
                    continue
                today_d = [(day, bx[0], bx[1], bx[2], bx[3], bx[4], bx[5]) for bx in bt]
                bear_obs, bull_obs = merge_obs_with_today(
                    _state["prior_obs"].get(sym),
                    _state["prior_tail"].get(sym) or [],
                    today_d,
                )
                opp_obs = bear_obs if d == 1 else bull_obs
                ob2 = 0
                for (ob_lo, ob_hi, _bl, _bh, _od, _oh) in opp_obs:
                    if d == 1 and ob_hi > entry_px:
                        if max(0.0, (ob_lo - entry_px) / entry_px * 100.0) <= OB_WINDOW_PCT:
                            ob2 += 1
                    elif d == -1 and ob_lo < entry_px:
                        if max(0.0, (entry_px - ob_hi) / entry_px * 100.0) <= OB_WINDOW_PCT:
                            ob2 += 1
                if ob2 > 0:
                    continue

                # Gate 5: Adaptive Asymmetric Live OI (front expiry, strictly causal)
                g0_rec = _state["oi_0915"].get(sym)
                ge_rec = live_chain.get(sym)
                g0 = g0_rec.get("s") if g0_rec else None
                ge = ge_rec[1] if ge_rec else None
                # Guard: keep expiry consistent between 09:15 baseline and live cut
                if g0_rec and ge_rec and g0_rec.get("exp") and ge_rec[0] and g0_rec["exp"] != ge_rec[0]:
                    g0 = None
                oi_ok, oi_meta = _eval_adaptive_oi(sym, d, trig_px, float(_state["denom"].get(sym, 0.0)), g0, ge)
                if not oi_ok:
                    continue

                sl_px = entry_px * (1.0 - (SL_PCT / 100.0) * d)
                t1_px = entry_px * (1.0 + (T1_PCT / 100.0) * d)
                t2_px = entry_px * (1.0 + (T2_PCT / 100.0) * d)

                sig = {
                    "id": f"scout_v2:{day}:{sym}:{side}",
                    "sym": sym,
                    "side": side,
                    "u_rank": int(u_rank),
                    "u_rfac": float(u_rfac),
                    "date": day,
                    "body_bar": str(ps["cross_hm"]),
                    "pb_bar": str(ps["pb_hm"]),
                    "orig_trig": str(ps["orig_trig"] or bar_hm),
                    "conf_bar": bar_hm,
                    "entry_bar": cut_hm,
                    "waited_wick": bool(waited_wick),
                    "level": round(float(lvl), 2),
                    "trigger": round(float(trig_px), 2),
                    "entry": round(float(entry_px), 2),
                    "ltp": round(float(entry_px), 2),
                    "sl_px": round(float(sl_px), 2),
                    "t1_px": round(float(t1_px), 2),
                    "t2_px": round(float(t2_px), 2),
                    "trig_atr": round(float(trig_atr), 2),
                    "vwap": round(float(vwap), 2),
                    "ob_all": len(opp_obs),
                    "wall_st": oi_meta.get("wall_st"),
                    "next_wall_dist": oi_meta.get("next_wall_dist"),
                    "nw_mult": oi_meta.get("nw_mult"),
                    "dir_pcr_shift": oi_meta.get("dir_pcr_shift"),
                    "status": "OPEN",
                    "mtm_pct": 0.0,
                    "mfe_pct": 0.0,
                    "mae_pct": 0.0,
                    "r_075": 0.0,
                    "sl_hit": False,
                    "sl_bar": None,
                    "clean1": False,
                    "clean2": False,
                    "bars": list(_state["chart_series"][sym][-75:]),
                }
                _state["signals"].append(sig)
                _state["signal_keys"].add((sym, side))
                new_sigs += 1

    # Always update live MTM, SL/T1/T2 status, and Pine Script chart bars for fired signals
    _update_mtm(cut_hm)
    _state["last_cut"] = cut_hm
    _state["last_bar"] = bar_hm
    payload = _build_payload(day, cut_hm, bar_hm)

    if persist:
        _atomic_write(root / f"{day}.json", payload)
        if cut_hm <= "11:35" or _state["signals"]:
            _save_runtime(day, root=root)

    return payload, new_sigs


async def _publish_ords(client: Any, cfg: dict[str, Any] | None, ords_token: Any, payload: dict[str, Any]) -> bool:
    if not cfg or client is None or ords_token is None:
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
    doc: dict[str, Any] | None,
    candles: dict[str, Any] | None,
    cfg: dict[str, Any] | None,
    ords_token: Any,
    chain_rows: list | None = None,
    levels: dict[str, Any] | None = None,
) -> str:
    """Fail-open 5m cut hook called from ocelot.py inside publish_rusty()."""
    cut_hm = cut_ts.strftime("%H:%M")
    payload, new_sigs = process_cut(
        cut_ts,
        candles,
        chain_rows=chain_rows,
        levels=levels,
        persist=True,
    )
    pub = False
    if "09:55" <= cut_hm <= "15:35" and (cut_hm <= "11:35" or payload["signals"]):
        pub = await _publish_ords(client, cfg, ords_token, payload)
    return f"cut={cut_hm} bar={payload['last_bar']} new={new_sigs} tot={payload['summary']['total']} oi={payload['summary']['oi_syms']} ords={pub}"
