"""Dynamic Cross-Sectional RVOL Surge (P >= 97, Log-MAD Z-score) live engine for VM2 (ocelot.service).

Zero external dependencies (stdlib only, uses ocelot's existing httpx AsyncClient).
Fail-open, bounded atomic JSON state in rvol_surge_data/YYYY-MM-DD.json.

Two live modes:
  1. 5m Confirmed (`on_cut`): runs on every 5m cut (09:35..12:35 for bars 09:30..12:30,
     plus MTM/MFE/MAE tracking through 15:25). Stamps inline badges onto the Rusty
     snapshot before publish_rusty, writes local state (read by telegram-signals.service
     for A+ alerts), and publishes compact ORDS doc `source="rvol_surge"`.
  2. Per-Tick Forming (`tick_forming`): runs inside ocelot's 15s idle loop (09:30..12:30)
     after 60s elapsed in the forming 5m bar. Polls VM1 chart-stream `/active-bars`
     (~10 KB), computes pace-projected cross-sectional P97 & Z_rvol, updates local state,
     and publishes compact ORDS doc `source="rvol_surge_live"`.
"""
from __future__ import annotations

import json
import math
import os
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(os.environ.get("RVOL_SURGE_DATA_DIR", str(Path(__file__).with_name("rvol_surge_data"))))
VM1_ACTIVE_BARS_URL = os.environ.get("VM1_ACTIVE_BARS_URL", "https://140.238.241.210.sslip.io/active-bars")

WINDOW_START = "09:30"
WINDOW_END = "12:30"
PCT_THRESHOLD = 97.0
SURGE_MIN = 2.0
BODY_MIN = 0.80
BAR_RET_MIN_PCT = 0.30
DIST_EXT_MAX_PCT = 0.25
RFAC_MIN = 1.0
FORMING_MIN_ELAPSED = 60
FORMING_MAX_ELAPSED = 285
FORMING_RAW_RVOL_MIN = 1.5
FORMING_MIN_BARS = 30
MAX_CONFIRMED_PER_DAY = 60
MAX_FORMING_ITEMS = 12
SL_PCT = 0.75
T1_PCT = 1.50
T2_PCT = 2.00

_state: dict[str, Any] = {
    "day": None,
    "confirmed": [],
    "confirmed_syms": {},
    "forming": [],
    "forming_meta": {},
    "regime": {},
    "debug": {},
    "last_forming_pub_ts": 0.0,
    "last_forming_sig": "",
    "last_forming_poll_ts": 0.0,
}


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _save_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    body = json.dumps(data, separators=(",", ":"), allow_nan=False)
    with tmp.open("w", encoding="utf-8") as f:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_day_state(day: str, root: Path = ROOT) -> None:
    if _state["day"] == day:
        return
    _state["day"] = day
    _state["confirmed"] = []
    _state["confirmed_syms"] = {}
    _state["forming"] = []
    _state["forming_meta"] = {}
    _state["regime"] = {}
    _state["debug"] = {}
    _state["last_forming_pub_ts"] = 0.0
    _state["last_forming_sig"] = ""
    _state["last_forming_poll_ts"] = 0.0

    p = root / f"{day}.json"
    if p.exists() and p.stat().st_size <= 500_000:
        try:
            saved = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("date") == day:
                conf = saved.get("confirmed")
                if isinstance(conf, list):
                    _state["confirmed"] = conf[:MAX_CONFIRMED_PER_DAY]
                    _state["confirmed_syms"] = {
                        str(c.get("sym", "")).upper(): c
                        for c in _state["confirmed"]
                        if isinstance(c, dict) and c.get("sym")
                    }
                if isinstance(saved.get("regime"), dict):
                    _state["regime"] = saved["regime"]
                if isinstance(saved.get("forming"), list):
                    _state["forming"] = saved["forming"][:MAX_FORMING_ITEMS]
                if isinstance(saved.get("forming_meta"), dict):
                    _state["forming_meta"] = saved["forming_meta"]
                if isinstance(saved.get("debug"), dict):
                    _state["debug"] = saved["debug"]
        except Exception:
            pass


