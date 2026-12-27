"""Kairos-Neo V2 — 1-Lot Paper Options Engine Powered by Live Neo-Carbon V2 Dynamic Signals.

Upgraded to the 72-session verified Neo-Carbon V2 Dynamic + Kairos champion spec:
  - Primary Exit  : Asymmetric Adaptive Trail — BULL uses OPT_EMA13_SPIKELOCK_50_20 [5m], BEAR uses
                    OPT_EMA9_SPIKELOCK_50_20 [5m] (+50% arm / -20% giveback + 15s BID SL)
  - Shadow A      : OPT_EMA13_SL20 [5m]
  - Shadow B      : OPT_ST10_2.0 [3m] (SuperTrend(10, 2.0) on 3m option candles)
  - Shadow C      : OPT_EMA9_SL20 [5m] (pure EMA9 without SpikeLock)

Hardened Live Microstructure & Regime Safety Guardrails:
  1. Front-Month DTE >= 2 Only (`MIN_DTE = 2`, No Next-Month Roll): Nearest-ATM strike picker argmin(|strike - spot|)
     on the front active monthly expiry when DTE >= 2 calendar days; skips E-1 & expiry day (DTE < 2, heavy delivery
     margin & theta cliff) instead of rolling into low-gamma DTE 28–36 next-month contracts.
  2. Tight Spread & Liquidity Guard (`MAX_SPREAD_PCT = 2.0%`):
       - bid > 0 and ask > 0 and ask >= bid
       - (ask - bid) / mid <= 2.0% (MAX_SPREAD_PCT = 2.0)
       - ask >= 2.0 (hard floor; flags WARN_CHEAP if ask < 3.0)
       - preceding 5m option volume >= 5 * lot_size
  3. Portfolio Concurrency & Daily Loss Circuit Breaker:
       - Max 3 concurrent open primary positions (`MAX_CONCURRENT_POS = 3`; else `SKIP_RISK:MAX_OPEN_3`).
       - Daily Circuit Breaker: halts new entries for the rest of the session (`SKIP_RISK:DAILY_CIRCUIT_BREAKER`)
         if today's closed primary trades hit >= 2 full stops (`net_pct <= -18.0%` or `DISASTER_SL_20` / `FLASH_SL_25`)
         OR cumulative realized `sum(net_inr) <= -35%` of mean 1-lot slot capital.
  4. Zero-volume phantom-bar guard + SIEMENS overhead-EMA guard + 15s live-BID -20% (2-poll) / -25% flash SL.
  5. True post-charge reporting: net_pct = (net_inr / cap_inr) * 100, separate in_trade_mae_pct and eod_mae_pct.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

IST = timezone(timedelta(hours=5, minutes=30))
SOURCE = "kairos_neo"
CAP = "KAIROS_NEO"
ENGINE_VERSION = "kairos-neo-v2-paper"

OCELOT_DIR = Path(os.environ.get("OCELOT_DIR", "/home/ubuntu/ocelot"))
DATA_DIR = OCELOT_DIR / "kairos_neo_data"
TOKENS_PATH = OCELOT_DIR / "tokens.json"
INSTRUMENT_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"

# --- Strategy & Regime Safety Constants ---
MIN_DTE = 2                   # Front-month DTE >= 2 only (skip DTE 0-1 E-1/expiry; no DTE 26+ next-month roll)
MAX_SPREAD_PCT = 2.0          # tightened to 2.0% round-trip spread guard
MIN_ASK_HARD = 2.0            # INR hard floor
WARN_CHEAP_ASK = 3.0          # INR warning flag
MIN_PREV_5M_LOTS = 5          # anti-phantom-bar volume gate

MAX_CONCURRENT_POS = 3        # max simultaneous open positions
DAILY_MAX_FULL_STOPS = 2      # halt new entries after 2 full stops in one day
FULL_STOP_NET_PCT = -18.0     # threshold counting as a full stop
DAILY_LOSS_CAP_FRAC = -0.35   # -35% of mean 1-lot slot capital halts new entries for the day

HARD_SL_PCT = -20.0           # -20% on option bid (2 consecutive 15s polls)
FLASH_SL_PCT = -25.0          # -25% on option bid (immediate 1-poll exit)
SL_CONFIRM_POLLS = 2

SPIKE_LOCK_ARM_PCT = 50.0     # Primary exit (+50% arm / -20% off peak giveback)
SPIKE_LOCK_GIVEBACK = 0.20

EOD_SQUARE_OFF_IST = "15:15"
SESSION_START_HM = "09:15"
SESSION_END_EXCL_HM = "15:30"  # Strictly clip Upstox 15:30-15:44 post-close bars!

_state: dict[str, Any] = {
    "day": None,
    "positions": [],          # active + closed primary trades (with embedded shadow_a/b/c)
    "skipped": [],            # SKIP_LIQ / SKIP_NO_CONTRACT / SKIP_RISK audit log
    "seen_sig_ids": set(),    # Neo signal IDs already processed
    "inst_cache_day": None,
    "inst_cache": {},         # (sym, leg) -> [(expiry_iso, strike, lot_size, instrument_key, tsym), ...]
}


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def _hm_to_min(hm: str) -> int:
    return int(hm[:2]) * 60 + int(hm[3:5])


def _min_to_hm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def _dte_days(day_iso: str, expiry_iso: str | None) -> int | None:
    if not expiry_iso:
        return None
    try:
        return (date.fromisoformat(str(expiry_iso)[:10]) - date.fromisoformat(str(day_iso)[:10])).days
    except ValueError:
        return None


def calc_nse_option_charges(entry_px: float, exit_px: float, qty: int) -> float:
    """Exact NSE stock-option round-trip charges (₹40 brokerage + STT + exch + SEBI + stamp + GST)."""
    buy_val = entry_px * qty
    sell_val = exit_px * qty
    turnover = buy_val + sell_val
    brokerage = 40.0
    stt = 0.001 * sell_val
    exch = 0.0003503 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brokerage + exch + sebi)
    return round(brokerage + stt + exch + sebi + stamp + gst, 2)


def clip_session_1m_candles(candles_1m: list | None) -> list[list]:
    """Strictly retain 09:15 <= hm < 15:30 IST ascending candles (drops Upstox 15:30-15:44 post-close bars)."""
    if not candles_1m:
        return []
    kept = []
    for row in candles_1m:
        if not row or len(row) < 5:
            continue
        ts = str(row[0])
        hm = ts[11:16] if len(ts) >= 16 else ts[:5]
        if SESSION_START_HM <= hm < SESSION_END_EXCL_HM:
            kept.append(row)
    kept.sort(key=lambda r: str(r[0]))
    return kept


def resample_bars(candles_1m: list, tf_min: int) -> list[dict[str, Any]]:
    """Resample strictly clipped 1m candles into session-anchored tf_min OHLCV bars."""
    clipped = clip_session_1m_candles(candles_1m)
    buckets: dict[int, list] = {}
    for row in clipped:
        ts = str(row[0])
        hm = ts[11:16] if len(ts) >= 16 else ts[:5]
        m = _hm_to_min(hm)
        b = 555 + ((m - 555) // tf_min) * tf_min  # 555 = 09:15
        buckets.setdefault(b, []).append(row)
    out = []
    for b in sorted(buckets.keys()):
        g = buckets[b]
        o, h, l, c = float(g[0][1]), max(float(r[2]) for r in g), min(float(r[3]) for r in g), float(g[-1][4])
        v = sum(float(r[5] or 0.0) for r in g if len(r) > 5)
        out.append({
            "hm": _min_to_hm(b),
            "close_hm": _min_to_hm(b + tf_min),
            "o": o, "h": h, "l": l, "c": c, "v": v,
        })
    return out


def compute_ema_series(bars: list[dict[str, Any]], period: int, live_mid: float | None = None) -> tuple[list[float], list[bool]]:
    """Session-seeded EMA on option bars with zero-volume carry-forward guard."""
    if not bars:
        return [], []
    k = 2.0 / (period + 1.0)
    emas: list[float] = []
    stales: list[bool] = []
    prev_px = float(bars[0]["c"])
    for idx, b in enumerate(bars):
        vol = float(b.get("v") or 0.0)
        is_stale = vol <= 0
        if is_stale:
            if idx == len(bars) - 1 and live_mid is not None and live_mid > 0:
                px = float(live_mid)
            else:
                px = prev_px
        else:
            px = float(b["c"])
            prev_px = px
        if idx == 0:
            emas.append(px)
        else:
            emas.append(px * k + emas[-1] * (1.0 - k))
        stales.append(is_stale)
    return emas, stales


def compute_supertrend(bars: list[dict[str, Any]], period: int = 10, mult: float = 2.0) -> list[int]:
    """Standard Wilder SuperTrend(period, mult) returning +1 (bull) or -1 (bear) per bar."""
    n = len(bars)
    if n == 0:
        return []
    h = [float(b["h"]) for b in bars]
    l = [float(b["l"]) for b in bars]
    c = [float(b["c"]) for b in bars]
    tr = [h[0] - l[0]]
    for i in range(1, n):
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    atr = [tr[0]]
    alpha = 1.0 / period
    for i in range(1, n):
        atr.append(alpha * tr[i] + (1.0 - alpha) * atr[-1])
    up = [0.0] * n
    dn = [0.0] * n
    dirs = [1] * n
    for i in range(n):
        hl2 = 0.5 * (h[i] + l[i])
        bu = hl2 + mult * atr[i]
        bd = hl2 - mult * atr[i]
        if i == 0:
            up[i], dn[i], dirs[i] = bu, bd, 1
        else:
            up[i] = bu if (bu < up[i - 1] or c[i - 1] > up[i - 1]) else up[i - 1]
            dn[i] = bd if (bd > dn[i - 1] or c[i - 1] < dn[i - 1]) else dn[i - 1]
            if dirs[i - 1] == 1:
                dirs[i] = -1 if c[i] < dn[i] else 1
            else:
                dirs[i] = 1 if c[i] > up[i] else -1
    return dirs


def select_nearest_atm_contract(
    contracts: list[dict[str, Any]],
    spot: float,
    day_iso: str,
    min_dte: int = MIN_DTE,
) -> dict[str, Any] | None:
    """Select nearest-ATM contract on front active expiry ONLY if front DTE >= min_dte (skip DTE < min_dte, no next-month roll)."""
    if not contracts or spot <= 0:
        return None
    active = []
    for c in contracts:
        exp = str(c.get("expiry") or "")[:10]
        dte = _dte_days(day_iso, exp)
        strike = float(c.get("strike") or 0.0)
        if dte is None or dte < 0 or strike <= 0:
            continue
        active.append((exp, dte, abs(strike - spot), strike, c))
    if not active:
        return None
    front_exp = min(v[0] for v in active)
    same_exp = [v for v in active if v[0] == front_exp]
    front_dte = same_exp[0][1]
    if front_dte < min_dte:
        return None
    same_exp.sort(key=lambda v: (v[2], v[3]))
    best = dict(same_exp[0][4])
    best["dte"] = front_dte
    return best


def check_entry_liquidity_gates(
    bid: float | None,
    ask: float | None,
    prev_5m_vol: float,
    lot_size: int,
    max_spread_pct: float = MAX_SPREAD_PCT,
    min_ask_hard: float = MIN_ASK_HARD,
    min_prev_5m_lots: int = MIN_PREV_5M_LOTS,
) -> tuple[bool, str | None, list[str], float | None]:
    """Validate 4 mandatory entry microstructure gates (with tightened 2.0% spread guard)."""
    warnings: list[str] = []
    if bid is None or ask is None or not _finite(bid) or not _finite(ask) or bid <= 0 or ask <= 0 or ask < bid:
        return False, "SKIP_LIQ:INVALID_BOOK", warnings, None
    mid = 0.5 * (float(bid) + float(ask))
    spread_pct = round(((float(ask) - float(bid)) / mid) * 100.0, 2) if mid > 0 else 999.0
    if spread_pct > max_spread_pct:
        return False, f"SKIP_LIQ:SPREAD_{spread_pct:.2f}%", warnings, spread_pct
    if float(ask) < min_ask_hard:
        return False, f"SKIP_LIQ:ASK_{ask:.2f}<{min_ask_hard:.2f}", warnings, spread_pct
    if float(ask) < WARN_CHEAP_ASK:
        warnings.append("WARN_CHEAP")
    min_vol = max(1, int(lot_size)) * int(min_prev_5m_lots)
    if float(prev_5m_vol or 0.0) < min_vol:
        return False, f"SKIP_LIQ:VOL_{int(prev_5m_vol or 0)}<{min_vol}", warnings, spread_pct
    return True, None, warnings, spread_pct


def check_portfolio_risk_gates(
    positions: list[dict[str, Any]],
    max_concurrent: int = MAX_CONCURRENT_POS,
    max_full_stops: int = DAILY_MAX_FULL_STOPS,
    loss_cap_frac: float = DAILY_LOSS_CAP_FRAC,
) -> tuple[bool, str | None]:
    """Enforce MaxConcurrent = 3 and Daily Loss Circuit Breaker (-35% slot cap OR 2 full stops)."""
    open_n = sum(1 for p in positions if (p.get("primary") or {}).get("status") == "OPEN")
    if open_n >= max_concurrent:
        return False, f"SKIP_RISK:MAX_OPEN_{max_concurrent}"

    closed = [p for p in positions if (p.get("primary") or {}).get("status") == "CLOSED"]
    if not closed:
        return True, None

    full_stops = 0
    net_inr_sum = 0.0
    caps: list[float] = []
    for p in closed:
        pr = p["primary"]
        net_pct = float(pr.get("net_pct") or 0.0)
        rsn = str(pr.get("exit_reason") or "")
        if net_pct <= FULL_STOP_NET_PCT or rsn in ("DISASTER_SL_20", "FLASH_SL_25"):
            full_stops += 1
        net_inr_sum += float(pr.get("net_inr") or 0.0)
        cap = float(p.get("cap_inr") or 0.0)
        if cap > 0:
            caps.append(cap)

    if full_stops >= max_full_stops:
        return False, f"SKIP_RISK:DAILY_CB_{full_stops}_STOPS"

    if caps:
        avg_slot_cap = sum(caps) / len(caps)
        if avg_slot_cap > 0 and net_inr_sum <= loss_cap_frac * avg_slot_cap:
            return False, "SKIP_RISK:DAILY_CB_LOSS_35PCT"

    return True, None


def evaluate_disaster_sl_tick(
    tracker: dict[str, Any],
    entry_fill: float,
    live_bid: float | None,
    hm_now: str,
) -> str | None:
    """15s disaster SL evaluated strictly on LIVE BID (never LTP)."""
    if entry_fill <= 0:
        return None
    if hm_now >= EOD_SQUARE_OFF_IST:
        return "EOD_1515"
    if live_bid is None or not _finite(live_bid) or live_bid <= 0:
        return None
    ret_pct = (float(live_bid) / entry_fill - 1.0) * 100.0
    tracker["last_opt_bid"] = round(float(live_bid), 2)
    tracker["last_opt_ret_pct"] = round(ret_pct, 2)
    tracker["peak_bid"] = round(max(float(tracker.get("peak_bid") or entry_fill), float(live_bid)), 2)
    tracker["peak_pct"] = round((tracker["peak_bid"] / entry_fill - 1.0) * 100.0, 2)

    if ret_pct <= FLASH_SL_PCT:
        tracker["sl_streak"] = int(tracker.get("sl_streak") or 0) + 1
        return "FLASH_SL_25"
    if ret_pct <= HARD_SL_PCT:
        streak = int(tracker.get("sl_streak") or 0) + 1
        tracker["sl_streak"] = streak
        if streak >= SL_CONFIRM_POLLS:
            return "DISASTER_SL_20"
        return None
    tracker["sl_streak"] = 0
    return None


def evaluate_ema_exit_on_bar(
    tracker: dict[str, Any],
    bar: dict[str, Any],
    ema_val: float,
    is_stale: bool,
    live_bid: float | None,
    enable_spike_lock: bool = False,
    entry_fill: float = 0.0,
) -> str | None:
    """Evaluate completed 5m option bar against hardened EMA(9) / EMA(13) + optional SpikeLock(50/20)."""
    bar_hm = str(bar["hm"])
    entry_bar_hm = str(tracker.get("entry_bar_hm") or "")
    if bar_hm < entry_bar_hm:
        return None
    if bar_hm >= EOD_SQUARE_OFF_IST:
        return "EOD_1515"

    o_open = float(bar["o"])
    o_high = float(bar["h"])
    o_close = float(bar["c"])

    bars_held = int(tracker.get("bars_held") or 0)
    last_eval_hm = str(tracker.get("last_eval_hm") or "")
    if bar_hm == last_eval_hm:
        return None
    tracker["last_eval_hm"] = bar_hm

    if enable_spike_lock and entry_fill > 0:
        prev_peak = float(tracker.get("peak_bid") or entry_fill)
        prev_peak_pct = (prev_peak / entry_fill - 1.0) * 100.0
        if prev_peak_pct >= SPIKE_LOCK_ARM_PCT:
            lock_floor = prev_peak * (1.0 - SPIKE_LOCK_GIVEBACK)
            check_px = float(live_bid) if (live_bid and live_bid > 0) else o_close
            if check_px <= lock_floor:
                return "SPIKE_LOCK_50_20"
        tracker["peak_bid"] = round(max(prev_peak, o_high), 2)
        tracker["peak_pct"] = round((tracker["peak_bid"] / entry_fill - 1.0) * 100.0, 2)

    if o_close >= ema_val and not is_stale:
        tracker["armed_above_ema"] = True
    armed = bool(tracker.get("armed_above_ema"))

    if bars_held == 0:
        tracker["bars_held"] = 1
        return None

    tracker["bars_held"] = bars_held + 1

    if is_stale:
        if live_bid is not None and live_bid > 0 and live_bid < ema_val:
            return "EMA_STALE_BID_BRK"
        return None

    if not armed and bars_held in (1, 2) and o_close > o_open:
        return None

    if o_close < ema_val:
        return "OPT_EMA_BRK"
    return None


def evaluate_st_exit_on_bar(
    tracker: dict[str, Any],
    bar: dict[str, Any],
    st_dir: int,
) -> str | None:
    """Shadow B: 3m option SuperTrend(10, 2.0) exit."""
    bar_hm = str(bar["hm"])
    if bar_hm < str(tracker.get("entry_bar_hm") or ""):
        return None
    if bar_hm >= EOD_SQUARE_OFF_IST:
        return "EOD_1515"
    if bar_hm == str(tracker.get("last_eval_hm") or ""):
        return None
    tracker["last_eval_hm"] = bar_hm
    bars_held = int(tracker.get("bars_held") or 0)
    tracker["bars_held"] = bars_held + 1
    if bars_held == 0:
        return None
    if float(bar.get("v") or 0.0) <= 0:
        return None
    if int(st_dir) == -1:
        return "OPT_ST10_2_FLIP"
    return None


def _finalize_tracker(
    tracker: dict[str, Any],
    entry_fill: float,
    lot_size: int,
    exit_bid: float,
    exit_ask: float | None,
    exit_hm: str,
    reason: str,
) -> None:
    """Close a primary or shadow tracker with true post-charge net_pct."""
    if tracker.get("status") == "CLOSED":
        return
    exit_fill = round(max(0.05, float(exit_bid)), 2)
    qty = int(lot_size)
    cap_inr = round(entry_fill * qty, 2)
    charges = calc_nse_option_charges(entry_fill, exit_fill, qty)
    gross_inr = round((exit_fill - entry_fill) * qty, 2)
    net_inr = round(gross_inr - charges, 2)
    net_pct = round((net_inr / cap_inr) * 100.0, 2) if cap_inr > 0 else 0.0
    ex_sp = None
    if exit_ask and exit_ask >= exit_fill and exit_fill > 0:
        mid = 0.5 * (exit_fill + float(exit_ask))
        ex_sp = round(((float(exit_ask) - exit_fill) / mid) * 100.0, 2)
    tracker.update({
        "status": "CLOSED",
        "exit_hm": exit_hm,
        "exit_bid": exit_fill,
        "exit_ask": round(float(exit_ask), 2) if exit_ask else None,
        "exit_spread_pct": ex_sp,
        "exit_reason": reason,
        "charges_inr": charges,
        "gross_inr": gross_inr,
        "net_inr": net_inr,
        "net_pct": net_pct,
    })


def _update_mae_mfe(pos: dict[str, Any], live_bid: float | None) -> None:
    """Track separate in-trade MAE/MFE vs full-day post-entry EOD MAE/MFE."""
    entry_fill = float(pos.get("entry_fill") or 0.0)
    if entry_fill <= 0 or live_bid is None or live_bid <= 0:
        return
    ret = (float(live_bid) / entry_fill - 1.0) * 100.0
    pos["eod_mae_pct"] = round(min(float(pos.get("eod_mae_pct") or 0.0), ret), 2)
    pos["eod_mfe_pct"] = round(max(float(pos.get("eod_mfe_pct") or 0.0), ret), 2)
    if pos["primary"]["status"] == "OPEN":
        pos["in_trade_mae_pct"] = round(min(float(pos.get("in_trade_mae_pct") or 0.0), ret), 2)
        pos["in_trade_mfe_pct"] = round(max(float(pos.get("in_trade_mfe_pct") or 0.0), ret), 2)


def _load_upstox_token() -> str | None:
    if not TOKENS_PATH.exists():
        return None
    try:
        raw = json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
        items = raw if isinstance(raw, list) else [raw]
        for item in items:
            if isinstance(item, str) and len(item) > 20:
                return item.strip()
            if isinstance(item, dict):
                for k in ("access_token", "token", "upstox_token"):
                    v = item.get(k)
                    if isinstance(v, str) and len(v) > 20:
                        return v.strip()
    except Exception:
        return None
    return None


def _ensure_day_state(day: str) -> None:
    if _state["day"] == day:
        return
    positions, skipped, seen = [], [], set()
    fp = DATA_DIR / f"{day}.json"
    if fp.exists():
        try:
            saved = json.loads(fp.read_text(encoding="utf-8"))
            positions = list(saved.get("positions") or [])
            skipped = list(saved.get("skipped") or [])
            seen = set(saved.get("seen_sig_ids") or [])
        except Exception:
            pass
    _state.update({
        "day": day,
        "positions": positions,
        "skipped": skipped,
        "seen_sig_ids": seen,
    })


def _save_day_state(day: str) -> None:
    _atomic_write(
        DATA_DIR / f"{day}.json",
        {
            "day": day,
            "version": ENGINE_VERSION,
            "positions": _state["positions"],
            "skipped": _state["skipped"],
            "seen_sig_ids": sorted(_state["seen_sig_ids"]),
        },
    )


async def _ensure_inst_cache(client: Any, day: str) -> dict[tuple[str, str], list[dict[str, Any]]]:
    if _state["inst_cache_day"] == day and _state["inst_cache"]:
        return _state["inst_cache"]
    r = await client.get(INSTRUMENT_URL, timeout=60)
    rows = json.loads(gzip.decompress(r.content).decode("utf-8"))
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for x in rows:
        if x.get("segment") != "NSE_FO":
            continue
        sym = str(x.get("underlying_symbol") or "").upper()
        leg = str(x.get("instrument_type") or "").upper()
        e_ms = x.get("expiry")
        if not (sym and leg in ("CE", "PE") and e_ms):
            continue
        e_iso = datetime.fromtimestamp(e_ms / 1000.0, IST).date().isoformat()
        if e_iso <= day:
            continue
        out.setdefault((sym, leg), []).append({
            "expiry": e_iso,
            "strike": float(x.get("strike_price") or 0.0),
            "lot_size": int(x.get("lot_size") or 0),
            "instrument_key": x.get("instrument_key"),
            "trading_symbol": x.get("trading_symbol"),
        })
    _state["inst_cache_day"] = day
    _state["inst_cache"] = out
    return out


async def _fetch_option_1m_candles(client: Any, token: str, ikey: str) -> list[list]:
    enc = urllib.parse.quote(ikey, safe="")
    url = f"https://api.upstox.com/v3/historical-candle/intraday/{enc}/minutes/1"
    r = await client.get(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}, timeout=8)
    if r.status_code != 200:
        return []
    candles = ((r.json() or {}).get("data") or {}).get("candles") or []
    return clip_session_1m_candles(candles)


async def _fetch_option_quotes(client: Any, token: str, ikeys: list[str]) -> dict[str, dict[str, float | None]]:
    if not ikeys:
        return {}
    url = "https://api.upstox.com/v2/market-quote/quotes"
    r = await client.get(
        url,
        params={"instrument_key": ",".join(ikeys)},
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        timeout=8,
    )
    if r.status_code != 200:
        return {}
    data = (r.json() or {}).get("data") or {}
    out: dict[str, dict[str, float | None]] = {}
    for _, q in data.items():
        if not isinstance(q, dict):
            continue
        ikey = str(q.get("instrument_token") or "")
        depth = q.get("depth") or {}
        buys = depth.get("buy") or []
        sells = depth.get("sell") or []
        bid = float(buys[0]["price"]) if buys and buys[0].get("price") else None
        ask = float(sells[0]["price"]) if sells and sells[0].get("price") else None
        ltp = float(q.get("last_price")) if q.get("last_price") else None
        if ikey:
            out[ikey] = {"bid": bid, "ask": ask, "ltp": ltp}
    return out


def _open_position_record(
    day: str,
    hm_now: str,
    sig: dict[str, Any],
    contract: dict[str, Any],
    bid: float,
    ask: float,
    spread_pct: float,
    warnings: list[str],
) -> dict[str, Any]:
    entry_fill = round(float(ask), 2)
    lot = int(contract["lot_size"])
    cap_inr = round(entry_fill * lot, 2)

    def _mk_tracker(name: str, bar_hm: str) -> dict[str, Any]:
        return {
            "name": name,
            "status": "OPEN",
            "entry_bar_hm": bar_hm,
            "last_eval_hm": "",
            "bars_held": 0,
            "armed_above_ema": False,
            "sl_streak": 0,
            "peak_bid": entry_fill,
            "peak_pct": 0.0,
            "last_opt_bid": round(float(bid), 2),
            "last_opt_ret_pct": round((float(bid) / entry_fill - 1.0) * 100.0, 2),
        }

    side_u = str(sig["side"]).upper()
    primary_name = "OPT_EMA13_SPIKELOCK_50_20" if side_u == "BULL" else "OPT_EMA9_SPIKELOCK_50_20"
    return {
        "id": f"kneo:{day}:{sig['sym']}:{side_u}",
        "neo_id": sig.get("id"),
        "date": day,
        "sig_hm": sig.get("hm"),
        "entry_hm": hm_now,
        "sym": str(sig["sym"]).upper(),
        "side": side_u,
        "leg": "CE" if side_u == "BULL" else "PE",
        "trading_symbol": contract["trading_symbol"],
        "instrument_key": contract["instrument_key"],
        "expiry": contract["expiry"],
        "dte": contract["dte"],
        "strike": contract["strike"],
        "lot_size": lot,
        "entry_spot": float(sig.get("entry") or 0.0),
        "entry_bid": round(float(bid), 2),
        "entry_ask": round(float(ask), 2),
        "entry_fill": entry_fill,
        "entry_spread_pct": spread_pct,
        "cap_inr": cap_inr,
        "warnings": warnings,
        "in_trade_mae_pct": 0.0,
        "in_trade_mfe_pct": 0.0,
        "eod_mae_pct": 0.0,
        "eod_mfe_pct": 0.0,
        "primary": _mk_tracker(primary_name, hm_now),
        "shadow_a": _mk_tracker("OPT_EMA13_SL20_5M", hm_now),
        "shadow_b": _mk_tracker("OPT_ST10_2_3M", hm_now),
        "shadow_c": _mk_tracker("OPT_EMA9_SL20_5M", hm_now),
    }


def _build_payload(day: str, cut_hm: str) -> dict[str, Any]:
    positions = list(_state["positions"])
    open_n = sum(1 for p in positions if p["primary"]["status"] == "OPEN")
    closed = [p for p in positions if p["primary"]["status"] == "CLOSED"]
    net_inr = round(sum(float(p["primary"].get("net_inr") or 0.0) for p in closed), 2)
    wins = sum(1 for p in closed if float(p["primary"].get("net_inr") or 0.0) > 0)
    risk_ok, risk_rsn = check_portfolio_risk_gates(positions, max_concurrent=9999)
    return {
        "source": SOURCE,
        "cap": CAP,
        "name": "KAIROS NEO",
        "version": ENGINE_VERSION,
        "date": day,
        "sig_date": day.replace("-", ""),
        "cut": cut_hm,
        "ts": round(time.time(), 2),
        "summary": {
            "total": len(positions),
            "open": open_n,
            "closed": len(closed),
            "skipped": len(_state["skipped"]),
            "wins": wins,
            "net_inr": net_inr,
            "circuit_breaker": not risk_ok,
            "circuit_reason": risk_rsn,
        },
        "positions": positions,
        "skipped": _state["skipped"],
    }


async def _publish_ords(client: Any, cfg: dict[str, Any] | None, ords_token: Callable | None, payload: dict[str, Any]) -> bool:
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


def _manage_position_on_bars(
    pos: dict[str, Any],
    candles_1m: list[list],
    bid: float | None,
    ask: float | None,
    cut_hm: str,
) -> bool:
    """Evaluate Primary (EMA9+SpikeLock 50/20) + Shadows A/B/C on completed 5m / 3m option bars."""
    changed = False
    entry_fill = float(pos["entry_fill"])
    lot = int(pos["lot_size"])
    mid = 0.5 * (bid + ask) if (bid and ask and bid > 0 and ask >= bid) else bid
    _update_mae_mfe(pos, bid)

    bars_5m = resample_bars(candles_1m, 5)
    done_5m = [b for b in bars_5m if b["close_hm"] <= cut_hm]
    bars_3m = resample_bars(candles_1m, 3)
    done_3m = [b for b in bars_3m if b["close_hm"] <= cut_hm]

    if done_5m:
        ema9, st9 = compute_ema_series(done_5m, 9, live_mid=mid)
        ema13, st13 = compute_ema_series(done_5m, 13, live_mid=mid)
        last_b = done_5m[-1]
        exit_px_bid = bid if (bid and bid > 0) else float(last_b["c"])

        # Primary: OPT_EMA9_SPIKELOCK_50_20 [5m] (enable_spike_lock=True)
        if pos["primary"]["status"] == "OPEN":
            p_name = str(pos["primary"].get("name") or "")
            p_slock = p_name != "OPT_EMA9_SL20_5M"
            use_ema13 = (p_name == "OPT_EMA13_SPIKELOCK_50_20")
            p_ema, p_stale = (ema13[-1], st13[-1]) if use_ema13 else (ema9[-1], st9[-1])
            rsn = evaluate_ema_exit_on_bar(pos["primary"], last_b, p_ema, p_stale, bid, p_slock, entry_fill)
            if rsn:
                _finalize_tracker(pos["primary"], entry_fill, lot, exit_px_bid, ask, cut_hm, rsn)
                changed = True

        # Shadow A: OPT_EMA13_SL20 [5m]
        if pos["shadow_a"]["status"] == "OPEN":
            rsn = evaluate_ema_exit_on_bar(pos["shadow_a"], last_b, ema13[-1], st13[-1], bid, False, entry_fill)
            if rsn:
                _finalize_tracker(pos["shadow_a"], entry_fill, lot, exit_px_bid, ask, cut_hm, rsn)
                changed = True

        # Shadow C: Pure OPT_EMA9_SL20 [5m] (or legacy SpikeLock if pre-v2 position)
        if pos["shadow_c"]["status"] == "OPEN":
            c_slock = pos["shadow_c"].get("name") == "OPT_EMA9_SPIKELOCK_50_20"
            rsn = evaluate_ema_exit_on_bar(pos["shadow_c"], last_b, ema9[-1], st9[-1], bid, c_slock, entry_fill)
            if rsn:
                _finalize_tracker(pos["shadow_c"], entry_fill, lot, exit_px_bid, ask, cut_hm, rsn)
                changed = True

    if done_3m and pos["shadow_b"]["status"] == "OPEN":
        st_dirs = compute_supertrend(done_3m, 10, 2.0)
        last_3m = done_3m[-1]
        exit_px_bid = bid if (bid and bid > 0) else float(last_3m["c"])
        rsn = evaluate_st_exit_on_bar(pos["shadow_b"], last_3m, st_dirs[-1])
        if rsn:
            _finalize_tracker(pos["shadow_b"], entry_fill, lot, exit_px_bid, ask, cut_hm, rsn)
            changed = True

    return changed


async def on_cut(
    client: Any,
    cut_ts: datetime,
    neo_signals: list[dict[str, Any]],
    cfg: dict[str, Any] | None,
    ords_token: Callable | None,
    chain_rows: list | None = None,
) -> str:
    """5-minute cut hook: manage existing positions first, then enter new Neo-Carbon V2 signals (w/ liquidity & risk gates)."""
    day = cut_ts.strftime("%Y-%m-%d")
    cut_hm = cut_ts.strftime("%H:%M")
    _ensure_day_state(day)
    token = _load_upstox_token()
    if not token or client is None:
        return f"cut={cut_hm} skipped=no_token"

    # 1. Manage existing positions FIRST so slots freed on this cut & realized stops update before new entry checks
    existing_keys = [p["instrument_key"] for p in _state["positions"]]
    quotes_existing = await _fetch_option_quotes(client, token, existing_keys) if existing_keys else {}
    for pos in _state["positions"]:
        ikey = pos["instrument_key"]
        q = quotes_existing.get(ikey) or {}
        bid, ask = q.get("bid"), q.get("ask")
        any_open = any(pos[t]["status"] == "OPEN" for t in ("primary", "shadow_a", "shadow_b", "shadow_c"))
        if any_open:
            c1m = await _fetch_option_1m_candles(client, token, ikey)
            _manage_position_on_bars(pos, c1m, bid, ask, cut_hm)
        else:
            _update_mae_mfe(pos, bid)

    # 2. Process any newly arrived Neo-Carbon V2 signals
    new_opened = 0
    new_skipped = 0
    unseen = [s for s in (neo_signals or []) if s.get("id") and s["id"] not in _state["seen_sig_ids"]]
    if unseen and cut_hm < EOD_SQUARE_OFF_IST:
        inst_map = await _ensure_inst_cache(client, day)
        for sig in unseen:
            sid = sig["id"]
            _state["seen_sig_ids"].add(sid)
            sym = str(sig["sym"]).upper()

            # Check MaxConcurrent = 3 & Daily Circuit Breaker before touching option quotes
            risk_ok, risk_rsn = check_portfolio_risk_gates(_state["positions"])
            if not risk_ok:
                _state["skipped"].append({"id": sid, "hm": cut_hm, "sym": sym, "reason": risk_rsn})
                new_skipped += 1
                continue

            leg = "CE" if str(sig["side"]).upper() == "BULL" else "PE"
            spot = float(sig.get("entry") or 0.0)
            cands = inst_map.get((sym, leg)) or []
            contract = select_nearest_atm_contract(cands, spot, day, min_dte=MIN_DTE)
            if not contract:
                _state["skipped"].append({"id": sid, "hm": cut_hm, "sym": sym, "reason": f"SKIP_NO_CONTRACT_DTE{MIN_DTE}"})
                new_skipped += 1
                continue
            ikey = contract["instrument_key"]
            qmap = await _fetch_option_quotes(client, token, [ikey])
            q = qmap.get(ikey) or {}
            c1m = await _fetch_option_1m_candles(client, token, ikey)
            bars_5m = [b for b in resample_bars(c1m, 5) if b["close_hm"] <= cut_hm]
            prev_vol = float(bars_5m[-1]["v"]) if bars_5m else 0.0
            ok, skip_rsn, warns, sp_pct = check_entry_liquidity_gates(
                q.get("bid"), q.get("ask"), prev_vol, int(contract["lot_size"]),
            )
            if not ok:
                _state["skipped"].append({
                    "id": sid, "hm": cut_hm, "sym": sym, "contract": contract["trading_symbol"],
                    "dte": contract["dte"], "reason": skip_rsn,
                })
                new_skipped += 1
                continue
            pos = _open_position_record(day, cut_hm, sig, contract, float(q["bid"]), float(q["ask"]), float(sp_pct), warns)
            _state["positions"].append(pos)
            new_opened += 1

    _save_day_state(day)
    payload = _build_payload(day, cut_hm)
    pub = await _publish_ords(client, cfg, ords_token, payload) if (new_opened or new_skipped or _state["positions"] or cut_hm in ("09:20", "15:25")) else False
    return f"cut={cut_hm} open={new_opened} skip={new_skipped} tot={len(_state['positions'])} ords={pub}"


async def tick_safety_15s(
    client: Any,
    now_ist: datetime,
    cfg: dict[str, Any] | None,
    ords_token: Callable | None,
) -> str | None:
    """Lightweight 15s disaster-SL monitor checked strictly on LIVE BID (2-poll -20% / 1-poll -25% flash)."""
    day = now_ist.strftime("%Y-%m-%d")
    hm_now = now_ist.strftime("%H:%M")
    _ensure_day_state(day)
    open_pos = [
        p for p in _state["positions"]
        if any(p[t]["status"] == "OPEN" for t in ("primary", "shadow_a", "shadow_b", "shadow_c"))
    ]
    if not open_pos or client is None:
        return None
    token = _load_upstox_token()
    if not token:
        return None
    quotes = await _fetch_option_quotes(client, token, [p["instrument_key"] for p in open_pos])
    exited = 0
    for pos in open_pos:
        q = quotes.get(pos["instrument_key"]) or {}
        bid, ask = q.get("bid"), q.get("ask")
        _update_mae_mfe(pos, bid)
        entry_fill = float(pos["entry_fill"])
        lot = int(pos["lot_size"])
        for tkey in ("primary", "shadow_a", "shadow_b", "shadow_c"):
            tr = pos[tkey]
            if tr["status"] != "OPEN":
                continue
            rsn = evaluate_disaster_sl_tick(tr, entry_fill, bid, hm_now)
            if rsn and bid and bid > 0:
                _finalize_tracker(tr, entry_fill, lot, float(bid), ask, hm_now, rsn)
                exited += 1
    if exited:
        _save_day_state(day)
        await _publish_ords(client, cfg, ords_token, _build_payload(day, hm_now))
        return f"safety_exits={exited}"
    return None
