"""Kairos H29 v2 (kairos_h29 + h29_signals + h29_control) — 1-Auto-Trade/Day + Manual-Trade
Accepted Breakout Pullback Paper Engine & All-Passing-Signals Watchlist Publisher for VM2 Ocelot.

Runs fail-open inside VM2 ocelot.py at every completed 5-minute cut (09:20-15:15 IST) plus
lightweight 15-second control polling during market hours (09:15-15:30 IST):
  - Zero extra processes, zero extra broker sockets, ~0 extra RAM on 1 GB VM2 (pure Python stdlib).
  - Publishes two isolated ORDS feeds:
      1. source="kairos_h29"  (cap="KAIROS_H29")  -> Paper ATM Options Ledger (HEALTH/ENTRY/MTM/EXIT/SKIP)
      2. source="h29_signals" (cap="H29_SIGNALS") -> All Passing Kairos H29 Stocks Watchlist (SNAPSHOT)
  - Consumes authenticated ORDS control commands (source="h29_control"):
      * MANUAL_TRADE (symbol, side): opens a manual paper ATM option position managed by Kairos H29
      * TAKE_PROFIT  (signal_id?):   exits open position(s) at live Bid (MANUAL_TAKE_PROFIT)
      * CLOSE_ALL    ():             exits all open positions at live Bid (MANUAL_CLOSE_ALL)
      * KILL_BOT     ():             halts all new entries (durable across restart) & closes all open positions
      * RESUME_BOT   ():             re-arms bot after KILL_BOT
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    from kairos_cr_live import (
        LotSizeStore,
        _chain_by_symbol,
        _dte_days,
        _fmt_strike,
        _valid_book,
        calc_nse_option_charges,
    )
except ImportError:
    LotSizeStore = None  # type: ignore

    def _dte_days(day_iso: str, expiry_iso: Optional[str]) -> Optional[int]:
        if not expiry_iso:
            return None
        try:
            return (date.fromisoformat(str(expiry_iso)[:10]) - date.fromisoformat(str(day_iso)[:10])).days
        except ValueError:
            return None

    def _fmt_strike(k: float) -> str:
        return str(int(k)) if float(k).is_integer() else f"{float(k):g}"

    def _valid_book(bid: Optional[float], ask: Optional[float]) -> Tuple[Optional[float], Optional[float]]:
        b = float(bid) if (bid is not None and math.isfinite(float(bid)) and float(bid) > 0) else None
        a = float(ask) if (ask is not None and math.isfinite(float(ask)) and float(ask) > 0) else None
        if b is not None and a is not None and b > a:
            return None, None
        return b, a

    def _chain_by_symbol(chain_rows: Optional[List[tuple]]) -> Dict[str, List[dict]]:
        out: Dict[str, List[dict]] = {}
        for row in chain_rows or []:
            if isinstance(row, dict):
                sym = str(row.get("symbol") or "").upper()
                if sym:
                    out.setdefault(sym, []).append(row)
                continue
            if not row or len(row) < 13:
                continue
            sym = str(row[1]).upper()
            out.setdefault(sym, []).append({
                "symbol": sym,
                "expiry": str(row[2])[:10],
                "strike": float(row[3]),
                "leg": str(row[4]).upper(),
                "spot": float(row[5]) if row[5] is not None else 0.0,
                "ltp": float(row[6]) if row[6] is not None else 0.0,
                "oi": int(row[8] or 0),
                "vol": int(row[10] or 0),
                "bid": float(row[11]) if row[11] is not None else None,
                "ask": float(row[12]) if row[12] is not None else None,
            })
        return out

    def calc_nse_option_charges(entry_px: float, exit_px: float, qty: int) -> float:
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


IST = timezone(timedelta(hours=5, minutes=30))
SOURCE = "kairos_h29"
CAP = "KAIROS_H29"
SIG_SOURCE = "h29_signals"
SIG_CAP = "H29_SIGNALS"
CTRL_SOURCE = "h29_control"
ENGINE_VERSION = "kairos-h29-v2-paper"

ENTRY_START_IST = "09:40"
ENTRY_END_IST = "11:00"
EOD_SQUARE_OFF_IST = "15:15"

MIN_DTE = 5
MIN_OPTION_LTP = 2.0
BUDGET_INR = 30000.0
ONE_LOT_CAP_INR = 45000.0
MAX_SPREAD_PCT = 2.5
FALLBACK_SLIP = 0.009

SPOT_CLOSE_SL_PCT = -0.55
SPOT_HARD_SL_PCT = -1.00
TRAIL_STEPS = ((1.0, 0.2), (1.8, 0.9), (2.8, 1.8), (4.0, 2.8))

# Parallel A/B Profit-Lock shadow exit (never alters live current exit)
ALT_TRAIL_STEPS = ((1.0, 0.3), (1.5, 0.8), (2.0, 1.4), (2.5, 2.0), (3.5, 2.8))
ALT_OPT_LOCK_ARM_PCT = 25.0
ALT_OPT_LOCK_GIVEBACK = 0.10
ALT_OPT_LOCK_FLOOR_PCT = 15.0

# Real-Money Forward-Test Simulator defaults (active on Auto Kairos H29 & Manual Forward-Test trades)
SIM_DEFAULT_MAX_SPREAD_PCT = 2.5
SIM_DEFAULT_DISASTER_SL_PCT = -28.0
SIM_DEFAULT_OPT_MAX_LOSS_PCT = -25.0
SIM_MTM_PUBLISH_INTERVAL_SEC = 30.0
AUTO_REAL_SIM_CFG = {
    "real_sim": True,
    "max_spread_pct": SIM_DEFAULT_MAX_SPREAD_PCT,
    "lots_mode": "1_lot",
    "disaster_sl_pct": SIM_DEFAULT_DISASTER_SL_PCT,
    "opt_max_loss_pct": SIM_DEFAULT_OPT_MAX_LOSS_PCT,
    "profit_lock": True,
    "strict_liquidity": True,
}


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))
    except (TypeError, ValueError):
        return default


def evaluate_intrabar_safety_exit(
    position: dict,
    live_spot: Optional[float],
    opt_ltp: float,
    opt_bid: float,
    hm_now: str,
) -> Optional[str]:
    """Real-money forward-test intrabar safety monitor (runs every ~15s on live quotes).

    Enforces all 4 real-money safeguards without waiting for a 5m candle close:
      1. EXCH_DISASTER_SL   : simulated resting NSE SL-L on option premium (default -28%)
      2. OPT_MAX_LOSS_GUARD : hard option-bid max loss cap for IV crush / theta bleed (default -25%)
      3. LIVE_SPOT_HARD_SL  : live intrabar spot drop <= -1.00% before 5m candle close
      4. LIVE_OPT_PROFIT_LOCK: +25% option-bid profit lock (-10% off peak / +15% floor)
    """
    entry_fill = float(position.get("entry_fill") or 0.0)
    if entry_fill > 0 and opt_bid > 0:
        opt_ret_pct = (opt_bid / entry_fill - 1.0) * 100.0
        position["opt_ret_pct"] = round(opt_ret_pct, 2)
        peak_bid = max(float(position.get("alt_opt_peak_bid") or entry_fill), opt_bid)
        peak_pct = (peak_bid / entry_fill - 1.0) * 100.0
        position["alt_opt_peak_bid"] = round(peak_bid, 2)
        position["alt_opt_peak_pct"] = round(peak_pct, 2)

        exch_sl_px = float(position.get("exch_sl_px") or 0.0)
        if exch_sl_px > 0 and (opt_bid <= exch_sl_px or (opt_ltp > 0 and opt_ltp <= exch_sl_px)):
            return "EXCH_DISASTER_SL"

        opt_guard_px = float(position.get("opt_guard_px") or 0.0)
        if opt_guard_px > 0 and opt_bid <= opt_guard_px:
            return "OPT_MAX_LOSS_GUARD"

        if position.get("profit_lock_active") and peak_pct >= ALT_OPT_LOCK_ARM_PCT:
            opt_floor = max(
                entry_fill * (1.0 + ALT_OPT_LOCK_FLOOR_PCT / 100.0),
                peak_bid * (1.0 - ALT_OPT_LOCK_GIVEBACK),
            )
            if opt_bid <= opt_floor:
                return "LIVE_OPT_PROFIT_LOCK"

    entry_spot = float(position.get("entry_spot") or 0.0)
    if live_spot is not None and math.isfinite(float(live_spot)) and float(live_spot) > 0 and entry_spot > 0:
        sign = 1 if position["side"] == "BULL" else -1
        spot_ret = sign * (float(live_spot) / entry_spot - 1.0) * 100.0
        position["spot_ret"] = round(spot_ret, 2)
        if spot_ret > float(position.get("spot_peak_ret", 0.0)):
            position["spot_peak_ret"] = round(spot_ret, 3)
        stop = float(position.get("spot_stop_pct", SPOT_CLOSE_SL_PCT))
        if stop < 0 and spot_ret <= SPOT_HARD_SL_PCT:
            return "LIVE_SPOT_HARD_SL"

    return "EOD_1515" if hm_now >= EOD_SQUARE_OFF_IST else None


def evaluate_profit_lock_exit(position: dict, bar: Optional[list], opt_bid: float, cut: str) -> Optional[str]:
    """Shadow A/B exit: tighter stepped spot trail + +25% option-premium profit lock."""
    entry_fill = float(position.get("entry_fill") or 0.0)
    if entry_fill > 0 and opt_bid > 0:
        peak_bid = max(float(position.get("alt_opt_peak_bid") or entry_fill), opt_bid)
        peak_pct = (peak_bid / entry_fill - 1.0) * 100.0
        position["alt_opt_peak_bid"] = round(peak_bid, 2)
        position["alt_opt_peak_pct"] = round(peak_pct, 2)
        if peak_pct >= ALT_OPT_LOCK_ARM_PCT:
            opt_floor = max(entry_fill * (1.0 + ALT_OPT_LOCK_FLOOR_PCT / 100.0), peak_bid * (1.0 - ALT_OPT_LOCK_GIVEBACK))
            if opt_bid <= opt_floor:
                return "OPT_PROFIT_LOCK"
    if bar and bar[0] >= position["entry_cut"] and float(position.get("entry_spot") or 0) > 0:
        sign = 1 if position["side"] == "BULL" else -1
        entry_spot = float(position["entry_spot"])
        high, low, close = float(bar[2]), float(bar[3]), float(bar[4])
        adverse = sign * ((low if sign == 1 else high) / entry_spot - 1.0) * 100.0
        close_return = sign * (close / entry_spot - 1.0) * 100.0
        stop = float(position.get("alt_spot_stop_pct", SPOT_CLOSE_SL_PCT))
        peak = float(position.get("alt_spot_peak_ret", 0.0))
        if stop < 0 and adverse <= SPOT_HARD_SL_PCT:
            return "SPOT_HARD_SL"
        if close_return <= stop:
            return "SPOT_CLOSE_SL" if stop < 0 else "ALT_SPOT_TRAIL"
        peak = max(peak, close_return)
        for trigger, locked in ALT_TRAIL_STEPS:
            if peak >= trigger:
                stop = max(stop, locked)
        position["alt_spot_peak_ret"] = round(peak, 3)
        position["alt_spot_stop_pct"] = round(stop, 2)
    return "EOD_1515" if cut >= EOD_SQUARE_OFF_IST else None


def evaluate_spot_exit(position: dict, bar: Optional[list], cut: str) -> Optional[str]:
    """Apply the H29 cash stop to one completed candle and advance the trail."""
    if bar and bar[0] >= position["entry_cut"] and float(position.get("entry_spot") or 0) > 0:
        sign = 1 if position["side"] == "BULL" else -1
        entry_spot = float(position["entry_spot"])
        high, low, close = float(bar[2]), float(bar[3]), float(bar[4])
        adverse = sign * ((low if sign == 1 else high) / entry_spot - 1.0) * 100.0
        close_return = sign * (close / entry_spot - 1.0) * 100.0
        stop = float(position.get("spot_stop_pct", SPOT_CLOSE_SL_PCT))
        peak = float(position.get("spot_peak_ret", 0.0))
        if stop < 0 and adverse <= SPOT_HARD_SL_PCT:
            return "SPOT_HARD_SL"
        if close_return <= stop:
            return "SPOT_CLOSE_SL" if stop < 0 else "SPOT_RUNNER_TRAIL"
        peak = max(peak, close_return)
        steps = ALT_TRAIL_STEPS if (position.get("real_sim") and position.get("profit_lock_active")) else TRAIL_STEPS
        for trigger, locked in steps:
            if peak >= trigger:
                stop = max(stop, locked)
        position["spot_peak_ret"] = round(peak, 3)
        position["spot_stop_pct"] = round(stop, 2)
        position["spot_ret"] = round(close_return, 2)
    return "EOD_1515" if cut >= EOD_SQUARE_OFF_IST else None

DEFAULT_DATA_DIR = Path("/home/ubuntu/ocelot/kairos_h29_data")
DEFAULT_PB_DIR = Path("/home/ubuntu/ocelot/rusty_pullback_data")
DEFAULT_CR_DIR = Path("/home/ubuntu/ocelot/kairos_cr_data")
TOKENS_PATH = Path("/home/ubuntu/ocelot/tokens.json")

NIFTY50_SYMS = frozenset({
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK", "BSE",
    "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL", "CIPLA",
    "COALINDIA", "DRREDDY", "EICHERMOT", "ETERNAL", "GRASIM", "HCLTECH",
    "HDFCBANK", "HDFCLIFE", "HINDALCO", "HINDUNILVR", "ICICIBANK", "ITC",
    "INFY", "INDIGO", "JSWSTEEL", "JIOFIN", "KOTAKBANK", "LT", "M&M",
    "MARUTI", "MAXHEALTH", "NTPC", "NESTLEIND", "ONGC", "POWERGRID",
    "RELIANCE", "SBILIFE", "SHRIRAMFIN", "SBIN", "SUNPHARMA", "TCS",
    "TATACONSUM", "TMPV", "TATASTEEL", "TECHM", "TITAN", "TRENT", "ULTRACEMCO",
})


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, separators=(",", ":"), allow_nan=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _hm_sub_5(hm: str) -> str:
    m = int(hm[:2]) * 60 + int(hm[3:5]) - 5
    return f"{m // 60:02d}:{m % 60:02d}"


def _compute_st10_1(bars: List[list]) -> List[int]:
    n = len(bars)
    if n == 0:
        return []
    h = [float(b[2]) for b in bars]
    l = [float(b[3]) for b in bars]
    c = [float(b[4]) for b in bars]
    tr = [0.0] * n
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    atr = [0.0] * n
    atr[0] = tr[0]
    alpha = 1.0 / 10.0
    for i in range(1, n):
        atr[i] = alpha * tr[i] + (1.0 - alpha) * atr[i - 1]
    up = [0.0] * n
    dn = [0.0] * n
    st_dir = [1] * n
    for i in range(n):
        hl2 = 0.5 * (h[i] + l[i])
        bu = hl2 + atr[i]
        bd = hl2 - atr[i]
        if i == 0:
            up[i], dn[i], st_dir[i] = bu, bd, 1
        else:
            up[i] = bu if (bu < up[i - 1] or c[i - 1] > up[i - 1]) else up[i - 1]
            dn[i] = bd if (bd > dn[i - 1] or c[i - 1] < dn[i - 1]) else dn[i - 1]
            if st_dir[i - 1] == 1:
                st_dir[i] = -1 if c[i] < dn[i] else 1
            else:
                st_dir[i] = 1 if c[i] > up[i] else -1
    return st_dir


def _compute_live_oi_metrics(
    chain_rows: Optional[List[tuple]],
    sym: str,
    side_sgn: int,
    spot: float,
) -> Tuple[Optional[float], Optional[float]]:
    """Compute (oi_wall_pct, oi_flow) directly from Ocelot's 17-element chain_rows tuples.
    Tuple indices: (1=sym, 3=strike, 4=leg, 8=oi, 9=prev_oi).
    Returns (None, None) if no OI rows exist for sym (fail-open).
    """
    if not chain_rows or spot <= 0:
        return None, None
    sym_u = sym.upper()
    ce_oi = ce_prev = pe_oi = pe_prev = 0.0
    best_r1_oi = -1.0
    best_r1_k: Optional[float] = None
    best_s1_oi = -1.0
    best_s1_k: Optional[float] = None
    seen = 0
    for row in chain_rows:
        if isinstance(row, dict) or not row or len(row) < 10:
            continue
        if str(row[1]).upper() != sym_u:
            continue
        oi = float(row[8] or 0.0)
        if oi <= 0:
            continue
        seen += 1
        k = float(row[3])
        leg = str(row[4]).upper()
        poi = float(row[9] or 0.0)
        if leg == "CE":
            ce_oi += oi
            ce_prev += poi
            if k >= spot * 0.995 and oi > best_r1_oi:
                best_r1_oi = oi
                best_r1_k = k
        elif leg == "PE":
            pe_oi += oi
            pe_prev += poi
            if k <= spot * 1.005 and oi > best_s1_oi:
                best_s1_oi = oi
                best_s1_k = k
    if seen == 0:
        return None, None
    ce_chg = ((ce_oi - ce_prev) / ce_prev * 100.0) if ce_prev > 0 else 0.0
    pe_chg = ((pe_oi - pe_prev) / pe_prev * 100.0) if pe_prev > 0 else 0.0
    oi_flow = (pe_chg - ce_chg) if side_sgn == 1 else (ce_chg - pe_chg)
    wall_k = best_r1_k if side_sgn == 1 else best_s1_k
    if wall_k is not None and wall_k > 0:
        wall_pct = side_sgn * (wall_k - spot) / spot * 100.0
        if wall_pct < 0:
            wall_pct = 5.0
    else:
        wall_pct = 5.0
    return round(wall_pct, 2), round(oi_flow, 1)


def _parse_single_bar(b: Any) -> Optional[list]:
    if isinstance(b, dict):
        hm = str(b.get("time") or b.get("hm") or "")[:5]
        if not ("09:15" <= hm <= "15:25"):
            return None
        o = b.get("open", b.get("o"))
        h = b.get("high", b.get("h"))
        l = b.get("low", b.get("l"))
        c = b.get("close", b.get("c"))
        v = b.get("volume", b.get("v", 0.0))
        if o is None or h is None or l is None or c is None:
            return None
        o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(c)
        v_f = float(v) if v is not None else 0.0
        if o_f > 0 and h_f > 0 and l_f > 0 and c_f > 0:
            return [hm, o_f, h_f, l_f, c_f, v_f]
        return None
    if isinstance(b, (list, tuple)) and len(b) >= 5:
        hm = str(b[0])[:5]
        if not ("09:15" <= hm <= "15:25"):
            return None
        o_f, h_f, l_f, c_f = float(b[1]), float(b[2]), float(b[3]), float(b[4])
        v_f = float(b[5]) if len(b) > 5 and b[5] is not None else 0.0
        if o_f > 0 and h_f > 0 and l_f > 0 and c_f > 0:
            return [hm, o_f, h_f, l_f, c_f, v_f]
    return None


def _extract_bars_map(candles: Optional[Dict[str, Any]]) -> Dict[str, List[list]]:
    out: Dict[str, List[list]] = {}
    for sym, raw in (candles or {}).items():
        if not raw:
            continue
        sym_u = str(sym).upper()
        by_hm: Dict[str, list] = {}
        if isinstance(raw, dict):
            single = _parse_single_bar(raw)
            if single:
                by_hm[single[0]] = single
            else:
                for val in raw.values():
                    parsed = _parse_single_bar(val)
                    if parsed:
                        by_hm[parsed[0]] = parsed
        elif isinstance(raw, (list, tuple)):
            for b in raw:
                parsed = _parse_single_bar(b)
                if parsed:
                    by_hm[parsed[0]] = parsed
        if by_hm:
            out[sym_u] = [by_hm[k] for k in sorted(by_hm.keys())]
    return out


def _read_upstox_token(tokens_path: Path = TOKENS_PATH) -> Optional[str]:
    if not tokens_path.exists():
        return None
    try:
        raw = json.loads(tokens_path.read_text(encoding="utf-8"))
        if isinstance(raw, str):
            return raw.strip() or None
        if isinstance(raw, dict):
            tok = raw.get("access_token") or raw.get("token")
            return str(tok).strip() if tok else None
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    return item.strip()
                if isinstance(item, dict):
                    tok = item.get("access_token") or item.get("token")
                    if tok:
                        return str(tok).strip()
    except Exception:
        return None
    return None


async def fetch_india_vix_chg_open(client: Any) -> Optional[float]:
    if client is None:
        return None
    try:
        tok = _read_upstox_token(TOKENS_PATH)
        if not tok:
            return None
        r = await client.get(
            "https://api.upstox.com/v2/market-quote/ohlc",
            params={"instrument_key": "NSE_INDEX|India VIX", "interval": "1d"},
            headers={
                "Authorization": f"Bearer {tok}",
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            },
            timeout=5,
        )
        if r.status_code != 200:
            return None
        data = r.json().get("data") or {}
        for _, v in data.items():
            lp = float(v.get("last_price") or 0.0)
            op = float((v.get("ohlc") or {}).get("open") or 0.0)
            if lp > 0 and op > 0:
                return round((lp / op - 1.0) * 100.0, 3)
    except Exception:
        return None
    return None


def _parse_upstox_chain_rows(sym: str, expiry: str, raw_rows: list) -> Tuple[List[dict], Optional[float]]:
    """Convert raw Upstox /v2/option/chain data list into normalized chain dicts + live spot."""
    sym_u = sym.upper()
    exp_s = str(expiry or "")[:10]
    out: List[dict] = []
    spot: Optional[float] = None
    for r in raw_rows or []:
        if not isinstance(r, dict):
            continue
        sp = r.get("underlying_spot_price")
        if spot is None and sp is not None and float(sp) > 0:
            spot = float(sp)
        strike = r.get("strike_price")
        if strike is None:
            continue
        k = float(strike)
        for leg, node_key in (("CE", "call_options"), ("PE", "put_options")):
            node = r.get(node_key)
            if not isinstance(node, dict):
                continue
            m = node.get("market_data") or {}
            ltp = float(m.get("ltp") or 0.0)
            if ltp <= 0:
                continue
            bid = m.get("bid_price")
            ask = m.get("ask_price")
            out.append({
                "symbol": sym_u,
                "expiry": exp_s,
                "strike": k,
                "leg": leg,
                "spot": float(sp or spot or 0.0),
                "ltp": ltp,
                "oi": int(m.get("oi") or 0),
                "vol": int(m.get("volume") or 0),
                "bid": float(bid) if (bid is not None and float(bid) > 0) else None,
                "ask": float(ask) if (ask is not None and float(ask) > 0) else None,
            })
    return out, spot


async def fetch_live_option_chain(
    client: Any,
    sym: str,
    eq_key: Optional[str],
    expiry: Optional[str],
    upstox_hdr: Optional[dict] = None,
) -> Tuple[List[dict], Optional[float]]:
    """Fetch fresh real-time option chain (live Bid/Ask/LTP/Spot) for 1 symbol from Upstox."""
    if client is None or not eq_key or not expiry:
        return [], None
    try:
        hdr = dict(upstox_hdr) if upstox_hdr else {}
        if "Authorization" not in hdr:
            tok = _read_upstox_token(TOKENS_PATH)
            if not tok:
                return [], None
            hdr["Authorization"] = f"Bearer {tok}"
            hdr.setdefault("Accept", "application/json")
            hdr.setdefault("User-Agent", "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36")
        r = await client.get(
            "https://api.upstox.com/v2/option/chain",
            params={"instrument_key": eq_key, "expiry_date": str(expiry)[:10]},
            headers=hdr,
            timeout=6,
        )
        if r.status_code != 200:
            return [], None
        return _parse_upstox_chain_rows(sym, str(expiry)[:10], (r.json() or {}).get("data") or [])
    except Exception:
        return [], None


async def fetch_control_commands(client: Any, cfg: Optional[dict], ords_token_fn: Callable, day_iso: str) -> List[dict]:
    """Read today's H29_CONTROL commands from ORDS (bounded, fail-open)."""
    if not cfg or client is None:
        return []
    try:
        tok = await ords_token_fn(client, cfg)
        sig_date = day_iso.replace("-", "")
        url = f"{cfg['base']}{cfg['path']}?sig_date={sig_date}&src={CTRL_SOURCE}"
        r = await client.get(url, headers={"Authorization": "Bearer " + tok}, timeout=10)
        if r.status_code != 200:
            return []
        items = (r.json() or {}).get("items") or []
        cmds: List[dict] = []
        for it in items:
            doc = {}
            if isinstance(it.get("doc"), str):
                try:
                    doc = json.loads(it["doc"])
                except Exception:
                    continue
            merged = {**doc, **{k: v for k, v in it.items() if k != "doc"}}
            if str(merged.get("source") or "") == CTRL_SOURCE and merged.get("cmd_id") and merged.get("action"):
                cmds.append(merged)
        cmds.sort(key=lambda c: float(c.get("ts") or 0.0))
        return cmds
    except Exception:
        return []