def _state_doc(day: str, now_ts: float | None = None) -> dict:
    return {
        "source": "rvol_surge",
        "cap": "RVOL_SURGE",
        "sig_date": day.replace("-", ""),
        "date": day,
        "ts": round(now_ts if now_ts is not None else time.time(), 3),
        "regime": _state["regime"],
        "confirmed": _state["confirmed"],
        "forming": _state["forming"],
        "forming_meta": _state["forming_meta"],
        "debug": _state["debug"],
    }


def _slot_avg(rvol_history: dict, sym: str, hm: str) -> float | None:
    day_map = rvol_history.get(sym)
    if not isinstance(day_map, dict):
        return None
    vals = [
        float(bars[hm])
        for bars in day_map.values()
        if isinstance(bars, dict) and _finite(bars.get(hm)) and float(bars[hm]) >= 0
    ]
    if not vals:
        return None
    total = sum(vals)
    return (total / len(vals)) if total > 0 else None


def _prior3_median_rvol(rvol_history: dict, rvol_today: dict, sym: str, cur_hm: str) -> float:
    bars_today = rvol_today.get(sym)
    if not isinstance(bars_today, dict):
        return 0.0
    prior_hms = sorted(hm for hm in bars_today.keys() if "09:15" <= hm < cur_hm)[-3:]
    if len(prior_hms) < 3:
        return 0.0
    rvols = []
    for hm in prior_hms:
        v = bars_today.get(hm)
        avg = _slot_avg(rvol_history, sym, hm)
        if _finite(v) and avg and avg > 0:
            rvols.append(float(v) / avg)
        else:
            rvols.append(0.0)
    return statistics.median(rvols) if rvols else 0.0


def compute_cross_section(rvol_map: dict[str, float]) -> dict[str, Any]:
    """Compute causal cross-sectional median, P97, log-MAD Z-score, and percentile."""
    vals = sorted(float(v) for v in rvol_map.values() if _finite(v) and v > 0)
    n = len(vals)
    if n == 0:
        return {"n": 0, "med": 0.0, "p97": 0.0, "lmed": 0.0, "mad": 0.15, "vals": []}
    med = statistics.median(vals)
    p97 = vals[min(n - 1, int((PCT_THRESHOLD / 100.0) * n))]
    lvals = [math.log(max(x, 0.05)) for x in vals]
    lmed = statistics.median(lvals)
    mad = max(statistics.median([abs(x - lmed) for x in lvals]), 0.15)
    return {"n": n, "med": med, "p97": p97, "lmed": lmed, "mad": mad, "vals": vals}


def score_rvol_against_cs(rv: float, cs: dict[str, Any]) -> tuple[float, float]:
    """Return (percentile 0..100, robust log-MAD Z-score) for rv against cs."""
    vals = cs["vals"]
    n = cs["n"]
    if n == 0 or rv <= 0:
        return 0.0, 0.0
    lo, hi = 0, n
    while lo < hi:
        mid = (lo + hi) // 2
        if vals[mid] <= rv:
            lo = mid + 1
        else:
            hi = mid
    pct = (lo / n) * 100.0
    z = (math.log(max(rv, 0.05)) - cs["lmed"]) / (1.4826 * cs["mad"])
    return pct, z


def _compute_rfac_ranks(rfac_store, live_closes: dict[str, float] | None = None) -> dict[str, int]:
    """Rank symbols by running peak R.Fac descending."""
    denoms = getattr(rfac_store, "denoms", None) or {}
    today = getattr(rfac_store, "today", None) or {}
    pairs: list[tuple[float, str]] = []
    for sym, rec in today.items():
        if not isinstance(rec, dict):
            continue
        den = denoms.get(sym)
        o20 = rec.get("o20")
        if not (_finite(den) and den > 0 and _finite(o20) and o20 > 0):
            continue
        pk = float(rec.get("pk") or 0.0)
        if live_closes and sym in live_closes:
            mv = abs(live_closes[sym] - float(o20))
            if mv > pk:
                pk = mv
        elif _finite(rec.get("last_c")):
            mv = abs(float(rec["last_c"]) - float(o20))
            if mv > pk:
                pk = mv
        pairs.append((pk / float(den), sym))
    pairs.sort(key=lambda x: x[0], reverse=True)
    return {sym: rk for rk, (_, sym) in enumerate(pairs, 1)}


