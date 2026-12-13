#!/usr/bin/env python3
"""
2-Stage Options Squeeze Runner (Live 5-Minute Hook for Ocelot / Intraday Boost).

100% Python Standard Library, fail-open, atomic JSON state in rvol_surge_data/squeeze_YYYY-MM-DD.json.
Stage 1 (09:30-12:30 IST): Arms stocks passing the 5-Gate Bull Squeeze (PDH break, low opening PCR,
  near-ATM CE unwinding, near-ATM PE chase + PE LTP decay, Top-10 Option Vol/OI, <= +4.3% vs PDC).
Stage 2 (09:45-14:15 IST): Confirms armed stocks on 5m SuperTrend(10,3) UP + Above Session VWAP +
  Above PDH + 30-min/Day-High Consolidation Breakout + Strong Green Close (CLV >= 0.65).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

MAX_CONFIRMED_PER_DAY = 3
MAX_ARMED_ITEMS = 25

_sqz_state: dict[str, Any] = {
    "date": None,
    "open_meta": {},   # sym -> {spot0, pdh, pdc, oi0, pcr0, nce0, npe0, npe_ltp0}
    "ce_hist": {},     # sym -> [(hm, nce_oi)] last 6 cuts for causal 15m CE delta
    "armed": {},       # sym -> {sym, status, arm_hm, vo, vr}
    "confirmed": {},   # sym -> {sym, status, arm_hm, trig_hm, entry, ret_pct}
}


def _save_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _load_day(day: str, root: Path) -> None:
    if _sqz_state["date"] == day:
        return
    _sqz_state["date"] = day
    _sqz_state["open_meta"] = {}
    _sqz_state["ce_hist"] = {}
    _sqz_state["armed"] = {}
    _sqz_state["confirmed"] = {}
    p = root / f"squeeze_{day}.json"
    if p.exists():
        try:
            saved = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("date") == day:
                for k in ("open_meta", "ce_hist", "armed", "confirmed"):
                    if isinstance(saved.get(k), dict):
                        _sqz_state[k] = saved[k]
        except Exception:
            pass


def _extract_doc_levels(doc: dict | None) -> dict[str, tuple[float, float]]:
    """Extract (pdh, pdc) per symbol from Rusty/Ocelot doc rows or baselines."""
    levels: dict[str, tuple[float, float]] = {}
    if not isinstance(doc, dict):
        return levels
    # Check baselines dict if present
    baselines = doc.get("baselines")
    if isinstance(baselines, dict):
        for sym, b in baselines.items():
            if isinstance(b, dict):
                pdh = float(b.get("pdh") or 0.0)
                pdc = float(b.get("pdc") or b.get("prev_close") or b.get("spot") or 0.0)
                if pdh > 0 and pdc > 0:
                    levels[str(sym).upper()] = (pdh, pdc)
    # Check bulls/bears/rows lists in Rusty snapshot
    for key in ("bulls", "bears", "rows", "stocks"):
        arr = doc.get(key)
        if not isinstance(arr, list):
            continue
        for r in arr:
            if not isinstance(r, dict):
                continue
            sym = str(r.get("sym") or r.get("symbol") or "").strip().upper()
            if not sym or sym in levels:
                continue
            pdh = float(r.get("pdh") or r.get("prev_high") or 0.0)
            pdc = float(r.get("pdc") or r.get("prev_close") or r.get("p_close") or 0.0)
            if pdc <= 0:
                ltp = float(r.get("ltp") or r.get("close") or r.get("price") or 0.0)
                chg = r.get("chg") if r.get("chg") is not None else r.get("pct")
                if ltp > 0 and chg is not None:
                    try:
                        pdc = ltp / (1.0 + float(chg) / 100.0)
                    except Exception:
                        pdc = 0.0
            if pdh > 0 and pdc > 0:
                levels[sym] = (pdh, pdc)
    return levels


def _parse_chain_rows(chain_rows: list | None) -> dict[str, dict[str, Any]]:
    """Group Ocelot chain_rows by symbol -> {spot, rows: [(strike, leg, ltp, oi, vol)]}."""
    by_sym: dict[str, dict[str, Any]] = {}
    if not chain_rows:
        return by_sym
    for row in chain_rows:
        if isinstance(row, dict):
            sym = str(row.get("symbol") or "").strip().upper()
            if not sym:
                continue
            k = float(row.get("strike") or 0.0)
            leg = str(row.get("leg") or "").upper()
            sp = float(row.get("spot") or 0.0)
            ltp = float(row.get("ltp") or 0.0)
            oi = float(row.get("oi") or 0.0)
            vol = float(row.get("volume") or 0.0)
        elif isinstance(row, (list, tuple)) and len(row) >= 11:
            # 17-col ocelot tuple: (cut_ts, symbol, expiry, strike, leg, spot, ltp, close, oi, prev_oi, volume, ...)
            sym = str(row[1] or "").strip().upper()
            if not sym:
                continue
            k = float(row[3] or 0.0)
            leg = str(row[4] or "").upper()
            sp = float(row[5] or 0.0)
            ltp = float(row[6] or 0.0)
            oi = float(row[8] or 0.0)
            vol = float(row[10] or 0.0)
        else:
            continue
        if leg not in ("CE", "PE") or k <= 0:
            continue
        entry = by_sym.setdefault(sym, {"spot": 0.0, "rows": []})
        if sp > 0:
            entry["spot"] = sp
        entry["rows"].append((k, leg, ltp, oi, vol))
    return by_sym


def _compute_supertrend_bull(bars: list[tuple[str, float, float, float, float, float]], period: int = 10, mult: float = 3.0) -> bool:
    n = len(bars)
    if n == 0:
        return False
    tr = [bars[0][2] - bars[0][3]] + [
        max(bars[i][2] - bars[i][3], abs(bars[i][2] - bars[i - 1][4]), abs(bars[i][3] - bars[i - 1][4]))
        for i in range(1, n)
    ]
    atr: list[float] = []
    for i in range(n):
        atr.append(sum(tr[: i + 1]) / (i + 1) if i < period else (atr[-1] * (period - 1) + tr[i]) / period)
    upper, lower, bull = [0.0] * n, [0.0] * n, [True] * n
    for i, (_, o, h, l, c, _) in enumerate(bars):
        hl2 = (h + l) / 2.0
        bu, bl = hl2 + mult * atr[i], hl2 - mult * atr[i]
        if i == 0:
            upper[i], lower[i], bull[i] = bu, bl, c >= o
        else:
            pc = bars[i - 1][4]
            upper[i] = bu if (bu < upper[i - 1] or pc > upper[i - 1]) else upper[i - 1]
            lower[i] = bl if (bl > lower[i - 1] or pc < lower[i - 1]) else lower[i - 1]
            if bull[i - 1]:
                bull[i] = False if c < lower[i] else True
            else:
                bull[i] = True if c > upper[i] else False
    return bool(bull[-1])


def _normalize_bars(raw_bars: list | None) -> list[tuple[str, float, float, float, float, float]]:
    out: list[tuple[str, float, float, float, float, float]] = []
    if not raw_bars:
        return out
    for b in raw_bars:
        if isinstance(b, dict):
            hm = str(b.get("hm") or b.get("time") or "")[:5]
            o = float(b.get("o") or b.get("open") or 0.0)
            h = float(b.get("h") or b.get("high") or 0.0)
            l = float(b.get("l") or b.get("low") or 0.0)
            c = float(b.get("c") or b.get("close") or 0.0)
            v = float(b.get("v") or b.get("volume") or 0.0)
            if c > 0:
                out.append((hm, o or c, h or c, l or c, c, v))
        elif isinstance(b, (list, tuple)) and len(b) >= 6:
            c = float(b[4] or 0.0)
            if c > 0:
                out.append((str(b[0])[:5], float(b[1] or c), float(b[2] or c), float(b[3] or c), c, float(b[5] or 0.0)))
    return out


def public_payload() -> dict[str, list[dict[str, Any]]]:
    """Compact UI-safe payload (zero formula disclosures)."""
    armed_list = [
        v for sym, v in _sqz_state["armed"].items()
        if sym not in _sqz_state["confirmed"]
    ][:MAX_ARMED_ITEMS]
    conf_list = list(_sqz_state["confirmed"].values())[:MAX_CONFIRMED_PER_DAY]
    return {"armed": armed_list, "confirmed": conf_list}


def on_5m_cut(
    day: str,
    cut_hm: str,
    doc: dict | None,
    candles: dict | None,
    bar_hist: dict | None,
    chain_rows: list | None,
    root: Path,
) -> dict[str, list[dict[str, Any]]]:
    """Strictly causal 5m update called inside rvol_surge_live.enrich_and_record."""
    _load_day(day, root)
    if not ("09:15" <= cut_hm <= "14:20") or not chain_rows:
        return public_payload()

    levels = _extract_doc_levels(doc)
    by_sym = _parse_chain_rows(chain_rows)
    if not by_sym:
        return public_payload()

    open_meta = _sqz_state["open_meta"]
    ce_hist = _sqz_state["ce_hist"]
    armed = _sqz_state["armed"]
    confirmed = _sqz_state["confirmed"]

    # 1. Capture opening 09:15 (or earliest morning) baseline per symbol
    if cut_hm <= "09:20" or not open_meta:
        for sym, info in by_sym.items():
            if sym in open_meta:
                continue
            sp = info["spot"]
            if sp <= 0:
                continue
            rows = info["rows"]
            lo_k, hi_k = sp * 0.94, sp * 1.06
            ce0 = sum(r[3] for r in rows if r[1] == "CE")
            pe0 = sum(r[3] for r in rows if r[1] == "PE")
            nce0 = sum(r[3] for r in rows if r[1] == "CE" and lo_k <= r[0] <= hi_k)
            npe0 = sum(r[3] for r in rows if r[1] == "PE" and lo_k <= r[0] <= hi_k)
            if min(ce0, pe0, nce0, npe0) <= 0:
                continue
            p_num = sum(r[2] * r[3] for r in rows if r[1] == "PE" and sp * 0.95 <= r[0] <= sp * 1.03)
            p_den = sum(r[3] for r in rows if r[1] == "PE" and sp * 0.95 <= r[0] <= sp * 1.03)
            pdh, pdc = levels.get(sym, (0.0, sp))
            open_meta[sym] = {
                "spot0": sp, "pdh": pdh, "pdc": pdc,
                "oi0": ce0 + pe0, "pcr0": pe0 / ce0,
                "nce0": nce0, "npe0": npe0,
                "npe_ltp0": (p_num / p_den) if p_den > 0 else 0.0,
            }

    # Backfill pdh/pdc if they arrived on a later cut's doc
    for sym, (pdh, pdc) in levels.items():
        if sym in open_meta and open_meta[sym].get("pdh", 0) <= 0 and pdh > 0:
            open_meta[sym]["pdh"] = pdh
            if pdc > 0:
                open_meta[sym]["pdc"] = pdc

    # 2. Compute current-cut metrics & cross-sectional Vol/OI rank
    cur_metrics: dict[str, dict[str, float]] = {}
    vol_arr: list[tuple[float, str]] = []
    for sym, om in open_meta.items():
        info = by_sym.get(sym)
        if not info:
            continue
        sp = info["spot"]
        if sp <= 0:
            continue
        s0 = float(om["spot0"])
        lo_k, hi_k = s0 * 0.94, s0 * 1.06
        rows = info["rows"]
        tvol = sum(r[4] for r in rows)
        nce = sum(r[3] for r in rows if r[1] == "CE" and lo_k <= r[0] <= hi_k)
        npe = sum(r[3] for r in rows if r[1] == "PE" and lo_k <= r[0] <= hi_k)
        p_num = sum(r[2] * r[3] for r in rows if r[1] == "PE" and s0 * 0.95 <= r[0] <= s0 * 1.03)
        p_den = sum(r[3] for r in rows if r[1] == "PE" and s0 * 0.95 <= r[0] <= s0 * 1.03)
        npe_ltp = (p_num / p_den) if p_den > 0 else 0.0
        vo = tvol / max(1.0, float(om["oi0"]))
        vol_arr.append((vo, sym))

        hist = ce_hist.setdefault(sym, [])
        prev15_nce = hist[-3][1] if len(hist) >= 3 else float(om["nce0"])
        if not hist or hist[-1][0] != cut_hm:
            hist.append([cut_hm, nce])
            if len(hist) > 6:
                ce_hist[sym] = hist[-6:]

        cur_metrics[sym] = {
            "sp": sp, "vo": vo, "nce": nce, "npe": npe,
            "nce_chg": (nce / float(om["nce0"]) - 1.0) * 100.0,
            "npe_chg": (npe / float(om["npe0"]) - 1.0) * 100.0,
            "ce15_chg": (nce / max(1.0, float(prev15_nce)) - 1.0) * 100.0,
            "npe_ltp_chg": ((npe_ltp / float(om["npe_ltp0"]) - 1.0) * 100.0) if float(om["npe_ltp0"]) > 0 else 0.0,
        }

    vol_arr.sort(reverse=True)
    vol_rank = {sym: rk for rk, (_, sym) in enumerate(vol_arr, 1)}

    # 3. Stage 1 (09:30-12:30): Arm qualifying Squeeze stocks
    if "09:30" <= cut_hm <= "12:30":
        for sym, m in cur_metrics.items():
            if sym in armed or sym in confirmed:
                continue
            om = open_meta[sym]
            pdh, pdc = float(om.get("pdh") or 0.0), float(om.get("pdc") or 0.0)
            if pdh <= 0 or pdc <= 0 or m["sp"] <= pdh or float(om["pcr0"]) > 1.00:
                continue
            ret_pdc = (m["sp"] / pdc - 1.0) * 100.0
            if not (0.5 <= ret_pdc <= 4.3):
                continue
            vr = vol_rank.get(sym, 999)
            if (
                m["nce_chg"] <= -3.0
                and m["ce15_chg"] <= 0.0
                and m["npe_chg"] >= 15.0
                and m["npe_ltp_chg"] <= -10.0
                and vr <= 10
                and m["vo"] >= 0.8
            ):
                armed[sym] = {
                    "sym": sym,
                    "status": "ARMED",
                    "arm_hm": cut_hm,
                    "vo": round(m["vo"], 2),
                    "vr": vr,
                }

    # 4. Stage 2 (09:45-14:15): Confirm armed stocks on 5m Price Action (SuperTrend + VWAP + 30m Breakout + CLV >= 0.65)
    if "09:45" <= cut_hm <= "14:15" and len(confirmed) < MAX_CONFIRMED_PER_DAY:
        ready = []
        for sym, ainfo in list(armed.items()):
            if sym in confirmed:
                continue
            m = cur_metrics.get(sym)
            om = open_meta.get(sym)
            if not m or not om:
                continue
            bars = _normalize_bars((bar_hist or {}).get(sym))
            # Append current completed candle if not yet in bar_hist
            cnd = (candles or {}).get(sym)
            if isinstance(cnd, dict) and cnd.get("close"):
                c_hm = str(cnd.get("time") or cut_hm)[:5]
                if not bars or bars[-1][0] != c_hm:
                    cl = float(cnd["close"])
                    bars.append((
                        c_hm,
                        float(cnd.get("open") or cl),
                        float(cnd.get("high") or cl),
                        float(cnd.get("low") or cl),
                        cl,
                        float(cnd.get("volume") or 0.0),
                    ))
            if len(bars) < 7:
                continue
            last_hm, o, h, l, cl, _ = bars[-1]
            st_bull = _compute_supertrend_bull(bars, period=10, mult=3.0)
            cum_pv = sum(((b[2] + b[3] + b[4]) / 3.0) * b[5] for b in bars)
            cum_v = sum(b[5] for b in bars)
            vwap = (cum_pv / cum_v) if cum_v > 0 else cl
            clv = ((cl - l) / (h - l)) if (h - l) > 0 else 0.5
            prev6_hi = max(b[2] for b in bars[-7:-1])
            day_hi_prev = max(b[2] for b in bars[:-1])
            pdh, pdc = float(om.get("pdh") or 0.0), float(om.get("pdc") or cl)
            cur_ret = (cl / pdc - 1.0) * 100.0

            if (
                st_bull
                and cl > vwap
                and cl > pdh
                and cl > o
                and clv >= 0.65
                and (cl > prev6_hi or cl > day_hi_prev)
                and m["nce_chg"] <= -2.0
                and m["npe_chg"] >= 15.0
                and cur_ret <= 5.5
            ):
                ready.append((float(ainfo.get("vo") or 0.0), sym, ainfo, cl, cur_ret))

        ready.sort(reverse=True)
        for _, sym, ainfo, cl, cur_ret in ready:
            if len(confirmed) >= MAX_CONFIRMED_PER_DAY:
                break
            confirmed[sym] = {
                "sym": sym,
                "status": "CONFIRMED",
                "arm_hm": ainfo["arm_hm"],
                "trig_hm": cut_hm,
                "entry": round(cl, 2),
                "ret_pct": round(cur_ret, 2),
            }

    _save_atomic(root / f"squeeze_{day}.json", _sqz_state)
    return public_payload()
