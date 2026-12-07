"""H29 SWING TRADE — Automated Paper/Live Swing Bot (S9 Balanced Sector-Alpha Strategy).

100% Python standard library (zero pandas/numpy/httpx required on 1 GB Oracle VMs; <30 MB peak RAM).
Runs as a scheduled oneshot systemd timer (0 MB RAM when idle):
  --phase open   (09:16 IST) : Execute queued 50E/21E morning exits + hard-stop check + ORDS publish
  --phase mtm    (every 15m) : Live LTP MTM running P&L + hard-stop check + website control commands
  --phase entry  (15:18 IST) : Live regime check + Ready Watchlist 15:18 confirmed breakouts + entries
  --phase eod    (16:25 IST) : NSE Bhavcopy + 26 Nifty Sectoral Indices sync + trail exits + watchlist

Strategy Spec (S9 Balanced — verified 2024–2026 across 2,429 NSE EQ stocks: +20.4% CAGR, PF 2.02, -15.4% DD):
  - Universe: All NSE EQ stocks (ADTV20 >= ₹10 Cr, Price >= ₹50, >= 210 bars)
  - Trend: Close > 21E > 50E > 200E, 200E rising vs 20d ago, within 5% of 52W High
  - Base/VCP: 15-session pivot, base depth <= 18%, (tight5 <= 8% OR ATR5/ATR20 <= 0.95)
  - Breakout (15:18 IST): Close > Pivot (prev <= Pivot*1.01), Vol >= 1.5x 50d avg, ClosePos >= 0.60, not extended
  - Alpha: Cross-sectional RS >= 85, Top 40% sector, Official Sector Index > 21E & 50E, Double RS (Stock > Sector > N500)
  - Regime Gate: Nifty 500 > 50E, Midcap 150 > 50E, Market Breadth > 50E >= 45%, India VIX < 20
  - Risk: ₹10,00,000 capital, max 8 positions, max 3/sector, 1.5% risk/trade, 16% max pos cap, base-low -8% SL
  - Dynamic Exit (DynExit): Trail 50 EMA close; tighten to 21 EMA if Stock's Sector Index < 50E or Nifty 500 < 50E
"""
from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import io
import json
import math
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

IST = timezone(timedelta(hours=5, minutes=30))
HOME = Path(__file__).resolve().parent
DEFAULT_DB = HOME / "data" / "nse_swing_vm.db"
STATE_JSON = HOME / "data" / "h29_swing_latest.json"

NSE_BHAV_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
UPSTOX_HIST_V2 = "https://api.upstox.com/v2/historical-candle/{key}/day/{to_date}/{from_date}"
UPSTOX_INTRA_V3 = "https://api.upstox.com/v3/historical-candle/intraday/{key}/days/1"