def _ob_count(rfac_store, sym: str, side: str, ref_price: float, day_h: float, day_l: float) -> tuple[int | None, float | None]:
    if side == "BULL":
        rl = (getattr(rfac_store, "supply_r", None) or {}).get(sym)
        if rl is None:
            return None, None
        ref = max(ref_price, day_h)
        ov = [lv for lv in rl if lv > ref]
        return len(ov), (ov[0] if ov else None)
    sl = (getattr(rfac_store, "supply_s", None) or {}).get(sym)
    if sl is None:
        return None, None
    ref = min(ref_price, day_l)
    ov = [lv for lv in sl if lv < ref]
    return len(ov), (ov[0] if ov else None)


def evaluate_bar_batch(
    *,
    day: str,
    bar_hm: str,
    cut_hm: str,
    bars: dict[str, dict[str, float]],
    rvol_history: dict,
    rvol_today: dict,
    rfac_store,
    already_confirmed: set[str],
    pace_factor: float = 1.0,
    is_forming: bool = False,
) -> tuple[list[dict], dict, dict]:
    """Pure causal evaluation of a cross-section of bars (completed 5m or forming intrabar).

    Returns (matches, regime_dict, debug_dict).
    """
    rvol_map: dict[str, float] = {}
    raw_rvol_map: dict[str, float] = {}
    live_closes: dict[str, float] = {}

    for sym, b in bars.items():
        vol = b.get("volume")
        c = b.get("close")
        if _finite(c) and c > 0:
            live_closes[sym] = float(c)
        if not (_finite(vol) and vol > 0):
            continue
        avg = _slot_avg(rvol_history, sym, bar_hm)
        if not (avg and avg > 0):
            continue
        raw_rv = float(vol) / avg
        raw_rvol_map[sym] = raw_rv
        rvol_map[sym] = raw_rv * pace_factor

    cs = compute_cross_section(rvol_map)
    regime = {
        "bar_hm": bar_hm,
        "cut": cut_hm,
        "n_rvol": cs["n"],
        "mkt_med": round(cs["med"], 2),
        "live_p97": round(cs["p97"], 2),
    }
    if cs["n"] < FORMING_MIN_BARS:
        return [], regime, {"status": "insufficient_bars", "n_rvol": cs["n"], "bar_hm": bar_hm}

    rank_map = _compute_rfac_ranks(rfac_store, live_closes=live_closes)
    denoms = getattr(rfac_store, "denoms", None) or {}
    today_map = getattr(rfac_store, "today", None) or {}

    matches: list[dict] = []
    top_rvol_syms = sorted(rvol_map.items(), key=lambda x: x[1], reverse=True)[:10]
    rejects: list[dict] = []

    for sym, rv in sorted(rvol_map.items(), key=lambda x: x[1], reverse=True):
        pct, z = score_rvol_against_cs(rv, cs)
        if pct < PCT_THRESHOLD:
            continue
        raw_rv = raw_rvol_map.get(sym, rv)
        b = bars[sym]
        o, h, l, c = b.get("open"), b.get("high"), b.get("low"), b.get("close")
        reason = None
        if sym in already_confirmed:
            reason = "already_confirmed"
        elif is_forming and raw_rv < FORMING_RAW_RVOL_MIN:
            reason = f"raw_rvol<{FORMING_RAW_RVOL_MIN}"
        elif not all(_finite(x) and x > 0 for x in (o, h, l, c)):
            reason = "bad_ohlc"
        else:
            o, h, l, c = float(o), float(h), float(l), float(c)
            rng = h - l
            rec = today_map.get(sym) or {}
            o20 = rec.get("o20")
            den = denoms.get(sym)
            if rng <= 0:
                reason = "zero_range"
            elif not (_finite(o20) and o20 > 0 and _finite(den) and den > 0):
                reason = "no_rfac_anchor"
            else:
                o20, den = float(o20), float(den)
                rfac_c = abs(c - o20) / den
                body = abs(c - o) / rng
                bar_ret = abs(c - o) / o * 100.0
                side = "BULL" if c >= o20 else "BEAR"
                day_h = max(float(rec.get("day_h") or h), h)
                day_l = min(float(rec.get("day_l") or l), l)
                dist_ext = ((day_h - c) / c * 100.0) if side == "BULL" else ((c - day_l) / c * 100.0)
                prev3 = _prior3_median_rvol(rvol_history, rvol_today, sym, bar_hm)
                surge_mult = (rv / prev3) if prev3 > 0 else 99.0

                if rfac_c < RFAC_MIN:
                    reason = f"rfac_c={rfac_c:.2f}<1"
                elif (side == "BULL" and c <= o) or (side == "BEAR" and c >= o):
                    reason = "candle_against_o20"
                elif body < BODY_MIN:
                    reason = f"body={body:.2f}<{BODY_MIN}"
                elif bar_ret < BAR_RET_MIN_PCT:
                    reason = f"ret={bar_ret:.2f}%<{BAR_RET_MIN_PCT}%"
                elif dist_ext > DIST_EXT_MAX_PCT:
                    reason = f"dist_ext={dist_ext:.2f}%>{DIST_EXT_MAX_PCT}%"
                elif surge_mult < SURGE_MIN:
                    reason = f"surge={surge_mult:.2f}x<{SURGE_MIN}x"
                else:
                    ob_cnt, ob_px = _ob_count(rfac_store, sym, side, c, day_h, day_l)
                    rk = rank_map.get(sym, 999)
                    # 6-month (130-day) walk-forward proven A+ gate: strictly 0-OB Clear Sky (PF 1.25 / Trail 1.31)
                    a_plus = ob_cnt == 0
                    super_ap = (ob_cnt == 0) and (z >= 3.0)
                    sl_px = round(c * (1.0 - SL_PCT / 100.0) if side == "BULL" else c * (1.0 + SL_PCT / 100.0), 2)
                    t1_px = round(c * (1.0 + T1_PCT / 100.0) if side == "BULL" else c * (1.0 - T1_PCT / 100.0), 2)
                    t2_px = round(c * (1.0 + T2_PCT / 100.0) if side == "BULL" else c * (1.0 - T2_PCT / 100.0), 2)
                    matches.append({
                        "date": day,
                        "sym": sym,
                        "side": side,
                        "bar_hm": bar_hm,
                        "cut": cut_hm,
                        "entry": round(c, 2),
                        "ltp": round(c, 2),
                        "rvol": round(rv, 1),
                        "raw_rvol": round(raw_rv, 1),
                        "p97": round(cs["p97"], 1),
                        "pct": round(pct, 1),
                        "z": round(z, 2),
                        "surge": round(min(surge_mult, 99.9), 1),
                        "rfac": round(rfac_c, 2),
                        "rfac_rank": rk,
                        "body": round(body, 2),
                        "bar_ret": round(bar_ret, 2),
                        "dist_ext": round(dist_ext, 2),
                        "ob_cnt": ob_cnt,
                        "ob_px": ob_px,
                        "a_plus": a_plus,
                        "super_ap": super_ap,
                        "sl_px": sl_px,
                        "t1_px": t1_px,
                        "t2_px": t2_px,
                        "ret_pct": 0.0,
                        "mfe_pct": 0.0,
                        "mae_pct": 0.0,
                        "mfe_hm": bar_hm,
                        "status": "FORMING" if is_forming else "CONFIRMED",
                    })
        if reason and len(rejects) < 8:
            rejects.append({"sym": sym, "rvol": round(rv, 1), "z": round(z, 2), "reason": reason})

    debug = {
        "bar_hm": bar_hm,
        "cut": cut_hm,
        "n_rvol": cs["n"],
        "live_p97": round(cs["p97"], 2),
        "mkt_med": round(cs["med"], 2),
        "top_rvol": [[s, round(v, 1)] for s, v in top_rvol_syms[:5]],
        "p97_rejects": rejects,
        "matched": [m["sym"] for m in matches],
    }
    return matches, regime, debug


