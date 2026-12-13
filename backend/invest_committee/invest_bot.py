#!/usr/bin/env python3
"""
Quant Radar — Private NSE Multi-Agent Investment Committee & Kite CNC Auto-Executor.

100% Python Standard Library (<30 MiB peak RAM on 1 GB Oracle VM2).
Reuses VM2's whitelisted Kite static egress IPv4 (10.0.0.13 / ens3:h29kite).

Architecture:
  - Agent 1 (Quant Technical & Delivery): S3 Low-Vol Quality, S4 52W Tight-Base RS,
    S2 Institutional Block Footprint, Market Breadth Regime Gate, Bulk/Block overlay.
  - Agent 2 (Fundamental Auditor): Screener.in consolidated ROCE/ROE/TTM/Q-PAT/OPM/D-E/PEG
    with 14-day local SQLite cache.
  - Agents 3, 4 & 6 (Optional Gemini AI Committee): Catalyst + Bull vs Adversarial Bear
    debate -> CIO Verdict (STRONG BUY / WATCH / PASS). Runs only on new A+/A candidates
    when GEMINI_API_KEY is configured; otherwise runs cleanly in Quant+Fundamental mode.
  - Agent 5 (Risk Manager & Kite CNC Executor):
    - Starter capital: ₹2,00,000 (configurable), max 10 positions (~₹20,000/slot)
    - Sleeve split: 5 S3 Core + 5 S4/S2 Growth, max 3 stocks/sector, max 3 new buys/day
    - CNC Delivery only, protected LIMIT orders (LTP +- 0.3%), No-Chase > +3.5% gap guard
    - Exits: 20% trailing stop from peak close OR 2 consecutive closes < 200-DMA
    - India LTCG guard alert for profitable holdings in Month 9-12
    - Full idempotency + live Pause / Kill Switch via Quant Radar (/invest)

Phases:
  --phase eod   (18:45 IST Mon-Fri) : Sync NSE Bhavcopy+Delivery+Bulk/Block, scan, audit, plan orders, publish ORDS + Telegram
  --phase exec  (09:25 IST Mon-Fri) : Pull /invest controls, check Kite LTP + No-Chase guard, execute CNC orders, publish + Telegram
  --phase sync  (15:40 IST Mon-Fri) : Sync Kite holdings/fills, update MTM & LTCG days, publish ORDS
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import gzip
import hashlib
import html as html_lib
import http.client
import io
import json
import math
import os
import re
import sqlite3
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HOME = Path.home()
BASE_DIR = Path(os.environ.get("INVEST_HOME", str(HOME / "invest-committee")))
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "invest_nse.db"
STATE_PATH = DATA_DIR / "portfolio_state.json"
LOCK_PATH = DATA_DIR / "state.lock"
KITE_SESSION_PATH = DATA_DIR / "kite_session.json"
ENV_PATH = BASE_DIR / "private.env"

# Whitelisted Kite egress IP on VM2 (ens3:h29kite)
KITE_SOURCE_IP = os.environ.get("KITE_SOURCE_IP", "10.0.0.13")

# Portfolio & Risk Defaults (₹2,00,000 starter capital, Full Auto CNC)
INITIAL_CAPITAL_RS = float(os.environ.get("INVEST_CAPITAL_RS", "200000"))
MAX_POSITIONS = int(os.environ.get("INVEST_MAX_POSITIONS", "10"))
CORE_SLOTS = int(os.environ.get("INVEST_CORE_SLOTS", "5"))
GROWTH_SLOTS = int(os.environ.get("INVEST_GROWTH_SLOTS", "5"))
MAX_ORDER_RS = float(os.environ.get("INVEST_MAX_ORDER_RS", "22000"))
MAX_NEW_BUYS_PER_DAY = int(os.environ.get("INVEST_MAX_BUYS_DAY", "3"))
MAX_PER_SECTOR = int(os.environ.get("INVEST_MAX_PER_SECTOR", "3"))
NO_CHASE_GAP_PCT = float(os.environ.get("INVEST_NO_CHASE_GAP_PCT", "3.5"))
TRAIL_STOP_PCT = float(os.environ.get("INVEST_TRAIL_STOP_PCT", "20.0"))
LIMIT_BUFFER_PCT = 0.30  # +-0.30% protected limit order
FUND_CACHE_DAYS = 14
AI_CACHE_DAYS = 7

# Agent 7 (Fund Manager / Treasury) Defaults — strictly ring-fenced inside fixed budgets
# Separate Dedicated Direct Mutual Fund Budget (default ₹5,00,000, NO Parag Parikh, NO blind SIP!)
# Daily 14:15 IST Dynamic Dip-Averaging & Pacing Monitor (15 min before Zerodha Coin 14:30 same-day NAV cutoff)
MF_BUDGET_DEFAULT_RS = float(os.environ.get("INVEST_MF_BUDGET_RS", "500000"))
MF_BASKET = [
    {
        "isin": "INF247L01502",
        "amfi_code": 129046,
        "name": "Motilal Oswal Flexi Cap Direct",
        "category": "Flexi Cap",
        "benchmark": "^NSEI",
        "weight": 0.25,
        "min_rs": 500.0,
    },
    {
        "isin": "INF205K01MV6",
        "amfi_code": 120403,
        "name": "Invesco India Midcap Direct",
        "category": "Mid Cap",
        "benchmark": "MID150BEES.NS",
        "weight": 0.30,
        "min_rs": 100.0,
    },
    {
        "isin": "INF03VN01597",
        "amfi_code": 150584,
        "name": "WhiteOak Capital Mid Cap Direct",
        "category": "Mid Cap",
        "benchmark": "MID150BEES.NS",
        "weight": 0.25,
        "min_rs": 500.0,
    },
    {
        "isin": "INF194KB1AL4",
        "amfi_code": 147946,
        "name": "Bandhan Small Cap Direct",
        "category": "Small Cap",
        "benchmark": "MID150BEES.NS",
        "weight": 0.20,
        "min_rs": 1000.0,
    },
]
LIQUID_ETF = os.environ.get("INVEST_LIQUID_ETF", "LIQUIDCASE")
GOLD_ETF = os.environ.get("INVEST_GOLD_ETF", "GOLDBEES")
CASH_BUFFER_RS = float(os.environ.get("INVEST_CASH_BUFFER_RS", "5000"))
INTRADAY_RESERVE_DEFAULT_RS = float(os.environ.get("INVEST_INTRADAY_RESERVE_RS", "0"))


class StateLock:
    """Process-level exclusive file lock preventing concurrent timer state races (e.g., 09:20 token vs treasury_pre)."""

    def __init__(self, path: Path = LOCK_PATH):
        self.path = path
        self._fp: Any = None

    def __enter__(self) -> "StateLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = open(self.path, "a+", encoding="utf-8")
        if fcntl is not None:
            fcntl.flock(self._fp.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._fp is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
            finally:
                self._fp.close()
                self._fp = None

ETF_SUBSTRS = ("BEES", "ETF", "LIQUID", "GOLD", "SILVER", "GILT", "BHARAT22", "CPSE", "NIFTY", "SENSEX", "MID150", "SML250")
WEB_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,text/csv,application/json,*/*",
}


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS eq_daily (
            date TEXT NOT NULL,
            symbol TEXT NOT NULL,
            prev_close REAL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            volume INTEGER,
            turnover_lacs REAL,
            trades INTEGER,
            deliv_qty INTEGER,
            deliv_pct REAL,
            PRIMARY KEY (date, symbol)
        );
        CREATE INDEX IF NOT EXISTS idx_eq_sym_date ON eq_daily(symbol, date);
        CREATE TABLE IF NOT EXISTS bulk_block (
            date TEXT NOT NULL,
            kind TEXT NOT NULL,
            symbol TEXT NOT NULL,
            client TEXT,
            side TEXT,
            qty INTEGER,
            price REAL,
            val_cr REAL
        );
        CREATE INDEX IF NOT EXISTS idx_bb_date_sym ON bulk_block(date, symbol);
        CREATE TABLE IF NOT EXISTS fund_cache (
            symbol TEXT PRIMARY KEY,
            updated_at TEXT NOT NULL,
            data_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ai_cache (
            symbol TEXT PRIMARY KEY,
            updated_at TEXT NOT NULL,
            verdict_json TEXT NOT NULL
        );
        """
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Kite HTTP Client (stdlib, bound to whitelisted egress IP 10.0.0.13)
# ---------------------------------------------------------------------------
class KiteCNCClient:
    def __init__(self, api_key: str, access_token: str, source_ip: str | None = KITE_SOURCE_IP, timeout: float = 10.0):
        self.api_key = api_key.strip()
        self.access_token = access_token.strip()
        self.source_ip = source_ip.strip() if source_ip else None
        self.timeout = timeout

    def _req(self, method: str, path: str, form: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {
            "X-Kite-Version": "3",
            "Authorization": f"token {self.api_key}:{self.access_token}",
            "Accept": "application/json",
        }
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn = http.client.HTTPSConnection(
            "api.kite.trade",
            timeout=self.timeout,
            source_address=(self.source_ip, 0) if self.source_ip else None,
        )
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", "ignore")
            data = json.loads(raw) if raw else {}
            if resp.status >= 400 or data.get("status") == "error":
                raise RuntimeError(f"Kite {method} {path} failed ({resp.status}): {data.get('message', raw[:200])}")
            return data
        finally:
            conn.close()

    @staticmethod
    def exchange_request_token(api_key: str, api_secret: str, request_token: str, source_ip: str | None = KITE_SOURCE_IP) -> str:
        checksum = hashlib.sha256((api_key + request_token + api_secret).encode("utf-8")).hexdigest()
        body = urllib.parse.urlencode({"api_key": api_key, "request_token": request_token, "checksum": checksum}).encode("utf-8")
        conn = http.client.HTTPSConnection(
            "api.kite.trade",
            timeout=10.0,
            source_address=(source_ip, 0) if source_ip else None,
        )
        try:
            conn.request("POST", "/session/token", body=body, headers={"X-Kite-Version": "3", "Content-Type": "application/x-www-form-urlencoded"})
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8", "ignore"))
            if resp.status >= 400 or data.get("status") != "success":
                raise RuntimeError(f"Kite token exchange failed: {data}")
            return str(data["data"]["access_token"])
        finally:
            conn.close()

    def get_ltp(self, symbols: list[str]) -> dict[str, float]:
        if not symbols:
            return {}
        out: dict[str, float] = {}
        try:
            qs = "&".join(f"i={urllib.parse.quote('NSE:' + s)}" for s in symbols)
            data = self._req("GET", f"/quote/ltp?{qs}").get("data", {})
            for s in symbols:
                row = data.get(f"NSE:{s}")
                if row and row.get("last_price"):
                    out[s] = float(row["last_price"])
        except Exception:
            # Kite Personal/free plan returns 403 on /quote/ltp; fall back to free Yahoo Finance NSE live LTP
            pass
        for s in symbols:
            if s in out:
                continue
            try:
                u = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(s)}.NS?interval=1m&range=1d"
                req = urllib.request.Request(u, headers=WEB_HDR)
                with urllib.request.urlopen(req, timeout=8) as r:
                    meta = json.loads(r.read().decode("utf-8", "ignore"))["chart"]["result"][0]["meta"]
                px = meta.get("regularMarketPrice")
                if px and float(px) > 0:
                    out[s] = float(px)
            except Exception:
                continue
        return out

    def get_holdings(self) -> list[dict[str, Any]]:
        return self._req("GET", "/portfolio/holdings").get("data", []) or []

    def get_orders(self) -> list[dict[str, Any]]:
        return self._req("GET", "/orders").get("data", []) or []

    def get_equity_live_balance(self) -> float | None:
        try:
            eq = (self._req("GET", "/user/margins").get("data") or {}).get("equity", {})
            avail = eq.get("available") or {}
            val = avail.get("live_balance")
            if val is None:
                val = avail.get("cash")
            return float(val) if val is not None else None
        except Exception:
            return None

    def get_mf_holdings(self) -> list[dict[str, Any]]:
        try:
            return self._req("GET", "/mf/holdings").get("data", []) or []
        except Exception:
            return []

    def get_mf_orders(self) -> list[dict[str, Any]]:
        try:
            return self._req("GET", "/mf/orders").get("data", []) or []
        except Exception:
            return []

    def place_mf_buy(self, tradingsymbol: str, amount_rs: float, tag: str = "QR_INV_MF") -> str:
        res = self._req(
            "POST",
            "/mf/orders",
            form={
                "tradingsymbol": tradingsymbol,
                "transaction_type": "BUY",
                "amount": str(int(round(amount_rs))),
                "tag": tag[:20],
            },
        )
        return str(res.get("data", {}).get("order_id", ""))

    def place_cnc_limit(self, symbol: str, side: str, qty: int, price: float, tag: str) -> str:
        tick_price = round(round(price / 0.05) * 0.05, 2)
        res = self._req(
            "POST",
            "/orders/regular",
            form={
                "exchange": "NSE",
                "tradingsymbol": symbol,
                "transaction_type": side.upper(),
                "quantity": str(int(qty)),
                "order_type": "LIMIT",
                "price": f"{tick_price:.2f}",
                "product": "CNC",
                "validity": "DAY",
                "tag": tag[:20],
            },
        )
        return str(res.get("data", {}).get("order_id", ""))


# ---------------------------------------------------------------------------
# Data Sync: NSE Daily Bhavcopy + Delivery + Bulk/Block Deals
# ---------------------------------------------------------------------------
def http_get_bytes(url: str, timeout: int = 15) -> bytes | None:
    req = urllib.request.Request(url, headers=WEB_HDR)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if r.status == 200:
                    return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if attempt == 0:
                time.sleep(1.5)
        except Exception:
            if attempt == 0:
                time.sleep(1.5)
    return None


