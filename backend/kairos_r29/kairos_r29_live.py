"""Kairos R29 (kairos_r29 + r29_control) — 1-Auto-Trade/Day + Manual-Trade
RVOL x R.Fac Elite Runner (PRIME Rs 10Cr+) Paper ATM Options Engine for VM2 Ocelot.

Runs fail-open inside VM2 ocelot.py at every completed 5-minute cut (09:35-15:15 IST) plus
lightweight 15-second control & real-money safety polling during market hours (09:15-15:30 IST):
  - Zero extra processes, zero extra broker sockets, ~0 extra RAM on 1 GB VM2 (pure Python stdlib).
  - Publishes isolated ORDS ledger feed:
      source="kairos_r29"  (cap="KAIROS_R29") -> Paper ATM Options Ledger (HEALTH/ENTRY/MTM/EXIT/SKIP)
  - Consumes authenticated ORDS control commands:
      source="r29_control" (cap="R29_CONTROL"):
        * MANUAL_TRADE (symbol, side, real_sim params): opens manual paper ATM option managed by Kairos R29
        * TAKE_PROFIT  (signal_id?): exits open position(s) at live Bid (MANUAL_TAKE_PROFIT)
        * CLOSE_ALL    ():           exits all open positions at live Bid (MANUAL_CLOSE_ALL)
        * KILL_BOT     ():           halts all new entries (durable across restart) & closes open positions
        * RESUME_BOT   ():           re-arms bot after KILL_BOT

Auto-Entry Policy (6-month walk-forward validated PRIME Rs 10Cr+, Max 1/Day FCFS):
  - Window: 09:35..12:35 IST cuts (completed 5m bars 09:30..12:30 IST)
  - Strictly `prime_10cr == True` from rvol_surge_live:
      Dynamic P>=97 RVOL Surge (Surge>=2.0x, Body>=0.80, BarRet>=0.30%, DistExt<=0.25%),
      R.Fac>=1.0, 0-OB Clear Sky, PDH/PDL Broken, Anti-Top Run3<=0.80%,
      5m Cash Turnover >= Rs 10 Cr, Sector Mean R.Fac >= 0.40.
  - Real-Money Exit & 4 Live 15s Safeguards:
      * Target: +1.00% Spot (6m: 75.7% WR, PF 3.29, Blind OOS PF 3.87, MDD -1.7%)
      * 5m Spot Close SL: -0.75% | Live Intrabar Spot Hard SL: -1.00%
      * Simulated Exchange Disaster SL: -28% option premium (15s intrabar)
      * Hard Option Max-Loss Guard: -25% option bid (catches IV crush / theta bleed)
      * Live Option Profit-Lock: +25% peak bid -> -10% trail / +15% floor
      * Real-Money Liquidity: 1 Lot default, Spread <= 2.5%, Prime DTE >= 5, live Ask/Bid + NSE charges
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

try:
    from kairos_h29_live import fetch_live_option_chain
except ImportError:
    async def fetch_live_option_chain(
        client: Any,
        sym: str,
        eq_key: Optional[str],
        expiry: Optional[str],
        upstox_hdr: Optional[dict] = None,
    ) -> Tuple[List[dict], Optional[float]]:
        return [], None


IST = timezone(timedelta(hours=5, minutes=30))
SOURCE = "kairos_r29"
CAP = "KAIROS_R29"
CTRL_SOURCE = "r29_control"
ENGINE_VERSION = "kairos-r29-v1-paper"

ENTRY_START_IST = "09:35"
ENTRY_END_IST = "12:35"
EOD_SQUARE_OFF_IST = "15:15"

MIN_DTE = 5
MIN_OPTION_LTP = 2.0
BUDGET_INR = 30000.0
ONE_LOT_CAP_INR = 45000.0
MAX_SPREAD_PCT = 2.5
FALLBACK_SLIP = 0.009

# Proven R29 High-WR Lock (+1.00% spot target / -0.75% 5m close SL / -1.00% live hard SL)
SPOT_TARGET_PCT = 1.00
SPOT_CLOSE_SL_PCT = -0.75
SPOT_HARD_SL_PCT = -1.00

OPT_LOCK_ARM_PCT = 25.0
OPT_LOCK_GIVEBACK = 0.10
OPT_LOCK_FLOOR_PCT = 15.0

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

DEFAULT_DATA_DIR = Path(os.environ.get("KAIROS_R29_DATA_DIR", "/home/ubuntu/ocelot/kairos_r29_data"))
DEFAULT_RVOL_DIR = Path(os.environ.get("RVOL_SURGE_DATA_DIR", "/home/ubuntu/ocelot/rvol_surge_data"))


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))
    except (TypeError, ValueError):
        return default


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        json.dump(payload, fh, separators=(",", ":"), allow_nan=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _hm_sub_5(hm: str) -> str:
    m = int(hm[:2]) * 60 + int(hm[3:5]) - 5
    return f"{m // 60:02d}:{m % 60:02d}"


def evaluate_r29_intrabar_exit(
    position: dict,
    live_spot: Optional[float],
    opt_ltp: float,
    opt_bid: float,
    hm_now: str,
) -> Optional[str]:
    """15s real-money safety & target monitor for Kairos R29 open positions."""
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

        if position.get("profit_lock_active") and peak_pct >= OPT_LOCK_ARM_PCT:
            opt_floor = max(
                entry_fill * (1.0 + OPT_LOCK_FLOOR_PCT / 100.0),
                peak_bid * (1.0 - OPT_LOCK_GIVEBACK),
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
        if spot_ret <= SPOT_HARD_SL_PCT:
            return "LIVE_SPOT_HARD_SL"
        if spot_ret >= SPOT_TARGET_PCT:
            return "LIVE_SPOT_TARGET_1PCT"

    return "EOD_1515" if hm_now >= EOD_SQUARE_OFF_IST else None


def evaluate_r29_spot_exit(position: dict, candle: Optional[dict], cut: str) -> Optional[str]:
    """Apply Kairos R29 5m cash exit (+1.00% target / -0.75% close SL / -1.00% hard SL)."""
    entry_spot = float(position.get("entry_spot") or 0.0)
    if isinstance(candle, dict) and entry_spot > 0:
        bar_hm = str(candle.get("time") or "")[:5]
        if bar_hm >= str(position.get("entry_cut") or "09:30"):
            h = candle.get("high")
            l = candle.get("low")
            c = candle.get("close")
            if all(isinstance(x, (int, float)) and math.isfinite(float(x)) and float(x) > 0 for x in (h, l, c)):
                h_f, l_f, c_f = float(h), float(l), float(c)
                sign = 1 if position["side"] == "BULL" else -1
                adverse = sign * ((l_f if sign == 1 else h_f) / entry_spot - 1.0) * 100.0
                favorable = sign * ((h_f if sign == 1 else l_f) / entry_spot - 1.0) * 100.0
                close_ret = sign * (c_f / entry_spot - 1.0) * 100.0
                position["spot_ret"] = round(close_ret, 2)
                if favorable > float(position.get("spot_peak_ret", 0.0)):
                    position["spot_peak_ret"] = round(favorable, 3)
                # Conservative ordering on same bar: check hard SL before target
                if adverse <= SPOT_HARD_SL_PCT:
                    return "SPOT_HARD_SL"
                if favorable >= SPOT_TARGET_PCT:
                    return "SPOT_TARGET_1PCT"
                if close_ret <= SPOT_CLOSE_SL_PCT:
                    return "SPOT_CLOSE_SL"
    return "EOD_1515" if cut >= EOD_SQUARE_OFF_IST else None


async def fetch_control_commands(
    client: Any,
    cfg: Optional[dict],
    ords_token_fn: Callable,
    day_iso: str,
) -> List[dict]:
    if not cfg or client is None:
        return []
    try:
        tok = await ords_token_fn(client, cfg)
        sig_date = day_iso.replace("-", "")
        url = f"{cfg['base']}{cfg['path']}?sig_date={sig_date}&src={CTRL_SOURCE}"
        r = await client.get(url, headers={"Authorization": "Bearer " + tok}, timeout=8)
        if r.status_code != 200:
            return []
        data = r.json()
        out: List[dict] = []
        for it in data.get("items") or []:
            doc = it
            if isinstance(it.get("doc"), str):
                try:
                    doc = json.loads(it["doc"])
                except Exception:
                    continue
            if not isinstance(doc, dict):
                continue
            if doc.get("source") != CTRL_SOURCE or doc.get("kind") != "COMMAND":
                continue
            out.append(doc)
        out.sort(key=lambda d: float(d.get("ts") or 0.0))
        return out
    except Exception:
        return []


class KairosR29Engine:
    """Stateful 1-Auto-Trade/Day + Manual-Trade R29 paper ATM options engine."""

    def __init__(
        self,
        data_dir: Path = DEFAULT_DATA_DIR,
        rvol_dir: Path = DEFAULT_RVOL_DIR,
        lot_store: Any = None,
    ):
        self.data_dir = Path(data_dir)
        self.rvol_dir = Path(rvol_dir)
        self.lot_store = lot_store if lot_store is not None else (LotSizeStore(self.data_dir) if LotSizeStore else None)
        self.state: Dict[str, Any] = {}
        self.last_candles: Dict[str, dict] = {}
        self.last_chain_rows: List[tuple] = []
        self.last_expiry: Optional[str] = None
        self._last_live_mtm_ts: Dict[str, float] = {}

    def _state_path(self, day_iso: str) -> Path:
        return self.data_dir / f"state_{day_iso}.json"

    def _kill_path(self) -> Path:
        return self.data_dir / "kill_switch.json"

    def _load_kill_flag(self) -> bool:
        kp = self._kill_path()
        if not kp.exists():
            return False
        try:
            d = json.loads(kp.read_text(encoding="utf-8"))
            return bool(d.get("killed"))
        except Exception:
            return False

    def _save_kill_flag(self, killed: bool, hm: str, reason: str) -> None:
        _atomic_write_json(self._kill_path(), {"killed": bool(killed), "updated_hm": hm, "reason": reason, "ts": round(time.time(), 2)})

    def load_day(self, day_iso: str) -> Dict[str, Any]:
        if self.state.get("date") == day_iso:
            return self.state
        sp = self._state_path(day_iso)
        if sp.exists():
            try:
                loaded = json.loads(sp.read_text(encoding="utf-8"))
                if loaded.get("date") == day_iso:
                    self.state = loaded
                    self.state.setdefault("positions", [])
                    self.state.setdefault("processed_cmds", [])
                    self.state.setdefault("pending", [])
                    self.state.setdefault("skipped_ids", [])
                    self.state.setdefault("seen_prime_syms", [])
                    self.state["killed"] = self._load_kill_flag()
                    return self.state
            except Exception:
                pass
        self.state = {
            "date": day_iso,
            "last_cut": None,
            "auto_taken": False,
            "killed": self._load_kill_flag(),
            "prime_count": 0,
            "seen_prime_syms": [],
            "positions": [],
            "skipped_ids": [],
            "processed_cmds": [],
            "last_decision": None,
            "last_error": None,
            "pending": [],
        }
        return self.state

    def save(self) -> None:
        if not self.state.get("date"):
            return
        _atomic_write_json(self._state_path(self.state["date"]), self.state)

    def _emit(self, kind: str, ts_val: float, hm_sec: str, payload: dict, suffix: str) -> None:
        day_iso = self.state["date"]
        doc_key = f"{SOURCE}|{day_iso}|{kind}|{suffix}"
        doc = {
            "Doc_ID": hashlib.sha1(doc_key.encode("utf-8")).hexdigest()[:24],
            "sig_date": day_iso.replace("-", ""),
            "source": SOURCE,
            "cap": CAP,
            "mode": "paper",
            "version": ENGINE_VERSION,
            "kind": kind,
            "ts": round(ts_val, 3),
            "time": hm_sec,
            **payload,
        }
        self.state["pending"].append(doc)
        if len(self.state["pending"]) > 200:
            self.state["pending"] = self.state["pending"][-200:]

    def _open_positions(self) -> List[dict]:
        return [p for p in self.state.get("positions", []) if not p.get("closed")]

    def _lot_size(self, sym: str) -> int:
        if self.lot_store:
            ls = self.lot_store.get(sym)
            if ls and int(ls) > 0:
                return int(ls)
        return 0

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
        lots_mode: str = "1_lot",
        strict_liquidity: bool = True,
    ) -> Tuple[Optional[dict], Optional[str]]:
        leg = "CE" if side == "BULL" else "PE"
        lot_size = self._lot_size(sym)
        if lot_size <= 0:
            return None, f"Missing lot size for {sym}"
        rows = [r for r in chain_by_sym.get(sym.upper(), []) if str(r.get("leg", "")).upper() == leg]
        if not rows:
            return None, f"No {leg} chain rows for {sym}"
        exp_iso = str(expiry or rows[0].get("expiry") or "")[:10]
        dte = _dte_days(day_iso, exp_iso)
        if enforce_prime_dte and dte is not None and dte < MIN_DTE:
            return None, f"DTE {dte} < {MIN_DTE} (expiry week)"
        if dte is not None and dte < 1:
            return None, f"DTE {dte} < 1"

        if spot <= 0:
            spot = next((float(r.get("spot") or 0) for r in rows if float(r.get("spot") or 0) > 0), 0.0)
        if spot <= 0:
            return None, f"No valid spot for {sym}"

        strikes_sorted = sorted(rows, key=lambda r: float(r["strike"]))
        atm_idx = min(range(len(strikes_sorted)), key=lambda i: abs(float(strikes_sorted[i]["strike"]) - spot))
        if leg == "CE":
            order = [("ATM", atm_idx), ("ITM1", atm_idx - 1), ("OTM1", atm_idx + 1)]
        else:
            order = [("ATM", atm_idx), ("ITM1", atm_idx + 1), ("OTM1", atm_idx - 1)]

        last_err = f"No liquid {leg} strike for {sym}"
        for stype, idx in order:
            if not (0 <= idx < len(strikes_sorted)):
                continue
            r = strikes_sorted[idx]
            ltp = float(r.get("ltp") or 0.0)
            if ltp < MIN_OPTION_LTP:
                last_err = f"{stype} LTP {ltp:.2f} < {MIN_OPTION_LTP}"
                continue
            bid, ask = _valid_book(r.get("bid"), r.get("ask"))
            if bid and ask:
                spread_pct = (ask - bid) / ((ask + bid) / 2.0) * 100.0
                if spread_pct > max_spread_pct:
                    last_err = f"{stype} spread {spread_pct:.1f}% > {max_spread_pct:.1f}%"
                    continue
                fill = ask
                fill_mode = "ASK"
            else:
                if strict_liquidity:
                    last_err = f"{stype} missing live Bid/Ask quote"
                    continue
                spread_pct = FALLBACK_SLIP * 200.0
                fill = round(ltp * (1.0 + FALLBACK_SLIP), 2)
                fill_mode = "LTP_SLIP"
            cost_1 = fill * lot_size
            if lots_mode == "1_lot":
                if cost_1 > ONE_LOT_CAP_INR:
                    last_err = f"{stype} 1-lot cost ₹{cost_1:,.0f} > ₹{ONE_LOT_CAP_INR:,.0f}"
                    continue
                lots = 1
            else:
                if cost_1 > ONE_LOT_CAP_INR:
                    last_err = f"{stype} 1-lot cost ₹{cost_1:,.0f} > ₹{ONE_LOT_CAP_INR:,.0f}"
                    continue
                lots = max(1, int(BUDGET_INR // cost_1))
            qty = lots * lot_size
            strike = float(r["strike"])
            return {
                "symbol": sym.upper(),
                "side": side,
                "leg": leg,
                "strike": strike,
                "strike_type": stype,
                "expiry": exp_iso,
                "dte": dte,
                "contract_name": f"{sym.upper()} {_fmt_strike(strike)} {leg}",
                "spot": round(spot, 2),
                "ltp": round(ltp, 2),
                "bid": bid,
                "ask": ask,
                "entry_fill": round(fill, 2),
                "fill_mode": fill_mode,
                "spread_pct": round(spread_pct, 2),
                "lot_size": lot_size,
                "lots": lots,
                "quantity": qty,
                "capital_used": round(fill * qty, 2),
            }, None
        return None, last_err

    def _quote_contract(self, sym: str, leg: str, strike: float, chain_by_sym: Dict[str, List[dict]]) -> Optional[Tuple[float, float, Optional[float]]]:
        for r in chain_by_sym.get(sym.upper(), []):
            if str(r.get("leg", "")).upper() == leg and abs(float(r.get("strike", 0)) - strike) < 1e-6:
                ltp = float(r.get("ltp") or 0.0)
                bid, ask = _valid_book(r.get("bid"), r.get("ask"))
                spread_pct = round((ask - bid) / ((ask + bid) / 2.0) * 100.0, 2) if (bid and ask) else None
                exit_bid = bid if bid else (round(ltp * (1.0 - FALLBACK_SLIP), 2) if ltp > 0 else 0.0)
                if exit_bid > 0:
                    return round(ltp if ltp > 0 else exit_bid, 2), round(exit_bid, 2), spread_pct
        return None

    def _open_position(
        self,
        day_iso: str,
        hm_now: str,
        now_ts: float,
        opt: dict,
        meta: dict,
        origin: str = "auto",
        sim_cfg: Optional[dict] = None,
    ) -> dict:
        idx = len(self.state["positions"]) + 1
        sig_id = f"r29-{day_iso}-{opt['symbol']}-{opt['side']}-{origin}-{idx}"
        cfg = sim_cfg or AUTO_REAL_SIM_CFG
        real_sim = bool(cfg.get("real_sim", True))
        disaster_sl_pct = _clamp_float(cfg.get("disaster_sl_pct"), -60.0, -5.0, SIM_DEFAULT_DISASTER_SL_PCT)
        opt_max_loss_pct = _clamp_float(cfg.get("opt_max_loss_pct"), -50.0, -5.0, SIM_DEFAULT_OPT_MAX_LOSS_PCT)
        profit_lock_active = bool(cfg.get("profit_lock", True))
        max_spread_pct = _clamp_float(cfg.get("max_spread_pct"), 0.5, 10.0, SIM_DEFAULT_MAX_SPREAD_PCT)
        exch_sl_px = round(opt["entry_fill"] * (1.0 + disaster_sl_pct / 100.0), 2) if real_sim else None
        opt_guard_px = round(opt["entry_fill"] * (1.0 + opt_max_loss_pct / 100.0), 2) if real_sim else None

        pos = {
            "signal_id": sig_id,
            "origin": origin,
            "real_sim": real_sim,
            "symbol": opt["symbol"],
            "side": opt["side"],
            "leg": opt["leg"],
            "strike": opt["strike"],
            "strike_type": opt["strike_type"],
            "expiry": opt["expiry"],
            "dte": opt["dte"],
            "contract_name": opt["contract_name"],
            "entry_cut": hm_now,
            "entry_ts": round(now_ts, 3),
            "entry_spot": opt["spot"],
            "entry_fill": opt["entry_fill"],
            "entry_ltp": opt["ltp"],
            "fill_mode": opt["fill_mode"],
            "entry_spread_pct": opt["spread_pct"],
            "live_spread_pct": opt["spread_pct"],
            "max_spread_pct": max_spread_pct,
            "lots_mode": str(cfg.get("lots_mode") or "1_lot"),
            "exch_sl_px": exch_sl_px,
            "disaster_sl_pct": disaster_sl_pct if real_sim else None,
            "opt_guard_px": opt_guard_px,
            "opt_max_loss_pct": opt_max_loss_pct if real_sim else None,
            "profit_lock_active": profit_lock_active,
            "lot_size": opt["lot_size"],
            "lots": opt["lots"],
            "quantity": opt["quantity"],
            "capital_used": opt["capital_used"],
            "spot_stop_pct": SPOT_CLOSE_SL_PCT,
            "spot_target_pct": SPOT_TARGET_PCT,
            "spot_peak_ret": 0.0,
            "spot_ret": 0.0,
            "opt_ret_pct": 0.0,
            "last_opt_ltp": opt["ltp"],
            "last_opt_bid": opt["bid"] if opt["bid"] else opt["entry_fill"],
            "alt_opt_peak_bid": opt["bid"] if opt["bid"] else opt["entry_fill"],
            "alt_opt_peak_pct": 0.0,
            "rfac": meta.get("rfac"),
            "rfac_rank": meta.get("rfac_rank"),
            "rvol": meta.get("rvol"),
            "z": meta.get("z"),
            "turn_cr": meta.get("turn_cr"),
            "sec_name": meta.get("sec_name"),
            "sec_score": meta.get("sec_score"),
            "tier": meta.get("tier") or ("MANUAL" if origin == "manual" else "PRIME_10CR"),
            "closed": False,
        }
        self.state["positions"].append(pos)
        if origin == "auto":
            self.state["auto_taken"] = True
        self.state["last_decision"] = {
            "symbol": opt["symbol"],
            "cut": hm_now,
            "reason": f"{'MANUAL ' if origin == 'manual' else ''}{'REAL-SIM ' if real_sim else ''}ENTRY {opt['contract_name']} ({opt['strike_type']}) @ ₹{opt['entry_fill']} ({opt['spread_pct']}% sp) x {opt['lots']} lot",
        }
        stop_label = f"SL ₹{exch_sl_px} ({disaster_sl_pct:.0f}%) · Tgt +{SPOT_TARGET_PCT:.1f}% / SL {SPOT_CLOSE_SL_PCT:+.2f}% spot" if real_sim else f"Tgt +{SPOT_TARGET_PCT:.1f}% / SL {SPOT_CLOSE_SL_PCT:+.2f}% spot"
        self._emit("ENTRY", now_ts, f"{hm_now}:00", {
            "signal_id": sig_id,
            "origin": origin,
            "real_sim": real_sim,
            "name": opt["contract_name"],
            "symbol": opt["symbol"],
            "side": opt["side"],
            "expiry": opt["expiry"],
            "dte": opt["dte"],
            "entry": opt["entry_fill"],
            "ltp": opt["ltp"],
            "entry_spread_pct": opt["spread_pct"],
            "max_spread_pct": max_spread_pct,
            "exch_sl_px": exch_sl_px,
            "disaster_sl_pct": pos["disaster_sl_pct"],
            "opt_guard_px": opt_guard_px,
            "opt_max_loss_pct": pos["opt_max_loss_pct"],
            "profit_lock_active": profit_lock_active,
            "quantity": opt["quantity"],
            "lots": opt["lots"],
            "lot_size": opt["lot_size"],
            "capital_used": opt["capital_used"],
            "fill_mode": opt["fill_mode"],
            "rfac": pos["rfac"],
            "rfac_rank": pos["rfac_rank"],
            "rvol": pos["rvol"],
            "turn_cr": pos["turn_cr"],
            "tier_note": pos["tier"],
            "stop_pct": SPOT_CLOSE_SL_PCT,
            "stop_premium": stop_label,
            "cr_state": "REAL_SIM" if real_sim else "OPEN",
            "entry_at": f"{hm_now} IST",
        }, sig_id)
        return pos

    def _close_position(
        self,
        pos: dict,
        reason: str,
        hm_now: str,
        now_ts: float,
        chain_by_sym: Dict[str, List[dict]],
    ) -> None:
        if pos.get("closed"):
            return
        q = self._quote_contract(pos["symbol"], pos["leg"], pos["strike"], chain_by_sym)
        exit_bid = q[1] if q else float(pos.get("last_opt_bid", pos["entry_fill"]))
        exit_ltp = q[0] if q else float(pos.get("last_opt_ltp", exit_bid))
        if q:
            pos["live_spread_pct"] = q[2]
        qty = int(pos["quantity"])
        ent_fill = float(pos["entry_fill"])
        gross_pnl = round((exit_bid - ent_fill) * qty, 2)
        charges = calc_nse_option_charges(ent_fill, exit_bid, qty)
        net_pnl = round(gross_pnl - charges, 2)
        opt_ret_pct = round((exit_bid / ent_fill - 1.0) * 100.0, 2) if ent_fill > 0 else 0.0

        pos["closed"] = True
        pos["exit_cut"] = hm_now
        pos["exit_ts"] = round(now_ts, 3)
        pos["exit_fill"] = exit_bid
        pos["exit_reason"] = reason
        pos["gross_pnl"] = gross_pnl
        pos["charges"] = charges
        pos["net_pnl"] = net_pnl
        pos["opt_ret_pct"] = opt_ret_pct

        self._emit("EXIT", now_ts, f"{hm_now}:00", {
            "signal_id": pos["signal_id"],
            "origin": pos.get("origin", "auto"),
            "real_sim": bool(pos.get("real_sim")),
            "name": pos["contract_name"],
            "symbol": pos["symbol"],
            "side": pos["side"],
            "expiry": pos["expiry"],
            "entry_fill": ent_fill,
            "entry": exit_bid,
            "ltp": exit_ltp,
            "entry_spread_pct": pos.get("entry_spread_pct"),
            "spread_pct": pos.get("live_spread_pct"),
            "exch_sl_px": pos.get("exch_sl_px"),
            "disaster_sl_pct": pos.get("disaster_sl_pct"),
            "opt_guard_px": pos.get("opt_guard_px"),
            "opt_max_loss_pct": pos.get("opt_max_loss_pct"),
            "profit_lock_active": bool(pos.get("profit_lock_active")),
            "opt_ret_pct": opt_ret_pct,
            "quantity": qty,
            "lots": pos["lots"],
            "gross_pnl": gross_pnl,
            "charges": charges,
            "pnl": net_pnl,
            "reason": reason,
            "rfac": pos.get("rfac"),
            "rfac_rank": pos.get("rfac_rank"),
            "rvol": pos.get("rvol"),
            "turn_cr": pos.get("turn_cr"),
            "tier_note": pos.get("tier"),
            "exit_at": f"{hm_now} IST",
        }, f"{pos['signal_id']}|EXIT")

    def _emit_position_mtm(self, pos: dict, opt_ltp: float, opt_bid: float, hm_label: str, now_ts: float, suffix: str) -> None:
        qty = int(pos["quantity"])
        ent_fill = float(pos["entry_fill"])
        charges = calc_nse_option_charges(ent_fill, opt_bid, qty)
        net_pnl = round((opt_bid - ent_fill) * qty - charges, 2)
        opt_ret_pct = round((opt_bid / ent_fill - 1.0) * 100.0, 2) if ent_fill > 0 else 0.0
        pos["opt_ret_pct"] = opt_ret_pct
        real_sim = bool(pos.get("real_sim"))
        exch_sl_px = pos.get("exch_sl_px")
        stop_str = f"SL ₹{exch_sl_px} ({pos.get('disaster_sl_pct', SIM_DEFAULT_DISASTER_SL_PCT):.0f}%) · Tgt +{SPOT_TARGET_PCT:.1f}% / SL {SPOT_CLOSE_SL_PCT:+.2f}%" if (real_sim and exch_sl_px) else f"Tgt +{SPOT_TARGET_PCT:.1f}% / SL {SPOT_CLOSE_SL_PCT:+.2f}%"
        hm_sec = hm_label if len(hm_label) >= 8 else f"{hm_label}:00"
        self._emit("MTM", now_ts, hm_sec, {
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
            "stop_pct": SPOT_CLOSE_SL_PCT,
            "stop_premium": stop_str,
            "cr_state": "REAL_SIM" if real_sim else "OPEN",
            "quote_at": f"{hm_label} IST",
            "alt_opt_peak_pct": pos.get("alt_opt_peak_pct", 0.0),
        }, suffix)

    def _emit_health(self, hm_now: str, now_ts: float, expiry: Optional[str], suffix: str) -> None:
        dte = _dte_days(self.state["date"], expiry or self.last_expiry)
        killed = bool(self.state.get("killed"))
        open_n = len(self._open_positions())
        tot_n = len(self.state.get("positions", []))
        status = "KILLED (manual halt)" if killed else (
            f"Monitoring {open_n} open R29 position{'s' if open_n != 1 else ''}" if open_n > 0 else "Armed · Scanning PRIME ₹10Cr+ (09:30–12:30)"
        )
        self._emit("HEALTH", now_ts, f"{hm_now}:00", {
            "status": status,
            "killed": killed,
            "expiry": str(expiry or self.last_expiry or "")[:10] or None,
            "dte": dte,
            "last_cut": self.state.get("last_cut"),
            "open_positions": open_n,
            "slots_used": tot_n,
            "max_trades": 1,
            "passing_count": int(self.state.get("prime_count") or 0),
            "heartbeat_seconds": 360,
            "last_decision": self.state.get("last_decision"),
            "last_error": self.state.get("last_error"),
        }, suffix)

    def apply_control_commands(
        self,
        day_iso: str,
        now_ts: float,
        commands: List[dict],
        candles: Optional[Dict[str, dict]] = None,
        chain_rows: Optional[List[tuple]] = None,
        expiry: Optional[str] = None,
        live_chains_by_sym: Optional[Dict[str, List[dict]]] = None,
        live_spots: Optional[Dict[str, float]] = None,
    ) -> int:
        self.load_day(day_iso)
        hm_now = datetime.fromtimestamp(now_ts, IST).strftime("%H:%M")
        chain_by_sym = _chain_by_symbol(chain_rows if chain_rows is not None else self.last_chain_rows)
        if live_chains_by_sym:
            for sym_k, rows_v in live_chains_by_sym.items():
                if rows_v:
                    chain_by_sym[sym_k.upper()] = rows_v
        exp = expiry or self.last_expiry
        applied = 0

        for cmd in commands:
            cid = str(cmd.get("cmd_id") or "")
            if not cid or cid in self.state["processed_cmds"]:
                continue
            self.state["processed_cmds"].append(cid)
            if len(self.state["processed_cmds"]) > 300:
                self.state["processed_cmds"] = self.state["processed_cmds"][-300:]
            action = str(cmd.get("action") or "").upper()

            if action == "KILL_BOT":
                self.state["killed"] = True
                self._save_kill_flag(True, hm_now, "User KILL_BOT command")
                for pos in list(self._open_positions()):
                    self._close_position(pos, "MANUAL_KILL_BOT", hm_now, now_ts, chain_by_sym)
                self.state["last_decision"] = {"symbol": "BOT", "cut": hm_now, "reason": "KILL_BOT executed — all entries halted & positions closed"}
                self._emit_health(hm_now, now_ts, exp, f"KILL|{cid}")
                applied += 1

            elif action == "RESUME_BOT":
                self.state["killed"] = False
                self._save_kill_flag(False, hm_now, "User RESUME_BOT command")
                self.state["last_decision"] = {"symbol": "BOT", "cut": hm_now, "reason": "RESUME_BOT executed — Kairos R29 re-armed"}
                self._emit_health(hm_now, now_ts, exp, f"RESUME|{cid}")
                applied += 1

            elif action in ("TAKE_PROFIT", "CLOSE_ALL"):
                target_id = str(cmd.get("signal_id") or "").strip()
                reason = "MANUAL_TAKE_PROFIT" if action == "TAKE_PROFIT" else "MANUAL_CLOSE_ALL"
                closed_any = False
                for pos in list(self._open_positions()):
                    if target_id and pos.get("signal_id") != target_id:
                        continue
                    self._close_position(pos, reason, hm_now, now_ts, chain_by_sym)
                    closed_any = True
                if closed_any:
                    self.state["last_decision"] = {"symbol": target_id or "ALL", "cut": hm_now, "reason": f"{reason} executed at live Bid"}
                    self._emit_health(hm_now, now_ts, exp, f"CTRL|{cid}")
                applied += 1

            elif action == "MANUAL_TRADE":
                sym = str(cmd.get("symbol") or "").strip().upper()
                side = str(cmd.get("side") or "").strip().upper()
                if not sym or side not in ("BULL", "BEAR"):
                    continue
                if self.state.get("killed"):
                    self.state["last_decision"] = {"symbol": sym, "cut": hm_now, "reason": "MANUAL_TRADE rejected: bot is KILLED"}
                    self._emit("SKIP", now_ts, f"{hm_now}:00", {"name": sym, "side": side, "reason": "Bot is KILLED — click Resume first"}, f"MAN|{cid}")
                    applied += 1
                    continue

                real_sim = bool(cmd.get("real_sim", True))
                lots_mode = "budget" if str(cmd.get("lots_mode") or "1_lot").lower() == "budget" else "1_lot"
                max_spread_pct = _clamp_float(cmd.get("max_spread_pct"), 0.5, 10.0, SIM_DEFAULT_MAX_SPREAD_PCT)
                disaster_sl_pct = _clamp_float(cmd.get("disaster_sl_pct"), -60.0, -5.0, SIM_DEFAULT_DISASTER_SL_PCT)
                opt_max_loss_pct = _clamp_float(cmd.get("opt_max_loss_pct"), -50.0, -5.0, SIM_DEFAULT_OPT_MAX_LOSS_PCT)
                profit_lock = bool(cmd.get("profit_lock", True))
                strict_liquidity = bool(cmd.get("strict_liquidity", True))

                spot = float((live_spots or {}).get(sym) or 0.0)
                if spot <= 0 and candles and isinstance(candles.get(sym), dict):
                    spot = float(candles[sym].get("close") or 0.0)
                if spot <= 0 and self.last_candles and isinstance(self.last_candles.get(sym), dict):
                    spot = float(self.last_candles[sym].get("close") or 0.0)

                opt_info, err = self._select_atm_contract(
                    sym, side, spot, day_iso, exp, chain_by_sym,
                    enforce_prime_dte=strict_liquidity,
                    max_spread_pct=max_spread_pct,
                    lots_mode=lots_mode,
                    strict_liquidity=strict_liquidity,
                )
                if opt_info:
                    sim_cfg = {
                        "real_sim": real_sim,
                        "lots_mode": lots_mode,
                        "max_spread_pct": max_spread_pct,
                        "disaster_sl_pct": disaster_sl_pct,
                        "opt_max_loss_pct": opt_max_loss_pct,
                        "profit_lock": profit_lock,
                        "strict_liquidity": strict_liquidity,
                    }
                    self._open_position(day_iso, hm_now, now_ts, opt_info, {"tier": "MANUAL"}, origin="manual", sim_cfg=sim_cfg)
                    self._emit_health(hm_now, now_ts, exp, f"MAN|{cid}")
                else:
                    self.state["last_decision"] = {"symbol": sym, "cut": hm_now, "reason": f"MANUAL_TRADE skipped: {err}"}
                    self._emit("SKIP", now_ts, f"{hm_now}:00", {"name": sym, "side": side, "reason": f"Manual trade skipped: {err}"}, f"MAN|{cid}")
                applied += 1

        if applied > 0:
            self.save()
        return applied

    def tick_live_positions(
        self,
        day_iso: str,
        now_ts: float,
        live_chains_by_sym: Dict[str, List[dict]],
        live_spots: Optional[Dict[str, float]] = None,
    ) -> int:
        """15s intrabar safety & target monitor for all open real_sim Kairos R29 positions."""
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
            exit_reason = evaluate_r29_intrabar_exit(pos, live_spot, opt_ltp, opt_bid, hm_now)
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

    def _read_rvol_state(self, day_iso: str) -> Optional[dict]:
        p = self.rvol_dir / f"{day_iso}.json"
        if not p.exists():
            return None
        try:
            if p.stat().st_size > 1_000_000:
                return None
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) and d.get("date") == day_iso else None
        except Exception:
            return None

    def process_cut(
        self,
        day_iso: str,
        hm_now: str,
        now_ts: float,
        candles: Optional[Dict[str, dict]],
        chain_rows: Optional[List[tuple]],
        expiry: Optional[str],
        rvol_doc: Optional[dict] = None,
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

        chain_by_sym = _chain_by_symbol(chain_rows)

        # 1. Manage open positions (auto + manual)
        for pos in list(self._open_positions()):
            sym = pos["symbol"]
            cnd = (candles or {}).get(sym)
            q = self._quote_contract(sym, pos["leg"], pos["strike"], chain_by_sym)
            opt_ltp = q[0] if q else float(pos.get("last_opt_ltp", pos["entry_fill"]))
            opt_bid = q[1] if q else float(pos.get("last_opt_bid", pos["entry_fill"]))
            if q:
                pos["live_spread_pct"] = q[2]
            pos["last_opt_ltp"] = opt_ltp
            pos["last_opt_bid"] = opt_bid

            exit_reason = None
            if pos.get("real_sim"):
                live_spot = float(cnd["close"]) if (isinstance(cnd, dict) and cnd.get("close")) else None
                exit_reason = evaluate_r29_intrabar_exit(pos, live_spot, opt_ltp, opt_bid, hm_now)
            if not exit_reason:
                exit_reason = evaluate_r29_spot_exit(pos, cnd, hm_now)

            if exit_reason:
                self._close_position(pos, exit_reason, hm_now, now_ts, chain_by_sym)
            else:
                self._emit_position_mtm(pos, opt_ltp, opt_bid, hm_now, now_ts, f"MTM|{pos['signal_id']}|{hm_now}")

        # 2. Check new PRIME Rs 10Cr+ signals from rvol_surge_live (09:35..12:35 IST cuts)
        sdoc = rvol_doc if isinstance(rvol_doc, dict) else self._read_rvol_state(day_iso)
        confirmed = list(sdoc.get("confirmed") or []) if isinstance(sdoc, dict) else []
        primes = [s for s in confirmed if isinstance(s, dict) and s.get("prime_10cr") is True]
        self.state["prime_count"] = len(primes)

        new_primes = []
        if ENTRY_START_IST <= hm_now <= ENTRY_END_IST:
            bar_hm = _hm_sub_5(hm_now)
            for s in primes:
                sym = str(s.get("sym") or "").strip().upper()
                if not sym or sym in self.state["seen_prime_syms"]:
                    continue
                if str(s.get("bar_hm") or "") != bar_hm and str(s.get("cut") or "") != hm_now:
                    continue
                new_primes.append(s)

            # First-come, first-served; if multiple PRIME Rs 10Cr+ fire on the exact same cut, highest turnover Cr wins
            new_primes.sort(key=lambda x: (-float(x.get("turn_cr") or 0.0), -float(x.get("z") or 0.0), str(x.get("sym") or "")))

            for cand in new_primes:
                sym = str(cand["sym"]).upper()
                side = str(cand.get("side") or "BULL").upper()
                self.state["seen_prime_syms"].append(sym)
                if self.state.get("auto_taken") or self.state.get("killed"):
                    continue
                spot = float(cand.get("entry") or cand.get("ltp") or 0.0)
                opt_info, opt_err = self._select_atm_contract(
                    sym, side, spot, day_iso, expiry, chain_by_sym,
                    enforce_prime_dte=True,
                    max_spread_pct=SIM_DEFAULT_MAX_SPREAD_PCT,
                    lots_mode="1_lot",
                    strict_liquidity=True,
                )
                if opt_info:
                    self._open_position(day_iso, hm_now, now_ts, opt_info, cand, origin="auto", sim_cfg=AUTO_REAL_SIM_CFG)
                else:
                    skip_key = f"{sym}|{hm_now}"
                    if skip_key not in self.state["skipped_ids"]:
                        self.state["skipped_ids"].append(skip_key)
                        self.state["last_decision"] = {"symbol": sym, "cut": hm_now, "reason": f"SKIPPED: {opt_err}"}
                        self._emit("SKIP", now_ts, f"{hm_now}:00", {
                            "name": sym, "side": side,
                            "reason": str(opt_err or "Contract unavailable"),
                        }, f"SKIP|{skip_key}")

        self._emit_health(hm_now, now_ts, expiry, f"HEALTH|{hm_now}")
        self.save()
        return {
            "cut": hm_now,
            "prime_total": len(primes),
            "new_primes": len(new_primes),
            "open_positions": len(self._open_positions()),
            "auto_taken": bool(self.state.get("auto_taken")),
            "killed": bool(self.state.get("killed")),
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


_ENGINE: Optional[KairosR29Engine] = None


def _get_engine() -> KairosR29Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = KairosR29Engine(DEFAULT_DATA_DIR, DEFAULT_RVOL_DIR)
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
    """15s poll for R29 user commands + real-time intrabar safety monitor on open positions."""
    eng = _get_engine()
    now_dt = datetime.now(IST)
    day_iso = now_dt.strftime("%Y-%m-%d")
    eng.load_day(day_iso)
    exp = expiry or eng.last_expiry
    if exp:
        eng.last_expiry = exp

    cmds = await fetch_control_commands(client, cfg, ords_token_fn, day_iso)
    new_cmds = [c for c in cmds if str(c.get("cmd_id") or "") and str(c.get("cmd_id")) not in eng.state.get("processed_cmds", [])]

    need_syms: set[str] = set()
    for c in new_cmds:
        act = str(c.get("action") or "").upper()
        if act == "MANUAL_TRADE":
            sym = str(c.get("symbol") or "").upper()
            if sym:
                need_syms.add(sym)
        elif act in ("TAKE_PROFIT", "CLOSE_ALL", "KILL_BOT"):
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
    candles: Optional[Dict[str, dict]],
    chain_rows: Optional[List[tuple]],
    expiry: Optional[str],
    cfg: Optional[dict],
    ords_token_fn: Callable,
    rvol_doc: Optional[dict] = None,
) -> Dict[str, Any]:
    eng = _get_engine()
    day_iso = cut_ts.strftime("%Y-%m-%d")
    hm_now = cut_ts.strftime("%H:%M")
    if eng.lot_store:
        await eng.lot_store.ensure_loaded(client, day_iso)
    cmds = await fetch_control_commands(client, cfg, ords_token_fn, day_iso)
    if cmds:
        eng.apply_control_commands(day_iso, time.time(), cmds, candles=candles, chain_rows=chain_rows, expiry=expiry)
    res = eng.process_cut(day_iso, hm_now, time.time(), candles, chain_rows, expiry, rvol_doc=rvol_doc)
    res["published"] = await eng.flush_pending(client, cfg, ords_token_fn)
    return res