def _update_mtm(confirmed: list[dict], candles: dict[str, dict], expected_hm: str) -> None:
    """Update live LTP, return%, MFE%, MAE% on today's already-confirmed signals."""
    for sig in confirmed:
        if sig.get("bar_hm") == expected_hm:
            continue
        sym = sig.get("sym")
        cnd = candles.get(sym) if isinstance(candles, dict) else None
        if not isinstance(cnd, dict) or cnd.get("time") != expected_hm:
            continue
        entry = sig.get("entry")
        h, l, c = cnd.get("high"), cnd.get("low"), cnd.get("close")
        if not all(_finite(x) and x > 0 for x in (entry, h, l, c)):
            continue
        entry, h, l, c = float(entry), float(h), float(l), float(c)
        if sig.get("side") == "BULL":
            ret = (c - entry) / entry * 100.0
            bar_mfe = (h - entry) / entry * 100.0
            bar_mae = (l - entry) / entry * 100.0
        else:
            ret = (entry - c) / entry * 100.0
            bar_mfe = (entry - l) / entry * 100.0
            bar_mae = (entry - h) / entry * 100.0
        sig["ltp"] = round(c, 2)
        sig["ret_pct"] = round(ret, 2)
        if bar_mfe > float(sig.get("mfe_pct") or 0.0):
            sig["mfe_pct"] = round(bar_mfe, 2)
            sig["mfe_hm"] = expected_hm
        if bar_mae < float(sig.get("mae_pct") or 0.0):
            sig["mae_pct"] = round(bar_mae, 2)