def sync_nse_date(conn: sqlite3.Connection, d: dt.date) -> int:
    ds = d.strftime("%d%m%Y")
    raw = http_get_bytes(f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ds}.csv")
    if not raw:
        return 0
    rows = []
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8", "ignore")))
    for r in reader:
        rc = {k.strip().upper(): (v.strip() if isinstance(v, str) else "") for k, v in r.items() if k}
        if rc.get("SERIES") != "EQ":
            continue
        sym = rc.get("SYMBOL", "")
        if not sym:
            continue
        # Verify DATE1 matches requested date
        d1 = rc.get("DATE1", "")
        if d1:
            try:
                if dt.datetime.strptime(d1, "%d-%b-%Y").date() != d:
                    return 0
            except Exception:
                pass
        try:
            def fnum(k):
                val = rc.get(k, "")
                return float(val) if val and val != "-" else None
            def inum(k):
                val = rc.get(k, "")
                return int(float(val)) if val and val != "-" else 0
            c = fnum("CLOSE_PRICE")
            o = fnum("OPEN_PRICE")
            h = fnum("HIGH_PRICE")
            l = fnum("LOW_PRICE")
            if not (c and o and h and l and c > 0 and o > 0):
                continue
            rows.append((
                d.isoformat(), sym, fnum("PREV_CLOSE"), o, h, l, c,
                inum("TTL_TRD_QNTY"), fnum("TURNOVER_LACS") or 0.0,
                inum("NO_OF_TRADES"), inum("DELIV_QTY"), fnum("DELIV_PER"),
            ))
        except Exception:
            continue
    if rows:
        conn.executemany(
            "INSERT OR REPLACE INTO eq_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
    return len(rows)


def sync_bulk_block(conn: sqlite3.Connection) -> int:
    total = 0
    for kind, url in [
        ("BULK", "https://nsearchives.nseindia.com/content/equities/bulk.csv"),
        ("BLOCK", "https://nsearchives.nseindia.com/content/equities/block.csv"),
    ]:
        raw = http_get_bytes(url)
        if not raw:
            continue
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8", "ignore")))
        to_ins = []
        seen_date = None
        for r in reader:
            rc = {k.strip().upper(): (v.strip() if isinstance(v, str) else "") for k, v in r.items() if k}
            d_raw = rc.get("DATE", "")
            sym = rc.get("SYMBOL", "")
            if not d_raw or not sym:
                continue
            try:
                iso_d = dt.datetime.strptime(d_raw.upper(), "%d-%b-%Y").date().isoformat()
            except Exception:
                continue
            seen_date = iso_d
            qty = int(float(rc.get("QUANTITY TRADED", "0").replace(",", "") or 0))
            px = float(rc.get("TRADE PRICE / WGHT. AVG. PRICE", "0").replace(",", "") or 0)
            val_cr = round((qty * px) / 1e7, 2)
            side = rc.get("BUY/SELL", "").upper()
            client = rc.get("CLIENT NAME", "")
            to_ins.append((iso_d, kind, sym, client, side, qty, px, val_cr))
        if seen_date and to_ins:
            conn.execute("DELETE FROM bulk_block WHERE date = ? AND kind = ?", (seen_date, kind))
            conn.executemany("INSERT INTO bulk_block VALUES (?,?,?,?,?,?,?,?)", to_ins)
            conn.commit()
            total += len(to_ins)
    return total


# ---------------------------------------------------------------------------
# Agent 1: Deterministic Quant Technical & Delivery Scanner (stdlib)
# ---------------------------------------------------------------------------
def is_etf(sym: str) -> bool:
    u = sym.upper()
    return any(k in u for k in ETF_SUBSTRS)


def run_quant_scan(conn: sqlite3.Connection) -> dict[str, Any]:
    dates = [r[0] for r in conn.execute("SELECT DISTINCT date FROM eq_daily ORDER BY date DESC LIMIT 290").fetchall()][::-1]
    if len(dates) < 220:
        raise RuntimeError(f"Insufficient EOD history in {DB_PATH}: only {len(dates)} days (need >=220)")

    d_idx_map = {d: i for i, d in enumerate(dates)}
    start_d = dates[0]
    latest_d = dates[-1]
    recent_10 = set(dates[-10:])

    # Stream rows 1 symbol at a time (ORDER BY symbol, date) so peak RAM stays <25 MiB on 1 GB VMs
    features: dict[str, dict[str, Any]] = {}
    top500_pool: list[tuple[float, str]] = []
    nifty_above_200 = True

    def process_symbol(sym: str, rows: list[tuple]) -> None:
        nonlocal nifty_above_200
        if sym == "NIFTYBEES":
            if len(rows) >= 200:
                nb_closes = [r[5] for r in rows]
                nifty_above_200 = nb_closes[-1] > (sum(nb_closes[-200:]) / 200.0)
            return
        if is_etf(sym) or len(rows) < 220 or rows[-1][0] != latest_d:
            return
        n = len(rows)
        ds = [r[0] for r in rows]
        d_idxs = [d_idx_map[x] for x in ds]
        pc = [r[1] or r[5] for r in rows]
        op = [r[2] for r in rows]
        hi = [r[3] for r in rows]
        lo = [r[4] for r in rows]
        cl = [r[5] for r in rows]
        tov = [r[6] or 0.0 for r in rows]
        trd = [r[7] or 0 for r in rows]
        dq = [r[8] or 0 for r in rows]
        dp = [r[9] if r[9] is not None else 0.0 for r in rows]

        cum_factor = 1.0
        for i in range(n - 1, 0, -1):
            if d_idxs[i] - d_idxs[i - 1] == 1 and cl[i - 1] > 0:
                pc_r = pc[i] / cl[i - 1]
                op_r = op[i] / cl[i - 1]
                step = 1.0
                if abs(pc_r - 1.0) > 0.12 and 0.02 < pc_r < 6.0:
                    step = pc_r
                elif (op_r < 0.72 or op_r > 1.38) and 0.02 < op_r < 10.0:
                    step = op_r
                if step != 1.0:
                    cum_factor *= step
            op[i - 1] *= cum_factor
            hi[i - 1] *= cum_factor
            lo[i - 1] *= cum_factor
            cl[i - 1] *= cum_factor

        c_now = cl[-1]
        if c_now < 50.0:
            return
        adtv60 = statistics.median(tov[-60:])
        adtv20 = statistics.median(tov[-20:])
        top500_pool.append((adtv60, sym))

        sma50 = sum(cl[-50:]) / 50.0
        sma150 = sum(cl[-150:]) / 150.0
        sma200 = sum(cl[-200:]) / 200.0
        sma200_20ago = sum(cl[-220:-20]) / 200.0
        sma200_up = sma200 > sma200_20ago
        high_252 = max(hi[-252:]) if n >= 252 else max(hi)

        rets = []
        for i in range(max(1, n - 61), n):
            r1 = (cl[i] / cl[i - 1] - 1.0) if cl[i - 1] > 0 else 0.0
            if -0.40 < r1 < 0.40:
                rets.append(r1)
        vol60 = (statistics.stdev(rets) * math.sqrt(252)) if len(rets) >= 30 else 0.45

        ret1d = (cl[-1] / cl[-2] - 1.0) if cl[-2] > 0 else 0.0
        ret63 = (cl[-1] / cl[-64] - 1.0) if n >= 64 and cl[-64] > 0 else 0.0
        ret126 = (cl[-1] / cl[-127] - 1.0) if n >= 127 and cl[-127] > 0 else 0.0
        ret252 = (cl[-1] / cl[-253] - 1.0) if n >= 253 and cl[-253] > 0 else (cl[-1] / cl[0] - 1.0)

        deliv_vals = [(dq[i] * cl[i] / 1e5) for i in range(max(0, n - 25), n)]
        med_dv20 = statistics.median(deliv_vals[:-1]) if len(deliv_vals) >= 15 else 1.0
        dv_mult = (deliv_vals[-1] / med_dv20) if med_dv20 > 0 else 0.0
        avg_dp20 = sum(dp[-20:]) / 20.0

        trade_sizes = [(tov[i] / trd[i]) if trd[i] > 0 else 0.0 for i in range(max(0, n - 25), n)]
        med_ts20 = statistics.median(trade_sizes[:-1]) if len(trade_sizes) >= 15 else 1.0
        ts_mult = (trade_sizes[-1] / med_ts20) if med_ts20 > 0 else 0.0

        rng = hi[-1] - lo[-1]
        clv = ((cl[-1] - lo[-1]) / rng) if rng > 0 else 0.5
        hi10_prev = max(hi[-11:-1])
        lo10_prev = min(lo[-11:-1])
        tight10 = (hi10_prev / lo10_prev - 1.0) if lo10_prev > 0 else 1.0
        pct_52w = (c_now / high_252 - 1.0) * 100.0
        prev_all_hi = max(hi[:-1]) if n >= 220 else high_252
        broke_ath = c_now >= prev_all_hi

        sma200_prev = sum(cl[-201:-1]) / 200.0 if n >= 201 else sma200
        below_200_2d = (cl[-1] < sma200) and (cl[-2] < sma200_prev)

        features[sym] = {
            "symbol": sym,
            "close": round(c_now, 2),
            "adtv20_cr": round(adtv20 / 100.0, 1),
            "adtv60_cr": round(adtv60 / 100.0, 1),
            "sma50": round(sma50, 2),
            "sma150": round(sma150, 2),
            "sma200": round(sma200, 2),
            "sma200_up": sma200_up,
            "below_200_2d": below_200_2d,
            "pct_from_52w": round(pct_52w, 2),
            "ret1d_pct": round(ret1d * 100.0, 2),
            "ret63_pct": round(ret63 * 100.0, 2),
            "ret126_pct": round(ret126 * 100.0, 2),
            "ret252_pct": round(ret252 * 100.0, 2),
            "vol60_pct_ann": round(vol60 * 100.0, 1),
            "deliv_pct_today": round(dp[-1], 1),
            "avg_deliv_pct20": round(avg_dp20, 1),
            "deliv_mult": round(dv_mult, 2),
            "trade_mult": round(ts_mult, 2),
            "clv": round(clv, 2),
            "tight10_pct": round(tight10 * 100.0, 2),
            "broke_hi10": c_now > hi10_prev,
            "broke_ath": broke_ath,
        }

    cur = conn.execute(
        "SELECT symbol, date, prev_close, open, high, low, close, turnover_lacs, trades, deliv_qty, deliv_pct "
        "FROM eq_daily WHERE date >= ? ORDER BY symbol, date",
        (start_d,),
    )
    cur_sym: str | None = None
    cur_rows: list[tuple] = []
    for row in cur:
        sym = row[0]
        if sym != cur_sym:
            if cur_sym is not None:
                process_symbol(cur_sym, cur_rows)
            cur_sym = sym
            cur_rows = [row[1:]]
        else:
            cur_rows.append(row[1:])
    if cur_sym is not None:
        process_symbol(cur_sym, cur_rows)

    # Top-500 Liquid Universe & Market Breadth Regime Gate
    top500_pool.sort(reverse=True)
    top500_syms = {s for _, s in top500_pool[:500]}
    t500_feats = [features[s] for s in top500_syms if s in features]

    above200_cnt = sum(1 for f in t500_feats if f["close"] > f["sma200"])
    breadth_pct = round((above200_cnt / max(1, len(t500_feats))) * 100.0, 1)
    regime_bull = (breadth_pct >= 40.0) or nifty_above_200

    # Benchmark 3M / 6M median returns of Top-500 for RS
    bm_ret63 = statistics.median([f["ret63_pct"] for f in t500_feats]) if t500_feats else 0.0
    bm_ret126 = statistics.median([f["ret126_pct"] for f in t500_feats]) if t500_feats else 0.0

    # Volatility percentile among Top-500 liquid
    vols_sorted = sorted(f["vol60_pct_ann"] for f in t500_feats)
    vol35_cut = vols_sorted[int(0.35 * len(vols_sorted))] if vols_sorted else 32.0

    # Bulk/Block deals in last 5 sessions
    recent_5_d = dates[-5]
    bb_rows = conn.execute(
        "SELECT symbol, kind, side, client, val_cr, date FROM bulk_block WHERE date >= ? AND val_cr >= 5.0",
        (recent_5_d,),
    ).fetchall()
    bb_by_sym: dict[str, list[str]] = {}
    for sym, kind, side, client, val_cr, bdate in bb_rows:
        bb_by_sym.setdefault(sym, []).append(f"{kind} {side} ₹{val_cr:.1f}Cr ({bdate})")

    # Build S3 Core, KEY59 ATH Breakout, S4 52W-RS, S2 Inst Block lists
    s3_list, ath_list, s4_list, s2_list = [], [], [], []
    for f in t500_feats:
        if f["adtv20_cr"] < 15.0:
            continue
        f["bulk_block"] = bb_by_sym.get(f["symbol"], [])

        # S3 Core: Low-Vol Quality Compounder
        if (
            f["close"] > f["sma200"]
            and f["sma200_up"]
            and f["vol60_pct_ann"] <= vol35_cut
            and f["avg_deliv_pct20"] >= 55.0
            and f["ret126_pct"] > 5.0
            and f["ret252_pct"] > 12.0
        ):
            f["s3_score"] = round(f["ret252_pct"] / max(10.0, f["vol60_pct_ann"]), 3)
            s3_list.append(f)

        # KEY59 ATH: Market Lens Multi-Year / ATH Breakout (+16.2% CAGR, Sharpe 0.96 with Regime ON)
        if f["broke_ath"] and f["close"] > f["sma200"] and f["sma200_up"]:
            ath_list.append(f)

        # S4 Growth: 52W High Tight-Base RS
        if (
            f["pct_from_52w"] >= -8.0
            and f["close"] > f["sma50"] > f["sma150"] > f["sma200"]
            and f["sma200_up"]
            and (f["ret63_pct"] - bm_ret63) > 5.0
            and (f["ret126_pct"] - bm_ret126) > 10.0
            and f["tight10_pct"] <= 12.0
            and f["broke_hi10"]
            and f["deliv_mult"] >= 1.5
        ):
            s4_list.append(f)

        # S2 Inst Block Footprint
        if (
            f["close"] > f["sma50"] > f["sma200"]
            and f["trade_mult"] >= 2.0
            and f["deliv_mult"] >= 2.0
            and f["deliv_pct_today"] >= 55.0
            and f["ret1d_pct"] >= 1.5
            and f["clv"] >= 0.65
        ):
            s2_list.append(f)

    s3_list.sort(key=lambda x: x["s3_score"], reverse=True)
    ath_list.sort(key=lambda x: x["deliv_mult"], reverse=True)
    s4_list.sort(key=lambda x: x["ret126_pct"], reverse=True)
    s2_list.sort(key=lambda x: x["trade_mult"] * x["deliv_mult"], reverse=True)

    return {
        "date": latest_d,
        "universe_count": len(t500_feats),
        "breadth_200_pct": breadth_pct,
        "nifty_above_200": nifty_above_200,
        "regime_bull": regime_bull,
        "s3_core": s3_list[:20],
        "ath_growth": ath_list[:15],
        "s4_growth": s4_list[:15],
        "s2_block": s2_list[:15],
        "all_features": features,
    }


# ---------------------------------------------------------------------------
# Agent 2: Fundamental Auditor (Screener.in + 14-day SQLite Cache)
# ---------------------------------------------------------------------------
def _pnum(s: str | None) -> float | None:
    if not s:
        return None
    clean = re.sub(r"<.*?>", "", s).replace(",", "").replace("%", "").replace("₹", "").replace("Cr.", "").strip()
    m = re.search(r"[-+]?\d+(?:\.\d+)?", clean)
    return float(m.group(0)) if m else None


def get_fundamentals(conn: sqlite3.Connection, symbol: str) -> dict[str, Any]:
    row = conn.execute("SELECT updated_at, data_json FROM fund_cache WHERE symbol = ?", (symbol,)).fetchone()
    if row:
        age = (dt.date.today() - dt.date.fromisoformat(row[0])).days
        cached = json.loads(row[1])
        if age <= FUND_CACHE_DAYS and cached.get("ok"):
            return cached

    raw = None
    used_url = f"https://www.screener.in/company/{urllib.parse.quote(symbol)}/"
    for suffix in ["/consolidated/", "/"]:
        url = f"https://www.screener.in/company/{urllib.parse.quote(symbol)}{suffix}"
        b = http_get_bytes(url, timeout=12)
        if b:
            text = b.decode("utf-8", "ignore")
            # Keep consolidated whenever it has top ratios (even if standalone link also exists)
            if suffix == "/consolidated/" and 'id="top-ratios"' not in text:
                continue
            raw = text
            used_url = url
            break
        time.sleep(0.5)

    if not raw:
        return {"symbol": symbol, "ok": False, "grade": "NO_DATA", "fund_score": 0, "sector": "—", "notes": "Fetch pending"}

    ratios = {}
    for k, v in re.findall(r'<span class="name">\s*(.*?)\s*</span>.*?<span class="number">(.*?)</span>', raw, re.S):
        ratios[re.sub(r"\s+", " ", k).strip()] = _pnum(v)

    sec_m = re.findall(r'href="/market/[^"]*"[^>]*>(.*?)</a>', raw, re.S)
    sector = html_lib.unescape(re.sub(r"<.*?>", "", sec_m[0]).strip()) if sec_m else "General"
    industry = html_lib.unescape(re.sub(r"<.*?>", "", sec_m[1]).strip()) if len(sec_m) > 1 else ""
    is_fin = any(w in (sector + " " + industry).lower() for w in ["bank", "finance", "nbfc", "insurance", "broking", "wealth", "financial"])

    def cagr_tbl(title: str) -> dict[str, float | None]:
        m = re.search(rf"{title}.*?</table>", raw, re.S)
        out: dict[str, float | None] = {}
        if m:
            for k, v in re.findall(r"<td>(.*?)</td>\s*<td>(.*?)</td>", m.group(0), re.S):
                out[re.sub(r"<.*?>", "", k).strip().rstrip(":")] = _pnum(v)
        return out

    sg = cagr_tbl("Compounded Sales Growth")
    pg = cagr_tbl("Compounded Profit Growth")
    rt = cagr_tbl("Return on Equity")

    def sec_rows(sid: str) -> dict[str, list[str]]:
        m = re.search(rf'id="{sid}".*?</section>', raw, re.S)
        out: dict[str, list[str]] = {}
        if not m:
            return out
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(0), re.S):
            cells = [re.sub(r"\s+", " ", re.sub(r"<.*?>", "", c, flags=re.S)).strip() for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.S)]
            if len(cells) >= 2:
                lbl = cells[0].replace("+", "").strip()
                if lbl and lbl not in out:
                    out[lbl] = cells[1:]
        return out

    q_rows = sec_rows("quarters")
    bs_rows = sec_rows("balance-sheet")
    cf_rows = sec_rows("cash-flow")
    pl_rows = sec_rows("profit-loss")
    sh_rows = sec_rows("shareholding")

    opm_chg, q_pat_yoy = None, None
    for k, vals in q_rows.items():
        if k.upper().startswith("OPM") or "financing margin" in k.lower():
            nums = [_pnum(v) for v in vals]
            if len(nums) >= 5 and nums[-1] is not None and nums[-5] is not None:
                opm_chg = round(nums[-1] - nums[-5], 1)
        if "net profit" in k.lower():
            nums = [_pnum(v) for v in vals]
            if len(nums) >= 5 and nums[-1] is not None and nums[-5] is not None and nums[-5] > 0:
                q_pat_yoy = round((nums[-1] / nums[-5] - 1.0) * 100.0, 1)

    # Operating Cash Flow / Net Profit quality ratio (CFO / PAT)
    cfo_pat_ratio = None
    cfo_latest, pat_annual = None, None
    for k, vals in cf_rows.items():
        if "operating activity" in k.lower():
            nums = [_pnum(v) for v in vals if _pnum(v) is not None]
            if nums:
                cfo_latest = nums[-1]
            break
    for k, vals in pl_rows.items():
        if k.lower().startswith("net profit"):
            nums = [_pnum(v) for v in vals if _pnum(v) is not None]
            # Use last full FY (second-to-last if TTM is last)
            if len(nums) >= 2:
                pat_annual = nums[-2]
            elif nums:
                pat_annual = nums[-1]
            break
    if cfo_latest is not None and pat_annual is not None and pat_annual > 0:
        cfo_pat_ratio = round(cfo_latest / pat_annual, 2)

    # Robust Balance Sheet Debt / Equity (matches Borrowings even with button markup)
    def bs_latest(prefix: str) -> float | None:
        for k, vals in bs_rows.items():
            if k.lower().startswith(prefix) and vals:
                return _pnum(vals[-1])
        return None

    eq_cap = bs_latest("equity capital")
    reserves = bs_latest("reserves")
    borr = bs_latest("borrowings")
    de_ratio = round(borr / (eq_cap + reserves), 2) if (eq_cap is not None and reserves is not None and borr is not None and (eq_cap + reserves) > 0) else None

    # Promoter Pledge detection from Screener pros/cons or shareholding text
    pledge_pct = 0.0
    pm = re.search(r"Promoters?\s+have\s+pledged\s+([\d.]+)%", raw, re.I)
    if pm:
        pledge_pct = float(pm.group(1))

    def sh_delta(prefix: str):
        for k, vals in sh_rows.items():
            if k.lower().startswith(prefix):
                nums = [_pnum(v) for v in vals]
                if nums and nums[-1] is not None:
                    prev = nums[-3] if len(nums) >= 3 and nums[-3] is not None else nums[0]
                    return nums[-1], (round(nums[-1] - prev, 2) if prev is not None else None)
        return None, None

    prom_pct, _ = sh_delta("promoter")
    fii_pct, fii_chg = sh_delta("fii")
    dii_pct, dii_chg = sh_delta("dii")
    inst_pct = round((fii_pct or 0.0) + (dii_pct or 0.0), 1) if (fii_pct is not None or dii_pct is not None) else None
    inst_chg = round((fii_chg or 0.0) + (dii_chg or 0.0), 1) if (fii_chg is not None or dii_chg is not None) else None

    roce = ratios.get("ROCE")
    roe = ratios.get("ROE") or rt.get("Last Year")
    pe = ratios.get("Stock P/E")
    sales_ttm = sg.get("TTM")
    profit_ttm = pg.get("TTM")
    profit_3y = pg.get("3 Years")

    # 100-point scoring
    score, flags, red = 0.0, [], []
    if is_fin:
        if roe is not None:
            if roe >= 16: score += 24
            elif roe >= 13: score += 18
            elif roe >= 10: score += 11
            else: red.append(f"Low ROE {roe:.1f}%")
    else:
        if roce is not None:
            if roce >= 22: score += 16
            elif roce >= 16: score += 12
            elif roce >= 12: score += 7
            else: red.append(f"Low ROCE {roce:.1f}%")
        if roe is not None:
            if roe >= 20: score += 10
            elif roe >= 15: score += 7
            elif roe >= 10: score += 4
            else: red.append(f"Low ROE {roe:.1f}%")
    if opm_chg is not None:
        if opm_chg >= 1.0:
            score += 4
            flags.append(f"OPM +{opm_chg:.0f}%")
        elif opm_chg >= -1.0:
            score += 2
    s_ref = sales_ttm if sales_ttm is not None else sg.get("3 Years")
    p_ref = profit_ttm if profit_ttm is not None else profit_3y
    if s_ref is not None:
        if s_ref >= 20: score += 12
        elif s_ref >= 12: score += 9
        elif s_ref >= 6: score += 5
        elif s_ref < 0: red.append(f"Neg Sales {s_ref:.0f}%")
    if p_ref is not None:
        if p_ref >= 25: score += 12
        elif p_ref >= 15: score += 9
        elif p_ref >= 8: score += 5
        elif p_ref < 0: red.append(f"Neg PAT {p_ref:.0f}%")
    if q_pat_yoy is not None:
        if q_pat_yoy >= 20:
            score += 6
            flags.append(f"Q-PAT +{q_pat_yoy:.0f}%")
        elif q_pat_yoy >= 5:
            score += 3
        elif q_pat_yoy < -15:
            red.append(f"Q-PAT {q_pat_yoy:.0f}%")
    if is_fin:
        score += 8
    elif de_ratio is not None:
        if de_ratio <= 0.25:
            score += 10
            flags.append("Low Debt")
        elif de_ratio <= 0.60:
            score += 7
        elif de_ratio <= 1.0:
            score += 4
            flags.append(f"Mod Debt {de_ratio:.2f}")
        else:
            red.append(f"High D/E {de_ratio:.2f}")
    if not is_fin and cfo_pat_ratio is not None:
        if cfo_pat_ratio >= 0.80:
            score += 4
            flags.append(f"CFO/PAT {cfo_pat_ratio:.1f}x")
        elif cfo_pat_ratio < 0.40:
            red.append(f"Weak CFO/PAT {cfo_pat_ratio:.1f}x")
    if pledge_pct >= 25.0:
        red.append(f"Heavy Pledge {pledge_pct:.0f}%")
    elif pledge_pct >= 10.0:
        red.append(f"Pledge {pledge_pct:.0f}%")
    # Earnings growth consistency: penalize if 3Y profit CAGR is negative despite TTM bounce
    if profit_3y is not None and profit_3y < 0:
        red.append(f"3Y PAT {profit_3y:.0f}%")
    if inst_chg is not None:
        if inst_chg >= 1.0:
            score += 6
            flags.append(f"Inst +{inst_chg:.1f}%")
        elif inst_chg >= 0:
            score += 3
    if prom_pct is not None and (prom_pct >= 40 or (inst_pct or 0) >= 40):
        score += 4
    g_ref = max([x for x in [profit_3y, profit_ttm, sales_ttm] if x is not None and x > 0], default=None)
    peg = round(pe / g_ref, 2) if (pe and pe > 0 and g_ref and g_ref >= 5) else None
    if pe is None or pe <= 0:
        red.append("Neg/No PE")
    elif pe > 110:
        red.append(f"Extreme PE {pe:.0f}")
    else:
        if pe <= 30: score += 10
        elif pe <= 50: score += 7
        elif pe <= 75: score += 4
    if peg is not None:
        if peg <= 1.5:
            score += 10
            flags.append(f"PEG {peg:.1f}")
        elif peg <= 2.5:
            score += 6
        elif peg <= 3.5:
            score += 3

    score = round(min(100.0, score), 1)
    if len(red) >= 2 or pe is None or pe <= 0 or (pe and pe > 130):
        grade = "REJECT"
    elif score >= 75 and len(red) == 0:
        grade = "A+"
    elif score >= 62 and len(red) <= 1:
        grade = "A"
    elif score >= 48:
        grade = "B"
    else:
        grade = "C"

    res = {
        "symbol": symbol,
        "ok": True,
        "screener_url": used_url,
        "sector": sector,
        "industry": industry,
        "is_financial": is_fin,
        "mcap_cr": ratios.get("Market Cap"),
        "pe": pe,
        "peg": peg,
        "roce": roce,
        "roe": roe,
        "sales_ttm": sales_ttm,
        "profit_ttm": profit_ttm,
        "q_pat_yoy": q_pat_yoy,
        "opm_chg": opm_chg,
        "de_ratio": de_ratio,
        "cfo_pat_ratio": cfo_pat_ratio,
        "pledge_pct": pledge_pct,
        "profit_3y": profit_3y,
        "prom_pct": prom_pct,
        "inst_pct": inst_pct,
        "inst_chg": inst_chg,
        "fund_score": score,
        "grade": grade,
        "notes": " · ".join((["⚠ " + x for x in red] + flags)[:4]) or "—",
    }
    conn.execute(
        "INSERT OR REPLACE INTO fund_cache VALUES (?,?,?)",
        (symbol, dt.date.today().isoformat(), json.dumps(res)),
    )
    conn.commit()
    time.sleep(0.6)
    return res