BROWSER_HDR = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json,text/csv,*/*",
}
UPSTOX_HDR = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

# Exact S9 Balanced Production Parameters
CFG = {
    "initial_capital": 1_000_000.0,
    "min_price": 50.0,
    "min_adtv_cr": 10.0,
    "min_history": 210,
    "max_pct_52w": 5.0,
    "max_base_depth": 18.0,
    "max_tight5": 8.0,
    "max_atr_ratio": 0.95,
    "min_vol_ratio": 1.5,
    "min_close_pos": 0.60,
    "max_above_pivot": 5.0,
    "max_above_ema21": 12.0,
    "min_rs_rating": 85.0,
    "top_sec_pct": 0.40,
    "min_breadth": 45.0,
    "max_vix": 20.0,
    "max_positions": 8,
    "max_per_sector": 3,
    "risk_per_trade_pct": 1.5,
    "max_pos_pct": 16.0,
    "max_risk_pct": 8.0,
    "min_risk_pct": 4.5,
    "slip_bps": 15.0,
    "ready_below_pivot_pct": 4.5,
}

SECTOR_INDICES = {
    "NIFTY50": "NSE_INDEX|Nifty 50",
    "NIFTY500": "NSE_INDEX|Nifty 500",
    "IDX_MID150": "NSE_INDEX|NIFTY MIDCAP 150",
    "IDX_SML250": "NSE_INDEX|NIFTY SMLCAP 250",
    "IDX_VIX": "NSE_INDEX|India VIX",
    "IDX_AUTO": "NSE_INDEX|Nifty Auto",
    "IDX_BANK": "NSE_INDEX|Nifty Bank",
    "IDX_FINSERV": "NSE_INDEX|Nifty Fin Service",
    "IDX_PSUBANK": "NSE_INDEX|Nifty PSU Bank",
    "IDX_PVTBANK": "NSE_INDEX|Nifty Pvt Bank",
    "IDX_CAPMKT": "NSE_INDEX|Nifty Capital Mkt",
    "IDX_CHEM": "NSE_INDEX|Nifty Chemicals",
    "IDX_COMMOD": "NSE_INDEX|Nifty Commodities",
    "IDX_CONSDUR": "NSE_INDEX|NIFTY CONSR DURBL",
    "IDX_CONSUMP": "NSE_INDEX|Nifty Consumption",
    "IDX_DEFENCE": "NSE_INDEX|Nifty Ind Defence",
    "IDX_ENERGY": "NSE_INDEX|Nifty Energy",
    "IDX_FMCG": "NSE_INDEX|Nifty FMCG",
    "IDX_HEALTH": "NSE_INDEX|NIFTY HEALTHCARE",
    "IDX_PHARMA": "NSE_INDEX|Nifty Pharma",
    "IDX_IT": "NSE_INDEX|Nifty IT",
    "IDX_INFRA": "NSE_INDEX|Nifty Infra",
    "IDX_MFG": "NSE_INDEX|NIFTY INDIA MFG",
    "IDX_MEDIA": "NSE_INDEX|Nifty Media",
    "IDX_METAL": "NSE_INDEX|Nifty Metal",
    "IDX_OILGAS": "NSE_INDEX|NIFTY OIL AND GAS",
    "IDX_REALTY": "NSE_INDEX|Nifty Realty",
    "IDX_SERV": "NSE_INDEX|Nifty Serv Sector",
}

SECTOR_TO_INDEX = {
    "Automobile and Auto Components": "IDX_AUTO",
    "Capital Goods": "IDX_MFG",
    "Chemicals": "IDX_CHEM",
    "Construction": "IDX_INFRA",
    "Construction Materials": "IDX_COMMOD",
    "Consumer Durables": "IDX_CONSDUR",
    "Consumer Services": "IDX_CONSUMP",
    "Fast Moving Consumer Goods": "IDX_FMCG",
    "Financial Services": "IDX_FINSERV",
    "Healthcare": "IDX_HEALTH",
    "Information Technology": "IDX_IT",
    "Media Entertainment & Publication": "IDX_MEDIA",
    "Metals & Mining": "IDX_METAL",
    "Oil Gas & Consumable Fuels": "IDX_OILGAS",
    "Power": "IDX_ENERGY",
    "Realty": "IDX_REALTY",
    "Services": "IDX_SERV",
    "Telecommunication": "IDX_INFRA",
    "Textiles": "IDX_CONSUMP",
    "Utilities": "IDX_ENERGY",
}

BACKTEST_REF = {
    "strategy": "S9 Balanced (Double RS + Official Sector Index + DynExit 50E/21E + Mid150/VIX)",
    "window": "2024-01-01 to 2026-12-02",
    "universe": "2,429 NSE EQ Stocks (ADTV >= ₹10 Cr)",
    "trades": 119,
    "win_rate_pct": 42.9,
    "profit_factor": 2.02,
    "expectancy_r": 0.27,
    "cagr_pct": 20.4,
    "max_dd_pct": -15.4,
    "calmar": 1.33,
    "total_ret_pct": 71.8,
    "n500_ret_pct": 23.6,
    "max_streak": 6,
    "yearly": [
        {"year": "2024", "net_pnl_rs": 303233},
        {"year": "2025", "net_pnl_rs": 192818},
        {"year": "2026", "net_pnl_rs": 155477},
    ],
}


def log(msg: str) -> None:
    ts = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")
    print(f"{ts}  [h29-swing] {msg}", flush=True)


def http_get_bytes(url: str, headers: Optional[dict] = None, timeout: int = 20) -> Tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers or BROWSER_HDR)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def http_post_json(url: str, payload: dict, headers: dict, timeout: int = 20) -> Tuple[int, str]:
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={**headers, "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="ignore")
    except Exception as exc:
        return 0, str(exc)


# =============================================================================
# SQLITE SCHEMA (BOT LEDGER + MARKET DATA)
# =============================================================================
def init_bot_tables(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS bot_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bot_positions (
            symbol TEXT PRIMARY KEY,
            name TEXT,
            sector TEXT,
            entry_date TEXT NOT NULL,
            entry_time TEXT NOT NULL,
            entry_px REAL NOT NULL,
            qty INTEGER NOT NULL,
            cost_basis REAL NOT NULL,
            init_sl REAL NOT NULL,
            cur_sl REAL NOT NULL,
            init_risk_rs REAL NOT NULL,
            last_ltp REAL NOT NULL,
            last_ltp_ts TEXT,
            ema21 REAL,
            ema50 REAL,
            active_trail TEXT DEFAULT 'EMA50',
            sec_idx_above50 INTEGER DEFAULT 1,
            queued_exit_reason TEXT DEFAULT '',
            rs_rating REAL DEFAULT 0,
            vcp_score REAL DEFAULT 0,
            pivot REAL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS bot_trades (
            trade_id TEXT PRIMARY KEY,
            symbol TEXT NOT NULL,
            name TEXT,
            sector TEXT,
            entry_date TEXT NOT NULL,
            entry_time TEXT NOT NULL,
            exit_date TEXT NOT NULL,
            exit_time TEXT NOT NULL,
            entry_px REAL NOT NULL,
            exit_px REAL NOT NULL,
            qty INTEGER NOT NULL,
            init_sl REAL NOT NULL,
            pnl_rs REAL NOT NULL,
            ret_pct REAL NOT NULL,
            r_mult REAL NOT NULL,
            hold_days INTEGER NOT NULL,
            exit_reason TEXT NOT NULL,
            rs_rating REAL DEFAULT 0,
            vcp_score REAL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS bot_equity (
            date TEXT PRIMARY KEY,
            equity REAL NOT NULL,
            cash REAL NOT NULL,
            invested REAL NOT NULL,
            unrealized_pnl REAL NOT NULL,
            realized_pnl REAL NOT NULL,
            open_positions INTEGER NOT NULL,
            n500_close REAL
        );
        CREATE TABLE IF NOT EXISTS bot_commands_seen (
            cmd_id TEXT PRIMARY KEY,
            action TEXT NOT NULL,
            processed_at TEXT NOT NULL,
            result TEXT
        );
        CREATE TABLE IF NOT EXISTS bot_ready_cache (
            symbol TEXT PRIMARY KEY,
            instrument_key TEXT NOT NULL,
            name TEXT,
            sector TEXT,
            pivot REAL NOT NULL,
            base_low REAL NOT NULL,
            prev_close REAL NOT NULL,
            ema21 REAL NOT NULL,
            ema50 REAL NOT NULL,
            ema200 REAL NOT NULL,
            high_52w REAL NOT NULL,
            vol_sma50 REAL NOT NULL,
            adtv20_cr REAL NOT NULL,
            rs_rating REAL NOT NULL,
            vcp_score REAL NOT NULL,
            base_depth_pct REAL NOT NULL,
            tight5_pct REAL NOT NULL,
            atr_ratio REAL NOT NULL,
            ret63 REAL NOT NULL,
            sec_rank INTEGER NOT NULL,
            sec_score REAL NOT NULL,
            as_of_date TEXT NOT NULL
        );
        """
    )
    defaults = {
        "cash": str(CFG["initial_capital"]),
        "initial_capital": str(CFG["initial_capital"]),
        "status": "ACTIVE",
        "mode": os.environ.get("H29_SWING_MODE", "PAPER").upper(),
        "realized_pnl": "0.0",
        "last_eod_date": "",
        "launch_date": datetime.now(IST).date().isoformat(),
    }
    for k, v in defaults.items():
        con.execute("INSERT OR IGNORE INTO bot_state(key, value) VALUES (?, ?)", (k, v))
    con.commit()


def get_state(con: sqlite3.Connection, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM bot_state WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row else default


def set_state(con: sqlite3.Connection, key: str, value: Any) -> None:
    con.execute("INSERT OR REPLACE INTO bot_state(key, value) VALUES (?, ?)", (key, str(value)))


# =============================================================================
# STDLIB TECHNICAL INDICATORS (STREAMING, ZERO PANDAS/NUMPY)
# =============================================================================
def compute_ema_series(vals: List[float], span: int) -> List[Optional[float]]:
    n = len(vals)
    out: List[Optional[float]] = [None] * n
    if n == 0:
        return out
    alpha = 2.0 / (span + 1.0)
    ema = vals[0]
    for i, v in enumerate(vals):
        ema = v if i == 0 else (alpha * v + (1.0 - alpha) * ema)
        if i + 1 >= span:
            out[i] = ema
    return out


def compute_index_metrics(bars: List[Tuple[str, float, float, float, float, float]]) -> dict:
    if len(bars) < 60:
        return {"ok": False, "close": None, "ema21": None, "ema50": None, "ret63": None, "above21": False, "above50": False}
    closes = [b[4] for b in bars]
    e21 = compute_ema_series(closes, 21)[-1]
    e50 = compute_ema_series(closes, 50)[-1]
    c = closes[-1]
    prev = closes[-2] if len(closes) >= 2 else c
    r63 = (c / closes[-64] - 1.0) if len(closes) >= 64 and closes[-64] > 0 else 0.0
    return {
        "ok": True,
        "date": bars[-1][0],
        "close": round(c, 2),
        "chg_pct": round((c - prev) / prev * 100.0, 2) if prev > 0 else 0.0,
        "ema21": round(e21, 2) if e21 else None,
        "ema50": round(e50, 2) if e50 else None,
        "ret63": round(r63, 4),
        "above21": bool(e21 and c > e21),
        "above50": bool(e50 and c > e50),
    }


def analyze_stock_bars(
    bars: List[Tuple[str, float, float, float, float, float]],
    for_eod_watchlist: bool = True,
) -> Optional[dict]:
    """Compute all causal indicators for a single stock from its last ~280 daily bars."""
    n = len(bars)
    if n < 65:
        return None
    opens = [b[1] for b in bars]
    highs = [b[2] for b in bars]
    lows = [b[3] for b in bars]
    closes = [b[4] for b in bars]
    vols = [b[5] for b in bars]

    c = closes[-1]
    h = highs[-1]
    l = lows[-1]
    v = vols[-1]
    prev_c = closes[-2]
    if c <= 0 or h < l:
        return None

    # Liquidity (20d ADTV in ₹ Cr)
    win20 = min(20, n)
    adtv20_cr = sum(closes[-win20 + i] * vols[-win20 + i] for i in range(win20)) / win20 / 1e7

    # EMAs
    e21_s = compute_ema_series(closes, 21)
    e50_s = compute_ema_series(closes, 50)
    e200_s = compute_ema_series(closes, 200)
    e21 = e21_s[-1]
    e50 = e50_s[-1]
    e200 = e200_s[-1]
    e200_prev20 = e200_s[-21] if n >= 220 else None
    e200_rising = bool(e200 and e200_prev20 and e200 > e200_prev20)

    # 52W High (252 trading days)
    w52 = min(252, n)
    high_52w = max(highs[-w52:])
    pct_52w = (high_52w - c) / high_52w * 100.0 if high_52w > 0 else 99.0

    # IBD weighted raw RS
    r63 = c / closes[-64] - 1.0 if n >= 64 and closes[-64] > 0 else 0.0
    r126 = c / closes[-127] - 1.0 if n >= 127 and closes[-127] > 0 else r63
    r189 = c / closes[-190] - 1.0 if n >= 190 and closes[-190] > 0 else r126
    r252 = c / closes[-253] - 1.0 if n >= 253 and closes[-253] > 0 else r189
    rs_raw = 0.40 * r63 + 0.20 * r126 + 0.20 * r189 + 0.20 * r252

    # Volume SMA 50 (prior 50 bars for breakout, or latest 50 bars for next-day watchlist)
    if for_eod_watchlist:
        # Next-day pivot includes today (last 15 bars)
        piv_h = highs[-15:]
        piv_l = lows[-15:]
        piv_c5 = closes[-5:]
        vol_base = vols[-50:] if n >= 50 else vols
        vol_5d = vols[-5:]
    else:
        # Evaluating today's breakout against PRIOR 15 bars
        piv_h = highs[-16:-1]
        piv_l = lows[-16:-1]
        piv_c5 = closes[-6:-1]
        vol_base = vols[-51:-1] if n >= 51 else vols[:-1]
        vol_5d = vols[-6:-1]

    pivot = max(piv_h)
    base_low = min(piv_l)
    base_depth_pct = (pivot - base_low) / pivot * 100.0 if pivot > 0 else 99.0
    tight5_pct = (max(piv_c5) - min(piv_c5)) / (piv_c5[-1] or 1.0) * 100.0
    vol_sma50 = sum(vol_base) / max(len(vol_base), 1)
    vol_ratio = v / vol_sma50 if vol_sma50 > 0 else 0.0
    vol_dryup = (sum(vol_5d) / max(len(vol_5d), 1)) / vol_sma50 if vol_sma50 > 0 else 1.0

    # True range ATR5 / ATR20 on prior bars
    trs = []
    start_tr = max(1, n - 22)
    end_tr = n if for_eod_watchlist else n - 1
    for i in range(start_tr, end_tr):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        trs.append(tr)
    atr5 = sum(trs[-5:]) / max(len(trs[-5:]), 1) if trs else 0.0
    atr20 = sum(trs[-20:]) / max(len(trs[-20:]), 1) if trs else 1.0
    atr_ratio = atr5 / atr20 if atr20 > 0 else 1.0

    # Composite VCP score (0-100)
    depth_pts = max(0.0, min(1.0, (20.0 - base_depth_pct) / 14.0)) * 40.0
    tight_pts = max(0.0, min(1.0, (10.0 - tight5_pct) / 8.0)) * 30.0
    atr_pts = max(0.0, min(1.0, (1.15 - atr_ratio) / 0.55)) * 15.0
    dry_pts = max(0.0, min(1.0, (1.15 - vol_dryup) / 0.65)) * 15.0
    vcp_score = round(depth_pts + tight_pts + atr_pts + dry_pts, 1)

    close_pos = (c - l) / (h - l) if h > l else 0.5
    day_chg = (c - prev_c) / prev_c * 100.0 if prev_c > 0 else 0.0

    return {
        "date": bars[-1][0],
        "n_bars": n,
        "open": opens[-1],
        "high": h,
        "low": l,
        "close": c,
        "prev_close": prev_c,
        "day_chg_pct": round(day_chg, 2),
        "volume": v,
        "adtv20_cr": round(adtv20_cr, 2),
        "ema21": round(e21, 2) if e21 else None,
        "ema50": round(e50, 2) if e50 else None,
        "ema200": round(e200, 2) if e200 else None,
        "ema200_rising": e200_rising,
        "high_52w": round(high_52w, 2),
        "pct_52w": round(pct_52w, 2),
        "rs_raw": rs_raw,
        "ret63": round(r63, 4),
        "pivot": round(pivot, 2),
        "base_low": round(base_low, 2),
        "base_depth_pct": round(base_depth_pct, 2),
        "tight5_pct": round(tight5_pct, 2),
        "atr_ratio": round(atr_ratio, 2),
        "vol_sma50": round(vol_sma50, 1),
        "vol_ratio": round(vol_ratio, 2),
        "vol_dryup": round(vol_dryup, 2),
        "vcp_score": vcp_score,
        "close_pos": round(close_pos, 3),
    }


# =============================================================================
# LIVE UPSTOX V3 INTRADAY BAR & NSE BHAVCOPY FETCHERS (ZERO AUTH)
# =============================================================================
def fetch_upstox_today_bar(
    instrument_key: str,
    expected_date: Optional[str] = None,
) -> Optional[Tuple[str, float, float, float, float, float]]:
    qk = urllib.parse.quote(instrument_key, safe="")
    url = UPSTOX_INTRA_V3.format(key=qk)
    st, raw = http_get_bytes(url, headers=UPSTOX_HDR, timeout=12)
    if st != 200 or not raw:
        return None
    try:
        cs = (json.loads(raw.decode("utf-8")).get("data") or {}).get("candles") or []
        if not cs:
            return None
        c = cs[0]
        dt = str(c[0])[:10]
        if expected_date and dt != expected_date:
            return None
        o, h, l, cl, v = float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5] or 0.0)
        if h > 0 and l > 0 and cl > 0:
            return (dt, o, h, l, cl, v)
    except Exception:
        return None
    return None


def fetch_today_bars_parallel(
    key_map: Dict[str, str],
    max_workers: int = 8,
    expected_date: Optional[str] = None,
) -> Dict[str, Tuple[str, float, float, float, float, float]]:
    if not key_map:
        return {}
    out: Dict[str, Tuple[str, float, float, float, float, float]] = {}

    def _one(item: Tuple[str, str]):
        sym, key = item
        bar = fetch_upstox_today_bar(key, expected_date=expected_date)
        return sym, bar

    with ThreadPoolExecutor(max_workers=min(max_workers, len(key_map))) as ex:
        for sym, bar in ex.map(_one, key_map.items()):
            if bar:
                out[sym] = bar
    return out


def sync_eod_bhavcopy_and_indices(con: sqlite3.Connection) -> str:
    """Fast ~6-second EOD refresh: NSE UDiFF Bhavcopy (all ~2,429 EQ stocks) + 28 Indices."""
    today = datetime.now(IST).date()
    valid_syms = {
        r[0] for r in con.execute("SELECT symbol FROM instruments WHERE is_benchmark=0").fetchall()
    }
    latest_dt = ""

    # 1. Pull latest NSE Bhavcopy ZIP (tries today, yesterday, up to 5d back)
    for delta in range(6):
        d = today - timedelta(days=delta)
        if d.weekday() >= 5:
            continue
        ymd = d.strftime("%Y%m%d")
        st, content = http_get_bytes(NSE_BHAV_URL.format(ymd=ymd), headers=BROWSER_HDR, timeout=20)
        if st != 200 or not content:
            continue
        try:
            zf = zipfile.ZipFile(io.BytesIO(content))
            raw = zf.read(zf.namelist()[0]).decode("utf-8", errors="ignore")
            rows = []
            for row in csv.DictReader(io.StringIO(raw)):
                if (row.get("SctySrs") or "").strip().upper() != "EQ":
                    continue
                sym = (row.get("TckrSymb") or "").strip().upper()
                if valid_syms and sym not in valid_syms:
                    continue
                dt = (row.get("TradDt") or d.isoformat()).strip()[:10]
                o = float(row["OpnPric"])
                h = float(row["HghPric"])
                l = float(row["LwPric"])
                cl = float(row["ClsPric"])
                v = float(row.get("TtlTradgVol") or 0.0)
                if h > 0 and l > 0 and cl > 0 and h >= l:
                    rows.append((sym, dt, o, h, l, cl, v))
            if rows:
                con.executemany(
                    """
                    INSERT INTO daily_bars(symbol, date, open, high, low, close, volume)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol, date) DO UPDATE SET
                        open=excluded.open, high=excluded.high, low=excluded.low,
                        close=excluded.close, volume=excluded.volume
                    """,
                    rows,
                )
                con.commit()
                latest_dt = rows[0][1]
                log(f"Bhavcopy synced {latest_dt}: {len(rows)} EQ stocks")
                break
        except Exception as exc:
            log(f"Bhavcopy parse error {ymd}: {exc}")

    # 2. Refresh all 28 indices (aligned to latest_dt so indices and equities never mix dates)
    fr_d = (today - timedelta(days=12)).isoformat()
    to_d = latest_dt or today.isoformat()
    idx_urls_for = (
        lambda qk: (UPSTOX_HIST_V2.format(key=qk, to_date=to_d, from_date=fr_d), UPSTOX_INTRA_V3.format(key=qk))
        if latest_dt == today.isoformat()
        else (UPSTOX_HIST_V2.format(key=qk, to_date=to_d, from_date=fr_d),)
    )
    idx_rows = []
    for isym, ikey in SECTOR_INDICES.items():
        qk = urllib.parse.quote(ikey, safe="")
        for url in idx_urls_for(qk):
            st, raw = http_get_bytes(url, headers=UPSTOX_HDR, timeout=15)
            if st == 200 and raw:
                try:
                    for c in (json.loads(raw.decode("utf-8")).get("data") or {}).get("candles") or []:
                        dt = str(c[0])[:10]
                        if latest_dt and dt > latest_dt:
                            continue
                        o, h, l, cl, v = float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5] or 0.0)
                        if h > 0 and l > 0 and cl > 0:
                            idx_rows.append((isym, dt, o, h, l, cl, v))
                except Exception:
                    pass
            time.sleep(0.05)
    if idx_rows:
        con.executemany(
            """
            INSERT INTO daily_bars(symbol, date, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol, date) DO UPDATE SET
                open=excluded.open, high=excluded.high, low=excluded.low,
                close=excluded.close, volume=excluded.volume
            """,
            idx_rows,
        )
        con.commit()
        log(f"Sectoral indices synced: {len(idx_rows)} rows across {len(SECTOR_INDICES)} indices")

    # 3. Auto corporate-action split refresh (>35% single-day jump in last 10 days)
    splits = con.execute(
        """
        WITH rec AS (
            SELECT symbol, date, close, LAG(close) OVER (PARTITION BY symbol ORDER BY date) AS pc
            FROM daily_bars WHERE date >= date('now', '-15 days')
        )
        SELECT DISTINCT r.symbol, i.instrument_key FROM rec r
        JOIN instruments i ON i.symbol = r.symbol
        WHERE i.is_benchmark = 0 AND r.pc > 0 AND (r.close / r.pc < 0.62 OR r.close / r.pc > 1.62)
        """
    ).fetchall()
    if splits:
        fr_full = (today - timedelta(days=480)).isoformat()
        for sym, key in splits[:10]:
            qk = urllib.parse.quote(key, safe="")
            st, raw = http_get_bytes(UPSTOX_HIST_V2.format(key=qk, to_date=to_d, from_date=fr_full), headers=UPSTOX_HDR, timeout=20)
            if st == 200 and raw:
                cs = (json.loads(raw.decode("utf-8")).get("data") or {}).get("candles") or []
                s_rows = [(sym, str(c[0])[:10], float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5] or 0)) for c in cs if len(c) >= 6 and float(c[2]) > 0]
                if s_rows:
                    con.execute("DELETE FROM daily_bars WHERE symbol=? AND date < ?", (sym, latest_dt or to_d))
                    con.executemany(
                        "INSERT OR REPLACE INTO daily_bars(symbol, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
                        s_rows,
                    )
                    con.commit()
                    log(f"Split/corporate-action adjusted history refreshed for {sym} ({len(s_rows)} bars)")
            time.sleep(0.25)

    # Prune bars older than 480 calendar days to keep VM SQLite permanently small (~65 MB)
    cutoff = (today - timedelta(days=480)).isoformat()
    con.execute("DELETE FROM daily_bars WHERE date < ?", (cutoff,))
    con.commit()
    return latest_dt or con.execute("SELECT MAX(date) FROM daily_bars").fetchone()[0]


# =============================================================================
# FULL STREAMING EOD COMPUTATION (SECTORS, BREADTH, RS RATINGS, READY WATCHLIST)
# =============================================================================
def compute_full_market_snapshot(
    con: sqlite3.Connection,
    live_idx_bars: Optional[Dict[str, Tuple[str, float, float, float, float, float]]] = None,
) -> dict:
    """Streams all NSE EQ stocks one-by-one (<25 MB RAM!) to compute breadth, sector scores, RS, and Ready Watchlist."""
    # 1. Load index metrics
    idx_metrics: Dict[str, dict] = {}
    for isym in SECTOR_INDICES:
        bars = con.execute(
            "SELECT date, open, high, low, close, volume FROM daily_bars WHERE symbol=? ORDER BY date DESC LIMIT 270",
            (isym,),
        ).fetchall()
        bars.reverse()
        if live_idx_bars and isym in live_idx_bars:
            lb = live_idx_bars[isym]
            if bars and bars[-1][0] == lb[0]:
                bars[-1] = lb
            else:
                bars.append(lb)
        idx_metrics[isym] = compute_index_metrics(bars)

    n500 = idx_metrics.get("NIFTY500", {})
    n500_r63 = float(n500.get("ret63") or 0.0)
    mid150 = idx_metrics.get("IDX_MID150", {})
    vix = idx_metrics.get("IDX_VIX", {})

    # 2. Stream every equity stock (keep only compact summary dict in RAM!)
    insts = con.execute(
        "SELECT symbol, instrument_key, name, sector FROM instruments WHERE is_benchmark=0 ORDER BY symbol"
    ).fetchall()

    summaries: List[dict] = []
    liq_total = 0
    liq_above50 = 0
    as_of_date = ""

    for sym, ikey, name, sector in insts:
        bars = con.execute(
            "SELECT date, open, high, low, close, volume FROM daily_bars WHERE symbol=? ORDER BY date DESC LIMIT 275",
            (sym,),
        ).fetchall()
        if len(bars) < 65:
            continue
        bars.reverse()
        m = analyze_stock_bars(bars, for_eod_watchlist=True)
        if not m:
            continue
        if m["date"] > as_of_date:
            as_of_date = m["date"]
        m["symbol"] = sym
        m["instrument_key"] = ikey
        m["name"] = (name or "")[:36]
        m["sector"] = sector or "Other"
        summaries.append(m)

        if m["close"] >= CFG["min_price"] and m["adtv20_cr"] >= 5.0 and m["ema50"] is not None:
            liq_total += 1
            if m["close"] > m["ema50"]:
                liq_above50 += 1

    breadth_pct = round(liq_above50 / max(liq_total, 1) * 100.0, 1)

    # 3. Cross-sectional IBD RS Rating (1-99) across ALL NSE EQ stocks
    summaries.sort(key=lambda x: x["rs_raw"])
    n_sum = max(len(summaries), 1)
    for rank_i, m in enumerate(summaries):
        m["rs_rating"] = round((rank_i + 1) / n_sum * 99.0, 1)

    # 4. Sector Momentum Table (combining internal breadth/RS + Official Nifty Sectoral Index!)
    by_sec: Dict[str, List[dict]] = {}
    for m in summaries:
        if m["sector"] != "Other" and m["adtv20_cr"] >= 2.0 and m["ema50"] is not None:
            by_sec.setdefault(m["sector"], []).append(m)

    sector_rows: List[dict] = []
    for sec, lst in by_sec.items():
        if len(lst) < 3:
            continue
        b50 = sum(1 for x in lst if x["close"] > x["ema50"]) / len(lst) * 100.0
        n52 = sum(1 for x in lst if x["pct_52w"] <= 10.0) / len(lst) * 100.0
        rss = sorted(x["rs_rating"] for x in lst)
        med_rs = rss[len(rss) // 2]
        r63s = sorted(x["ret63"] * 100.0 for x in lst)
        med_3m = r63s[len(r63s) // 2]
        score = 0.45 * med_rs + 0.35 * b50 + 0.20 * n52

        ik = SECTOR_TO_INDEX.get(sec)
        im = idx_metrics.get(ik, {}) if ik else {}
        idx_trend = bool(im.get("above21") and im.get("above50")) if im.get("ok") else True
        idx_above50 = bool(im.get("above50")) if im.get("ok") else True
        idx_r63 = float(im.get("ret63") or 0.0) if im.get("ok") else (med_3m / 100.0)
        idx_beats_n500 = idx_r63 > n500_r63

        sector_rows.append(
            {
                "sector": sec,
                "index_sym": ik or "",
                "stocks": len(lst),
                "pct_above_50": round(b50, 1),
                "pct_near_52w": round(n52, 1),
                "median_rs": round(med_rs, 1),
                "median_3m_pct": round(med_3m, 1),
                "score": round(score, 1),
                "idx_close": im.get("close"),
                "idx_chg_pct": im.get("chg_pct"),
                "idx_trend_ok": idx_trend,
                "idx_above50": idx_above50,
                "idx_ret63_pct": round(idx_r63 * 100.0, 1),
                "idx_beats_n500": idx_beats_n500,
            }
        )

    sector_rows.sort(key=lambda x: (x["score"], x["median_rs"]), reverse=True)
    top_sec_cutoff = max(5, math.ceil(len(sector_rows) * CFG["top_sec_pct"]))
    sec_lookup: Dict[str, dict] = {}
    for idx_r, sr in enumerate(sector_rows, 1):
        sr["rank"] = idx_r
        sr["is_top"] = idx_r <= top_sec_cutoff
        sec_lookup[sr["sector"]] = sr

    # 5. Build S9 Ready / Tight-Base Watchlist (stocks sitting <=4.5% below Pivot, passing all S9 pre-conditions)
    ready: List[dict] = []
    for m in summaries:
        if m["n_bars"] < CFG["min_history"] or m["close"] < CFG["min_price"] or m["adtv20_cr"] < CFG["min_adtv_cr"]:
            continue
        if not (m["ema21"] and m["ema50"] and m["ema200"]):
            continue
        if not (m["close"] > m["ema21"] > m["ema50"] > m["ema200"] and m["ema200_rising"]):
            continue
        if m["pct_52w"] > CFG["max_pct_52w"] + 2.0:  # slight buffer so tomorrow's breakout can be <=5%
            continue
        if m["rs_rating"] < CFG["min_rs_rating"] - 2.0:
            continue
        if m["base_depth_pct"] > CFG["max_base_depth"]:
            continue
        if not (m["tight5_pct"] <= CFG["max_tight5"] or m["atr_ratio"] <= CFG["max_atr_ratio"]):
            continue
        sr = sec_lookup.get(m["sector"])
        if not sr or not sr["is_top"] or not sr["idx_trend_ok"] or not sr["idx_beats_n500"]:
            continue
        if m["ret63"] <= (sr["idx_ret63_pct"] / 100.0):
            continue  # Double RS check: Stock must beat its own Sector Index!
        dist_piv = (m["close"] - m["pivot"]) / m["pivot"] * 100.0
        dist_e21 = (m["close"] - m["ema21"]) / m["ema21"] * 100.0
        if dist_piv < -CFG["ready_below_pivot_pct"] or dist_piv > 1.0 or dist_e21 > 10.0:
            continue

        sec_pts = (1.0 - (sr["rank"] - 1) / max(len(sector_rows), 1)) * 100.0
        setup_score = round(0.35 * m["vcp_score"] + 0.35 * m["rs_rating"] + 0.30 * sec_pts, 1)
        planned_sl = round(
            max(m["pivot"] * (1.0 - CFG["max_risk_pct"] / 100.0), min(min(m["base_low"], m["ema21"]), m["pivot"] * (1.0 - CFG["min_risk_pct"] / 100.0))),
            2,
        )
        m["sec_rank"] = sr["rank"]
        m["sec_score"] = sr["score"]
        m["setup_score"] = setup_score
        m["dist_piv_pct"] = round(dist_piv, 2)
        m["planned_sl"] = planned_sl
        m["planned_risk_pct"] = round((m["pivot"] - planned_sl) / m["pivot"] * 100.0, 2)
        ready.append(m)

    ready.sort(key=lambda x: x["setup_score"], reverse=True)

    # Persist Ready Watchlist to SQLite for fast 15:18 IST live scan!
    con.execute("DELETE FROM bot_ready_cache")
    con.executemany(
        """
        INSERT INTO bot_ready_cache(
            symbol, instrument_key, name, sector, pivot, base_low, prev_close,
            ema21, ema50, ema200, high_52w, vol_sma50, adtv20_cr, rs_rating, vcp_score,
            base_depth_pct, tight5_pct, atr_ratio, ret63, sec_rank, sec_score, as_of_date
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        [
            (
                x["symbol"], x["instrument_key"], x["name"], x["sector"], x["pivot"], x["base_low"],
                x["close"], x["ema21"], x["ema50"], x["ema200"], x["high_52w"], x["vol_sma50"],
                x["adtv20_cr"], x["rs_rating"], x["vcp_score"], x["base_depth_pct"], x["tight5_pct"],
                x["atr_ratio"], x["ret63"], x["sec_rank"], x["sec_score"], as_of_date,
            )
            for x in ready[:100]
        ],
    )
    set_state(con, "breadth_above_50", str(breadth_pct))
    set_state(con, "last_eod_date", as_of_date)
    con.commit()

    # Build Market Regime gate status
    n500_ok = bool(n500.get("above50"))
    mid_ok = bool(mid150.get("above50"))
    vix_val = float(vix.get("close") or 15.0)
    vix_ok = vix_val < CFG["max_vix"]
    br_ok = breadth_pct >= CFG["min_breadth"]
    gate_ok = n500_ok and mid_ok and vix_ok and br_ok

    reasons = []
    if not n500_ok:
        reasons.append("Nifty 500 < 50 EMA")
    if not mid_ok:
        reasons.append("Midcap 150 < 50 EMA")
    if not br_ok:
        reasons.append(f"Breadth {breadth_pct:.1f}% < {CFG['min_breadth']:.0f}%")
    if not vix_ok:
        reasons.append(f"India VIX {vix_val:.1f} >= {CFG['max_vix']:.0f}")

    regime = {
        "as_of": as_of_date,
        "gate_ok": gate_ok,
        "label": "ENTRIES ARMED (S9 GO)" if gate_ok else f"ENTRIES PAUSED ({', '.join(reasons)})",
        "tone": "bull" if gate_ok else ("warn" if n500_ok else "bear"),
        "breadth_above_50": breadth_pct,
        "liquid_count": liq_total,
        "nifty50": idx_metrics.get("NIFTY50", {}),
        "nifty500": n500,
        "midcap150": mid150,
        "vix": vix,
        "checks": {
            "n500_above_50": n500_ok,
            "mid150_above_50": mid_ok,
            "breadth_ge_45": br_ok,
            "vix_lt_20": vix_ok,
        },
    }

    return {
        "as_of_date": as_of_date,
        "regime": regime,
        "sectors": sector_rows,
        "sec_lookup": sec_lookup,
        "ready": ready[:50],
        "idx_metrics": idx_metrics,
        "summaries_by_sym": {m["symbol"]: m for m in summaries},
    }


# =============================================================================
# PAPER PORTFOLIO LEDGER OPERATIONS (ENTRY, EXIT, MTM, STOP, DYNAMIC TRAIL)
# =============================================================================
def portfolio_equity(con: sqlite3.Connection) -> Tuple[float, float, float, float]:
    cash = float(get_state(con, "cash", str(CFG["initial_capital"])))
    rows = con.execute("SELECT qty, cost_basis, last_ltp FROM bot_positions").fetchall()
    invested = sum(r[1] for r in rows)
    mtm_val = sum(r[0] * r[2] for r in rows)
    unreal = mtm_val - invested
    return cash + mtm_val, cash, invested, unreal


def close_position(
    con: sqlite3.Connection,
    symbol: str,
    raw_exit_px: float,
    reason: str,
    apply_slip: bool = True,
) -> Optional[dict]:
    row = con.execute(
        """
        SELECT symbol, name, sector, entry_date, entry_time, entry_px, qty, cost_basis,
               init_sl, init_risk_rs, rs_rating, vcp_score
        FROM bot_positions WHERE symbol=?
        """,
        (symbol,),
    ).fetchone()
    if not row:
        return None
    sym, name, sector, edate, etime, epx, qty, cost, isl, irisk, rsr, vcps = row
    slip = CFG["slip_bps"] / 10_000.0 if apply_slip else 0.0
    exit_px = round(raw_exit_px * (1.0 - slip), 2)
    proceeds = qty * exit_px
    pnl_rs = round(proceeds - cost, 2)
    ret_pct = round(pnl_rs / max(cost, 1.0) * 100.0, 2)
    r_mult = round(pnl_rs / max(irisk, 1.0), 2)

    now = datetime.now(IST)
    xdate = now.date().isoformat()
    xtime = now.strftime("%H:%M:%S")
    try:
        hold_days = max(0, (date.fromisoformat(xdate) - date.fromisoformat(edate)).days)
    except Exception:
        hold_days = 0

    tid = f"H29SW-{sym}-{edate.replace('-','')}-{int(time.time())}"
    con.execute(
        """
        INSERT INTO bot_trades(
            trade_id, symbol, name, sector, entry_date, entry_time, exit_date, exit_time,
            entry_px, exit_px, qty, init_sl, pnl_rs, ret_pct, r_mult, hold_days, exit_reason,
            rs_rating, vcp_score
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (tid, sym, name, sector, edate, etime, xdate, xtime, epx, exit_px, qty, isl, pnl_rs, ret_pct, r_mult, hold_days, reason, rsr, vcps),
    )
    con.execute("DELETE FROM bot_positions WHERE symbol=?", (sym,))

    cash = float(get_state(con, "cash")) + proceeds
    realized = float(get_state(con, "realized_pnl", "0.0")) + pnl_rs
    set_state(con, "cash", f"{cash:.2f}")
    set_state(con, "realized_pnl", f"{realized:.2f}")
    con.commit()
    log(f"EXIT {sym} qty={qty} @ ₹{exit_px:.2f} (entry ₹{epx:.2f}) | PnL ₹{pnl_rs:+,.0f} ({ret_pct:+.2f}%, {r_mult:+.2f}R) | {reason}")
    return {"symbol": sym, "exit_px": exit_px, "pnl_rs": pnl_rs, "ret_pct": ret_pct, "reason": reason}


def open_position(
    con: sqlite3.Connection,
    cand: dict,
    raw_entry_px: float,
    source_tag: str = "AUTO_1518",
) -> Optional[dict]:
    sym = cand["symbol"]
    if con.execute("SELECT 1 FROM bot_positions WHERE symbol=?", (sym,)).fetchone():
        return None
    open_rows = con.execute("SELECT symbol, sector FROM bot_positions").fetchall()
    if len(open_rows) >= CFG["max_positions"]:
        return None
    sec_cnt = sum(1 for _, s in open_rows if s == cand["sector"])
    if sec_cnt >= CFG["max_per_sector"]:
        return None

    eq, cash, _, _ = portfolio_equity(con)
    slip = CFG["slip_bps"] / 10_000.0
    entry_px = round(raw_entry_px * (1.0 + slip), 2)
    raw_sl = min(float(cand["base_low"]), float(cand["ema21"]))
    min_sl = entry_px * (1.0 - CFG["max_risk_pct"] / 100.0)
    max_sl = entry_px * (1.0 - CFG["min_risk_pct"] / 100.0)
    sl_px = round(max(min_sl, min(raw_sl, max_sl)), 2)
    risk_sh = entry_px - sl_px
    if risk_sh <= 0:
        return None

    risk_budget = eq * (CFG["risk_per_trade_pct"] / 100.0)
    max_val = min(eq * (CFG["max_pos_pct"] / 100.0), cash * 0.98)
    qty = min(int(risk_budget / risk_sh), int(max_val / entry_px))
    if qty <= 0 or qty * entry_px > cash:
        return None

    cost = round(qty * entry_px, 2)
    now = datetime.now(IST)
    con.execute(
        """
        INSERT INTO bot_positions(
            symbol, name, sector, entry_date, entry_time, entry_px, qty, cost_basis,
            init_sl, cur_sl, init_risk_rs, last_ltp, last_ltp_ts, ema21, ema50,
            active_trail, sec_idx_above50, queued_exit_reason, rs_rating, vcp_score, pivot
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            sym, cand.get("name", ""), cand["sector"], now.date().isoformat(), now.strftime("%H:%M:%S"),
            entry_px, qty, cost, sl_px, sl_px, round(qty * risk_sh, 2), raw_entry_px,
            now.strftime("%H:%M:%S"), cand.get("ema21"), cand.get("ema50"), "EMA50", 1, "",
            cand.get("rs_rating", 0), cand.get("vcp_score", 0), cand.get("pivot", 0),
        ),
    )
    set_state(con, "cash", f"{cash - cost:.2f}")
    con.commit()
    log(f"ENTRY [{source_tag}] {sym} ({cand['sector']}) qty={qty} @ ₹{entry_px:.2f} | SL ₹{sl_px:.2f} ({risk_sh/entry_px*100:.1f}%) | Cost ₹{cost:,.0f}")
    return {"symbol": sym, "entry_px": entry_px, "qty": qty, "sl": sl_px, "cost": cost}


def refresh_open_positions_mtm(con: sqlite3.Connection, check_hard_stops: bool = True) -> List[dict]:
    """Fetch live Upstox v3 intraday bar for every open position -> update LTP & execute hard stops."""
    rows = con.execute(
        """
        SELECT p.symbol, i.instrument_key, p.cur_sl, p.entry_date
        FROM bot_positions p
        JOIN instruments i ON i.symbol = p.symbol
        """
    ).fetchall()
    if not rows:
        return []
    today_iso = datetime.now(IST).date().isoformat()
    key_map = {sym: key for sym, key, _, _ in rows}
    bars = fetch_today_bars_parallel(key_map, max_workers=8, expected_date=today_iso)
    now_hm = datetime.now(IST).strftime("%H:%M:%S")
    stopped = []

    for sym, _, cur_sl, entry_date in rows:
        b = bars.get(sym)
        if not b:
            continue
        bar_dt, o_px, h_px, l_px, c_px, _ = b
        con.execute("UPDATE bot_positions SET last_ltp=?, last_ltp_ts=? WHERE symbol=?", (round(c_px, 2), now_hm, sym))
        # Guard bar_dt > entry_date: Upstox days/1 low includes pre-15:18 morning dips on entry day.
        if check_hard_stops and bar_dt > entry_date and l_px <= cur_sl:
            raw_exit = min(o_px, cur_sl)
            res = close_position(con, sym, raw_exit, "INIT_SL")
            if res:
                stopped.append(res)
    con.commit()
    return stopped


# =============================================================================
# ORDS PUBLISH & WEBSITE CONTROL COMMAND CONSUMER
# =============================================================================
def _ords_cfg() -> Optional[dict]:
    for p in (Path("/home/ubuntu/footprint/.panther_env"), HOME / ".env"):
        if p.exists():
            for ln in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = ln.strip()
                if not ln or ln.startswith("#") or "=" not in ln:
                    continue
                k, v = ln.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                os.environ.setdefault(k, v)
    cid = os.environ.get("PANTHER_CLIENT_ID")
    csec = os.environ.get("PANTHER_CLIENT_SECRET")
    base = (os.environ.get("PANTHER_ORDS_BASE") or "").rstrip("/")
    spath = os.environ.get("PANTHER_SIGNALS_PATH") or "/api/signals"
    turl = os.environ.get("PANTHER_TOKEN_URL") or (f"{base}/oauth/token" if base else "")
    surl = os.environ.get("PANTHER_SIGNALS_URL") or (f"{base}{spath}" if base else "")
    if not (cid and csec and turl and surl):
        return None
    return {"client_id": cid, "client_secret": csec, "token_url": turl, "signals_url": surl}


def _ords_token(cfg: dict) -> str:
    basic = base64.b64encode(f"{cfg['client_id']}:{cfg['client_secret']}".encode()).decode()
    req = urllib.request.Request(
        cfg["token_url"],
        data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))["access_token"]


def process_ords_commands(con: sqlite3.Connection) -> int:
    """Poll ORDS for any manual website actions (CLOSE_POSITION, CLOSE_ALL, PAUSE_BOT, RESUME_BOT)."""
    ocfg = _ords_cfg()
    if not ocfg:
        return 0
    try:
        tok = _ords_token(ocfg)
        today_ymd = datetime.now(IST).strftime("%Y%m%d")
        url = f"{ocfg['signals_url']}?sig_date={today_ymd}&src=h29_swing_cmd"
        st, raw = http_get_bytes(url, headers={"Authorization": f"Bearer {tok}"}, timeout=15)
        if st != 200 or not raw:
            return 0
        items = json.loads(raw.decode("utf-8")).get("items") or []
    except Exception as exc:
        log(f"Command poll skipped: {exc}")
        return 0

    handled = 0
    cmds = []
    for it in items:
        d = it.get("doc")
        doc = json.loads(d) if isinstance(d, str) else (d or it)
        if isinstance(doc, dict) and doc.get("source") == "h29_swing_cmd" and doc.get("cmd_id"):
            cmds.append(doc)
    cmds.sort(key=lambda x: float(x.get("ts") or 0))

    for doc in cmds:
        cmd_id = str(doc["cmd_id"])
        if con.execute("SELECT 1 FROM bot_commands_seen WHERE cmd_id=?", (cmd_id,)).fetchone():
            continue
        action = str(doc.get("action") or "").upper()
        sym = str(doc.get("symbol") or "").upper()
        result = "IGNORED"

        if action == "PAUSE_BOT":
            set_state(con, "status", "PAUSED")
            result = "PAUSED"
        elif action == "RESUME_BOT":
            set_state(con, "status", "ACTIVE")
            result = "ACTIVE"
        elif action == "CLOSE_POSITION" and sym:
            row = con.execute("SELECT last_ltp FROM bot_positions WHERE symbol=?", (sym,)).fetchone()
            if row:
                # Refresh live LTP if possible before manual close
                ik = con.execute("SELECT instrument_key FROM instruments WHERE symbol=?", (sym,)).fetchone()
                bar = fetch_upstox_today_bar(ik[0]) if ik else None
                px = bar[4] if bar else float(row[0])
                res = close_position(con, sym, px, "MANUAL_CLOSE")
                result = f"CLOSED@{res['exit_px']}" if res else "NOT_OPEN"
        elif action == "CLOSE_ALL":
            open_syms = [r[0] for r in con.execute("SELECT symbol FROM bot_positions").fetchall()]
            closed_n = 0
            for s in open_syms:
                row = con.execute("SELECT last_ltp FROM bot_positions WHERE symbol=?", (s,)).fetchone()
                ik = con.execute("SELECT instrument_key FROM instruments WHERE symbol=?", (s,)).fetchone()
                bar = fetch_upstox_today_bar(ik[0]) if ik else None
                px = bar[4] if bar else float(row[0])
                if close_position(con, s, px, "MANUAL_CLOSE_ALL"):
                    closed_n += 1
            result = f"CLOSED_{closed_n}"

        con.execute(
            "INSERT INTO bot_commands_seen(cmd_id, action, processed_at, result) VALUES (?,?,?,?)",
            (cmd_id, action, datetime.now(IST).isoformat(timespec="seconds"), result),
        )
        con.commit()
        log(f"Processed command {cmd_id}: {action} {sym} -> {result}")
        handled += 1
    return handled


def build_dashboard_snapshot(
    con: sqlite3.Connection,
    phase: str,
    regime: dict,
    sectors: List[dict],
    ready: List[dict],
    today_breakouts: List[dict],
) -> dict:
    eq, cash, invested, unreal = portfolio_equity(con)
    init_cap = float(get_state(con, "initial_capital", str(CFG["initial_capital"])))
    realized = float(get_state(con, "realized_pnl", "0.0"))
    total_pnl = eq - init_cap
    total_ret_pct = total_pnl / max(init_cap, 1.0) * 100.0
    unreal_pct = unreal / max(invested, 1.0) * 100.0 if invested > 0 else 0.0

    # Open positions with running profit/loss
    open_positions = []
    today_d = datetime.now(IST).date()
    for r in con.execute(
        """
        SELECT symbol, name, sector, entry_date, entry_time, entry_px, qty, cost_basis,
               init_sl, cur_sl, init_risk_rs, last_ltp, last_ltp_ts, ema21, ema50,
               active_trail, sec_idx_above50, queued_exit_reason, rs_rating, vcp_score, pivot
        FROM bot_positions ORDER BY entry_date DESC, symbol ASC
        """
    ).fetchall():
        (sym, name, sec, ed, et, epx, qty, cost, isl, csl, irisk, ltp, lts, e21, e50, trail, s50, qex, rsr, vcps, piv) = r
        cur_val = qty * ltp
        run_pnl = cur_val - cost
        run_pct = run_pnl / max(cost, 1.0) * 100.0
        run_r = run_pnl / max(irisk, 1.0)
        sl_dist = (ltp - csl) / max(ltp, 1.0) * 100.0
        try:
            hold_d = max(0, (today_d - date.fromisoformat(ed)).days)
        except Exception:
            hold_d = 0
        open_positions.append(
            {
                "symbol": sym,
                "name": name or "",
                "sector": sec or "",
                "entry_date": ed,
                "entry_time": et,
                "entry_px": round(epx, 2),
                "qty": int(qty),
                "invested": round(cost, 2),
                "ltp": round(ltp, 2),
                "ltp_time": lts or "",
                "current_value": round(cur_val, 2),
                "running_pnl": round(run_pnl, 2),
                "running_pct": round(run_pct, 2),
                "running_r": round(run_r, 2),
                "init_sl": round(isl, 2),
                "cur_sl": round(csl, 2),
                "sl_dist_pct": round(sl_dist, 2),
                "ema21": round(e21, 2) if e21 else None,
                "ema50": round(e50, 2) if e50 else None,
                "active_trail": trail or "EMA50",
                "sec_idx_above50": bool(s50),
                "queued_exit": qex or "",
                "hold_days": hold_d,
                "rs_rating": round(rsr or 0, 1),
                "vcp_score": round(vcps or 0, 1),
                "pivot": round(piv or 0, 2),
            }
        )

    # Closed trades history + summary stats
    closed_trades = []
    wins = 0
    gross_win = 0.0
    gross_loss = 0.0
    r_sum = 0.0
    for r in con.execute(
        """
        SELECT trade_id, symbol, name, sector, entry_date, entry_time, exit_date, exit_time,
               entry_px, exit_px, qty, init_sl, pnl_rs, ret_pct, r_mult, hold_days, exit_reason,
               rs_rating, vcp_score
        FROM bot_trades ORDER BY exit_date DESC, exit_time DESC LIMIT 200
        """
    ).fetchall():
        (tid, sym, name, sec, ed, et, xd, xt, epx, xpx, qty, isl, pnl, rpct, rmult, hd, xres, rsr, vcps) = r
        if pnl > 0:
            wins += 1
            gross_win += pnl
        else:
            gross_loss += abs(pnl)
        r_sum += rmult
        closed_trades.append(
            {
                "trade_id": tid,
                "symbol": sym,
                "name": name or "",
                "sector": sec or "",
                "entry_date": ed,
                "entry_time": et,
                "exit_date": xd,
                "exit_time": xt,
                "entry_px": round(epx, 2),
                "exit_px": round(xpx, 2),
                "qty": int(qty),
                "init_sl": round(isl, 2),
                "pnl_rs": round(pnl, 2),
                "ret_pct": round(rpct, 2),
                "r_mult": round(rmult, 2),
                "hold_days": int(hd),
                "exit_reason": xres,
                "rs_rating": round(rsr or 0, 1),
                "vcp_score": round(vcps or 0, 1),
            }
        )

    n_closed = len(closed_trades)
    win_rate = round(wins / n_closed * 100.0, 1) if n_closed else 0.0
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    avg_r = round(r_sum / n_closed, 2) if n_closed else 0.0

    # Equity curve
    eq_rows = con.execute(
        "SELECT date, equity, cash, invested, unrealized_pnl, realized_pnl, open_positions, n500_close FROM bot_equity ORDER BY date ASC LIMIT 365"
    ).fetchall()
    eq_curve = [
        {
            "date": r[0],
            "equity": round(r[1], 2),
            "ret_pct": round((r[1] / init_cap - 1.0) * 100.0, 2),
            "open_positions": int(r[6]),
        }
        for r in eq_rows
    ]

    # Compact Ready Watchlist for UI
    ready_ui = [
        {
            "symbol": x["symbol"],
            "name": x.get("name", ""),
            "sector": x["sector"],
            "sec_rank": x.get("sec_rank", 99),
            "setup_score": x.get("setup_score", 0),
            "close": round(x["close"], 2),
            "pivot": round(x["pivot"], 2),
            "dist_piv_pct": x.get("dist_piv_pct", 0),
            "pct_52w": round(x.get("pct_52w", 0), 1),
            "base_depth_pct": round(x.get("base_depth_pct", 0), 1),
            "rs_rating": round(x.get("rs_rating", 0), 1),
            "vcp_score": round(x.get("vcp_score", 0), 1),
            "adtv20_cr": round(x.get("adtv20_cr", 0), 1),
            "planned_sl": x.get("planned_sl", 0),
            "planned_risk_pct": x.get("planned_risk_pct", 0),
        }
        for x in ready[:35]
    ]

    now = datetime.now(IST)
    return {
        "schema_version": 1,
        "brand": "H29 SWING TRADE",
        "strategy": "S9 Balanced",
        "updated_at_ist": now.strftime("%Y-%m-%d %H:%M:%S IST"),
        "phase": phase,
        "mode": get_state(con, "mode", "PAPER"),
        "status": get_state(con, "status", "ACTIVE"),
        "launch_date": get_state(con, "launch_date", now.date().isoformat()),
        "portfolio": {
            "initial_capital": round(init_cap, 2),
            "equity": round(eq, 2),
            "cash": round(cash, 2),
            "invested": round(invested, 2),
            "invested_pct": round(invested / max(eq, 1.0) * 100.0, 1),
            "unrealized_pnl": round(unreal, 2),
            "unrealized_pct": round(unreal_pct, 2),
            "realized_pnl": round(realized, 2),
            "total_pnl": round(total_pnl, 2),
            "total_ret_pct": round(total_ret_pct, 2),
            "open_count": len(open_positions),
            "max_positions": CFG["max_positions"],
            "closed_count": n_closed,
            "win_rate_pct": win_rate,
            "profit_factor": pf,
            "avg_r": avg_r,
        },
        "regime": regime,
        "open_positions": open_positions,
        "closed_trades": closed_trades,
        "today_breakouts": today_breakouts,
        "ready_watchlist": ready_ui,
        "sectors": sectors[:20],
        "equity_curve": eq_curve,
        "backtest_ref": BACKTEST_REF,
    }


def publish_to_ords(snapshot: dict) -> bool:
    """Publish compact gzip+base64 snapshot to Oracle ORDS under source='h29_swing'."""
    STATE_JSON.parent.mkdir(parents=True, exist_ok=True)
    STATE_JSON.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")

    ocfg = _ords_cfg()
    if not ocfg:
        log("ORDS credentials not found locally; saved local JSON only.")
        return False

    try:
        tok = _ords_token(ocfg)
        now = datetime.now(IST)
        sig_date = now.strftime("%Y%m%d")
        raw_bytes = json.dumps(snapshot, separators=(",", ":")).encode("utf-8")
        gz_b64 = base64.b64encode(gzip.compress(raw_bytes, compresslevel=6)).decode("ascii")
        doc_key = f"h29swing-{sig_date}-{int(time.time())}"
        doc = {
            "Doc_ID": hashlib.sha1(doc_key.encode()).hexdigest()[:24],
            "sig_date": sig_date,
            "date": now.date().isoformat(),
            "source": "h29_swing",
            "cap": "H29_SWING",
            "kind": "SNAPSHOT",
            "phase": snapshot.get("phase", ""),
            "encoding": "gzip+base64",
            "payload": gz_b64,
            "ts": int(time.time()),
            "time": now.strftime("%H:%M:%S"),
        }
        st, body = http_post_json(ocfg["signals_url"], doc, {"Authorization": f"Bearer {tok}"}, timeout=20)
        if 200 <= st < 300:
            log(f"Published ORDS h29_swing snapshot ({len(raw_bytes):,}B raw -> {len(gz_b64):,}B gz_b64, status={st})")
            return True
        log(f"ORDS publish failed status={st}: {body[:160]}")
        return False
    except Exception as exc:
        log(f"ORDS publish exception: {exc}")
        return False


# =============================================================================
# PHASE ORCHESTRATION (OPEN / MTM / ENTRY / EOD)
# =============================================================================
def run_phase(phase: str, db_path: Path = DEFAULT_DB, publish: bool = True) -> dict:
    con = sqlite3.connect(str(db_path))
    init_bot_tables(con)

    # Always process manual website controls first (Pause / Resume / Close / Close All)
    process_ords_commands(con)

    today_iso = datetime.now(IST).date().isoformat()
    today_breakouts: List[dict] = []
    cached_meta: Optional[dict] = None
    prev_state: dict = {}
    if STATE_JSON.exists():
        try:
            prev_state = json.loads(STATE_JSON.read_text(encoding="utf-8"))
        except Exception:
            prev_state = {}

    if phase == "open":
        # Execute any queued EOD 50E / 21E exits at today's morning open (only when today's bar exists!).
        queued = con.execute(
            """
            SELECT p.symbol, i.instrument_key, p.queued_exit_reason, p.last_ltp
            FROM bot_positions p JOIN instruments i ON i.symbol = p.symbol
            WHERE p.queued_exit_reason != ''
            """
        ).fetchall()
        if queued:
            bars = fetch_today_bars_parallel({s: k for s, k, _, _ in queued}, expected_date=today_iso)
            for sym, _, reason, _ in queued:
                b = bars.get(sym)
                if not b:
                    log(f"DEFERRED OPEN EXIT {sym} ({reason}): no {today_iso} bar yet (NSE holiday or 09:16 feed delay)")
                    continue
                close_position(con, sym, b[1], reason)
        refresh_open_positions_mtm(con, check_hard_stops=True)

    elif phase == "mtm":
        refresh_open_positions_mtm(con, check_hard_stops=True)

    elif phase == "entry":
        # 15:18 IST Confirmed Pre-Close Breakout Engine (S9 Balanced!)
        refresh_open_positions_mtm(con, check_hard_stops=True)

        # Fetch live 15:18 IST bars for benchmark/sectoral indices first (strictly today's session!)
        live_idx = fetch_today_bars_parallel(SECTOR_INDICES, max_workers=8, expected_date=today_iso)
        cached_meta = compute_full_market_snapshot(con, live_idx_bars=live_idx)
        regime = cached_meta["regime"]
        sec_lookup = cached_meta["sec_lookup"]

        if not live_idx:
            log(f"15:18 entry skipped: 0/{len(SECTOR_INDICES)} indices returned {today_iso} bar (NSE holiday or feed outage)")
        else:
            # Load Ready Watchlist from SQLite & fetch their live 15:18 IST bars
            ready_rows = con.execute(
                """
                SELECT symbol, instrument_key, name, sector, pivot, base_low, prev_close,
                       ema21, ema50, ema200, high_52w, vol_sma50, adtv20_cr, rs_rating, vcp_score,
                       base_depth_pct, tight5_pct, atr_ratio, ret63, sec_rank, sec_score
                FROM bot_ready_cache ORDER BY rs_rating DESC
                """
            ).fetchall()

            live_ready = fetch_today_bars_parallel({r[0]: r[1] for r in ready_rows}, max_workers=8, expected_date=today_iso)
            log(f"15:18 live bars fetched: indices={len(live_idx)}/{len(SECTOR_INDICES)}, ready={len(live_ready)}/{len(ready_rows)}")
            bot_active = get_state(con, "status", "ACTIVE") == "ACTIVE"
            cands_to_enter: List[dict] = []

            for r in ready_rows:
                (sym, _, name, sec, piv, blo, prev_c, e21, e50, e200, h52, vsma50, adtv, rsr, vcps, bd, t5, atrr, r63, srank, sscore) = r
                b = live_ready.get(sym)
                if not b:
                    continue
                _, o_px, h_px, l_px, c_px, vol = b
                vol_ratio = vol / vsma50 if vsma50 > 0 else 0.0
                close_pos = (c_px - l_px) / (h_px - l_px) if h_px > l_px else 0.5
                dist_piv = (c_px - piv) / piv * 100.0 if piv > 0 else 99.0
                dist_e21 = (c_px - e21) / e21 * 100.0 if e21 > 0 else 99.0
                pct_52w = (max(h52, h_px) - c_px) / max(h52, h_px) * 100.0

                # Exact S9 Balanced 15:18 Confirmed Breakout checks
                crossed = (c_px > piv) and (prev_c <= piv * 1.01)
                vol_ok = vol_ratio >= CFG["min_vol_ratio"]
                bar_ok = close_pos >= CFG["min_close_pos"]
                not_ext = (dist_piv <= CFG["max_above_pivot"]) and (dist_e21 <= CFG["max_above_ema21"])
                near_52 = pct_52w <= CFG["max_pct_52w"]
                rs_ok = rsr >= CFG["min_rs_rating"]
                sr = sec_lookup.get(sec, {})
                sec_ok = bool(sr.get("is_top") and sr.get("idx_trend_ok") and sr.get("idx_beats_n500"))

                if crossed and vol_ok and bar_ok and not_ext and near_52 and rs_ok and sec_ok:
                    sec_pts = (1.0 - (srank - 1) / max(len(cached_meta["sectors"]), 1)) * 100.0
                    score = round(0.30 * vcps + 0.30 * rsr + 0.25 * sec_pts + 0.15 * min(vol_ratio / 3.0, 1.0) * 100.0, 1)
                    cands_to_enter.append(
                        {
                            "symbol": sym, "name": name, "sector": sec, "pivot": piv, "base_low": blo,
                            "ema21": e21, "ema50": e50, "close": round(c_px, 2), "vol_ratio": round(vol_ratio, 2),
                            "rs_rating": rsr, "vcp_score": vcps, "score": score, "dist_piv_pct": round(dist_piv, 2),
                        }
                    )

            cands_to_enter.sort(key=lambda x: x["score"], reverse=True)
            for cand in cands_to_enter:
                status_str = "SKIPPED"
                if not bot_active:
                    status_str = "SKIPPED_PAUSED"
                elif not regime["gate_ok"]:
                    status_str = "SKIPPED_REGIME"
                else:
                    res = open_position(con, cand, cand["close"], source_tag="AUTO_1518")
                    if res:
                        status_str = f"ENTERED ({res['qty']} @ ₹{res['entry_px']})"
                    else:
                        status_str = "SKIPPED_SLOTS_OR_CAP"
                today_breakouts.append({**cand, "action_status": status_str})

    elif phase == "eod":
        # 16:25/18:30 IST Post-Close Full EOD Update
        prev_eod_date = get_state(con, "last_eod_date", "")
        latest_dt = sync_eod_bhavcopy_and_indices(con)
        cached_meta = compute_full_market_snapshot(con)
        regime = cached_meta["regime"]
        sec_lookup = cached_meta["sec_lookup"]
        sums = cached_meta["summaries_by_sym"]
        n500_above50 = bool(regime["nifty500"].get("above50"))

        is_fresh_session = bool(latest_dt and (latest_dt == today_iso or latest_dt > prev_eod_date))
        if not is_fresh_session:
            log(f"EOD Bhavcopy for {today_iso} not available (latest={latest_dt}); skipping position stop/trail & equity overwrite")
        else:
            # Update open positions EOD LTP, EMAs, Hard Stops, and Dynamic Sector Exit Trail (50E -> 21E)
            open_rows = con.execute(
                "SELECT symbol, sector, entry_date, cur_sl FROM bot_positions"
            ).fetchall()
            for sym, sec, edate, cur_sl in open_rows:
                m = sums.get(sym)
                if not m:
                    continue
                # Check EOD hard stop hit ONLY on sessions strictly after entry_date (entry is at 15:18!)
                if m["date"] > edate and m["low"] <= cur_sl:
                    close_position(con, sym, min(m["open"], cur_sl), "INIT_SL")
                    continue

                sr = sec_lookup.get(sec, {})
                sec_above50 = bool(sr.get("idx_above50", True))
                use_21 = (not sec_above50) or (not n500_above50)
                active_trail = "EMA21" if use_21 else "EMA50"
                trail_val = m["ema21"] if use_21 else m["ema50"]

                queued_reason = ""
                if m["date"] > edate and trail_val and m["close"] < trail_val:
                    queued_reason = "TIGHT_21E" if use_21 else "TRAIL_EMA50"
                    log(f"QUEUED EXIT {sym} for next 09:16 Open: close ₹{m['close']} < {active_trail} ₹{trail_val} ({queued_reason})")

                con.execute(
                    """
                    UPDATE bot_positions
                    SET last_ltp=?, last_ltp_ts='15:30:00', ema21=?, ema50=?,
                        active_trail=?, sec_idx_above50=?, queued_exit_reason=?
                    WHERE symbol=?
                    """,
                    (round(m["close"], 2), m["ema21"], m["ema50"], active_trail, 1 if sec_above50 else 0, queued_reason, sym),
                )
            con.commit()

            # Record daily equity curve point for the new session date
            eq, cash, inv, unreal = portfolio_equity(con)
            realized = float(get_state(con, "realized_pnl", "0.0"))
            open_n = con.execute("SELECT COUNT(*) FROM bot_positions").fetchone()[0]
            n500_c = regime["nifty500"].get("close")
            con.execute(
                """
                INSERT OR REPLACE INTO bot_equity(date, equity, cash, invested, unrealized_pnl, realized_pnl, open_positions, n500_close)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (latest_dt, round(eq, 2), round(cash, 2), round(inv, 2), round(unreal, 2), round(realized, 2), open_n, n500_c),
            )
            con.commit()

    # Preserve same-date 15:18 breakouts across post-entry MTM and EOD runs
    if phase != "entry" and str(prev_state.get("updated_at_ist") or "").startswith(today_iso):
        today_breakouts = list(prev_state.get("today_breakouts") or [])

    # For phases that didn't recompute full market snapshot (open/mtm), reuse cached JSON regime/sectors/ready
    if cached_meta is None:
        regime = prev_state.get("regime") or {}
        sectors = prev_state.get("sectors") or []
        ready = prev_state.get("ready_watchlist") or []
        if not regime:
            cached_meta = compute_full_market_snapshot(con)
            regime = cached_meta["regime"]
            sectors = cached_meta["sectors"]
            ready = cached_meta["ready"]
    else:
        regime = cached_meta["regime"]
        sectors = cached_meta["sectors"]
        ready = cached_meta["ready"]

    snap = build_dashboard_snapshot(con, phase, regime, sectors, ready, today_breakouts)
    if publish:
        publish_to_ords(snap)
    else:
        STATE_JSON.parent.mkdir(parents=True, exist_ok=True)
        STATE_JSON.write_text(json.dumps(snap, indent=2), encoding="utf-8")

    con.close()
    log(
        f"Phase '{phase}' done | Equity ₹{snap['portfolio']['equity']:,.0f} "
        f"(Open {snap['portfolio']['open_count']}/{CFG['max_positions']}, "
        f"Running ₹{snap['portfolio']['unrealized_pnl']:+,.0f}, Closed ₹{snap['portfolio']['realized_pnl']:+,.0f}) | "
        f"Ready={len(snap['ready_watchlist'])}"
    )
    return snap


def main() -> None:
    parser = argparse.ArgumentParser(description="H29 SWING TRADE automated paper/live bot.")
    parser.add_argument("--phase", choices=("open", "mtm", "entry", "eod"), required=True)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--no-publish", action="store_true")
    args = parser.parse_args()
    run_phase(args.phase, db_path=Path(args.db), publish=not args.no_publish)


if __name__ == "__main__":
    main()