def stamp_doc_rows(doc: dict, confirmed_syms: dict[str, dict]) -> None:
    """Stamp compact inline surge badge fields onto Rusty snapshot rows."""
    if not isinstance(doc, dict) or not confirmed_syms:
        return
    stamped = False
    for side in ("bull", "bear"):
        for row in doc.get(side, []):
            if not isinstance(row, dict):
                continue
            sym = str(row.get("s", "")).strip().upper()
            sig = confirmed_syms.get(sym)
            if not sig:
                continue
            row["rs_t"] = sig["bar_hm"]
            row["rs_z"] = sig["z"]
            row["rs_p97"] = sig["p97"]
            row["rs_ap"] = 1 if sig.get("a_plus") else 0
            stamped = True
    if stamped:
        doc["rs_v"] = 1


def _get_stores(day: str):
    import rusty_rfac
    import rusty_rvol

    rvol_store = getattr(rusty_rvol, "_store", None)
    if rvol_store is None:
        rvol_store = rusty_rvol.Store()
        rusty_rvol._store = rvol_store
    rvol_store.start(day)

    rfac_store = getattr(rusty_rfac, "_store", None)
    if rfac_store is None:
        rfac_store = rusty_rfac.Store()
        rusty_rfac._store = rfac_store
    rfac_store.start(day)
    return rvol_store, rfac_store


async def _publish_ords(client, cfg: dict, ords_token_fn, payload: dict) -> str:
    body = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    if len(body) > 150_000:
        return "over_budget"
    tok = await ords_token_fn(client, cfg)
    r = await client.post(
        cfg["base"] + cfg["path"],
        content=body,
        headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"},
        timeout=10,
    )
    return "ok" if r.status_code in (200, 201) else f"http_{r.status_code}"