# ---------------------------------------------------------------------------
# Agents 3, 4 & 6: True 3-Step Gemini Multi-Agent Debate + Live India News RSS
# ---------------------------------------------------------------------------
def fetch_live_news_headlines(symbol: str, limit: int = 5) -> list[str]:
    """Free live India financial news headlines via Google News RSS (zero API quota)."""
    q = urllib.parse.quote(f"{symbol} NSE stock results OR order OR expansion")
    url = f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"
    raw = http_get_bytes(url, timeout=8)
    if not raw:
        return []
    text = raw.decode("utf-8", "ignore")
    titles = re.findall(r"<item>.*?<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>.*?<pubDate>(.*?)</pubDate>", text, re.S)
    out = []
    for t, pub in titles[:limit]:
        clean_t = html_lib.unescape(re.sub(r"<.*?>", "", t)).strip()
        short_d = " ".join(pub.split()[:4]) if pub else ""
        if clean_t:
            out.append(f"[{short_d}] {clean_t}")
    return out


def _gemini_call(api_key: str, prompt: str, json_mode: bool = False) -> str:
    model = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
    gen_cfg: dict[str, Any] = {"temperature": 0.25}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": gen_cfg}).encode("utf-8")
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=25) as r:
                body = json.loads(r.read().decode("utf-8", "ignore"))
            return str(body["candidates"][0]["content"]["parts"][0]["text"]).strip()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(4.5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("Gemini retries exhausted")


def run_ai_committee(conn: sqlite3.Connection, candidate: dict[str, Any]) -> dict[str, Any]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return {
            "verdict": "BUY_QUANT" if candidate["grade"] in ("A+", "A") else "WATCH",
            "confidence": int(candidate["fund_score"]),
            "bull": "Passed backtested quant sleeve + Screener fundamental audit (AI Bull/Bear debate activates once GEMINI_API_KEY is set).",
            "bear": "Verify latest quarterly concall & promoter pledge before scaling.",
            "key_catalyst": "",
            "invalidation": "20% trailing stop or 2-day close below 200-DMA",
            "ai_active": False,
        }

    sym = candidate["symbol"]
    row = conn.execute("SELECT updated_at, verdict_json FROM ai_cache WHERE symbol = ?", (sym,)).fetchone()
    if row and (dt.date.today() - dt.date.fromisoformat(row[0])).days <= AI_CACHE_DAYS:
        return json.loads(row[1])

    headlines = fetch_live_news_headlines(sym, limit=5)
    news_block = "\n".join(f"  - {h}" for h in headlines) if headlines else "  - No recent headlines found."
    facts = (
        f"Stock: NSE:{sym} ({candidate.get('sector')} / {candidate.get('industry')})\n"
        f"Quant Sleeve: {candidate.get('sleeve')} | Close: ₹{candidate.get('close')} (52W {candidate.get('pct_from_52w')}%)\n"
        f"6M / 12M Return: {candidate.get('ret126_pct')}% / {candidate.get('ret252_pct')}% | 20d Avg Delivery: {candidate.get('avg_deliv_pct20')}% | Vol60: {candidate.get('vol60_pct_ann')}%\n"
        f"Screener Grade: {candidate.get('grade')} ({candidate.get('fund_score')}/100) | ROCE: {candidate.get('roce')}% | ROE: {candidate.get('roe')}%\n"
        f"TTM Sales / PAT Growth: {candidate.get('sales_ttm')}% / {candidate.get('profit_ttm')}% | Q-PAT YoY: {candidate.get('q_pat_yoy')}% | OPM YoY: {candidate.get('opm_chg')}%\n"
        f"P/E: {candidate.get('pe')} | PEG: {candidate.get('peg')} | D/E: {candidate.get('de_ratio')} | FII+DII: {candidate.get('inst_pct')}% (chg {candidate.get('inst_chg')}%)\n"
        f"Bulk/Block Deals (5d): {candidate.get('bulk_block') or 'None'}\n"
        f"Recent India News Headlines:\n{news_block}"
    )

    try:
        # Agent 3: Bull & Catalyst Researcher
        bull_prompt = (
            "You are Agent 3 (Bull & Catalyst Researcher) on an Indian Equity Investment Committee. "
            "Based ONLY on the verified numbers and headlines below (do not invent numbers), write 2 crisp sentences explaining "
            "the multi-quarter compounding thesis and why institutional money is accumulating now.\n\n" + facts
        )
        bull_text = _gemini_call(api_key, bull_prompt, json_mode=False)
        time.sleep(0.8)

        # Agent 4: Adversarial Bear / Forensic Auditor (reads Bull case & tries to kill it)
        bear_prompt = (
            "You are Agent 4 (Adversarial Bear & Forensic Risk Auditor). Your job is to CHALLENGE the Bull thesis and find the "
            "sharpest valuation, cyclical margin-peak, sector, regulatory, or governance risk that could cause a >20% drawdown. "
            "Write 2 crisp sentences (do not invent numbers).\n\n"
            f"{facts}\n\nAgent 3 Bull Thesis:\n{bull_text}"
        )
        bear_text = _gemini_call(api_key, bear_prompt, json_mode=False)
        time.sleep(0.8)

        # Agent 6: Chief Investment Officer (CIO) Synthesizer
        cio_prompt = (
            "You are Agent 6 (Chief Investment Officer) managing a ₹2L long-term Indian equity portfolio (max 10 stocks, 1-3 yr horizon). "
            "Weigh the verified metrics, Agent 3 Bull Thesis, and Agent 4 Bear Risk. Return STRICT JSON ONLY with keys:\n"
            '{"verdict": "STRONG_BUY"|"WATCH"|"PASS", "confidence": 0-100, "key_catalyst": "1 short line", "invalidation": "1 short line"}\n\n'
            f"{facts}\n\nBull:\n{bull_text}\n\nBear:\n{bear_text}"
        )
        cio_raw = _gemini_call(api_key, cio_prompt, json_mode=True)
        cio = json.loads(cio_raw)
        out = {
            "verdict": str(cio.get("verdict", "WATCH")).upper(),
            "confidence": int(cio.get("confidence", candidate["fund_score"])),
            "bull": bull_text[:420],
            "bear": bear_text[:420],
            "key_catalyst": str(cio.get("key_catalyst", ""))[:180],
            "invalidation": str(cio.get("invalidation", ""))[:180],
            "headlines": headlines[:3],
            "ai_active": True,
        }
        conn.execute("INSERT OR REPLACE INTO ai_cache VALUES (?,?,?)", (sym, dt.date.today().isoformat(), json.dumps(out)))
        conn.commit()
        time.sleep(0.8)
        return out
    except Exception as e:
        return {
            "verdict": "BUY_QUANT" if candidate["grade"] in ("A+", "A") else "WATCH",
            "confidence": int(candidate["fund_score"]),
            "bull": "Quant+Fundamental passed.",
            "bear": f"AI committee unavailable ({str(e)[:80]}).",
            "key_catalyst": "",
            "invalidation": "20% trailing stop or 2-day close < 200-DMA",
            "ai_active": False,
        }


# ---------------------------------------------------------------------------
# State, ORDS Publish, Control Polling & Telegram Alerts
# ---------------------------------------------------------------------------
def _default_mf_fund(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        **spec,
        "invested_rs": 0.0,
        "units": 0.0,
        "avg_nav": 0.0,
        "last_buy_date": None,
        "last_nav": 0.0,
        "last_nav_date": None,
        "dd_52w_pct": 0.0,
        "vs_sma50_pct": 0.0,
        "vs_sma200_pct": 0.0,
        "rsi14": 50.0,
        "vs_cost_pct": None,
        "opportunity_score": 0,
        "recommended_tranche_rs": 0.0,
        "action_label": "WAIT_FOR_DIP",
        "rationale": "Monitoring daily at 14:15 IST",
    }


def _default_mf_state() -> dict[str, Any]:
    return {
        "budget_rs": MF_BUDGET_DEFAULT_RS,
        "auto_enabled": True,
        "invested_rs": 0.0,
        "last_mf_date": None,
        "last_monitor_ist": None,
        "intraday_benchmarks": {},
        "funds": [_default_mf_fund(f) for f in MF_BASKET],
        "orders": [],
    }


def _sync_mf_basket(mf: dict[str, Any]) -> None:
    """Ensure MF state carries the active 4-fund non-Parag-Parikh basket while preserving any existing holdings/cost basis."""
    for legacy_k in ("isin", "name", "target_pct"):
        mf.pop(legacy_k, None)
    mf.setdefault("budget_rs", MF_BUDGET_DEFAULT_RS)
    mf.setdefault("auto_enabled", True)
    mf.setdefault("last_mf_date", None)
    mf.setdefault("last_monitor_ist", None)
    mf.setdefault("intraday_benchmarks", {})
    mf.setdefault("orders", [])
    existing_by_isin = {str(x.get("isin", "")): x for x in mf.get("funds", []) if isinstance(x, dict)}
    synced = []
    for spec in MF_BASKET:
        prev = existing_by_isin.get(spec["isin"], {})
        base = _default_mf_fund(spec)
        for keep_k in (
            "invested_rs", "units", "avg_nav", "last_buy_date", "last_nav", "last_nav_date",
            "dd_52w_pct", "vs_sma50_pct", "vs_sma200_pct", "rsi14", "vs_cost_pct",
            "opportunity_score", "recommended_tranche_rs", "action_label", "rationale",
        ):
            if keep_k in prev and prev[keep_k] is not None:
                base[keep_k] = prev[keep_k]
        synced.append(base)
    mf["funds"] = synced
    mf["invested_rs"] = round(sum(float(x.get("invested_rs", 0.0)) for x in synced), 2)


def load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        st = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        st.setdefault("treasury_enabled", True)
        st.setdefault("intraday_reserve_rs", INTRADAY_RESERVE_DEFAULT_RS)
        st.setdefault("reserved_cash_rs", 0.0)
        st.setdefault("submitted_orders", [])
        tr = st.setdefault("treasury", {
            "liquid_etf": {"symbol": LIQUID_ETF, "qty": 0, "avg_px": 0.0, "last_px": 0.0},
            "gold_etf": {"symbol": GOLD_ETF, "qty": 0, "avg_px": 0.0, "last_px": 0.0},
            "mf": _default_mf_state(),
            "last_sweep_ist": None,
        })
        mf = tr.setdefault("mf", _default_mf_state())
        _sync_mf_basket(mf)
        return st
    return {
        "mode": "AUTO",  # AUTO | PAPER | PAUSED
        "treasury_enabled": True,
        "intraday_reserve_rs": INTRADAY_RESERVE_DEFAULT_RS,
        "capital_rs": INITIAL_CAPITAL_RS,
        "cash_rs": INITIAL_CAPITAL_RS,
        "reserved_cash_rs": 0.0,
        "max_positions": MAX_POSITIONS,
        "open_positions": {},  # sym -> {qty, entry_px, entry_date, sleeve, sector, peak_close, last_close, order_id}
        "submitted_orders": [],  # in-flight Kite CNC LIMIT orders awaiting fill/sync verification
        "treasury": {
            "liquid_etf": {"symbol": LIQUID_ETF, "qty": 0, "avg_px": 0.0, "last_px": 0.0},
            "gold_etf": {"symbol": GOLD_ETF, "qty": 0, "avg_px": 0.0, "last_px": 0.0},
            "mf": _default_mf_state(),
            "last_sweep_ist": None,
        },
        "pending_orders": [],  # [{id, date, side, symbol, sleeve, sector, signal_close, target_rs, reason, status}]
        "closed_trades": [],
        "processed_cmd_ids": [],
        "last_eod_date": None,
        "last_exec_date": None,
        "last_sync_ist": None,
    }


def send_telegram(text: str) -> None:
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not tok or not chat:
        return
    payload = urllib.parse.urlencode({"chat_id": chat, "text": text[:3900], "disable_web_page_preview": "true"}).encode("utf-8")
    try:
        req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendMessage", data=payload, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read()
    except Exception as e:
        print(f"Telegram warn: {e}", file=sys.stderr)


def get_ords_token() -> str | None:
    url = os.environ.get("ORDS_OAUTH_URL") or os.environ.get("PANTHER_OAUTH_URL")
    cid = os.environ.get("ORDS_CLIENT_ID") or os.environ.get("PANTHER_CLIENT_ID")
    csec = os.environ.get("ORDS_CLIENT_SECRET") or os.environ.get("PANTHER_CLIENT_SECRET")
    if not (url and cid and csec):
        return None
    auth = base64.b64encode(f"{cid}:{csec}".encode()).decode()
    req = urllib.request.Request(
        url,
        data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=12) as r:
        return json.loads(r.read().decode("utf-8")).get("access_token")


def publish_ords_snapshot(snapshot: dict[str, Any]) -> bool:
    endpoint = os.environ.get("PANTHER_SIGNALS_URL", "").strip()
    if not endpoint:
        return False
    tok = get_ords_token()
    if not tok:
        return False
    sig_date = str(snapshot.get("as_of_date", now_ist().date().isoformat())).replace("-", "")
    raw_gz = gzip.compress(json.dumps(snapshot, separators=(",", ":")).encode("utf-8"))
    b64 = base64.b64encode(raw_gz).decode("ascii")
    doc_id = hashlib.sha1(f"invest_committee_{sig_date}_{int(time.time())}".encode()).hexdigest()[:24]
    doc = {
        "Doc_ID": doc_id,
        "sig_date": sig_date,
        "source": "invest_committee",
        "cap": "INVEST_COMMITTEE",
        "kind": "SNAPSHOT",
        "ts": int(time.time()),
        "time": now_ist().strftime("%H:%M:%S"),
        "payload_gz_b64": b64,
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(doc).encode("utf-8"),
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status < 300


def poll_ords_commands(state: dict[str, Any]) -> list[str]:
    endpoint = os.environ.get("PANTHER_SIGNALS_URL", "").strip()
    if not endpoint:
        return []
    tok = get_ords_token()
    if not tok:
        return []
    # Poll last 4 calendar days so Pause/Skip/Kill clicked over a weekend or Friday night is always honored
    sig_dates = [(now_ist().date() - dt.timedelta(days=b)).strftime("%Y%m%d") for b in range(3, -1, -1)]
    today_sig = sig_dates[-1]
    applied = []
    seen = set(state.get("processed_cmd_ids", []))
    try:
        items = []
        for sd in sig_dates:
            url = f"{endpoint}?src=invest_committee_cmd&sig_date={sd}"
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    body = json.loads(r.read().decode("utf-8", "ignore"))
                batch = body.get("items", body) if isinstance(body, dict) else body
                if batch:
                    items.extend(batch)
            except Exception:
                continue
        for raw_it in items:
            it = raw_it
            if isinstance(raw_it, dict) and "doc" in raw_it:
                d = raw_it["doc"]
                if isinstance(d, str):
                    try:
                        it = json.loads(d)
                    except Exception:
                        continue
                elif isinstance(d, dict):
                    it = d
            if not isinstance(it, dict):
                continue
            cid = str(it.get("cmd_id") or it.get("Doc_ID") or "")
            if not cid or cid in seen:
                continue
            act = str(it.get("action", "")).upper()
            sym = str(it.get("symbol", "")).upper()
            if act == "PAUSE_BOT":
                state["mode"] = "PAUSED"
                applied.append("PAUSED")
            elif act == "RESUME_BOT":
                state["mode"] = "AUTO"
                applied.append("AUTO")
            elif act == "SET_PAPER":
                state["mode"] = "PAPER"
                applied.append("PAPER")
            elif act == "SKIP_SYMBOL" and sym:
                state["pending_orders"] = [o for o in state.get("pending_orders", []) if o.get("symbol") != sym]
                applied.append(f"SKIP {sym}")
            elif act == "CLOSE_POSITION" and sym and sym in state.get("open_positions", {}):
                pos = state["open_positions"][sym]
                state["pending_orders"].append({
                    "id": f"manual-sell-{sym}-{today_sig}",
                    "date": now_ist().date().isoformat(),
                    "side": "SELL",
                    "symbol": sym,
                    "sleeve": pos.get("sleeve", "CORE"),
                    "sector": pos.get("sector", "General"),
                    "signal_close": pos.get("last_close", pos.get("entry_px", 0)),
                    "target_rs": 0,
                    "reason": "Manual Close via /invest",
                    "status": "QUEUED",
                })
                applied.append(f"QUEUE_SELL {sym}")
            elif act == "KILL_ALL":
                state["mode"] = "PAUSED"
                state["pending_orders"] = [o for o in state.get("pending_orders", []) if o.get("side") == "SELL"]
                applied.append("KILL_SWITCH_ENGAGED")
            elif act == "SET_CAPITAL_BUDGET":
                new_cap = float(it.get("amount_rs") or 0)
                if 20000 <= new_cap <= 50000000:
                    delta = new_cap - float(state.get("capital_rs", INITIAL_CAPITAL_RS))
                    state["capital_rs"] = round(new_cap, 2)
                    state["cash_rs"] = round(max(0.0, float(state.get("cash_rs", 0.0)) + delta), 2)
                    applied.append(f"BUDGET_SET_₹{new_cap:,.0f}")
                    send_telegram(f"💼 Agent 7 (Fund Manager): Active Equity budget updated to ₹{new_cap:,.0f} (free cash ₹{state['cash_rs']:,.0f}).")
            elif act == "SET_MF_BUDGET":
                new_mf = float(it.get("amount_rs") or 0)
                if 25000 <= new_mf <= 50000000:
                    state["treasury"]["mf"]["budget_rs"] = round(new_mf, 2)
                    applied.append(f"MF_BUDGET_₹{new_mf:,.0f}")
                    send_telegram(f"🏦 Agent 7 (Dynamic MF Manager): Dedicated Direct MF budget updated to ₹{new_mf:,.0f} (deployed ₹{state['treasury']['mf'].get('invested_rs', 0):,.0f}).")
            elif act == "SET_INTRADAY_RESERVE":
                new_res = float(it.get("amount_rs") if it.get("amount_rs") is not None else -1)
                if 0 <= new_res <= 50000000:
                    state["intraday_reserve_rs"] = round(new_res, 2)
                    applied.append(f"INTRADAY_RESERVE_₹{new_res:,.0f}")
                    send_telegram(f"🛡️ Agent 7 (Margin Ring-Fence): Intraday F&O margin reserve floor set to ₹{new_res:,.0f} (Invest AI will never spend Kite cash below this floor).")
            elif act == "TOGGLE_MF_AUTO":
                mf_node = state["treasury"]["mf"]
                mf_node["auto_enabled"] = not bool(mf_node.get("auto_enabled", True))
                applied.append(f"MF_AUTO_{'ON' if mf_node['auto_enabled'] else 'OFF'}")
            elif act == "TOGGLE_TREASURY":
                state["treasury_enabled"] = not bool(state.get("treasury_enabled", True))
                applied.append(f"TREASURY_{'ON' if state['treasury_enabled'] else 'OFF'}")
            elif act == "SET_KITE_REQUEST_TOKEN":
                raw_tok = str(it.get("request_token") or "").strip()
                # Accept either raw request_token or full redirected Kite URL
                if "request_token=" in raw_tok:
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_tok).query)
                    raw_tok = (qs.get("request_token") or [""])[0].strip()
                api_key = os.environ.get("KITE_API_KEY", "").strip()
                api_sec = os.environ.get("KITE_API_SECRET", "").strip()
                if raw_tok and api_key and api_sec:
                    try:
                        acc = KiteCNCClient.exchange_request_token(api_key, api_sec, raw_tok, source_ip=KITE_SOURCE_IP)
                        atomic_write_json(KITE_SESSION_PATH, {"date": now_ist().date().isoformat(), "access_token": acc, "set_ist": now_ist().strftime("%H:%M:%S")})
                        os.chmod(KITE_SESSION_PATH, 0o600)
                        applied.append("KITE_TOKEN_SAVED")
                        send_telegram("✅ Invest AI: Today's Kite CNC access token verified & saved via 10.0.0.13.")
                    except Exception as ex:
                        applied.append(f"KITE_TOKEN_ERR:{str(ex)[:60]}")
                        send_telegram(f"⚠️ Invest AI: Kite token exchange failed: {str(ex)[:120]}")
            seen.add(cid)
        state["processed_cmd_ids"] = list(seen)[-200:]
    except Exception as e:
        print(f"Control poll warn: {e}", file=sys.stderr)
    return applied