class KairosH29Engine:
    """Durable, strictly causal Kairos H29 v2 Paper Options Engine + Manual/Kill Controls."""

    def __init__(
        self,
        data_dir: Path = DEFAULT_DATA_DIR,
        pb_dir: Path = DEFAULT_PB_DIR,
        lot_store: Any = None,
    ):
        self.data_dir = Path(data_dir)
        self.pb_dir = Path(pb_dir)
        self.lot_store = lot_store if lot_store is not None else (LotSizeStore(DEFAULT_CR_DIR) if LotSizeStore else None)
        self.state: Dict[str, Any] = {}
        self.day: Optional[str] = None
        self._seed_cache: Optional[dict] = None
        # Latest market snapshot cached in-memory so 15s control commands execute immediately
        self.last_candles: Dict[str, Any] = {}
        self.last_chain_rows: List[tuple] = []
        self.last_expiry: Optional[str] = None
        self._day_bars_date: Optional[str] = None
        self._day_bars: Dict[str, Dict[str, list]] = {}
        self._last_live_mtm_ts: Dict[str, float] = {}

    def _bars_map_for_day(self, day_iso: str, candles: Optional[Dict[str, Any]]) -> Dict[str, List[list]]:
        if self._day_bars_date != day_iso:
            self._day_bars_date = day_iso
            self._day_bars = {}
        pb_today = self.pb_dir / f"v2_{day_iso}.json"
        if pb_today.exists():
            try:
                raw = json.loads(pb_today.read_text(encoding="utf-8"))
                for sym, bars in (raw.get("bars") or {}).items():
                    sym_u = str(sym).upper()
                    hm_map = self._day_bars.setdefault(sym_u, {})
                    seq = bars.values() if isinstance(bars, dict) else (bars if isinstance(bars, list) else [])
                    for b in seq:
                        parsed = _parse_single_bar(b)
                        if parsed:
                            hm_map[parsed[0]] = parsed
            except Exception:
                pass
        for sym_u, bar_list in _extract_bars_map(candles).items():
            hm_map = self._day_bars.setdefault(sym_u, {})
            for b in bar_list:
                hm_map[b[0]] = b
        return {
            sym_u: [hm_map[hm] for hm in sorted(hm_map.keys())]
            for sym_u, hm_map in self._day_bars.items()
            if hm_map
        }

    def _load_seed(self) -> dict:
        if self._seed_cache is not None:
            return self._seed_cache
        p = self.pb_dir / "seed_v54.json"
        if p.exists():
            self._seed_cache = json.loads(p.read_text(encoding="utf-8"))
        else:
            self._seed_cache = {"seed_ohlc": {}, "sectors": {}, "rfac_denom": {}}
        return self._seed_cache

    def _daily_hist_for_day(self, day_iso: str) -> Tuple[Dict[str, list], Dict[str, str], Dict[str, List[str]], Dict[str, float]]:
        seed = self._load_seed()
        hist: Dict[str, list] = {}
        for s, rows in (seed.get("seed_ohlc") or {}).items():
            sym_u = str(s).upper()
            parsed: List[list] = []
            if isinstance(rows, dict):
                for d_str, vals in sorted(rows.items()):
                    if str(d_str) < day_iso and isinstance(vals, (list, tuple)) and len(vals) >= 3:
                        hi, lo, cl = float(vals[0]), float(vals[1]), float(vals[2])
                        op = float(vals[3]) if len(vals) >= 4 else cl
                        if hi > 0 and lo > 0 and cl > 0:
                            parsed.append([str(d_str), hi, lo, cl, op])
            elif isinstance(rows, list):
                for x in rows:
                    if isinstance(x, (list, tuple)) and len(x) >= 4 and str(x[0]) < day_iso:
                        parsed.append(list(x))
                parsed.sort(key=lambda r: str(r[0]))
            if parsed:
                hist[sym_u] = parsed
        if self.pb_dir.exists():
            for fp in sorted(self.pb_dir.glob("v2_*.json")):
                fday = fp.stem.replace("v2_", "")
                if fday >= day_iso:
                    continue
                try:
                    raw = json.loads(fp.read_text(encoding="utf-8"))
                    bars_by_sym = raw.get("bars") or {}
                    for sym, bars in bars_by_sym.items():
                        if isinstance(bars, dict):
                            bars = sorted(bars.values(), key=lambda x: str(x[0]))
                        if len(bars) < 20:
                            continue
                        sym_u = str(sym).upper()
                        existing = hist.setdefault(sym_u, [])
                        if existing and str(existing[-1][0]) >= fday:
                            continue
                        o0 = float(bars[0][1])
                        hi = max(float(b[2]) for b in bars)
                        lo = min(float(b[3]) for b in bars)
                        cl = float(bars[-1][4])
                        if o0 > 0 and cl > 0:
                            existing.append([fday, hi, lo, cl, o0])
                except Exception:
                    continue

        sectors_raw = seed.get("sectors") or {}
        sec_to_syms: Dict[str, List[str]] = {}
        sym_to_sec: Dict[str, str] = {}
        for sec, syms in sectors_raw.items():
            su = [str(x).upper() for x in syms]
            sec_to_syms[str(sec)] = su
            for x in su:
                sym_to_sec[x] = str(sec)

        denoms: Dict[str, float] = {}
        for s, v in (seed.get("rfac_denom") or {}).items():
            if isinstance(v, (int, float)) and v > 0:
                denoms[str(s).upper()] = float(v)
        for s, rows in hist.items():
            if len(rows) >= 11:
                recent = rows[-33:]
                diffs = [abs(float(recent[i][3]) - float(recent[i - 1][3])) for i in range(1, len(recent))]
                if len(diffs) >= 10:
                    d_val = sum(diffs) / len(diffs)
                    if d_val > 0:
                        denoms[s] = d_val
        return hist, sym_to_sec, sec_to_syms, denoms

    def _state_path(self, day_iso: str) -> Path:
        return self.data_dir / f"state_{day_iso}.json"

    def load_day(self, day_iso: str) -> None:
        if self.day == day_iso and self.state.get("date") == day_iso:
            return
        self.day = day_iso
        p = self._state_path(day_iso)
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if raw.get("date") == day_iso:
                # Backward-compatible migration from schema 1 (single position -> positions list)
                if "positions" not in raw:
                    old_pos = raw.pop("position", None)
                    raw["positions"] = [old_pos] if old_pos else []
                raw.setdefault("auto_taken", any(p.get("origin", "auto") == "auto" for p in raw["positions"]))
                raw.setdefault("killed", False)
                raw.setdefault("processed_cmds", [])
                raw["schema"] = 2
                self.state = raw
                return
        self.state = {
            "schema": 2,
            "engine": ENGINE_VERSION,
            "date": day_iso,
            "sequence": 0,
            "last_cut": "",
            "signals": [],
            "signal_keys": [],
            "positions": [],
            "auto_taken": False,
            "killed": False,
            "processed_cmds": [],
            "skipped_ids": [],
            "pending": [],
            "status": "Ready for 09:40 IST Kairos H29 v2 signals",
            "last_decision": None,
            "last_error": None,
            "vix_chg_open": 0.0,
        }

    def save(self) -> None:
        if self.day:
            _atomic_write_json(self._state_path(self.day), self.state)

    def _open_positions(self) -> List[dict]:
        return [p for p in self.state.get("positions", []) if not p.get("closed")]

    def _doc_id(self, source: str, kind: str, suffix: str) -> str:
        raw = f"{source}|{self.day}|{kind}|{suffix}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]

    def _emit(self, source: str, cap: str, kind: str, now_ts: float, hm_str: str, fields: dict, suffix: str) -> None:
        self.state["sequence"] = int(self.state.get("sequence", 0)) + 1
        doc = {
            "Doc_ID": self._doc_id(source, kind, suffix),
            "sig_date": str(self.day).replace("-", ""),
            "source": source,
            "cap": cap,
            "kind": kind,
            "mode": "paper",
            "engine": ENGINE_VERSION,
            "ts": round(float(now_ts), 3),
            "time": hm_str,
            **fields,
        }
        self.state["pending"].append(doc)

    def _select_atm_contract(
        self,
        sym: str,
        side: str,
        spot: float,
        day_iso: str,
        expiry: Optional[str],
        chain_by_sym: Dict[str, List[dict]],
        enforce_prime_dte: bool = True,
        max_spread_pct: float = MAX_SPREAD_PCT,
        lots_mode: str = "budget",
        strict_liquidity: bool = False,
    ) -> Tuple[Optional[dict], Optional[str]]:
        enforce_guards = bool(enforce_prime_dte or strict_liquidity)
        dte = _dte_days(day_iso, expiry)
        min_dte = MIN_DTE if enforce_guards else 0
        if dte is None or dte < min_dte:
            return None, f"DTE {dte} < {min_dte}"
        leg = "CE" if side == "BULL" else "PE"
        all_rows = [r for r in chain_by_sym.get(sym, []) if r["leg"] == leg and float(r.get("ltp") or 0.0) > 0]
        if not all_rows:
            return None, f"No {leg} chain rows"
        if spot <= 0 and all_rows[0].get("spot", 0) > 0:
            spot = float(all_rows[0]["spot"])
        lot = self.lot_store.lookup(sym, str(expiry or ""), chain_by_sym.get(sym)) if self.lot_store else None
        if not lot or lot <= 0:
            return None, "Lot size unavailable"

        liquid = [
            r for r in all_rows
            if float(r.get("ltp") or 0.0) >= MIN_OPTION_LTP
            and int(r.get("oi") or 0) > 0
            and int(r.get("vol") or 0) >= lot
        ]

        def _build_contract(pick: dict, stype: str, spread_pct: Optional[float], entry_fill: float, lot_cost: float) -> dict:
            ltp = float(pick["ltp"])
            lots = 1 if lots_mode == "1_lot" else max(1, int(BUDGET_INR // lot_cost))
            qty = lots * lot
            return {
                "symbol": sym,
                "side": side,
                "leg": leg,
                "strike": float(pick["strike"]),
                "strike_type": stype,
                "spread_pct": round(spread_pct, 2) if spread_pct is not None else None,
                "expiry": str(expiry)[:10],
                "dte": int(dte),
                "ltp": round(ltp, 2),
                "entry_fill": round(entry_fill, 2),
                "lot_size": int(lot),
                "lots": int(lots),
                "quantity": int(qty),
                "capital_used": round(entry_fill * qty, 2),
                "contract_name": f"{sym} {_fmt_strike(pick['strike'])} {leg}",
                "spot": round(spot, 2),
            }

        if liquid:
            by_k = {float(r["strike"]): r for r in liquid}
            strikes = sorted(by_k.keys())
            atm_idx = min(range(len(strikes)), key=lambda i: (abs(strikes[i] - spot), strikes[i]))
            itm_idx = atm_idx - 1 if side == "BULL" else atm_idx + 1
            otm_idx = atm_idx + 1 if side == "BULL" else atm_idx - 1

            last_reason = "No contract passed liquidity/capital guards"
            for stype, idx in (("ATM", atm_idx), ("ITM1", itm_idx), ("OTM1", otm_idx)):
                if not (0 <= idx < len(strikes)):
                    continue
                pick = by_k[strikes[idx]]
                ltp = float(pick["ltp"])
                bid, ask = _valid_book(pick.get("bid"), pick.get("ask"))
                spread_pct = None
                if bid is not None and ask is not None and ltp > 0:
                    spread_pct = (ask - bid) / ltp * 100.0
                    if spread_pct > max_spread_pct:
                        last_reason = f"{stype} {_fmt_strike(pick['strike'])} {leg} spread {spread_pct:.1f}% > {max_spread_pct:.1f}%"
                        continue
                elif strict_liquidity:
                    last_reason = f"{stype} {_fmt_strike(pick['strike'])} {leg} missing live Bid/Ask depth"
                    continue
                entry_fill = ask if (ask is not None and ltp * 0.90 <= ask <= ltp * 1.10) else round(ltp * (1.0 + FALLBACK_SLIP), 2)
                lot_cost = entry_fill * lot
                if enforce_guards and lot_cost > ONE_LOT_CAP_INR:
                    last_reason = f"{stype} {_fmt_strike(pick['strike'])} {leg} 1-lot cost ₹{lot_cost:,.0f} > ₹{ONE_LOT_CAP_INR:,.0f} cap"
                    continue
                return _build_contract(pick, stype, spread_pct, entry_fill, lot_cost), None
            if enforce_guards:
                return None, last_reason
        elif enforce_guards:
            return None, f"No liquid {leg} strike (LTP>=₹{MIN_OPTION_LTP:.0f}, OI>0, vol>=1 lot)"

        # Manual override fallback (only when strict_liquidity=False): nearest strike with LTP > 0
        all_rows.sort(key=lambda r: (abs(float(r["strike"]) - spot), float(r["strike"])))
        pick = all_rows[0]
        ltp = float(pick["ltp"])
        bid, ask = _valid_book(pick.get("bid"), pick.get("ask"))
        spread_pct = ((ask - bid) / ltp * 100.0) if (bid is not None and ask is not None and ltp > 0) else None
        entry_fill = ask if (ask is not None and ltp * 0.90 <= ask <= ltp * 1.10) else round(ltp * (1.0 + FALLBACK_SLIP), 2)
        return _build_contract(pick, "ATM", spread_pct, entry_fill, entry_fill * lot), None

    def _quote_contract(self, sym: str, leg: str, strike: float, chain_by_sym: Dict[str, List[dict]]) -> Optional[Tuple[float, float, Optional[float]]]:
        for r in chain_by_sym.get(sym, []):
            if r["leg"] == leg and abs(float(r["strike"]) - float(strike)) < 1e-6 and float(r["ltp"]) > 0:
                ltp = float(r["ltp"])
                bid, ask = _valid_book(r.get("bid"), r.get("ask"))
                spread_pct = round((ask - bid) / ltp * 100.0, 2) if (bid is not None and ask is not None and ltp > 0) else None
                exit_fill = bid if (bid is not None and ltp * 0.90 <= bid <= ltp * 1.10) else round(ltp * (1.0 - FALLBACK_SLIP), 2)
                return round(ltp, 2), round(exit_fill, 2), spread_pct
        return None

    def _open_position(
        self,
        day_iso: str,
        hm_now: str,
        now_ts: float,
        opt_info: dict,
        meta: dict,
        origin: str,
        sim_cfg: Optional[dict] = None,
    ) -> dict:
        suffix = f"{origin}-{len(self.state['positions']) + 1}"
        sig_id = f"h29-{day_iso}-{opt_info['symbol']}-{opt_info['side']}-{suffix}"
        hm_sec = datetime.fromtimestamp(now_ts, IST).strftime("%H:%M:%S") if origin == "manual" else f"{hm_now}:00"
        real_sim = bool((sim_cfg or {}).get("real_sim"))
        ent_fill = float(opt_info["entry_fill"])
        disaster_sl_pct = float(sim_cfg["disaster_sl_pct"]) if (real_sim and sim_cfg and sim_cfg.get("disaster_sl_pct") is not None) else None
        opt_max_loss_pct = float(sim_cfg["opt_max_loss_pct"]) if (real_sim and sim_cfg and sim_cfg.get("opt_max_loss_pct") is not None) else None
        exch_sl_px = round(max(0.05, ent_fill * (1.0 + disaster_sl_pct / 100.0)), 2) if disaster_sl_pct is not None else None
        opt_guard_px = round(max(0.05, ent_fill * (1.0 + opt_max_loss_pct / 100.0)), 2) if opt_max_loss_pct is not None else None
        profit_lock_active = bool((sim_cfg or {}).get("profit_lock", True)) if real_sim else False
        max_spread_pct = float((sim_cfg or {}).get("max_spread_pct", SIM_DEFAULT_MAX_SPREAD_PCT)) if real_sim else MAX_SPREAD_PCT
        pos = {
            "signal_id": sig_id,
            "origin": origin,
            "real_sim": real_sim,
            "symbol": opt_info["symbol"],
            "side": opt_info["side"],
            "leg": opt_info["leg"],
            "strike": opt_info["strike"],
            "strike_type": opt_info.get("strike_type", "ATM"),
            "expiry": opt_info["expiry"],
            "dte": opt_info["dte"],
            "contract_name": opt_info["contract_name"],
            "entry_cut": hm_now,
            "entry_spot": float(meta.get("signal_spot") or opt_info.get("spot") or 0.0),
            "entry_fill": ent_fill,
            "entry_spread_pct": opt_info.get("spread_pct"),
            "live_spread_pct": opt_info.get("spread_pct"),
            "max_spread_pct": max_spread_pct,
            "disaster_sl_pct": disaster_sl_pct,
            "exch_sl_px": exch_sl_px,
            "opt_max_loss_pct": opt_max_loss_pct,
            "opt_guard_px": opt_guard_px,
            "profit_lock_active": profit_lock_active,
            "opt_ret_pct": 0.0,
            "last_opt_ltp": opt_info["ltp"],
            "last_opt_bid": opt_info["ltp"],
            "lot_size": opt_info["lot_size"],
            "lots": opt_info["lots"],
            "quantity": opt_info["quantity"],
            "capital_used": opt_info["capital_used"],
            "h29_score": meta.get("h29_score", 0.0),
            "rfac": meta.get("rfac", 0.0),
            "rfac_rank": meta.get("rfac_rank", 0),
            "bars_past_pd": meta.get("bars_past_pd", 0),
            "pb_vs_pd_pct": meta.get("pb_vs_pd_pct", 0.0),
            "spot_stop_pct": SPOT_CLOSE_SL_PCT,
            "spot_peak_ret": 0.0,
            "spot_ret": 0.0,
            "alt_spot_stop_pct": SPOT_CLOSE_SL_PCT,
            "alt_spot_peak_ret": 0.0,
            "alt_opt_peak_bid": ent_fill,
            "alt_opt_peak_pct": 0.0,
            "alt_closed": False,
            "closed": False,
        }
        self.state["positions"].append(pos)
        if origin == "auto":
            self.state["auto_taken"] = True
        if origin == "manual" and real_sim:
            tag = f"MANUAL REAL-SIM (1-Lot · ExchSL ₹{exch_sl_px} / Guard ₹{opt_guard_px})"
        elif origin == "manual":
            tag = "MANUAL ENTRY"
        elif real_sim:
            tag = f"AUTO #1 REAL-SIM (1-Lot · ExchSL ₹{exch_sl_px} / Guard ₹{opt_guard_px})"
        else:
            tag = "ENTERED #1 PICK"
        self.state["last_decision"] = {"symbol": opt_info["symbol"], "cut": hm_now, "reason": f"{tag} ({opt_info['contract_name']})"}
        stop_label = f"SL ₹{exch_sl_px} ({disaster_sl_pct:.0f}%) · {SPOT_CLOSE_SL_PCT:+.2f}% spot" if (real_sim and exch_sl_px) else f"{SPOT_CLOSE_SL_PCT:+.2f}% spot"
        self._emit(SOURCE, CAP, "ENTRY", now_ts, hm_sec, {
            "signal_id": sig_id,
            "origin": origin,
            "real_sim": real_sim,
            "name": opt_info["contract_name"],
            "symbol": opt_info["symbol"],
            "side": opt_info["side"],
            "expiry": opt_info["expiry"],
            "dte": opt_info["dte"],
            "entry": ent_fill,
            "ltp": opt_info["ltp"],
            "entry_spread_pct": opt_info.get("spread_pct"),
            "spread_pct": opt_info.get("spread_pct"),
            "max_spread_pct": max_spread_pct,
            "exch_sl_px": exch_sl_px,
            "disaster_sl_pct": disaster_sl_pct,
            "opt_guard_px": opt_guard_px,
            "opt_max_loss_pct": opt_max_loss_pct,
            "profit_lock_active": profit_lock_active,
            "opt_ret_pct": 0.0,
            "quantity": opt_info["quantity"],
            "lots": opt_info["lots"],
            "capital_used": opt_info["capital_used"],
            "stop_premium": stop_label,
            "stop_pct": SPOT_CLOSE_SL_PCT,
            "cr_state": "REAL_SIM" if real_sim else "OPEN",
            "entry_at": f"{day_iso} {hm_sec} IST",
            "h29_score": pos["h29_score"],
            "rfac": pos["rfac"],
            "rfac_rank": pos["rfac_rank"],
            "bars_past_pd": pos["bars_past_pd"],
            "pb_vs_pd_pct": pos["pb_vs_pd_pct"],
        }, f"ENTRY|{sig_id}")
        return pos

    def _close_position(
        self,
        pos: dict,
        exit_reason: str,
        hm_now: str,
        now_ts: float,
        chain_by_sym: Dict[str, List[dict]],
    ) -> None:
        if pos.get("closed"):
            return
        q = self._quote_contract(pos["symbol"], pos["leg"], pos["strike"], chain_by_sym)
        opt_bid = q[1] if q else float(pos.get("last_opt_bid", pos["entry_fill"]))
        spread_pct = q[2] if q else pos.get("live_spread_pct")
        qty = int(pos["quantity"])
        ent_fill = float(pos["entry_fill"])
        charges = calc_nse_option_charges(ent_fill, opt_bid, qty)
        net_pnl = round((opt_bid - ent_fill) * qty - charges, 2)
        opt_ret_pct = round((opt_bid / ent_fill - 1.0) * 100.0, 2) if ent_fill > 0 else 0.0
        intrabar_reason = exit_reason.startswith(("MANUAL_", "EXCH_", "OPT_", "LIVE_"))
        hm_sec = datetime.fromtimestamp(now_ts, IST).strftime("%H:%M:%S") if intrabar_reason else f"{hm_now}:00"
        pos["closed"] = True
        pos["exit_fill"] = opt_bid
        pos["exit_reason"] = exit_reason
        pos["exit_cut"] = hm_sec[:5] if intrabar_reason else hm_now
        pos["charges"] = charges
        pos["net_pnl"] = net_pnl
        pos["opt_ret_pct"] = opt_ret_pct
        pos["live_spread_pct"] = spread_pct
        if not pos.get("alt_closed"):
            pos["alt_closed"] = True
            pos["alt_exit_fill"] = opt_bid
            pos["alt_exit_reason"] = exit_reason
            pos["alt_exit_cut"] = pos["exit_cut"]
            pos["alt_net_pnl"] = net_pnl
        self._emit(SOURCE, CAP, "EXIT", now_ts, hm_sec, {
            "signal_id": pos["signal_id"],
            "origin": pos.get("origin", "auto"),
            "real_sim": bool(pos.get("real_sim")),
            "name": pos["contract_name"],
            "symbol": pos["symbol"],
            "side": pos["side"],
            "expiry": pos["expiry"],
            "dte": pos["dte"],
            "entry_fill": ent_fill,
            "entry": opt_bid,
            "entry_spread_pct": pos.get("entry_spread_pct"),
            "spread_pct": spread_pct,
            "exch_sl_px": pos.get("exch_sl_px"),
            "disaster_sl_pct": pos.get("disaster_sl_pct"),
            "opt_guard_px": pos.get("opt_guard_px"),
            "opt_max_loss_pct": pos.get("opt_max_loss_pct"),
            "profit_lock_active": bool(pos.get("profit_lock_active")),
            "opt_ret_pct": opt_ret_pct,
            "quantity": qty,
            "lots": pos["lots"],
            "charges": charges,
            "pnl": net_pnl,
            "reason": exit_reason,
            "exit_at": f"{self.day} {hm_sec} IST",
            "h29_score": pos["h29_score"],
            "rfac": pos["rfac"],
            "rfac_rank": pos["rfac_rank"],
            "spot_ret": pos.get("spot_ret", 0.0),
            "spot_stop_pct": pos.get("spot_stop_pct", SPOT_CLOSE_SL_PCT),
            "alt_pnl": pos.get("alt_net_pnl", net_pnl),
            "alt_fill": pos.get("alt_exit_fill", opt_bid),
            "alt_reason": pos.get("alt_exit_reason", exit_reason),
            "alt_cut": pos.get("alt_exit_cut", hm_now),
            "alt_closed": True,
            "alt_opt_peak_pct": pos.get("alt_opt_peak_pct", 0.0),
        }, f"EXIT|{pos['signal_id']}")

    def _emit_health(self, hm_now: str, now_ts: float, expiry: Optional[str], suffix: str) -> None:
        open_pos = self._open_positions()
        open_cnt = len(open_pos)
        total_cnt = len(self.state["positions"])
        killed = bool(self.state.get("killed"))
        if killed:
            status = "KILLED BY USER — entries halted"
        elif open_cnt > 0:
            names = ", ".join(p["contract_name"] for p in open_pos[:2])
            status = f"Monitoring {open_cnt} open ({names})"
        elif total_cnt > 0:
            last_p = self.state["positions"][-1]
            status = f"Done · {total_cnt} trade(s) · last {last_p['contract_name']} ({last_p.get('exit_reason')})"
        else:
            status = f"Scanning H29 v2 ({len(self.state['signals'])} passing · cut {hm_now})"
        self.state["status"] = status
        self._emit(SOURCE, CAP, "HEALTH", now_ts, datetime.fromtimestamp(now_ts, IST).strftime("%H:%M:%S"), {
            "status": status,
            "killed": killed,
            "last_cut": self.state.get("last_cut") or hm_now,
            "expiry": str(expiry or self.last_expiry or "")[:10],
            "dte": _dte_days(str(self.day), expiry or self.last_expiry),
            "open_positions": open_cnt,
            "slots_used": total_cnt,
            "daily_entries": total_cnt,
            "max_trades": 1,
            "passing_count": len(self.state["signals"]),
            "vix_chg_open": round(float(self.state.get("vix_chg_open", 0.0)), 2),
            "heartbeat_seconds": 900,
            "last_decision": self.state.get("last_decision"),
            "last_error": self.state.get("last_error"),
        }, suffix)

    def apply_control_commands(
        self,
        day_iso: str,
        now_ts: float,
        cmds: List[dict],
        candles: Optional[Dict[str, list]] = None,
        chain_rows: Optional[List[tuple]] = None,
        expiry: Optional[str] = None,
        live_chains_by_sym: Optional[Dict[str, List[dict]]] = None,
        live_spots: Optional[Dict[str, float]] = None,
    ) -> int:
        """Apply new idempotent user commands (MANUAL_TRADE, TAKE_PROFIT, CLOSE_ALL, KILL_BOT, RESUME_BOT)."""
        self.load_day(day_iso)
        if not cmds:
            return 0
        bars_map = self._bars_map_for_day(day_iso, candles if candles is not None else self.last_candles)
        chain_by_sym = _chain_by_symbol(chain_rows if chain_rows is not None else self.last_chain_rows)
        if live_chains_by_sym:
            for k, v in live_chains_by_sym.items():
                if v:
                    chain_by_sym[str(k).upper()] = v
        exp = expiry or self.last_expiry
        hm_now = datetime.fromtimestamp(now_ts, IST).strftime("%H:%M")
        applied = 0

        for cmd in cmds:
            cid = str(cmd.get("cmd_id") or "")
            if not cid or cid in self.state["processed_cmds"]:
                continue
            action = str(cmd.get("action") or "").upper()
            self.state["processed_cmds"].append(cid)
            applied += 1

            if action == "KILL_BOT":
                self.state["killed"] = True
                for pos in list(self._open_positions()):
                    self._close_position(pos, "MANUAL_KILL_EXIT", hm_now, now_ts, chain_by_sym)
                self.state["last_decision"] = {"symbol": "BOT", "cut": hm_now, "reason": "KILLED BY USER — all open positions closed"}

            elif action == "RESUME_BOT":
                self.state["killed"] = False
                self.state["last_decision"] = {"symbol": "BOT", "cut": hm_now, "reason": "RESUMED BY USER"}

            elif action == "CLOSE_ALL":
                closed_n = 0
                for pos in list(self._open_positions()):
                    self._close_position(pos, "MANUAL_CLOSE_ALL", hm_now, now_ts, chain_by_sym)
                    closed_n += 1
                self.state["last_decision"] = {"symbol": "ALL", "cut": hm_now, "reason": f"MANUAL CLOSE ALL ({closed_n} closed)"}

            elif action == "TAKE_PROFIT":
                target_sid = str(cmd.get("signal_id") or "")
                targets = [p for p in self._open_positions() if (not target_sid or p["signal_id"] == target_sid)]
                for pos in targets:
                    self._close_position(pos, "MANUAL_TAKE_PROFIT", hm_now, now_ts, chain_by_sym)
                self.state["last_decision"] = {"symbol": targets[0]["symbol"] if targets else "NONE", "cut": hm_now, "reason": f"MANUAL TAKE PROFIT ({len(targets)} closed)"}

            elif action == "MANUAL_TRADE":
                sym = str(cmd.get("symbol") or "").upper()
                side = str(cmd.get("side") or "").upper()
                if self.state.get("killed"):
                    self.state["last_decision"] = {"symbol": sym, "cut": hm_now, "reason": "MANUAL TRADE BLOCKED (bot is KILLED)"}
                    continue
                if not sym or side not in ("BULL", "BEAR"):
                    continue
                # Avoid duplicate open position on the same symbol
                if any(p["symbol"] == sym and not p.get("closed") for p in self.state["positions"]):
                    self.state["last_decision"] = {"symbol": sym, "cut": hm_now, "reason": "MANUAL TRADE SKIPPED (already open)"}
                    continue
                sig_match = next((s for s in self.state["signals"] if s["sym"] == sym and s["side"] == side), None)
                spot = float((live_spots or {}).get(sym) or 0.0)
                if spot <= 0 and sig_match:
                    spot = float(sig_match["spot_ltp"])
                if spot <= 0 and bars_map.get(sym):
                    spot = float(bars_map[sym][-1][4])

                real_sim = bool(cmd.get("real_sim", False))
                strict_liq = bool(cmd.get("strict_liquidity", False)) if real_sim else False
                max_spread = _clamp_float(cmd.get("max_spread_pct"), 0.5, 10.0, SIM_DEFAULT_MAX_SPREAD_PCT if real_sim else MAX_SPREAD_PCT)
                lots_mode = "1_lot" if str(cmd.get("lots_mode") or "").lower() == "1_lot" else "budget"
                disaster_sl = _clamp_float(cmd.get("disaster_sl_pct"), -60.0, -5.0, SIM_DEFAULT_DISASTER_SL_PCT)
                opt_max_loss = _clamp_float(cmd.get("opt_max_loss_pct"), -50.0, -5.0, SIM_DEFAULT_OPT_MAX_LOSS_PCT)
                profit_lock = bool(cmd.get("profit_lock", True))
                sim_cfg = {
                    "real_sim": real_sim,
                    "max_spread_pct": max_spread,
                    "lots_mode": lots_mode,
                    "disaster_sl_pct": disaster_sl,
                    "opt_max_loss_pct": opt_max_loss,
                    "profit_lock": profit_lock,
                    "strict_liquidity": strict_liq,
                } if real_sim else None

                opt_info, opt_err = self._select_atm_contract(
                    sym, side, spot, day_iso, exp, chain_by_sym,
                    enforce_prime_dte=False,
                    max_spread_pct=max_spread,
                    lots_mode=lots_mode,
                    strict_liquidity=strict_liq,
                )
                if opt_info:
                    meta = sig_match or {"signal_spot": spot or opt_info.get("spot", 0.0), "rfac": 0.0, "rfac_rank": 0, "h29_score": 0.0, "bars_past_pd": 0, "pb_vs_pd_pct": 0.0}
                    if spot > 0:
                        meta = {**meta, "signal_spot": spot}
                    self._open_position(day_iso, hm_now, now_ts, opt_info, meta, origin="manual", sim_cfg=sim_cfg)
                    if sig_match:
                        sig_match["manual_traded"] = 1
                else:
                    prefix = "MANUAL REAL-SIM BLOCKED" if real_sim else "MANUAL TRADE FAILED"
                    self.state["last_decision"] = {"symbol": sym, "cut": hm_now, "reason": f"{prefix}: {opt_err}"}
                    self._emit(SOURCE, CAP, "SKIP", now_ts, datetime.fromtimestamp(now_ts, IST).strftime("%H:%M:%S"), {
                        "name": sym, "side": side, "reason": f"{prefix}: {opt_err}",
                    }, f"SKIP|MAN|{cid}")

        if applied > 0:
            self._emit_health(hm_now, now_ts, exp, f"CTRL|{cid[:8]}|{self.state['sequence']}")
            self.save()
        return applied

    def _update_signal_tracking(self, hm_now: str, bars_map: Dict[str, List[list]]) -> None:
        bar_hm = _hm_sub_5(hm_now)
        for sig in self.state["signals"]:
            if sig.get("runner_done"):
                continue
            sym = sig["sym"]
            side_sgn = 1 if sig["side"] == "BULL" else -1
            bars = bars_map.get(sym) or []
            bar = next((b for b in bars if b[0] == bar_hm), None)
            if not bar:
                continue
            ep = sig.get("entry_spot")
            if not ep:
                if bar_hm >= sig["cut"]:
                    sig["entry_spot"] = float(bar[1])
                    ep = sig["entry_spot"]
                else:
                    continue
            hi, lo, cl = float(bar[2]), float(bar[3]), float(bar[4])
            fav = side_sgn * ((hi if side_sgn == 1 else lo) / ep - 1.0) * 100.0
            adv = side_sgn * ((lo if side_sgn == 1 else hi) / ep - 1.0) * 100.0
            c_ret = side_sgn * (cl / ep - 1.0) * 100.0

            sig["mfe_pct"] = round(max(float(sig.get("mfe_pct", 0.0)), fav), 2)
            sig["mae_pct"] = round(min(float(sig.get("mae_pct", 0.0)), adv), 2)
            sig["spot_ltp"] = round(cl, 2)

            stop_pct = float(sig.get("stop_pct", SPOT_CLOSE_SL_PCT))
            peak = float(sig.get("peak_ret", 0.0))

            if stop_pct < 0 and adv <= SPOT_HARD_SL_PCT:
                sig["runner_ret"] = round(SPOT_HARD_SL_PCT, 2)
                sig["runner_rs"] = "HARD_SL"
                sig["runner_ex"] = bar_hm
                sig["runner_done"] = True
                continue
            if c_ret <= stop_pct:
                sig["runner_ret"] = round(c_ret, 2)
                sig["runner_rs"] = "SL" if stop_pct < 0 else "TRAIL"
                sig["runner_ex"] = bar_hm
                sig["runner_done"] = True
                continue
            if c_ret > peak:
                peak = c_ret
            for tr, lk in TRAIL_STEPS:
                if peak >= tr:
                    stop_pct = max(stop_pct, lk)
            sig["peak_ret"] = round(peak, 3)
            sig["stop_pct"] = round(stop_pct, 2)
            sig["runner_ret"] = round(c_ret, 2)
            if hm_now >= EOD_SQUARE_OFF_IST:
                sig["runner_rs"] = "EOD"
                sig["runner_ex"] = bar_hm
                sig["runner_done"] = True
            else:
                sig["runner_rs"] = "TRAIL_OPEN" if stop_pct > 0 else "OPEN"
                sig["runner_ex"] = hm_now

    def _emit_position_mtm(self, pos: dict, opt_ltp: float, opt_bid: float, hm_label: str, now_ts: float, suffix: str) -> None:
        qty = int(pos["quantity"])
        ent_fill = float(pos["entry_fill"])
        charges = calc_nse_option_charges(ent_fill, opt_bid, qty)
        net_pnl = round((opt_bid - ent_fill) * qty - charges, 2)
        opt_ret_pct = round((opt_bid / ent_fill - 1.0) * 100.0, 2) if ent_fill > 0 else 0.0
        pos["opt_ret_pct"] = opt_ret_pct
        real_sim = bool(pos.get("real_sim"))
        exch_sl_px = pos.get("exch_sl_px")
        stop_pct = float(pos.get("spot_stop_pct", SPOT_CLOSE_SL_PCT))
        if real_sim and exch_sl_px:
            stop_str = f"SL ₹{exch_sl_px} ({pos.get('disaster_sl_pct', SIM_DEFAULT_DISASTER_SL_PCT):.0f}%) · {stop_pct:+.2f}% spot"
        else:
            stop_str = f"{stop_pct:+.2f}% spot"
        hm_sec = hm_label if len(hm_label) >= 8 else f"{hm_label}:00"
        self._emit(SOURCE, CAP, "MTM", now_ts, hm_sec, {
            "signal_id": pos["signal_id"],
            "origin": pos.get("origin", "auto"),
            "real_sim": real_sim,
            "name": pos["contract_name"],
            "symbol": pos["symbol"],
            "side": pos["side"],
            "expiry": pos["expiry"],
            "entry": opt_bid,
            "ltp": opt_ltp,
            "entry_spread_pct": pos.get("entry_spread_pct"),
            "spread_pct": pos.get("live_spread_pct"),
            "exch_sl_px": exch_sl_px,
            "disaster_sl_pct": pos.get("disaster_sl_pct"),
            "opt_guard_px": pos.get("opt_guard_px"),
            "opt_max_loss_pct": pos.get("opt_max_loss_pct"),
            "profit_lock_active": bool(pos.get("profit_lock_active")),
            "opt_ret_pct": opt_ret_pct,
            "quantity": qty,
            "lots": pos["lots"],
            "pnl": net_pnl,
            "spot_ret": pos.get("spot_ret", 0.0),
            "peak_gain_pct": pos.get("spot_peak_ret", 0.0),
            "stop_pct": stop_pct,
            "stop_premium": stop_str,
            "cr_state": "TRAIL_OPEN" if stop_pct > 0 else ("REAL_SIM" if real_sim else "OPEN"),
            "quote_at": f"{hm_label} IST",
            "alt_pnl": pos.get("alt_net_pnl", net_pnl) if pos.get("alt_closed") else net_pnl,
            "alt_fill": pos.get("alt_exit_fill", opt_bid) if pos.get("alt_closed") else opt_bid,
            "alt_reason": pos.get("alt_exit_reason", "") if pos.get("alt_closed") else "",
            "alt_cut": pos.get("alt_exit_cut", "") if pos.get("alt_closed") else "",
            "alt_closed": bool(pos.get("alt_closed")),
            "alt_opt_peak_pct": pos.get("alt_opt_peak_pct", 0.0),
        }, suffix)

    def tick_live_positions(
        self,
        day_iso: str,
        now_ts: float,
        live_chains_by_sym: Dict[str, List[dict]],
        live_spots: Optional[Dict[str, float]] = None,
    ) -> int:
        """15s intrabar safety monitor for open real_sim manual forward-test positions."""
        self.load_day(day_iso)
        sim_open = [p for p in self._open_positions() if p.get("real_sim")]
        if not sim_open:
            return 0
        hm_now = datetime.fromtimestamp(now_ts, IST).strftime("%H:%M")
        hm_sec = datetime.fromtimestamp(now_ts, IST).strftime("%H:%M:%S")
        events = 0
        for pos in sim_open:
            sym = pos["symbol"]
            if sym not in live_chains_by_sym or not live_chains_by_sym[sym]:
                continue
            q = self._quote_contract(sym, pos["leg"], pos["strike"], live_chains_by_sym)
            if not q:
                continue
            opt_ltp, opt_bid, spread_pct = q
            pos["last_opt_ltp"] = opt_ltp
            pos["last_opt_bid"] = opt_bid
            pos["live_spread_pct"] = spread_pct
            live_spot = (live_spots or {}).get(sym)
            if live_spot is None:
                for row in live_chains_by_sym[sym]:
                    if float(row.get("spot") or 0) > 0:
                        live_spot = float(row["spot"])
                        break
            exit_reason = evaluate_intrabar_safety_exit(pos, live_spot, opt_ltp, opt_bid, hm_now)
            if exit_reason:
                self.state["last_decision"] = {"symbol": sym, "cut": hm_sec, "reason": f"REAL-SIM EXIT: {exit_reason} @ ₹{opt_bid}"}
                self._close_position(pos, exit_reason, hm_now, now_ts, live_chains_by_sym)
                self._emit_health(hm_now, now_ts, pos.get("expiry"), f"SIMEXIT|{pos['signal_id']}|{int(now_ts)}")
                events += 1
            else:
                last_pub = float(self._last_live_mtm_ts.get(pos["signal_id"], 0.0))
                if now_ts - last_pub >= SIM_MTM_PUBLISH_INTERVAL_SEC:
                    self._last_live_mtm_ts[pos["signal_id"]] = now_ts
                    self._emit_position_mtm(pos, opt_ltp, opt_bid, hm_sec, now_ts, f"LIVE|{pos['signal_id']}|{int(now_ts)}")
                    events += 1
        if events > 0:
            self.save()
        return events

    def _manage_open_positions(
        self,
        hm_now: str,
        now_ts: float,
        bars_map: Dict[str, List[list]],
        chain_by_sym: Dict[str, List[dict]],
    ) -> None:
        bar_hm = _hm_sub_5(hm_now)
        for pos in list(self._open_positions()):
            sym = pos["symbol"]
            bars = bars_map.get(sym) or []
            bar = next((b for b in bars if b[0] == bar_hm), None)

            q = self._quote_contract(sym, pos["leg"], pos["strike"], chain_by_sym)
            opt_ltp = q[0] if q else float(pos.get("last_opt_ltp", pos["entry_fill"]))
            opt_bid = q[1] if q else float(pos.get("last_opt_bid", pos["entry_fill"]))
            if q:
                pos["live_spread_pct"] = q[2]
            pos["last_opt_ltp"] = opt_ltp
            pos["last_opt_bid"] = opt_bid

            # Shadow A/B Profit-Lock evaluation (parallel, never alters live auto exit)
            if not pos.get("alt_closed"):
                alt_reason = evaluate_profit_lock_exit(pos, bar, opt_bid, hm_now)
                if alt_reason:
                    qty = int(pos["quantity"])
                    ent_fill = float(pos["entry_fill"])
                    alt_chg = calc_nse_option_charges(ent_fill, opt_bid, qty)
                    pos["alt_closed"] = True
                    pos["alt_exit_fill"] = opt_bid
                    pos["alt_exit_reason"] = alt_reason
                    pos["alt_exit_cut"] = hm_now
                    pos["alt_net_pnl"] = round((opt_bid - ent_fill) * qty - alt_chg, 2)

            exit_reason = None
            if pos.get("real_sim"):
                live_spot = float(bar[4]) if bar else None
                exit_reason = evaluate_intrabar_safety_exit(pos, live_spot, opt_ltp, opt_bid, hm_now)
            if not exit_reason:
                exit_reason = evaluate_spot_exit(pos, bar, hm_now)

            if exit_reason:
                self._close_position(pos, exit_reason, hm_now, now_ts, chain_by_sym)
            else:
                self._emit_position_mtm(pos, opt_ltp, opt_bid, hm_now, now_ts, f"MTM|{pos['signal_id']}|{hm_now}")

    def process_cut(
        self,
        day_iso: str,
        hm_now: str,
        now_ts: float,
        rusty_doc: Optional[dict],
        candles: Optional[Dict[str, list]],
        chain_rows: Optional[List[tuple]],
        expiry: Optional[str],
        vix_chg_open: Optional[float] = None,
    ) -> Dict[str, Any]:
        self.load_day(day_iso)
        if candles:
            self.last_candles = candles
        if chain_rows:
            self.last_chain_rows = chain_rows
        if expiry:
            self.last_expiry = expiry

        if self.state.get("last_cut") == hm_now:
            return {"cut": hm_now, "status": "duplicate_cut"}
        self.state["last_cut"] = hm_now
        if vix_chg_open is not None and math.isfinite(vix_chg_open):
            self.state["vix_chg_open"] = float(vix_chg_open)
        vix_now = float(self.state.get("vix_chg_open", 0.0))

        bars_map = self._bars_map_for_day(day_iso, candles)
        chain_by_sym = _chain_by_symbol(chain_rows)

        # 1. Manage all open paper positions (auto + manual) & update signal tracking
        self._manage_open_positions(hm_now, now_ts, bars_map, chain_by_sym)
        self._update_signal_tracking(hm_now, bars_map)

        # 2. Scan for new Kairos H29 v2 qualifying stocks within 09:40..11:00 IST
        new_cands: List[dict] = []
        if ENTRY_START_IST <= hm_now <= ENTRY_END_IST and rusty_doc:
            bar_hm = _hm_sub_5(hm_now)
            hist, sym_to_sec, sec_to_syms, denoms = self._daily_hist_for_day(day_iso)

            sym_rf: Dict[str, Tuple[float, float, int]] = {}
            for sym, bars in bars_map.items():
                den = denoms.get(sym)
                if not den or den <= 0:
                    continue
                o20 = None
                pk_mv = 0.0
                cur_mv = 0.0
                sgn = 1
                found = False
                for b in bars:
                    if b[0] > bar_hm:
                        break
                    if b[0] >= "09:20":
                        if o20 is None:
                            o20 = float(b[1])
                        if o20 > 0:
                            cx = float(b[4])
                            cur_mv = abs(cx - o20)
                            if cur_mv > pk_mv:
                                pk_mv = cur_mv
                            sgn = 1 if cx >= o20 else -1
                            if b[0] == bar_hm:
                                found = True
                if found and o20 and o20 > 0:
                    sym_rf[sym] = (pk_mv / den, cur_mv / den, sgn)

            bulls = sorted([(v[0], s) for s, v in sym_rf.items() if v[2] == 1], reverse=True)
            bears = sorted([(v[0], s) for s, v in sym_rf.items() if v[2] == -1], reverse=True)
            bull_rank = {s: i + 1 for i, (_, s) in enumerate(bulls)}
            bear_rank = {s: i + 1 for i, (_, s) in enumerate(bears)}

            n50_net = sum(sym_rf[s][2] * sym_rf[s][1] for s in NIFTY50_SYMS if s in sym_rf)
            sec_scores: Dict[str, float] = {}
            for sec, syms in sec_to_syms.items():
                vals = [sym_rf[s] for s in syms if s in sym_rf]
                if vals:
                    sec_scores[sec] = sum(v[2] * v[0] for v in vals) / len(vals)

            rusty_rows: List[dict] = []
            for bucket in ("all", "bull", "bear"):
                b_rows = rusty_doc.get(bucket)
                if isinstance(b_rows, list):
                    rusty_rows.extend(b_rows)
            seen_cut_keys = set()
            for r in rusty_rows:
                if not isinstance(r, dict):
                    continue
                sym = str(r.get("s") or r.get("symbol") or r.get("n") or "").upper()
                pb_n = r.get("pb_n")
                pb_cut = str(r.get("pb_cut") or "")
                pb_dir = str(r.get("pb_dir") or "").upper()
                if not sym or pb_cut != hm_now or pb_n not in (1, 2) or pb_dir not in ("BULL", "BEAR"):
                    continue
                cand_key = f"{sym}|{pb_dir}"
                if cand_key in seen_cut_keys or cand_key in self.state["signal_keys"]:
                    continue
                seen_cut_keys.add(cand_key)

                side_sgn = 1 if pb_dir == "BULL" else -1
                rf_info = sym_rf.get(sym)
                if not rf_info:
                    continue
                rfac_pk = rf_info[0]
                rfac_rk = bull_rank.get(sym, 999) if side_sgn == 1 else bear_rank.get(sym, 999)
                if rfac_pk < 1.15 or rfac_rk > 20:
                    continue

                h_rows = hist.get(sym) or []
                if len(h_rows) < 3:
                    continue
                pd_h, pd_l, pd_c = float(h_rows[-1][1]), float(h_rows[-1][2]), float(h_rows[-1][3])
                pd_o = float(h_rows[-1][4]) if len(h_rows[-1]) > 4 else pd_c
                h3 = max(float(x[1]) for x in h_rows[-3:])
                l3 = min(float(x[2]) for x in h_rows[-3:])
                brk_pd = pd_h if side_sgn == 1 else pd_l
                brk_3d = h3 if side_sgn == 1 else l3

                bars = [b for b in (bars_map.get(sym) or []) if b[0] <= bar_hm]
                if len(bars) < 3 or bars[-1][0] != bar_hm:
                    continue
                idx = len(bars) - 1
                c_i = float(bars[idx][4])

                if not ((c_i > brk_pd and c_i > brk_3d) if side_sgn == 1 else (c_i < brk_pd and c_i < brk_3d)):
                    continue

                bars_past_pd = sum(1 for k in range(idx) if (float(bars[k][4]) > brk_pd if side_sgn == 1 else float(bars[k][4]) < brk_pd))
                bars_past_3d = sum(1 for k in range(idx) if (float(bars[k][4]) > brk_3d if side_sgn == 1 else float(bars[k][4]) < brk_3d))
                if bars_past_pd < 1:
                    continue
                lo_i = max(0, idx - 3)
                pb_ext = min(float(bars[k][3]) for k in range(lo_i, idx + 1)) if side_sgn == 1 else max(float(bars[k][2]) for k in range(lo_i, idx + 1))
                pb_vs_pd_pct = side_sgn * (pb_ext - brk_pd) / brk_pd * 100.0
                if pb_vs_pd_pct < -0.20:
                    continue

                sd = _compute_st10_1(bars)
                st_streak = 0
                for k in range(idx, -1, -1):
                    if sd[k] == side_sgn:
                        st_streak += 1
                    else:
                        break
                st_flips = sum(1 for k in range(1, idx + 1) if sd[k] != sd[k - 1])
                if st_streak < 3 or st_flips > 1:
                    continue
                ws = max(0, idx - 11)
                sr = sum(max(1e-6, float(bars[k][2]) - float(bars[k][3])) for k in range(ws, idx + 1))
                trend_er = (side_sgn * (c_i - float(bars[ws][1])) / sr) if sr > 0 else 0.0
                tr_rng = float(bars[idx][2]) - float(bars[idx][3])
                trig_body = (side_sgn * (c_i - float(bars[idx][1])) / tr_rng) if tr_rng > 0 else 0.0
                if trend_er < 0.28 or trig_body < 0.40:
                    continue

                rej_wick = 0.0
                for k in range(max(0, idx - 1), idx + 1):
                    ok, hk, lk, ck = float(bars[k][1]), float(bars[k][2]), float(bars[k][3]), float(bars[k][4])
                    rk = hk - lk
                    if rk > 0:
                        w = ((min(ok, ck) - lk) / rk) if side_sgn == -1 else ((hk - max(ok, ck)) / rk)
                        if w > rej_wick:
                            rej_wick = w
                if rej_wick >= 0.50:
                    continue

                move_prev_cl = side_sgn * (c_i / pd_c - 1.0) * 100.0 if pd_c > 0 else 0.0
                pd_same_dir = side_sgn * ((pd_c / pd_o - 1.0) * 100.0) if pd_o > 0 else 0.0
                cum_2d = max(0.0, pd_same_dir) + max(0.0, move_prev_cl)
                if pd_same_dir >= 3.5 and cum_2d >= 6.0:
                    continue
                n50_dir = side_sgn * n50_net
                if move_prev_cl > 4.5 or (n50_dir < 0.0 and move_prev_cl > 3.5):
                    continue

                sec = sym_to_sec.get(sym, "OTHER")
                sec_dir = side_sgn * sec_scores.get(sec, 0.0)
                if not ((n50_dir > 0.0 and sec_dir >= 0.15) or sec_dir >= 0.45):
                    continue
                if side_sgn == 1 and vix_now > 6.0:
                    continue
                if side_sgn == -1 and vix_now <= 0.0:
                    continue

                # Live OI Microstructure Gate: Clear Room to Overhead OI Wall (>=1.0%) + Directional OI Flow (>0)
                oi_wall_pct, oi_flow = _compute_live_oi_metrics(chain_rows, sym, side_sgn, c_i)
                if oi_wall_pct is not None and oi_wall_pct < 1.0:
                    continue
                if oi_flow is not None and oi_flow <= 0.0:
                    continue

                score = round(
                    min(rfac_pk, 3.0) * 1.5
                    + (25.0 - min(rfac_rk, 25)) / 10.0
                    + trend_er * 2.5
                    + trig_body * 1.0
                    + (0.75 if pb_vs_pd_pct >= 0.0 else 0.0)
                    + (0.50 if bars_past_3d >= 2 else 0.0),
                    3,
                )
                opt_info, opt_err = self._select_atm_contract(
                    sym, pb_dir, c_i, day_iso, expiry, chain_by_sym,
                    enforce_prime_dte=True,
                    max_spread_pct=SIM_DEFAULT_MAX_SPREAD_PCT,
                    lots_mode="1_lot",
                    strict_liquidity=True,
                )
                new_cands.append({
                    "sym": sym, "side": pb_dir, "sector": sec, "cut": hm_now, "pb_num": int(pb_n),
                    "rfac": round(rfac_pk, 2), "rfac_rank": int(rfac_rk),
                    "bars_past_pd": int(bars_past_pd), "bars_past_3d": int(bars_past_3d),
                    "pb_vs_pd_pct": round(pb_vs_pd_pct, 2), "er": round(trend_er, 2), "body": round(trig_body, 2),
                    "move_pct": round(move_prev_cl, 2), "n50_rac": round(n50_dir, 1), "sec_score": round(sec_dir, 2),
                    "vix_chg": round(vix_now, 2), "oi_wall_pct": oi_wall_pct, "oi_flow": oi_flow, "h29_score": score,
                    "signal_spot": round(c_i, 2), "entry_spot": round(c_i, 2), "spot_ltp": round(c_i, 2),
                    "mfe_pct": 0.0, "mae_pct": 0.0, "runner_ret": 0.0, "runner_rs": "OPEN", "runner_ex": hm_now,
                    "runner_done": False,
                    "dte": opt_info["dte"] if opt_info else _dte_days(day_iso, expiry),
                    "strike": opt_info["strike"] if opt_info else None,
                    "opt_ltp": opt_info["ltp"] if opt_info else None,
                    "lots": opt_info["lots"] if opt_info else 0,
                    "opt_info": opt_info, "opt_err": opt_err,
                })

            new_cands.sort(key=lambda c: (-c["h29_score"], c["rfac_rank"], c["sym"]))

            for cand in new_cands:
                self.state["signal_keys"].append(f"{cand['sym']}|{cand['side']}")
                ord_n = len(self.state["signals"]) + 1
                is_picked = False

                if not self.state.get("auto_taken") and not self.state.get("killed"):
                    opt_info = cand.get("opt_info")
                    if opt_info:
                        is_picked = True
                        self._open_position(day_iso, hm_now, now_ts, opt_info, cand, origin="auto", sim_cfg=AUTO_REAL_SIM_CFG)
                    else:
                        skip_key = f"{cand['sym']}|{hm_now}"
                        if skip_key not in self.state["skipped_ids"]:
                            self.state["skipped_ids"].append(skip_key)
                            self.state["last_decision"] = {"symbol": cand["sym"], "cut": hm_now, "reason": f"SKIPPED: {cand.get('opt_err')}"}
                            self._emit(SOURCE, CAP, "SKIP", now_ts, f"{hm_now}:00", {
                                "name": cand["sym"], "side": cand["side"],
                                "reason": str(cand.get("opt_err") or "Contract unavailable"),
                            }, f"SKIP|{skip_key}")

                sig_clean = {k: v for k, v in cand.items() if k not in ("opt_info", "opt_err")}
                sig_clean["ord"] = ord_n
                sig_clean["picked"] = 1 if is_picked else 0
                self.state["signals"].append(sig_clean)

        if self.state["signals"] or hm_now in ("09:40", "10:00", "10:30", "11:00", "15:15"):
            self._emit(SIG_SOURCE, SIG_CAP, "SNAPSHOT", now_ts, f"{hm_now}:00", {
                "cut": hm_now,
                "expiry": str(expiry or "")[:10],
                "dte": _dte_days(day_iso, expiry),
                "vix_chg_open": round(vix_now, 2),
                "killed": bool(self.state.get("killed")),
                "count": len(self.state["signals"]),
                "rows": self.state["signals"],
            }, f"SNAP|{hm_now}")

        self._emit_health(hm_now, now_ts, expiry, f"HEALTH|{hm_now}")
        self.save()
        return {
            "cut": hm_now,
            "new_signals": len(new_cands),
            "total_signals": len(self.state["signals"]),
            "open_positions": len(self._open_positions()),
            "killed": bool(self.state.get("killed")),
            "vix_chg": vix_now,
        }

    def emit_startup_health(self, day_iso: str, now_ts: float, expiry: Optional[str]) -> None:
        self.load_day(day_iso)
        if expiry:
            self.last_expiry = expiry
        hm_now = datetime.fromtimestamp(now_ts, IST).strftime("%H:%M")
        self._emit_health(hm_now, now_ts, expiry, f"START|{hm_now}")
        self.save()

    async def flush_pending(self, client: Any, cfg: Optional[dict], ords_token_fn: Callable) -> int:
        if not cfg or client is None or not self.state.get("pending"):
            return 0
        sent = 0
        try:
            tok = await ords_token_fn(client, cfg)
            headers = {"Authorization": "Bearer " + tok, "Content-Type": "application/json"}
            url = cfg["base"] + cfg["path"]
            remaining = []
            failed = False
            for doc in self.state["pending"]:
                if failed:
                    remaining.append(doc)
                    continue
                try:
                    r = await client.post(url, content=json.dumps(doc), headers=headers, timeout=12)
                    if r.status_code in (200, 201):
                        sent += 1
                    else:
                        self.state["last_error"] = f"ORDS HTTP {r.status_code}"
                        remaining.append(doc)
                        failed = True
                except Exception as exc:
                    self.state["last_error"] = f"ORDS {type(exc).__name__}"
                    remaining.append(doc)
                    failed = True
            if not failed:
                self.state["last_error"] = None
            self.state["pending"] = remaining
            self.save()
        except Exception as exc:
            self.state["last_error"] = f"ORDS token {type(exc).__name__}"
            self.save()
        return sent


_ENGINE: Optional[KairosH29Engine] = None


def _get_engine() -> KairosH29Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = KairosH29Engine(DEFAULT_DATA_DIR, DEFAULT_PB_DIR)
    return _ENGINE


async def on_startup(client: Any, expiry: Optional[str], cfg: Optional[dict], ords_token_fn: Callable) -> int:
    eng = _get_engine()
    now_dt = datetime.now(IST)
    day_iso = now_dt.strftime("%Y-%m-%d")
    if eng.lot_store:
        await eng.lot_store.ensure_loaded(client, day_iso)
    eng.emit_startup_health(day_iso, now_dt.timestamp(), expiry)
    return await eng.flush_pending(client, cfg, ords_token_fn)


async def poll_controls(
    client: Any,
    cfg: Optional[dict],
    ords_token_fn: Callable,
    eq_keys: Optional[Dict[str, str]] = None,
    expiry: Optional[str] = None,
    upstox_hdr: Optional[dict] = None,
) -> int:
    """15s poll for user commands + real-time intrabar safety monitor on open real_sim positions."""
    eng = _get_engine()
    now_dt = datetime.now(IST)
    day_iso = now_dt.strftime("%Y-%m-%d")
    eng.load_day(day_iso)
    exp = expiry or eng.last_expiry
    if exp:
        eng.last_expiry = exp

    cmds = await fetch_control_commands(client, cfg, ords_token_fn, day_iso)
    new_cmds = [c for c in cmds if str(c.get("cmd_id") or "") and str(c.get("cmd_id")) not in eng.state.get("processed_cmds", [])]

    # Collect unique symbols needing a fresh live Upstox option chain (new MANUAL_TRADE or open real_sim)
    need_syms: set[str] = set()
    for c in new_cmds:
        if str(c.get("action") or "").upper() == "MANUAL_TRADE":
            sym = str(c.get("symbol") or "").upper()
            if sym:
                need_syms.add(sym)
        elif str(c.get("action") or "").upper() in ("TAKE_PROFIT", "CLOSE_ALL", "KILL_BOT"):
            for p in eng._open_positions():
                need_syms.add(str(p.get("symbol") or "").upper())
    for p in eng._open_positions():
        if p.get("real_sim"):
            need_syms.add(str(p.get("symbol") or "").upper())

    live_chains: Dict[str, List[dict]] = {}
    live_spots: Dict[str, float] = {}
    if need_syms and eq_keys and exp and client is not None:
        if eng.lot_store:
            await eng.lot_store.ensure_loaded(client, day_iso)
        for sym in sorted(need_syms):
            ek = eq_keys.get(sym)
            if not ek:
                continue
            rows, sp = await fetch_live_option_chain(client, sym, ek, exp, upstox_hdr=upstox_hdr)
            if rows:
                live_chains[sym] = rows
            if sp and sp > 0:
                live_spots[sym] = sp

    applied = 0
    if new_cmds:
        applied += eng.apply_control_commands(
            day_iso, now_dt.timestamp(), new_cmds,
            expiry=exp, live_chains_by_sym=live_chains, live_spots=live_spots,
        )
    if live_chains and any(p.get("real_sim") for p in eng._open_positions()):
        applied += eng.tick_live_positions(day_iso, now_dt.timestamp(), live_chains, live_spots)

    if applied > 0:
        await eng.flush_pending(client, cfg, ords_token_fn)
    return applied


async def on_cut(
    client: Any,
    cut_ts: datetime,
    rusty_doc: Optional[dict],
    candles: Optional[Dict[str, list]],
    chain_rows: Optional[List[tuple]],
    expiry: Optional[str],
    cfg: Optional[dict],
    ords_token_fn: Callable,
) -> Dict[str, Any]:
    eng = _get_engine()
    day_iso = cut_ts.strftime("%Y-%m-%d")
    hm_now = cut_ts.strftime("%H:%M")
    if eng.lot_store:
        await eng.lot_store.ensure_loaded(client, day_iso)
    # Apply any pending user control commands BEFORE evaluating the new cut
    cmds = await fetch_control_commands(client, cfg, ords_token_fn, day_iso)
    if cmds:
        eng.apply_control_commands(day_iso, time.time(), cmds, candles=candles, chain_rows=chain_rows, expiry=expiry)
    vix_chg = await fetch_india_vix_chg_open(client) if ENTRY_START_IST <= hm_now <= ENTRY_END_IST else None
    res = eng.process_cut(day_iso, hm_now, time.time(), rusty_doc, candles, chain_rows, expiry, vix_chg)
    res["published"] = await eng.flush_pending(client, cfg, ords_token_fn)
    return res