def enrich_and_record(
    cut_ts: datetime,
    doc: dict,
    candles: dict | None,
    rvol_store,
    rfac_store,
    root: Path = ROOT,
) -> tuple[dict, int]:
    """Synchronous core of on_cut (easy to unit test without network). Returns (state_doc, new_count)."""
    day = cut_ts.strftime("%Y-%m-%d")
    cut_hm = cut_ts.strftime("%H:%M")
    expected_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")
    _load_day_state(day, root=root)

    candles = candles or {}
    # 1. Update MTM on previously confirmed signals
    _update_mtm(_state["confirmed"], candles, expected_hm)

    # 2. Evaluate new confirmed signals strictly inside 09:30..12:30 bar window
    new_count = 0
    if WINDOW_START <= expected_hm <= WINDOW_END:
        bar_map = {
            str(sym).strip().upper(): cnd
            for sym, cnd in candles.items()
            if isinstance(cnd, dict) and cnd.get("time") == expected_hm
        }
        matches, regime, debug = evaluate_bar_batch(
            day=day,
            bar_hm=expected_hm,
            cut_hm=cut_hm,
            bars=bar_map,
            rvol_history=rvol_store.history,
            rvol_today=rvol_store.today,
            rfac_store=rfac_store,
            already_confirmed=set(_state["confirmed_syms"].keys()),
            pace_factor=1.0,
            is_forming=False,
        )
        _state["regime"] = regime
        _state["debug"] = debug
        for m in matches:
            if len(_state["confirmed"]) >= MAX_CONFIRMED_PER_DAY:
                break
            sym = m["sym"]
            if sym in _state["confirmed_syms"]:
                continue
            _state["confirmed"].append(m)
            _state["confirmed_syms"][sym] = m
            new_count += 1

    # Clear forming strip on completed 5m cut (new bar just started)
    _state["forming"] = []
    _state["last_forming_sig"] = ""

    # 3. Stamp inline badges onto Rusty snapshot rows before publish_rusty
    stamp_doc_rows(doc, _state["confirmed_syms"])

    # 4. Atomically persist local state (read by telegram-signals.service for A+ alerts)
    sdoc = _state_doc(day)
    _save_atomic(root / f"{day}.json", sdoc)
    return sdoc, new_count


async def on_cut(client, cut_ts: datetime, doc: dict, candles: dict | None, cfg: dict, ords_token_fn) -> str:
    """Fail-open 5m cut hook called from ocelot.py right BEFORE publish_rusty."""
    day = cut_ts.strftime("%Y-%m-%d")
    rvol_store, rfac_store = _get_stores(day)
    sdoc, new_count = enrich_and_record(cut_ts, doc, candles, rvol_store, rfac_store, root=ROOT)

    # Publish confirmed state to ORDS whenever inside window or we have confirmed signals
    expected_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")
    pub = "skip"
    if (WINDOW_START <= expected_hm <= WINDOW_END) or sdoc["confirmed"]:
        pub = await _publish_ords(client, cfg, ords_token_fn, sdoc)
    return f"ok(bar={expected_hm},new={new_count},tot={len(sdoc['confirmed'])},p97={sdoc['regime'].get('live_p97')},ords={pub})"