# ---------------------------------------------------------------------------
# Phase 1: EOD Scan + Fundamental Audit + AI Committee + Order Planning
# ---------------------------------------------------------------------------
def phase_eod(conn: sqlite3.Connection, skip_download: bool = False) -> dict[str, Any]:
    state = load_state()
    poll_ords_commands(state)

    if not skip_download:
        today = now_ist().date()
        # Catch up last 5 weekdays if any were missed
        for back in range(5, -1, -1):
            d = today - dt.timedelta(days=back)
            if d.weekday() < 5:
                exists = conn.execute("SELECT 1 FROM eq_daily WHERE date = ? LIMIT 1", (d.isoformat(),)).fetchone()
                if not exists:
                    n = sync_nse_date(conn, d)
                    if n:
                        print(f"Synced NSE Bhavcopy {d.isoformat()}: {n} EQ rows", flush=True)
        bb_n = sync_bulk_block(conn)
        print(f"Synced NSE Bulk/Block deals: {bb_n} rows", flush=True)

    q = run_quant_scan(conn)
    all_f = q["all_features"]
    as_of = q["date"]

    # Update open positions MTM, peak close, LTCG days, and check automated exit rules
    pending_sells = []
    existing_pending_sell_syms = {o["symbol"] for o in state["pending_orders"] if o.get("side") == "SELL" and o.get("status") == "QUEUED"}
    for sym, pos in state["open_positions"].items():
        f = all_f.get(sym)
        if not f:
            continue
        c = f["close"]
        pos["last_close"] = c
        pos["peak_close"] = max(float(pos.get("peak_close", c)), c)
        pos["running_pct"] = round((c / pos["entry_px"] - 1.0) * 100.0, 2)
        pos["running_pnl_rs"] = round((c - pos["entry_px"]) * pos["qty"], 0)
        days_held = (dt.date.fromisoformat(as_of) - dt.date.fromisoformat(pos["entry_date"])).days
        pos["days_held"] = days_held
        pos["ltcg_guard"] = (270 <= days_held < 365 and pos["running_pct"] > 5.0)
        pos["trail_stop_px"] = round(pos["peak_close"] * (1.0 - TRAIL_STOP_PCT / 100.0), 2)

        exit_reason = None
        if c <= pos["trail_stop_px"]:
            exit_reason = f"20% Trailing Stop (Peak ₹{pos['peak_close']:.1f})"
        elif f["below_200_2d"]:
            exit_reason = f"2-Day Close < 200-DMA (₹{f['sma200']:.1f})"

        if exit_reason and sym not in existing_pending_sell_syms:
            pending_sells.append({
                "id": f"sell-{sym}-{as_of}",
                "date": as_of,
                "side": "SELL",
                "symbol": sym,
                "sleeve": pos.get("sleeve", "CORE"),
                "sector": pos.get("sector", "General"),
                "signal_close": c,
                "target_rs": 0,
                "reason": exit_reason,
                "status": "QUEUED",
            })

    # Combine candidate pool from winning sleeves & audit fundamentals
    cand_map: dict[str, dict[str, Any]] = {}
    for tag, lst in [("S3 Core", q["s3_core"]), ("KEY59 ATH", q["ath_growth"]), ("S4 52W-RS", q["s4_growth"]), ("S2 Block", q["s2_block"])]:
        for f in lst:
            sym = f["symbol"]
            if sym not in cand_map:
                cand_map[sym] = {**f, "sleeves": [tag]}
            else:
                cand_map[sym]["sleeves"].append(tag)

    shortlist = []
    for sym, item in cand_map.items():
        item["sleeve"] = " + ".join(item["sleeves"])
        fund = get_fundamentals(conn, sym)
        merged = {**item, **fund}
        if merged["grade"] in ("A+", "A"):
            ai = run_ai_committee(conn, merged)
            merged.update(ai)
        else:
            merged.update({"verdict": "PASS", "confidence": 0, "bull": "", "bear": "", "ai_active": False})
        shortlist.append(merged)

    shortlist.sort(key=lambda x: (x["grade"] in ("A+", "A"), x.get("fund_score", 0), x.get("avg_deliv_pct20", 0)), reverse=True)

    # Plan tomorrow's CNC BUYs (Agent 5: Risk Manager)
    planned_buys = []
    if q["regime_bull"] and state["mode"] != "PAUSED":
        open_syms = set(state["open_positions"].keys())
        sector_counts: dict[str, int] = {}
        core_held = 0
        growth_held = 0
        for p in state["open_positions"].values():
            sec = p.get("sector", "General")
            sector_counts[sec] = sector_counts.get(sec, 0) + 1
            if "S3" in p.get("sleeve", ""):
                core_held += 1
            else:
                growth_held += 1

        # Active Equity budget is strictly ring-fenced inside state["capital_rs"] (separate from dedicated MF budget)
        tr = state["treasury"]
        liq_val = tr["liquid_etf"]["qty"] * (tr["liquid_etf"].get("last_px") or tr["liquid_etf"].get("avg_px") or 0.0)
        gold_val = tr["gold_etf"]["qty"] * (tr["gold_etf"].get("last_px") or tr["gold_etf"].get("avg_px") or 0.0)
        eq_invested = sum(p["qty"] * p.get("last_close", p["entry_px"]) for p in state["open_positions"].values())
        deployable_eq_pool = max(0.0, state["cash_rs"] + float(state.get("reserved_cash_rs", 0.0)) + liq_val + gold_val + eq_invested)
        slot_rs = min(MAX_ORDER_RS, round(deployable_eq_pool / MAX_POSITIONS, 0))

        for c in shortlist:
            if len(open_syms) + len(planned_buys) >= MAX_POSITIONS:
                break
            if len(planned_buys) >= MAX_NEW_BUYS_PER_DAY:
                break
            sym = c["symbol"]
            if sym in open_syms:
                continue
            if c["grade"] not in ("A+", "A"):
                continue
            if c.get("verdict") == "PASS":
                continue
            sec = c.get("sector", "General")
            if sector_counts.get(sec, 0) >= MAX_PER_SECTOR:
                continue
            is_core = "S3" in c["sleeve"]
            if is_core and core_held >= CORE_SLOTS:
                continue
            if (not is_core) and growth_held >= GROWTH_SLOTS:
                continue
            # Valuation-Based Position Sizing (Astra discipline):
            # - Full Slot (100%): Strong verdict + reasonable valuation (PE <= 42 or PEG <= 1.1) + low debt
            # - Staggered Slot (65%): Demanding valuation (PE 42-65) or moderate debt (D/E 0.6-1.0)
            # - Satellite Slot (40%): WATCH verdict, rich PE > 65, or higher risk
            pe_val = c.get("pe")
            peg_val = c.get("peg")
            de_val = c.get("de_ratio")
            verd = str(c.get("verdict") or "")
            if verd == "WATCH" or (pe_val is not None and pe_val > 65) or (not c.get("is_financial") and de_val is not None and de_val > 0.85):
                size_mult, tier_lbl = 0.40, "SATELLITE 40%"
            elif (pe_val is not None and pe_val > 42) or (c.get("fund_score", 0) < 75) or (not c.get("is_financial") and de_val is not None and de_val > 0.50):
                size_mult, tier_lbl = 0.65, "STAGGERED 65%"
            else:
                size_mult, tier_lbl = 1.00, "FULL 100%"

            sized_rs = min(MAX_ORDER_RS, round(slot_rs * size_mult, 0))
            available_for_buys = state["cash_rs"] + liq_val * 0.80
            if available_for_buys < sized_rs or sized_rs < c["close"]:
                continue

            planned_buys.append({
                "id": f"buy-{sym}-{as_of}",
                "date": as_of,
                "side": "BUY",
                "symbol": sym,
                "sleeve": c["sleeve"],
                "sector": sec,
                "grade": c["grade"],
                "fund_score": c["fund_score"],
                "signal_close": c["close"],
                "target_rs": sized_rs,
                "size_tier": tier_lbl,
                "est_qty": max(1, int(sized_rs // c["close"])),
                "reason": f"{c['sleeve']} · {c['grade']} ({c['fund_score']:.0f}) · {verd} · {tier_lbl}",
                "status": "QUEUED",
            })
            sector_counts[sec] = sector_counts.get(sec, 0) + 1
            if is_core:
                core_held += 1
            else:
                growth_held += 1

    # Refresh daily AMFI Opportunity Scores for the 4-Fund Dynamic Direct MF Basket
    refresh_mf_scores(state, use_intraday=False)

    # Replace stale queued BUYs with fresh EOD plan; preserve queued SELLs
    state["pending_orders"] = [o for o in state["pending_orders"] if o.get("side") == "SELL" and o.get("status") == "QUEUED"] + pending_sells + planned_buys
    state["last_eod_date"] = as_of
    atomic_write_json(STATE_PATH, state)

    kite_opt = get_kite_client()
    snapshot = {
        "as_of_date": as_of,
        "updated_ist": now_ist().strftime("%Y-%m-%d %H:%M IST"),
        "mode": state["mode"],
        "regime": {
            "bull": q["regime_bull"],
            "breadth_200_pct": q["breadth_200_pct"],
            "nifty_above_200": q["nifty_above_200"],
            "universe_count": q["universe_count"],
        },
        "portfolio": _compute_portfolio_summary(state, kite=kite_opt),
        "treasury": state["treasury"],
        "open_positions": list(state["open_positions"].values()),
        "submitted_orders": state.get("submitted_orders", []),
        "pending_orders": state["pending_orders"],
        "shortlist": shortlist[:35],
        "closed_trades": state["closed_trades"][-30:],
    }
    atomic_write_json(DATA_DIR / "latest_snapshot.json", snapshot)

    pub_ok = publish_ords_snapshot(snapshot)
    print(f"EOD complete ({as_of}): breadth={q['breadth_200_pct']}% regime={'BULL' if q['regime_bull'] else 'DEFENSIVE'} "
          f"shortlist={len(shortlist)} planned_buys={len(planned_buys)} planned_sells={len(pending_sells)} ords={pub_ok}", flush=True)

    # Telegram EOD digest (only when there are planned orders or regime change)
    if planned_buys or pending_sells:
        lines = [
            f"📊 Quant Radar Invest AI ({as_of})",
            f"Regime: {'🟢 BULL' if q['regime_bull'] else '🔴 DEFENSIVE'} (Breadth {q['breadth_200_pct']}%) | Mode: {state['mode']}",
        ]
        for o in pending_sells:
            lines.append(f"🔴 QUEUED SELL {o['symbol']} · {o['reason']}")
        for o in planned_buys:
            lines.append(f"🟢 QUEUED BUY {o['symbol']} ~{o['est_qty']} qty @ ₹{o['signal_close']:.1f} (₹{o['target_rs']:,.0f}) · {o['reason']}")
        lines.append("Executes tomorrow 09:25 IST via Kite CNC (No-Chase >+3.5% gap guard).")
        send_telegram("\n".join(lines))

    return snapshot


# ---------------------------------------------------------------------------
# Phase 2: 09:25 IST Kite CNC Auto-Executor (Whitelisted IP 10.0.0.13)
# ---------------------------------------------------------------------------
def _kite_token_valid_today() -> bool:
    if not KITE_SESSION_PATH.exists():
        return False
    try:
        s = json.loads(KITE_SESSION_PATH.read_text(encoding="utf-8"))
        return s.get("date") == now_ist().date().isoformat() and bool(s.get("access_token"))
    except Exception:
        return False


def get_kite_client() -> KiteCNCClient | None:
    api_key = os.environ.get("KITE_API_KEY", "").strip()
    if not api_key or not _kite_token_valid_today():
        return None
    s = json.loads(KITE_SESSION_PATH.read_text(encoding="utf-8"))
    return KiteCNCClient(api_key=api_key, access_token=s["access_token"], source_ip=KITE_SOURCE_IP)


def _margin_allows(live_bal: float | None, cost_rs: float, reserve_rs: float) -> bool:
    """True when Kite live balance covers cost_rs AND keeps at least reserve_rs untouched for intraday F&O."""
    if live_bal is None:
        return True
    return (live_bal - cost_rs) >= max(0.0, reserve_rs)


def _compute_portfolio_summary(state: dict[str, Any], kite: KiteCNCClient | None = None) -> dict[str, Any]:
    tr = state["treasury"]
    mf = tr["mf"]
    invested_rs = sum(p["qty"] * p.get("last_close", p["entry_px"]) for p in state["open_positions"].values())
    reserved_rs = round(float(state.get("reserved_cash_rs", 0.0)), 0)
    liq_val_rs = round(tr["liquid_etf"]["qty"] * (tr["liquid_etf"].get("last_px") or tr["liquid_etf"].get("avg_px") or 0.0), 0)
    gold_val_rs = round(tr["gold_etf"]["qty"] * (tr["gold_etf"].get("last_px") or tr["gold_etf"].get("avg_px") or 0.0), 0)
    mf_inv_rs = round(float(mf.get("invested_rs", 0.0)), 0)
    mf_cur_rs = 0.0
    for f in mf.get("funds", []):
        u = float(f.get("units") or 0.0)
        nav = float(f.get("last_nav") or 0.0)
        mf_cur_rs += (u * nav) if (u > 0 and nav > 0) else float(f.get("invested_rs") or 0.0)
    mf_cur_rs = round(mf_cur_rs, 0)
    mf_pnl_rs = round(mf_cur_rs - mf_inv_rs, 0)
    mf_budget_rs = round(float(mf.get("budget_rs", MF_BUDGET_DEFAULT_RS)), 0)
    eq_total_rs = round(state["cash_rs"] + reserved_rs + invested_rs + liq_val_rs + gold_val_rs, 0)
    running_pnl = sum(p.get("running_pnl_rs", 0) for p in state["open_positions"].values())
    realized_pnl = sum(t.get("pnl_rs", 0) for t in state["closed_trades"])
    live_bal = kite.get_equity_live_balance() if kite is not None else None
    return {
        "capital_rs": state["capital_rs"],
        "cash_rs": round(state["cash_rs"], 0),
        "reserved_cash_rs": reserved_rs,
        "intraday_reserve_rs": round(float(state.get("intraday_reserve_rs", 0.0)), 0),
        "kite_live_balance_rs": round(live_bal, 0) if live_bal is not None else None,
        "invested_rs": round(invested_rs, 0),
        "liquid_etf_rs": liq_val_rs,
        "gold_etf_rs": gold_val_rs,
        "equity_total_value_rs": eq_total_rs,
        "mf_invested_rs": mf_inv_rs,
        "mf_current_value_rs": mf_cur_rs,
        "mf_pnl_rs": mf_pnl_rs,
        "mf_budget_rs": mf_budget_rs,
        "mf_target_rs": mf_budget_rs,
        "mf_auto_enabled": bool(mf.get("auto_enabled", True)),
        "total_value_rs": eq_total_rs,  # strictly Equity Pool total (matches Start Equity Capital ₹2L)
        "combined_wealth_rs": round(eq_total_rs + mf_cur_rs, 0),
        "running_pnl_rs": round(running_pnl, 0),
        "realized_pnl_rs": round(realized_pnl, 0),
        "open_count": len(state["open_positions"]),
        "submitted_count": len(state.get("submitted_orders", [])),
        "max_positions": MAX_POSITIONS,
        "treasury_enabled": bool(state.get("treasury_enabled", True)),
        "last_sync_ist": state.get("last_sync_ist"),
        "ai_enabled": bool(os.environ.get("GEMINI_API_KEY")),
        "kite_token_ready": _kite_token_valid_today(),
        "kite_login_url": f"https://kite.zerodha.com/connect/login?v=3&api_key={os.environ.get('KITE_API_KEY', '').strip()}" if os.environ.get("KITE_API_KEY", "").strip() else None,
    }


def _yahoo_chart_meta(ticker: str) -> dict[str, Any] | None:
    try:
        u = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(ticker)}?interval=5m&range=1d"
        req = urllib.request.Request(u, headers=WEB_HDR)
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))["chart"]["result"][0]["meta"]
    except Exception:
        return None


def is_nse_holiday_today() -> bool:
    """Detect weekday NSE exchange holidays (e.g. Christmas Dec 25, Diwali) during market hours (>=09:17 IST)."""
    now = now_ist()
    if now.weekday() >= 5:
        return True
    if now.time() < dt.time(9, 17):
        return False
    today_d = now.date()
    stale_votes = 0
    checked = 0
    for tk in ("^NSEI", "NIFTYBEES.NS"):
        meta = _yahoo_chart_meta(tk)
        ts = int((meta or {}).get("regularMarketTime") or 0)
        if ts > 0:
            checked += 1
            mkt_d = dt.datetime.fromtimestamp(ts, IST).date()
            if mkt_d == today_d:
                return False
            if mkt_d < today_d:
                stale_votes += 1
    return checked > 0 and stale_votes == checked


def _reconcile_submitted_orders(state: dict[str, Any], kite: KiteCNCClient | None, force_expire_eod: bool = False) -> list[str]:
    """Reconcile in-flight Kite CNC LIMIT orders against real broker fills, partial fills, rejections & 15:30 expiry."""
    sub = state.get("submitted_orders", [])
    if not sub or kite is None:
        return []
    try:
        orders_by_id = {str(r.get("order_id")): r for r in kite.get_orders()}
    except Exception as e:
        print(f"Order sync warn: {e}", file=sys.stderr)
        return []

    logs: list[str] = []
    still_open: list[dict[str, Any]] = []
    tr = state["treasury"]

    for item in sub:
        oid = str(item.get("order_id", ""))
        row = orders_by_id.get(oid)
        if not row and not force_expire_eod:
            still_open.append(item)
            continue

        status = str((row or {}).get("status", "CANCELLED" if force_expire_eod else "OPEN")).upper()
        filled_qty = int((row or {}).get("filled_quantity") or 0)
        avg_px = float((row or {}).get("average_price") or item.get("limit_px") or 0.0)
        prev_qty = int(item.get("accounted_qty", 0))
        new_qty = max(0, filled_qty - prev_qty)
        kind = str(item.get("kind", ""))
        sym = str(item.get("symbol", ""))

        if new_qty > 0 and avg_px > 0:
            if kind == "STOCK_BUY":
                pos = state["open_positions"].get(sym)
                if pos:
                    old_q = int(pos["qty"])
                    tot_q = old_q + new_qty
                    pos["entry_px"] = round(((old_q * float(pos["entry_px"])) + (new_qty * avg_px)) / tot_q, 2)
                    pos["qty"] = tot_q
                    pos["last_close"] = avg_px
                    pos["peak_close"] = max(float(pos.get("peak_close", avg_px)), avg_px)
                    pos["trail_stop_px"] = round(pos["peak_close"] * (1.0 - TRAIL_STOP_PCT / 100.0), 2)
                else:
                    state["open_positions"][sym] = {
                        "symbol": sym,
                        "qty": new_qty,
                        "entry_px": round(avg_px, 2),
                        "last_close": round(avg_px, 2),
                        "peak_close": round(avg_px, 2),
                        "entry_date": item.get("date") or now_ist().date().isoformat(),
                        "sleeve": item.get("sleeve", "CORE"),
                        "sector": item.get("sector", "General"),
                        "grade": item.get("grade", "A"),
                        "order_id": oid,
                        "running_pct": 0.0,
                        "running_pnl_rs": 0.0,
                        "days_held": 0,
                        "trail_stop_px": round(avg_px * (1.0 - TRAIL_STOP_PCT / 100.0), 2),
                    }
                logs.append(f"🟢 FILLED BUY {sym}: +{new_qty} qty @ ₹{avg_px:.2f} [{oid}]")
            elif kind == "STOCK_SELL":
                pos = state["open_positions"].get(sym)
                entry_px = float((pos or {}).get("entry_px") or item.get("entry_px") or avg_px)
                entry_d = str((pos or {}).get("entry_date") or item.get("entry_date") or now_ist().date().isoformat())
                proceeds = round(new_qty * avg_px, 2)
                pnl = round((avg_px - entry_px) * new_qty, 0)
                state["cash_rs"] = round(float(state["cash_rs"]) + proceeds, 2)
                state["closed_trades"].append({
                    "symbol": sym,
                    "entry_date": entry_d,
                    "exit_date": now_ist().date().isoformat(),
                    "qty": new_qty,
                    "entry_px": entry_px,
                    "exit_px": round(avg_px, 2),
                    "pnl_rs": pnl,
                    "pnl_pct": round((avg_px / max(0.01, entry_px) - 1.0) * 100.0, 2),
                    "reason": item.get("reason", "Exit"),
                    "order_id": oid,
                })
                if pos:
                    rem_q = int(pos["qty"]) - new_qty
                    if rem_q <= 0:
                        del state["open_positions"][sym]
                    else:
                        pos["qty"] = rem_q
                logs.append(f"🔴 FILLED SELL {sym}: {new_qty} qty @ ₹{avg_px:.2f} (P&L ₹{pnl:+,.0f}) [{oid}]")
            elif kind == "ETF_BUY":
                bucket = tr["liquid_etf"] if sym == LIQUID_ETF else tr["gold_etf"]
                old_q = int(bucket.get("qty", 0))
                old_avg = float(bucket.get("avg_px", 0.0))
                tot_q = old_q + new_qty
                bucket["avg_px"] = round(((old_q * old_avg) + (new_qty * avg_px)) / tot_q, 2)
                bucket["qty"] = tot_q
                bucket["last_px"] = round(avg_px, 2)
                logs.append(f"💧 FILLED ETF BUY {sym}: +{new_qty} qty @ ₹{avg_px:.2f} [{oid}]")
            elif kind == "ETF_SELL":
                bucket = tr["liquid_etf"] if sym == LIQUID_ETF else tr["gold_etf"]
                proceeds = round(new_qty * avg_px, 2)
                bucket["qty"] = max(0, int(bucket.get("qty", 0)) - new_qty)
                bucket["last_px"] = round(avg_px, 2)
                state["cash_rs"] = round(float(state["cash_rs"]) + proceeds, 2)
                logs.append(f"💼 FILLED ETF SELL {sym}: {new_qty} qty @ ₹{avg_px:.2f} (+₹{proceeds:,.0f} cash) [{oid}]")

            item["accounted_qty"] = filled_qty
            item["accounted_rs"] = round(filled_qty * avg_px, 2)

        is_terminal = status in ("COMPLETE", "CANCELLED", "REJECTED") or force_expire_eod
        if is_terminal:
            if kind in ("STOCK_BUY", "ETF_BUY"):
                res_rs = float(item.get("reserved_rs", 0.0))
                spent_rs = float(item.get("accounted_rs", 0.0))
                refund_rs = round(max(0.0, res_rs - spent_rs), 2)
                if refund_rs > 0:
                    state["cash_rs"] = round(float(state["cash_rs"]) + refund_rs, 2)
                state["reserved_cash_rs"] = round(max(0.0, float(state.get("reserved_cash_rs", 0.0)) - res_rs), 2)
            elif kind == "STOCK_SELL":
                pos = state["open_positions"].get(sym)
                if pos and pos.get("pending_sell_oid") == oid:
                    pos.pop("pending_sell_oid", None)
            if status in ("REJECTED", "CANCELLED") and filled_qty < int(item.get("req_qty", 0)):
                s_msg = str((row or {}).get("status_message") or status)[:90]
                logs.append(f"⚠️ Order {sym} ({kind}) {status} ({filled_qty}/{item.get('req_qty')} filled): {s_msg} [{oid}]")
            # Sync matching pending_order status badge
            for po in state.get("pending_orders", []):
                if po.get("order_id") == oid:
                    po["status"] = "EXECUTED" if filled_qty > 0 else f"{status}"
        else:
            still_open.append(item)

    state["submitted_orders"] = still_open
    return logs