def evaluate_forming_payload(
    now_ist: datetime,
    vm1_payload: dict,
    rvol_store,
    rfac_store,
    root: Path = ROOT,
) -> tuple[list[dict], dict, dict]:
    """Synchronous core of per-tick forming evaluation (easy to unit test)."""
    day = now_ist.strftime("%Y-%m-%d")
    _load_day_state(day, root=root)

    bar_min = (now_ist.minute // 5) * 5
    bar_hm = f"{now_ist.hour:02d}:{bar_min:02d}"
    cut_hm = now_ist.strftime("%H:%M")
    elapsed = (now_ist.minute - bar_min) * 60 + now_ist.second

    if not (WINDOW_START <= bar_hm <= WINDOW_END):
        return [], {}, {"status": "outside_window", "bar_hm": bar_hm}
    if elapsed < FORMING_MIN_ELAPSED or elapsed > FORMING_MAX_ELAPSED:
        return [], {}, {"status": "elapsed_guard", "bar_hm": bar_hm, "elapsed": elapsed}
    if not isinstance(vm1_payload, dict) or vm1_payload.get("recovering"):
        return [], {}, {"status": "vm1_recovering", "bar_hm": bar_hm}

    bar_start_dt = now_ist.replace(minute=bar_min, second=0, microsecond=0)
    expected_epoch = int(bar_start_dt.timestamp())

    bars: dict[str, dict[str, float]] = {}
    for row in vm1_payload.get("bars") or []:
        if not isinstance(row, list) or len(row) < 7:
            continue
        sym = str(row[0] or "").strip().upper()
        b_epoch = int(row[1]) if _finite(row[1]) else 0
        if not sym or b_epoch != expected_epoch:
            continue
        bars[sym] = {
            "open": float(row[2]),
            "high": float(row[3]),
            "low": float(row[4]),
            "close": float(row[5]),
            "volume": float(row[6]),
        }

    pace_factor = min(5.0, 300.0 / max(FORMING_MIN_ELAPSED, elapsed))
    matches, regime, debug = evaluate_bar_batch(
        day=day,
        bar_hm=bar_hm,
        cut_hm=cut_hm,
        bars=bars,
        rvol_history=rvol_store.history,
        rvol_today=rvol_store.today,
        rfac_store=rfac_store,
        already_confirmed=set(_state["confirmed_syms"].keys()),
        pace_factor=pace_factor,
        is_forming=True,
    )
    for m in matches:
        m["elapsed_sec"] = elapsed
        m["secs_left"] = max(0, 300 - elapsed)
        m["detected_at"] = now_ist.strftime("%H:%M:%S")

    meta = {
        "bar_hm": bar_hm,
        "at": now_ist.strftime("%H:%M:%S"),
        "elapsed": elapsed,
        "secs_left": max(0, 300 - elapsed),
        "n_bars": len(bars),
        "live_p97": regime.get("live_p97"),
        "mkt_med": regime.get("mkt_med"),
        "vm1_ok": True,
    }
    return matches[:MAX_FORMING_ITEMS], meta, debug


async def tick_forming(client, cfg: dict, ords_token_fn) -> str | None:
    """Fail-open per-tick forming surge checker called from ocelot.py's 15s idle loop."""
    now = datetime.now(IST)
    hm = now.strftime("%H:%M")
    if hm < WINDOW_START or hm > "12:34":
        return None
    bar_min = (now.minute // 5) * 5
    bar_hm = f"{now.hour:02d}:{bar_min:02d}"
    elapsed = (now.minute - bar_min) * 60 + now.second
    if not (WINDOW_START <= bar_hm <= WINDOW_END):
        return None
    if elapsed < FORMING_MIN_ELAPSED or elapsed > FORMING_MAX_ELAPSED:
        return None

    now_ts = time.time()
    if now_ts - float(_state["last_forming_poll_ts"] or 0.0) < 12.0:
        return None
    _state["last_forming_poll_ts"] = now_ts

    day = now.strftime("%Y-%m-%d")
    _load_day_state(day, root=ROOT)

    try:
        rvol_store, rfac_store = _get_stores(day)
    except Exception:
        return None
    if not getattr(rfac_store, "today", None):
        return None

    try:
        r = await client.get(VM1_ACTIVE_BARS_URL, timeout=4)
        if r.status_code != 200:
            _state["forming_meta"] = {"at": now.strftime("%H:%M:%S"), "vm1_ok": False, "err": f"http_{r.status_code}"}
            return f"vm1_http_{r.status_code}"
        vm1_payload = r.json()
    except Exception as exc:
        _state["forming_meta"] = {"at": now.strftime("%H:%M:%S"), "vm1_ok": False, "err": type(exc).__name__}
        return f"vm1_err_{type(exc).__name__}"

    matches, meta, debug = evaluate_forming_payload(now, vm1_payload, rvol_store, rfac_store, root=ROOT)
    _state["forming"] = matches
    _state["forming_meta"] = meta
    _state["debug"]["last_forming"] = debug

    sdoc = _state_doc(day, now_ts=now_ts)
    _save_atomic(ROOT / f"{day}.json", sdoc)

    # Publish compact live forming doc to ORDS only when changed or every 30s while active
    sig = "|".join(f"{m['sym']}:{m['side']}:{m['bar_hm']}" for m in matches)
    prev_sig = _state["last_forming_sig"]
    should_pub = (sig != prev_sig) or (bool(matches) and (now_ts - float(_state["last_forming_pub_ts"] or 0.0) >= 30.0))
    if not should_pub:
        return None

    live_doc = {
        "source": "rvol_surge_live",
        "cap": "RVOL_SURGE_LIVE",
        "sig_date": day.replace("-", ""),
        "date": day,
        "ts": round(now_ts, 3),
        "forming": matches,
        "forming_meta": meta,
    }
    pub = await _publish_ords(client, cfg, ords_token_fn, live_doc)
    _state["last_forming_sig"] = sig
    _state["last_forming_pub_ts"] = now_ts
    return f"forming({meta.get('bar_hm')}+{elapsed}s,n={len(matches)},p97={meta.get('live_p97')},ords={pub})"