def reconcile_mf_with_kite(state: dict[str, Any], kite: KiteCNCClient | None) -> list[str]:
    """Reconcile Zerodha Coin /mf/orders (reversing any rejected orders) and /mf/holdings (syncing allotted units & avg NAV)."""
    if kite is None:
        return []
    mf = state["treasury"]["mf"]
    _sync_mf_basket(mf)
    logs: list[str] = []
    today_iso = now_ist().date().isoformat()
    funds_by_isin = {str(f["isin"]): f for f in mf.get("funds", [])}

    # 1. Check /mf/orders for rejections/cancellations or completions
    mf_orders = {str(r.get("order_id")): r for r in kite.get_mf_orders() if r.get("order_id")}
    in_flight_isins: set[str] = set()
    for rec in mf.get("orders", []):
        oid = str(rec.get("order_id", ""))
        if not oid or oid.startswith("PAPER-"):
            continue
        cur_st = str(rec.get("status", "PLACED")).upper()
        if cur_st in ("REJECTED_REVERSED", "COMPLETE"):
            continue
        krow = mf_orders.get(oid)
        if not krow:
            if rec.get("date") == today_iso:
                in_flight_isins.add(str(rec.get("isin", "")))
            continue
        kst = str(krow.get("status", "")).upper()
        f = funds_by_isin.get(str(rec.get("isin", "")))
        if kst in ("REJECTED", "CANCELLED"):
            amt = float(rec.get("amount_rs", 0.0))
            est_u = float(rec.get("est_units", 0.0))
            if f:
                f["invested_rs"] = round(max(0.0, float(f.get("invested_rs", 0.0)) - amt), 2)
                f["units"] = round(max(0.0, float(f.get("units", 0.0)) - est_u), 4)
                f["avg_nav"] = round(f["invested_rs"] / f["units"], 2) if f["units"] > 0 else 0.0
            rec["status"] = "REJECTED_REVERSED"
            reason = str(krow.get("status_message") or kst)[:90]
            logs.append(f"⚠️ Coin MF order REJECTED/REVERSED: {rec.get('name')} ₹{amt:,.0f} ({reason}) [{oid}]")
        elif kst == "COMPLETE":
            rec["status"] = "COMPLETE"
        else:
            rec["status"] = kst or cur_st
            in_flight_isins.add(str(rec.get("isin", "")))

    # 2. Sync settled T+1 units & average NAV directly from Zerodha Coin /mf/holdings
    for h in kite.get_mf_holdings():
        isin = str(h.get("tradingsymbol") or "").strip()
        f = funds_by_isin.get(isin)
        if not f or isin in in_flight_isins:
            continue
        qty = float(h.get("quantity") or 0.0)
        avg_px = float(h.get("average_price") or 0.0)
        if qty > 0 and avg_px > 0:
            real_inv = round(qty * avg_px, 2)
            if abs(float(f.get("units", 0.0)) - qty) > 0.001 or abs(float(f.get("invested_rs", 0.0)) - real_inv) > 2.0:
                f["units"] = round(qty, 4)
                f["avg_nav"] = round(avg_px, 2)
                f["invested_rs"] = real_inv
                logs.append(f"🏦 Synced Coin MF holding {f['name']}: {qty:.3f} units @ avg ₹{avg_px:.2f} (₹{real_inv:,.0f})")

    mf["invested_rs"] = round(sum(float(x.get("invested_rs", 0.0)) for x in mf["funds"]), 2)
    return logs


def phase_exec() -> None:
    if is_nse_holiday_today():
        print("09:25 exec: weekend/holiday guard — NSE closed today, skipping.", flush=True)
        return
    state = load_state()
    poll_ords_commands(state)
    queued = [o for o in state.get("pending_orders", []) if o.get("status") == "QUEUED"]
    if not queued:
        atomic_write_json(STATE_PATH, state)
        print("09:25 exec: no queued CNC orders.", flush=True)
        return

    if state["mode"] == "PAUSED":
        atomic_write_json(STATE_PATH, state)
        print("09:25 exec: bot is PAUSED — skipping queued orders.", flush=True)
        return

    kite = get_kite_client() if state["mode"] == "AUTO" else None
    if state["mode"] == "AUTO" and kite is None:
        msg = f"⚠️ Invest AI: {len(queued)} CNC order(s) queued for 09:25 IST, but today's Kite access token is not set on VM2."
        print(msg, flush=True)
        send_telegram(msg)
        return

    # Reconcile any earlier 09:20 ETF sell before sizing 09:25 buys
    executed_msgs = _reconcile_submitted_orders(state, kite)

    syms = sorted({o["symbol"] for o in queued})
    ltps = kite.get_ltp(syms) if kite else {o["symbol"]: float(o["signal_close"]) for o in queued}
    reserve_rs = float(state.get("intraday_reserve_rs", 0.0))
    live_bal = kite.get_equity_live_balance() if (state["mode"] == "AUTO" and kite) else None
    placed_live = False

    # 1. Execute SELLs first
    for o in [x for x in queued if x["side"] == "SELL"]:
        sym = o["symbol"]
        pos = state["open_positions"].get(sym)
        if not pos or pos.get("pending_sell_oid"):
            o["status"] = "SKIPPED_NO_POS"
            continue
        ltp = ltps.get(sym)
        if not ltp or ltp <= 0:
            o["status"] = "SKIPPED_NO_LTP"
            continue
        limit_px = round(ltp * (1.0 - LIMIT_BUFFER_PCT / 100.0), 2)
        qty = int(pos["qty"])
        if state["mode"] == "AUTO" and kite:
            oid = kite.place_cnc_limit(sym, "SELL", qty, limit_px, tag="QR_INV_SELL")
            pos["pending_sell_oid"] = oid
            o["status"] = "SUBMITTED"
            o["order_id"] = oid
            state.setdefault("submitted_orders", []).append({
                "order_id": oid,
                "kind": "STOCK_SELL",
                "symbol": sym,
                "req_qty": qty,
                "limit_px": limit_px,
                "accounted_qty": 0,
                "accounted_rs": 0.0,
                "entry_px": pos["entry_px"],
                "entry_date": pos["entry_date"],
                "reason": o["reason"],
                "date": now_ist().date().isoformat(),
            })
            placed_live = True
        else:
            oid = f"PAPER-SELL-{int(time.time())}"
            proceeds = qty * ltp
            pnl = round((ltp - pos["entry_px"]) * qty, 0)
            state["cash_rs"] = round(state["cash_rs"] + proceeds, 2)
            state["closed_trades"].append({
                "symbol": sym,
                "entry_date": pos["entry_date"],
                "exit_date": now_ist().date().isoformat(),
                "qty": qty,
                "entry_px": pos["entry_px"],
                "exit_px": ltp,
                "pnl_rs": pnl,
                "pnl_pct": round((ltp / pos["entry_px"] - 1.0) * 100.0, 2),
                "reason": o["reason"],
                "order_id": oid,
            })
            del state["open_positions"][sym]
            o["status"] = "EXECUTED"
            o["order_id"] = oid
            executed_msgs.append(f"🔴 PAPER SOLD {sym} {qty} qty @ ₹{ltp:.1f} (P&L ₹{pnl:+,.0f}) [{oid}]")

    if placed_live and kite:
        time.sleep(2.5)
        executed_msgs.extend(_reconcile_submitted_orders(state, kite))
        live_bal = kite.get_equity_live_balance()
        placed_live = False

    # 2. Execute BUYs with strict No-Chase, Hard Cap & Intraday Reserve Floor guards
    in_flight_buys = {x["symbol"] for x in state.get("submitted_orders", []) if x.get("kind") == "STOCK_BUY"}
    buys_done = 0
    for o in [x for x in queued if x["side"] == "BUY"]:
        if buys_done >= MAX_NEW_BUYS_PER_DAY or (len(state["open_positions"]) + len(in_flight_buys)) >= MAX_POSITIONS:
            o["status"] = "SKIPPED_CAP"
            continue
        sym = o["symbol"]
        if sym in state["open_positions"] or sym in in_flight_buys:
            o["status"] = "SKIPPED_DUP"
            continue
        ltp = ltps.get(sym)
        sig_c = float(o["signal_close"])
        if not ltp or ltp <= 0:
            o["status"] = "SKIPPED_NO_LTP"
            continue
        gap_pct = (ltp / sig_c - 1.0) * 100.0
        if gap_pct > NO_CHASE_GAP_PCT:
            o["status"] = f"SKIPPED_GAP_{gap_pct:.1f}%"
            executed_msgs.append(f"⏭ SKIPPED BUY {sym}: gapped +{gap_pct:.1f}% (>+{NO_CHASE_GAP_PCT}% no-chase guard)")
            continue
        limit_px = round(round((ltp * (1.0 + LIMIT_BUFFER_PCT / 100.0)) / 0.05) * 0.05, 2)
        alloc = min(float(o["target_rs"]), MAX_ORDER_RS, float(state["cash_rs"]))
        qty = int(alloc // limit_px)
        est_reserve = round(qty * limit_px, 2)
        if qty < 1 or est_reserve > MAX_ORDER_RS:
            o["status"] = "SKIPPED_CASH"
            continue
        if state["mode"] == "AUTO" and kite and not _margin_allows(live_bal, est_reserve, reserve_rs):
            o["status"] = "SKIPPED_INTRADAY_RESERVE_GUARD"
            executed_msgs.append(
                f"🛡️ SKIPPED BUY {sym}: Kite live bal ₹{(live_bal or 0):,.0f} − ₹{est_reserve:,.0f} < Intraday Reserve ₹{reserve_rs:,.0f}"
            )
            continue

        if state["mode"] == "AUTO" and kite:
            oid = kite.place_cnc_limit(sym, "BUY", qty, limit_px, tag="QR_INV_BUY")
            state["cash_rs"] = round(float(state["cash_rs"]) - est_reserve, 2)
            state["reserved_cash_rs"] = round(float(state.get("reserved_cash_rs", 0.0)) + est_reserve, 2)
            state.setdefault("submitted_orders", []).append({
                "order_id": oid,
                "kind": "STOCK_BUY",
                "symbol": sym,
                "req_qty": qty,
                "limit_px": limit_px,
                "reserved_rs": est_reserve,
                "accounted_qty": 0,
                "accounted_rs": 0.0,
                "sleeve": o.get("sleeve", "CORE"),
                "sector": o.get("sector", "General"),
                "grade": o.get("grade", "A"),
                "date": now_ist().date().isoformat(),
            })
            o["status"] = "SUBMITTED"
            o["order_id"] = oid
            in_flight_buys.add(sym)
            if live_bal is not None:
                live_bal -= est_reserve
            placed_live = True
        else:
            oid = f"PAPER-BUY-{int(time.time())}"
            cost = round(qty * ltp, 2)
            state["cash_rs"] = round(float(state["cash_rs"]) - cost, 2)
            state["open_positions"][sym] = {
                "symbol": sym,
                "qty": qty,
                "entry_px": ltp,
                "last_close": ltp,
                "peak_close": ltp,
                "entry_date": now_ist().date().isoformat(),
                "sleeve": o.get("sleeve", "CORE"),
                "sector": o.get("sector", "General"),
                "grade": o.get("grade", "A"),
                "order_id": oid,
                "running_pct": 0.0,
                "running_pnl_rs": 0.0,
                "days_held": 0,
                "trail_stop_px": round(ltp * (1.0 - TRAIL_STOP_PCT / 100.0), 2),
            }
            o["status"] = "EXECUTED"
            o["order_id"] = oid
            executed_msgs.append(f"🟢 PAPER BOUGHT {sym} {qty} qty @ ₹{ltp:.1f} (₹{cost:,.0f}) [{oid}]")
        buys_done += 1

    if placed_live and kite:
        time.sleep(2.5)
        executed_msgs.extend(_reconcile_submitted_orders(state, kite))

    state["last_exec_date"] = now_ist().date().isoformat()
    atomic_write_json(STATE_PATH, state)
    _republish_snapshot_from_state(state, kite=kite)
    if executed_msgs:
        send_telegram(f"⚡ Invest AI 09:25 CNC Exec ({state['mode']}):\n" + "\n".join(executed_msgs))
        print("\n".join(executed_msgs), flush=True)


# ---------------------------------------------------------------------------
# Phase 3: 15:40 IST Post-Close Broker Fill, Coin MF & LTP Reconciliation
# ---------------------------------------------------------------------------
def phase_sync() -> None:
    """15:40 IST Mon-Fri: Reconcile all DAY CNC orders (partials/cancelled/rejected), Coin MF allotments, and MTM LTPs."""
    if is_nse_holiday_today():
        print("15:40 sync: weekend/holiday guard — NSE closed today, skipping.", flush=True)
        return
    state = load_state()
    poll_ords_commands(state)
    kite = get_kite_client()
    logs: list[str] = []

    if kite is not None:
        # At 15:40 IST NSE regular session is closed, so any remaining DAY orders are terminal
        logs.extend(_reconcile_submitted_orders(state, kite, force_expire_eod=True))
        logs.extend(reconcile_mf_with_kite(state, kite))

        # Refresh live closing LTPs on open CNC holdings & treasury ETFs
        hold_syms = sorted(state["open_positions"].keys())
        tr = state["treasury"]
        etf_syms = [s for s, b in [(LIQUID_ETF, tr["liquid_etf"]), (GOLD_ETF, tr["gold_etf"])] if int(b.get("qty", 0)) > 0]
        all_syms = sorted(set(hold_syms + etf_syms))
        if all_syms:
            ltps = kite.get_ltp(all_syms)
            for sym, pos in state["open_positions"].items():
                px = ltps.get(sym)
                if px and px > 0:
                    pos["last_close"] = round(px, 2)
                    pos["peak_close"] = max(float(pos.get("peak_close", px)), px)
                    pos["running_pct"] = round((px / pos["entry_px"] - 1.0) * 100.0, 2)
                    pos["running_pnl_rs"] = round((px - pos["entry_px"]) * pos["qty"], 0)
                    pos["trail_stop_px"] = round(pos["peak_close"] * (1.0 - TRAIL_STOP_PCT / 100.0), 2)
            if ltps.get(LIQUID_ETF):
                tr["liquid_etf"]["last_px"] = round(ltps[LIQUID_ETF], 2)
            if ltps.get(GOLD_ETF):
                tr["gold_etf"]["last_px"] = round(ltps[GOLD_ETF], 2)

    state["last_sync_ist"] = now_ist().strftime("%Y-%m-%d %H:%M IST")
    atomic_write_json(STATE_PATH, state)
    _republish_snapshot_from_state(state, kite=kite)
    if logs:
        msg = "🔄 Invest AI 15:40 Broker Sync:\n" + "\n".join(logs)
        print(msg, flush=True)
        send_telegram(msg)
    else:
        print("15:40 sync: state reconciled cleanly with Zerodha.", flush=True)


# ---------------------------------------------------------------------------
# Agent 7: Fund Manager & Treasury Agent (09:20 Pre-Exec & 09:35 Post-Exec)
# Strictly ring-fenced inside state["capital_rs"] — NEVER touches intraday funds
# ---------------------------------------------------------------------------
def phase_treasury_pre() -> None:
    """09:20 IST: Auto-liquidate LIQUIDCASE (80% instant Zerodha credit) if 09:25 stock BUYs need cash."""
    if is_nse_holiday_today():
        return
    state = load_state()
    poll_ords_commands(state)
    if state["mode"] == "PAUSED" or not state.get("treasury_enabled", True):
        atomic_write_json(STATE_PATH, state)
        return

    queued_buys = [o for o in state.get("pending_orders", []) if o.get("status") == "QUEUED" and o.get("side") == "BUY"]
    if not queued_buys:
        atomic_write_json(STATE_PATH, state)
        return

    needed_rs = sum(min(float(o.get("target_rs", 0)), MAX_ORDER_RS) for o in queued_buys[:MAX_NEW_BUYS_PER_DAY])
    shortfall = needed_rs - float(state.get("cash_rs", 0.0))
    if shortfall <= 500:
        return

    tr = state["treasury"]
    liq = tr["liquid_etf"]
    if liq["qty"] <= 0:
        return

    kite = get_kite_client() if state["mode"] == "AUTO" else None
    if state["mode"] == "AUTO" and kite is None:
        return

    ltps = kite.get_ltp([LIQUID_ETF]) if kite else {LIQUID_ETF: liq.get("last_px") or 100.0}
    px = ltps.get(LIQUID_ETF) or liq.get("last_px") or 0.0
    if px <= 0:
        return

    # Sell shortfall / 0.80 so Zerodha's 80% instant credit covers 09:25 stock buys
    sell_qty = min(int(liq["qty"]), int(math.ceil((shortfall / 0.80) / px)))
    if sell_qty < 1:
        return

    limit_px = round(round((px * 0.9985) / 0.05) * 0.05, 2)
    logs: list[str] = []
    if state["mode"] == "AUTO" and kite:
        oid = kite.place_cnc_limit(LIQUID_ETF, "SELL", sell_qty, limit_px, tag="QR_TR_LIQ_SELL")
        state.setdefault("submitted_orders", []).append({
            "order_id": oid,
            "kind": "ETF_SELL",
            "symbol": LIQUID_ETF,
            "req_qty": sell_qty,
            "limit_px": limit_px,
            "accounted_qty": 0,
            "accounted_rs": 0.0,
            "date": now_ist().date().isoformat(),
        })
        time.sleep(2.5)
        logs.extend(_reconcile_submitted_orders(state, kite))
    else:
        oid = f"PAPER-LIQ-SELL-{int(time.time())}"
        proceeds = round(sell_qty * px, 2)
        liq["qty"] = int(liq["qty"]) - sell_qty
        liq["last_px"] = px
        state["cash_rs"] = round(float(state["cash_rs"]) + proceeds, 2)
        logs.append(f"💼 PAPER Sold {sell_qty} {LIQUID_ETF} @ ₹{px:.2f} (₹{proceeds:,.0f}) [{oid}]")

    tr["last_sweep_ist"] = now_ist().strftime("%Y-%m-%d %H:%M IST")
    atomic_write_json(STATE_PATH, state)
    _republish_snapshot_from_state(state, kite=kite)
    msg = f"💼 Agent 7 (09:20 Pre-Exec {LIQUID_ETF}):\n" + ("\n".join(logs) if logs else f"Submitted SELL {sell_qty} {LIQUID_ETF} @ ₹{limit_px:.2f} [{oid}]")
    print(msg, flush=True)
    send_telegram(msg)


# ---------------------------------------------------------------------------
# Agent 7B: Dynamic Direct Mutual Fund Monitor (14:15 IST Mon-Fri)
# NO blind SIP — daily AMFI NAV + live 14:15 intraday dip-averaging & pacing
# ---------------------------------------------------------------------------
def fetch_yahoo_intraday_chg_pct(ticker: str) -> float | None:
    meta = _yahoo_chart_meta(ticker)
    if not meta:
        return None
    ts = int(meta.get("regularMarketTime") or 0)
    if ts > 0 and dt.datetime.fromtimestamp(ts, IST).date() != now_ist().date():
        # Holiday or pre-open stale quote — do not treat yesterday's move as today's live intraday dip
        return None
    px = float(meta.get("regularMarketPrice") or 0.0)
    prev = float(meta.get("chartPreviousClose") or meta.get("previousClose") or 0.0)
    if px > 0 and prev > 0:
        return round((px / prev - 1.0) * 100.0, 2)
    return None


def fetch_amfi_nav_series(amfi_code: int, limit: int = 265) -> list[tuple[str, float]]:
    """Return chronological [(YYYY-MM-DD, nav), ...] from api.mfapi.in (stdlib, <200 KB)."""
    raw = http_get_bytes(f"https://api.mfapi.in/mf/{int(amfi_code)}", timeout=12)
    if not raw:
        return []
    try:
        data = json.loads(raw.decode("utf-8", "ignore")).get("data", [])
    except Exception:
        return []
    out: list[tuple[str, float]] = []
    for row in data[:limit]:
        try:
            d_iso = dt.datetime.strptime(str(row["date"]), "%d-%m-%Y").date().isoformat()
            nav = float(row["nav"])
            if nav > 0:
                out.append((d_iso, nav))
        except Exception:
            continue
    out.reverse()  # chronological oldest -> newest
    return out


def _calc_rsi14(vals: list[float]) -> float:
    if len(vals) < 16:
        return 50.0
    gains, losses = [], []
    for i in range(len(vals) - 14, len(vals)):
        d = vals[i] - vals[i - 1]
        gains.append(max(0.0, d))
        losses.append(max(0.0, -d))
    avg_g = sum(gains) / 14.0
    avg_l = sum(losses) / 14.0
    if avg_l <= 1e-9:
        return 100.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def refresh_mf_scores(state: dict[str, Any], use_intraday: bool = False) -> dict[str, float]:
    """Fetch AMFI NAVs (+ optional 14:15 live intraday index move) and score each Direct MF (0-100)."""
    mf = state["treasury"]["mf"]
    _sync_mf_basket(mf)
    budget_rs = float(mf.get("budget_rs", MF_BUDGET_DEFAULT_RS))
    total_inv = float(mf.get("invested_rs", 0.0))
    rem_budget = max(0.0, budget_rs - total_inv)
    today = now_ist().date()

    bench_chgs: dict[str, float] = {}
    if use_intraday:
        for b in sorted({str(f.get("benchmark", "^NSEI")) for f in mf["funds"]}):
            chg = fetch_yahoo_intraday_chg_pct(b)
            if chg is not None:
                bench_chgs[b] = chg
        mf["intraday_benchmarks"] = bench_chgs

    last_any_d = mf.get("last_mf_date")
    days_since_any = (today - dt.date.fromisoformat(last_any_d)).days if last_any_d else 999

    for f in mf["funds"]:
        series = fetch_amfi_nav_series(int(f["amfi_code"]), limit=265)
        if len(series) < 55:
            f["action_label"] = "NAV_PENDING"
            f["rationale"] = "AMFI NAV feed temporarily unavailable"
            f["recommended_tranche_rs"] = 0.0
            continue

        navs = [x[1] for x in series]
        last_d, last_nav = series[-1]
        bench_chg = bench_chgs.get(str(f.get("benchmark", "^NSEI"))) if use_intraday else None
        if bench_chg is not None:
            ret1d = bench_chg
            eff_nav = last_nav * (1.0 + bench_chg / 100.0)
        else:
            ret1d = round((navs[-1] / navs[-2] - 1.0) * 100.0, 2) if navs[-2] > 0 else 0.0
            eff_nav = last_nav

        hi_252 = max(navs[-252:]) if len(navs) >= 252 else max(navs)
        sma50 = sum(navs[-50:]) / 50.0
        sma200 = sum(navs[-200:]) / 200.0 if len(navs) >= 200 else (sum(navs) / len(navs))
        rsi14 = _calc_rsi14(navs + ([eff_nav] if bench_chg is not None else []))

        dd_52w = round((eff_nav / hi_252 - 1.0) * 100.0, 2)
        vs_sma50 = round((eff_nav / sma50 - 1.0) * 100.0, 2)
        vs_sma200 = round((eff_nav / sma200 - 1.0) * 100.0, 2)

        avg_nav = float(f.get("avg_nav") or 0.0)
        vs_cost = round((eff_nav / avg_nav - 1.0) * 100.0, 2) if avg_nav > 0 else None

        score = 0
        reasons: list[str] = []
        # 1. Live intraday / 1-day dip (up to 30 pts)
        if ret1d <= -1.5:
            score += 30
            reasons.append(f"Sharp red day ({ret1d:+.1f}%)")
        elif ret1d <= -0.8:
            score += 22
            reasons.append(f"Red day ({ret1d:+.1f}%)")
        elif ret1d <= -0.3:
            score += 14
            reasons.append(f"Mild dip ({ret1d:+.1f}%)")
        elif ret1d < 0.0:
            score += 8

        # 2. Drawdown from 52W High NAV (up to 30 pts)
        if dd_52w <= -12.0:
            score += 30
            reasons.append(f"{dd_52w:.1f}% off 52W high")
        elif dd_52w <= -7.0:
            score += 22
            reasons.append(f"{dd_52w:.1f}% off 52W high")
        elif dd_52w <= -4.0:
            score += 14
            reasons.append(f"{dd_52w:.1f}% off 52W high")
        elif dd_52w <= -2.0:
            score += 7

        # 3. Mean-reversion vs 50-DMA & 200-DMA (up to 25 pts)
        if vs_sma200 <= 0.0:
            score += 15
            reasons.append("Below 200-DMA")
        if vs_sma50 <= -3.0:
            score += 10
            reasons.append(f"{vs_sma50:.1f}% vs 50-DMA")
        elif vs_sma50 <= -1.0:
            score += 6
        elif vs_sma50 <= 0.0:
            score += 3

        # 4. Oversold RSI(14) (up to 15 pts)
        if rsi14 <= 32.0:
            score += 15
            reasons.append(f"Oversold RSI {rsi14:.0f}")
        elif rsi14 <= 40.0:
            score += 10
        elif rsi14 <= 48.0:
            score += 5

        # 5. True Averaging Bonus below own Average Buy NAV (up to 15 pts)
        if vs_cost is not None:
            if vs_cost <= -5.0:
                score += 15
                reasons.append(f"Averaging {vs_cost:.1f}% below cost")
            elif vs_cost <= -2.0:
                score += 8
                reasons.append(f"Below avg cost ({vs_cost:.1f}%)")

        score = min(100, score)

        # Target room & cooldown pacing
        f_target = budget_rs * float(f["weight"])
        f_room = max(0.0, min(rem_budget, f_target - float(f.get("invested_rs", 0.0))))
        last_f_d = f.get("last_buy_date")
        days_since_f = (today - dt.date.fromisoformat(last_f_d)).days if last_f_d else 999

        overbought = (ret1d > 0.5 and dd_52w > -1.0 and rsi14 > 65.0)
        tranche = 0.0
        action = "WAIT_FOR_DIP"

        if f_room < float(f.get("min_rs", 500.0)):
            action = "TARGET_FULL"
            reasons = ["Target allocation reached"]
        elif overbought:
            action = "HOLD_OVERBOUGHT"
            reasons = [f"Overbought (RSI {rsi14:.0f}, {dd_52w:.1f}% off 52W)"]
        elif score >= 80:
            if days_since_f >= 4:
                tranche, action = 30000.0, "CRASH_BUY"
            else:
                action = "COOLDOWN"
                reasons.append(f"Bought {days_since_f}d ago")
        elif score >= 60:
            if days_since_f >= 7:
                tranche, action = 20000.0, "DIP_BUY"
            else:
                action = "COOLDOWN"
                reasons.append(f"Bought {days_since_f}d ago")
        elif score >= 40:
            if days_since_f >= 10:
                tranche, action = 12000.0, "MILD_PULLBACK"
            else:
                action = "COOLDOWN"
                reasons.append(f"Bought {days_since_f}d ago")
        elif days_since_any >= 25 and (ret1d <= 0.0 or dd_52w <= -1.5):
            tranche, action = 10000.0, "PACE_DEPLOY"
            reasons.append(f"Stale-cash pace ({days_since_any}d since last buy)")
        else:
            if not reasons:
                reasons.append(f"Near highs ({dd_52w:.1f}% off 52W, {vs_sma50:+.1f}% vs 50-DMA)")

        if tranche > 0:
            tranche = min(tranche, f_room)
            tranche = math.floor(tranche / 500.0) * 500.0
            if tranche < float(f.get("min_rs", 500.0)):
                tranche = 0.0
                action = "WAIT_FOR_DIP"

        f["last_nav"] = round(last_nav, 2)
        f["last_nav_date"] = last_d
        f["dd_52w_pct"] = dd_52w
        f["vs_sma50_pct"] = vs_sma50
        f["vs_sma200_pct"] = vs_sma200
        f["rsi14"] = rsi14
        f["vs_cost_pct"] = vs_cost
        f["opportunity_score"] = score
        f["recommended_tranche_rs"] = tranche
        f["action_label"] = action
        f["rationale"] = " · ".join(reasons[:3])

    mf["last_monitor_ist"] = now_ist().strftime("%Y-%m-%d %H:%M IST")
    return bench_chgs


def _republish_snapshot_from_state(state: dict[str, Any], kite: KiteCNCClient | None = None) -> bool:
    snap_p = DATA_DIR / "latest_snapshot.json"
    if not snap_p.exists():
        return False
    try:
        snap = json.loads(snap_p.read_text(encoding="utf-8"))
        kite_opt = kite if kite is not None else get_kite_client()
        snap["updated_ist"] = now_ist().strftime("%Y-%m-%d %H:%M IST")
        snap["mode"] = state["mode"]
        snap["treasury"] = state["treasury"]
        snap["open_positions"] = list(state["open_positions"].values())
        snap["submitted_orders"] = state.get("submitted_orders", [])
        snap["pending_orders"] = state.get("pending_orders", [])
        snap["closed_trades"] = state.get("closed_trades", [])[-30:]
        snap["portfolio"] = _compute_portfolio_summary(state, kite=kite_opt)
        atomic_write_json(snap_p, snap)
        return publish_ords_snapshot(snap)
    except Exception as e:
        print(f"Republish snapshot warn: {e}", file=sys.stderr)
        return False


def phase_mf_monitor() -> None:
    """14:15 IST Mon-Fri: Daily Dynamic Direct MF Monitor & Zerodha Coin Executor (15 min before 14:30 same-day NAV cutoff)."""
    if is_nse_holiday_today():
        print("14:15 mf_monitor: weekend/holiday guard — NSE closed today, skipping.", flush=True)
        return
    state = load_state()
    poll_ords_commands(state)
    kite = get_kite_client() if state["mode"] == "AUTO" else None
    if kite is not None:
        reconcile_mf_with_kite(state, kite)

    bench_chgs = refresh_mf_scores(state, use_intraday=True)
    mf = state["treasury"]["mf"]
    today_iso = now_ist().date().isoformat()

    if state["mode"] == "PAUSED" or not bool(mf.get("auto_enabled", True)):
        atomic_write_json(STATE_PATH, state)
        _republish_snapshot_from_state(state, kite=kite)
        print(f"14:15 mf_monitor: scores refreshed (paused={state['mode']=='PAUSED'}, mf_auto={mf.get('auto_enabled')}); no order placed.", flush=True)
        return

    if state["mode"] == "AUTO" and kite is None:
        atomic_write_json(STATE_PATH, state)
        _republish_snapshot_from_state(state)
        print("14:15 mf_monitor: scores refreshed, Kite token not set today — skipping execution.", flush=True)
        return

    budget_rs = float(mf.get("budget_rs", MF_BUDGET_DEFAULT_RS))
    reserve_rs = float(state.get("intraday_reserve_rs", 0.0))
    # Rank qualifying funds by highest Opportunity Score, tie-breaking by largest rupee shortfall
    qual = [f for f in mf["funds"] if float(f.get("recommended_tranche_rs", 0.0)) >= float(f.get("min_rs", 500.0))]
    qual.sort(
        key=lambda f: (
            int(f.get("opportunity_score", 0)),
            (budget_rs * float(f["weight"])) - float(f.get("invested_rs", 0.0)),
        ),
        reverse=True,
    )

    if not qual:
        atomic_write_json(STATE_PATH, state)
        _republish_snapshot_from_state(state, kite=kite)
        top_s = max((int(f.get("opportunity_score", 0)) for f in mf["funds"]), default=0)
        print(f"14:15 mf_monitor: holding fire (max opportunity score {top_s}/100, benchmarks={bench_chgs}).", flush=True)
        return

    # Pacing cap: max 1 fund/day normally, or up to 2 funds on a genuine washout (score >= 80)
    max_orders_today = 2 if int(qual[0].get("opportunity_score", 0)) >= 80 else 1
    live_bal = kite.get_equity_live_balance() if (state["mode"] == "AUTO" and kite) else None

    exec_lines = []
    for f in qual[:max_orders_today]:
        rem_budget = max(0.0, budget_rs - float(mf.get("invested_rs", 0.0)))
        tranche = min(float(f["recommended_tranche_rs"]), rem_budget)
        tranche = math.floor(tranche / 500.0) * 500.0
        if tranche < float(f.get("min_rs", 500.0)):
            continue
        if not _margin_allows(live_bal, tranche, reserve_rs):
            exec_lines.append(
                f"🛡️ Skipped {f['name']} ₹{tranche:,.0f}: Kite live bal ₹{(live_bal or 0):,.0f} − ₹{tranche:,.0f} < Intraday Reserve ₹{reserve_rs:,.0f}"
            )
            continue

        oid = kite.place_mf_buy(f["isin"], tranche, tag="QR_MF_DYN") if (state["mode"] == "AUTO" and kite) else f"PAPER-MF-{int(time.time())}"
        order_status = "PLACED" if (state["mode"] == "AUTO" and kite) else "PAPER_COMPLETE"
        if state["mode"] == "AUTO" and kite:
            time.sleep(2.0)
            mfo = {str(r.get("order_id")): r for r in kite.get_mf_orders() if r.get("order_id")}
            krow = mfo.get(oid)
            if krow:
                kst = str(krow.get("status", "")).upper()
                if kst in ("REJECTED", "CANCELLED"):
                    reason = str(krow.get("status_message") or kst)[:90]
                    exec_lines.append(f"⚠️ Coin MF order rejected by Zerodha: {f['name']} ₹{tranche:,.0f} ({reason}) [{oid}]")
                    continue
                order_status = kst or "PLACED"

        nav_est = float(f.get("last_nav") or 10.0)
        est_units = round(tranche / max(0.01, nav_est), 4)
        old_inv = float(f.get("invested_rs", 0.0))
        old_units = float(f.get("units", 0.0))
        new_inv = round(old_inv + tranche, 2)
        new_units = round(old_units + est_units, 4)
        f["invested_rs"] = new_inv
        f["units"] = new_units
        f["avg_nav"] = round(new_inv / max(0.0001, new_units), 2)
        f["last_buy_date"] = today_iso
        f["action_label"] = "EXECUTED_TODAY"
        mf["invested_rs"] = round(sum(float(x.get("invested_rs", 0.0)) for x in mf["funds"]), 2)
        mf["last_mf_date"] = today_iso
        mf.setdefault("orders", []).append({
            "date": today_iso,
            "isin": f["isin"],
            "name": f["name"],
            "amount_rs": tranche,
            "est_units": est_units,
            "score": int(f.get("opportunity_score", 0)),
            "trigger": f.get("rationale", ""),
            "status": order_status,
            "order_id": oid,
        })
        mf["orders"] = mf["orders"][-60:]
        if live_bal is not None:
            live_bal -= tranche
        exec_lines.append(
            f"🏦 {f['name']} ₹{tranche:,.0f} ({order_status}) · Score {f['opportunity_score']}/100 ({f['rationale']}) "
            f"[Total MF ₹{mf['invested_rs']:,.0f} / ₹{budget_rs:,.0f}] [{oid}]"
        )

    atomic_write_json(STATE_PATH, state)
    _republish_snapshot_from_state(state, kite=kite)
    if exec_lines:
        msg = f"🎯 Agent 7 Dynamic MF Entry (14:15 IST · Same-Day NAV · {state['mode']}):\n" + "\n".join(exec_lines)
        print(msg, flush=True)
        send_telegram(msg)
    else:
        print("14:15 mf_monitor: no orders executed after margin checks.", flush=True)


def phase_treasury_post() -> None:
    """09:35 IST: Sweep idle Active Equity cash into LIQUIDCASE / GOLDBEES (Direct MFs run separately at 14:15 IST)."""
    if is_nse_holiday_today():
        return
    state = load_state()
    poll_ords_commands(state)
    if state["mode"] == "PAUSED" or not state.get("treasury_enabled", True):
        atomic_write_json(STATE_PATH, state)
        print("09:35 treasury: paused or treasury disabled.", flush=True)
        return

    kite = get_kite_client() if state["mode"] == "AUTO" else None
    if state["mode"] == "AUTO" and kite is None:
        print("09:35 treasury: Kite token not set today — skipping.", flush=True)
        return

    # Reconcile any 09:25 stock orders first so free cash is accurate
    actions = _reconcile_submitted_orders(state, kite)

    # Check regime from latest snapshot
    regime_bull = True
    snap_p = DATA_DIR / "latest_snapshot.json"
    if snap_p.exists():
        try:
            regime_bull = bool(json.loads(snap_p.read_text(encoding="utf-8")).get("regime", {}).get("bull", True))
        except Exception:
            pass

    tr = state["treasury"]
    liq = tr["liquid_etf"]
    gold = tr["gold_etf"]
    reserve_rs = float(state.get("intraday_reserve_rs", 0.0))
    live_bal = kite.get_equity_live_balance() if (state["mode"] == "AUTO" and kite) else None
    placed_live = False

    # Idle Active Equity Cash Sweep into LIQUIDCASE (Bull: 100% Liquid | Bear: 70% Liquid + 30% GOLDBEES)
    excess = float(state["cash_rs"]) - CASH_BUFFER_RS
    if excess >= 5000.0:
        etf_syms = [LIQUID_ETF] if regime_bull else [LIQUID_ETF, GOLD_ETF]
        ltps = kite.get_ltp(etf_syms) if kite else {LIQUID_ETF: 100.0, GOLD_ETF: 80.0}
        allocs = [(LIQUID_ETF, liq, excess)] if regime_bull else [(LIQUID_ETF, liq, excess * 0.70), (GOLD_ETF, gold, excess * 0.30)]
        for sym, bucket, amt in allocs:
            px = ltps.get(sym)
            if not px or px <= 0:
                continue
            limit_px = round(round((px * 1.0015) / 0.05) * 0.05, 2)
            qty = int(amt // limit_px)
            est_reserve = round(qty * limit_px, 2)
            if qty < 1 or est_reserve < 2000.0:
                continue
            if not _margin_allows(live_bal, est_reserve, reserve_rs):
                actions.append(
                    f"🛡️ Skipped {sym} sweep (Kite live bal ₹{(live_bal or 0):,.0f} − ₹{est_reserve:,.0f} < Intraday Reserve ₹{reserve_rs:,.0f})"
                )
                continue
            if state["mode"] == "AUTO" and kite:
                oid = kite.place_cnc_limit(sym, "BUY", qty, limit_px, tag="QR_TR_SWEEP")
                state["cash_rs"] = round(float(state["cash_rs"]) - est_reserve, 2)
                state["reserved_cash_rs"] = round(float(state.get("reserved_cash_rs", 0.0)) + est_reserve, 2)
                state.setdefault("submitted_orders", []).append({
                    "order_id": oid,
                    "kind": "ETF_BUY",
                    "symbol": sym,
                    "req_qty": qty,
                    "limit_px": limit_px,
                    "reserved_rs": est_reserve,
                    "accounted_qty": 0,
                    "accounted_rs": 0.0,
                    "date": now_ist().date().isoformat(),
                })
                if live_bal is not None:
                    live_bal -= est_reserve
                placed_live = True
            else:
                oid = f"PAPER-ETF-{int(time.time())}"
                cost = round(qty * px, 2)
                old_qty = int(bucket.get("qty", 0))
                old_avg = float(bucket.get("avg_px", 0.0))
                new_qty = old_qty + qty
                bucket["avg_px"] = round(((old_qty * old_avg) + cost) / new_qty, 2)
                bucket["qty"] = new_qty
                bucket["last_px"] = px
                state["cash_rs"] = round(float(state["cash_rs"]) - cost, 2)
                actions.append(f"💧 PAPER Swept {qty} {sym} @ ₹{px:.2f} (₹{cost:,.0f}) [{oid}]")

    if placed_live and kite:
        time.sleep(2.5)
        actions.extend(_reconcile_submitted_orders(state, kite))

    if actions:
        tr["last_sweep_ist"] = now_ist().strftime("%Y-%m-%d %H:%M IST")
        atomic_write_json(STATE_PATH, state)
        _republish_snapshot_from_state(state, kite=kite)
        msg = f"💼 Agent 7 (Fund Manager · 09:35 Sweep · {'BULL' if regime_bull else 'BEAR'}):\n" + "\n".join(actions) + f"\nRemaining Free Cash: ₹{state['cash_rs']:,.0f}"
        print(msg, flush=True)
        send_telegram(msg)
    else:
        atomic_write_json(STATE_PATH, state)
        print(f"09:35 treasury: no sweep needed (free cash ₹{state['cash_rs']:,.0f}).", flush=True)


def main() -> None:
    load_env_file(ENV_PATH)
    parser = argparse.ArgumentParser(description="Quant Radar NSE Investment Committee & Kite CNC Auto-Executor")
    parser.add_argument("--phase", choices=["eod", "exec", "sync", "treasury_pre", "treasury_post", "mf_monitor", "token", "status"], required=True)
    parser.add_argument("--skip-download", action="store_true", help="Skip NSE download and scan existing DB")
    args = parser.parse_args()

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with StateLock():
        conn = sqlite3.connect(str(DB_PATH))
        init_db(conn)
        try:
            if args.phase == "eod":
                phase_eod(conn, skip_download=args.skip_download)
            elif args.phase == "exec":
                phase_exec()
            elif args.phase == "sync":
                phase_sync()
            elif args.phase == "treasury_pre":
                phase_treasury_pre()
            elif args.phase == "treasury_post":
                phase_treasury_post()
            elif args.phase == "mf_monitor":
                phase_mf_monitor()
            elif args.phase == "token":
                st = load_state()
                applied = poll_ords_commands(st)
                if applied:
                    atomic_write_json(STATE_PATH, st)
                    _republish_snapshot_from_state(st)
                    print("Applied commands:", applied, flush=True)
            elif args.phase == "status":
                st = load_state()
                mf = st["treasury"]["mf"]
                print(json.dumps({
                    "mode": st["mode"],
                    "capital_rs": st["capital_rs"],
                    "cash_rs": st["cash_rs"],
                    "reserved_cash_rs": st.get("reserved_cash_rs", 0.0),
                    "intraday_reserve_rs": st.get("intraday_reserve_rs", 0.0),
                    "mf_budget_rs": mf.get("budget_rs", MF_BUDGET_DEFAULT_RS),
                    "mf_invested_rs": mf.get("invested_rs", 0.0),
                    "mf_auto_enabled": mf.get("auto_enabled", True),
                    "open_positions": len(st["open_positions"]),
                    "submitted_orders": len(st.get("submitted_orders", [])),
                    "pending_orders": len(st["pending_orders"]),
                    "last_sync_ist": st.get("last_sync_ist"),
                    "kite_token_ready": _kite_token_valid_today(),
                    "ai_enabled": bool(os.environ.get("GEMINI_API_KEY")),
                }, indent=2))
        finally:
            conn.close()


if __name__ == "__main__":
    main()
