"""Neo live scanner engine (Live ATM Strike-Flip D2 — Strict Flip -10% / +20% + Slot-RF Top 50).

Runs fail-open inside ocelot.py on every 5m cut using in-memory `candles` and `chain_rows`:
  - Preloads prior-day PDH/PDL, Slot-RF medians, and 20d same-slot RVOL off-loop once per session.
  - Anchors fixed-strike front-expiry OI at 09:15 (persisted to disk for mid-day restart resilience).
  - Evaluates strictly causal first-PD-break + volume surge + strict fixed-strike OI flip + Slot-RF Top 50.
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

OCELOT_DIR = Path(os.environ.get("OCELOT_DIR", "/home/ubuntu/ocelot"))
PB_DIR = OCELOT_DIR / "rusty_pullback_data"
PALLAS_DIR = Path(os.environ.get("PALLAS_DIR", "/home/ubuntu/pallas/input"))
ROOT = OCELOT_DIR / "neo_data"

ENTRY_START = "09:30"
ENTRY_END = "14:30"
MIN_RVOL = 2.0
MIN_BODY = 0.60
MIN_TURN_CR = 3.0
MIN_BAR_RET = 0.30
MAX_BAR_RET = 1.50
MIN_BASE_OI = 5000
DEF_UNWIND_MAX = -10.0
ATK_SURGE_MIN = 20.0
MAX_SRF_RANK = 50

BarTuple = tuple[float, float, float, float, float]

_state: dict[str, Any] = {
    "day": None,
    "pdhl": {},           # sym -> (pdh, pdl)
    "slot_disps": {},     # sym -> {hm: median_disp}
    "slot_vols": {},      # sym -> {hm: mean_vol}
    "rvol_hist": {},      # sym -> {day: {hm: vol}}
    "live_bars": {},      # sym -> {hm: (o, h, l, c, v)}
    "o20": {},            # sym -> 09:20 open (persisted for mid-morning restart safety)
    "oi_0915": {},        # sym -> (exp, {(k, leg): oi})
    "checked_keys": set(),  # (sym, side) first-PD-break anti-chase lockout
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


def extract_front_chain_map(chain_rows: list | None) -> dict[str, tuple[str, dict[tuple[float, str], float]]]:
    """Filter ocelot chain_rows strictly to front expiry per symbol: sym -> (front_exp, {(k, leg): oi})."""
    if not chain_rows:
        return {}
    by_sym_exp: dict[str, dict[str, dict[tuple[float, str], float]]] = {}
    for r in chain_rows:
        try:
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


def _warm_prior_state(day: str, pb_dir: Path = PB_DIR) -> None:
    """Load prior-day PDH/PDL, Slot-RF medians, fallback slot volumes, and 20d RVOL history once per day."""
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
    disp_lists: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    vol_lists: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))

    prev_day = prior_files[-1].name[3:13] if prior_files else ""
    for fp in prior_files:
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
                pdhl[sym] = (max(b[1] for b in bmap.values()), min(b[2] for b in bmap.values()))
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
                oi_0915 = _load_pallas_snap(pallas_0915)
            except Exception:
                oi_0915 = {}

    signals: list[dict[str, Any]] = []
    signal_keys: set[tuple[str, str]] = set()
    checked_keys: set[tuple[str, str]] = set()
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
                    if "09:20" in parsed and su not in o20_map:
                        o20_map[su] = parsed["09:20"][0]
        except Exception:
            pass

    _state.update({
        "day": day,
        "pdhl": pdhl,
        "slot_disps": slot_disps,
        "slot_vols": slot_vols,
        "rvol_hist": rvol_hist,
        "live_bars": live_bars,
        "o20": o20_map,
        "oi_0915": oi_0915,
        "checked_keys": checked_keys,
        "signal_keys": signal_keys,
        "signals": signals,
    })


def _slot_rvol(sym: str, hm: str, vol: float) -> float:
    if not _finite(vol) or vol <= 0:
        return 0.0
    h_sym = (_state.get("rvol_hist") or {}).get(sym) or {}
    if isinstance(h_sym, dict) and h_sym:
        # Primary: rusty_rvol.Store.history shape {day: {hm: vol}}
        samples: list[float] = []
        for v_day in h_sym.values():
            if isinstance(v_day, dict):
                sv = v_day.get(hm)
                if _finite(sv) and float(sv) > 0:
                    samples.append(float(sv))
        if samples:
            return vol / (sum(samples) / len(samples))
        # Direct hm-keyed fallback
        h_slot = h_sym.get(hm)
        if isinstance(h_slot, dict) and h_slot:
            vals = [float(x) for x in h_slot.values() if _finite(x) and float(x) > 0]
            if vals:
                return vol / (sum(vals) / len(vals))
        elif _finite(h_slot) and float(h_slot) > 0:
            return vol / float(h_slot)
    avg_fb = ((_state.get("slot_vols") or {}).get(sym) or {}).get(hm, 0.0)
    return (vol / avg_fb) if avg_fb > 0 else 0.0


def evaluate_cut_bars(
    day: str,
    bar_hm: str,
    live_bars: dict[str, dict[str, BarTuple]],
    live_chain: dict[str, tuple[str, dict[tuple[float, str], float]]],
) -> list[dict[str, Any]]:
    """Pure synchronous evaluation of one confirmed 5m bar_hm. Returns newly fired signals."""
    # Update MFE/MAE on already-emitted signals strictly from bars > signal.hm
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

    if not (ENTRY_START <= bar_hm <= ENTRY_END):
        return []

    # Compute cross-sectional Slot-RF rank at bar_hm
    srf_scores: list[tuple[float, str]] = []
    o20_cache = _state.get("o20") or {}
    for sym, bmap in live_bars.items():
        if bar_hm not in bmap:
            continue
        o20 = bmap["09:20"][0] if "09:20" in bmap else float(o20_cache.get(sym, 0.0))
        c = bmap[bar_hm][3]
        if o20 <= 0:
            continue
        med = ((_state.get("slot_disps") or {}).get(sym) or {}).get(bar_hm, 0.0)
        srf = (abs(c - o20) / med) if med > 1e-6 else 0.0
        srf_scores.append((srf, sym))
    srf_scores.sort(key=lambda x: -x[0])
    srf_rank = {sym: idx + 1 for idx, (_, sym) in enumerate(srf_scores)}
    srf_val = {sym: val for val, sym in srf_scores}

    pdhl = _state["pdhl"]
    oi_0915 = _state["oi_0915"]
    new_sigs: list[dict[str, Any]] = []

    for sym, bmap in sorted(live_bars.items()):
        if bar_hm not in bmap or sym not in pdhl or sym not in oi_0915 or sym not in live_chain:
            continue
        o, h, l, c, v = bmap[bar_hm]
        rng = h - l
        if rng <= 0 or o <= 0:
            continue

        rv = _slot_rvol(sym, bar_hm, v)
        body = abs(c - o) / rng
        turn_cr = c * v / 1e7
        bar_ret = abs(c - o) / o * 100.0
        if not (rv >= MIN_RVOL and body >= MIN_BODY and turn_cr >= MIN_TURN_CR and MIN_BAR_RET <= bar_ret <= MAX_BAR_RET):
            continue

        side = "BULL" if c > o else "BEAR"
        key = (sym, side)
        if key in _state["checked_keys"] or key in _state["signal_keys"]:
            continue

        pdh, pdl = pdhl[sym]
        if not ((c > pdh) if side == "BULL" else (c < pdl)):
            continue

        exp0, smap0 = oi_0915[sym]
        exp_n, smap_n = live_chain[sym]
        if exp0 and exp_n and exp0 != exp_n:
            continue

        # Fixed-strike intersection within +/- 2.0% of close
        ce0 = {k: oi for (k, leg), oi in smap0.items() if leg == "CE" and oi >= MIN_BASE_OI}
        pe0 = {k: oi for (k, leg), oi in smap0.items() if leg == "PE" and oi >= MIN_BASE_OI}
        ce_n = {k: oi for (k, leg), oi in smap_n.items() if leg == "CE"}
        pe_n = {k: oi for (k, leg), oi in smap_n.items() if leg == "PE"}

        common_ce = [k for k in ce0 if k in ce_n and 0.98 * c <= k <= 1.02 * c]
        common_pe = [k for k in pe0 if k in pe_n and 0.98 * c <= k <= 1.02 * c]

        if side == "BEAR":
            def_chgs = [((pe_n[k] - pe0[k]) / pe0[k] * 100.0, k) for k in common_pe if k >= c * 0.995]
            atk_chgs = [((ce_n[k] - ce0[k]) / ce0[k] * 100.0, k) for k in common_ce if k >= c * 0.995]
        else:
            def_chgs = [((ce_n[k] - ce0[k]) / ce0[k] * 100.0, k) for k in common_ce if k <= c * 1.005]
            atk_chgs = [((pe_n[k] - pe0[k]) / pe0[k] * 100.0, k) for k in common_pe if k <= c * 1.005]

        if not def_chgs or not atk_chgs:
            continue

        # Lock first-PD-break bar (strict v1 anti-chase behavior)
        _state["checked_keys"].add(key)

        best_def = min(def_chgs, key=lambda x: x[0])
        best_atk = max(atk_chgs, key=lambda x: x[0])
        rk = srf_rank.get(sym, 999)

        if not (best_def[0] <= DEF_UNWIND_MAX and best_atk[0] >= ATK_SURGE_MIN and rk <= MAX_SRF_RANK):
            continue

        _state["signal_keys"].add(key)
        sig = {
            "id": f"neo:{day}:{sym}:{side}",
            "date": day,
            "hm": bar_hm,
            "sym": sym,
            "side": side,
            "entry": round(c, 2),
            "last_px": round(c, 2),
            "ret_pct": 0.0,
            "rvol": round(rv, 1),
            "slot_rf": round(srf_val.get(sym, 0.0), 2),
            "slot_rf_rank": int(rk),
            "turn_cr": round(turn_cr, 1),
            "mfe": 0.0,
            "mae": 0.0,
        }
        _state["signals"].append(sig)
        new_sigs.append(sig)

    return new_sigs


def _build_payload(day: str, cut_hm: str, bar_hm: str) -> dict[str, Any]:
    sigs = list(_state["signals"])
    bulls = sum(1 for s in sigs if s["side"] == "BULL")
    bears = sum(1 for s in sigs if s["side"] == "BEAR")
    return {
        "source": "neo_signals",
        "cap": "NEO",
        "name": "NEO",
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
                if hm == "09:20":
                    o20_cache[sym] = float(o)

    live_chain = extract_front_chain_map(chain_rows)

    # Anchor 09:15 fixed-strike OI baseline; backfill delayed symbols (<=09:30) and strikes (<=09:25)
    if live_chain and cut_hm <= "09:30":
        oi_dirty = False
        for sym, (fexp, smap) in live_chain.items():
            if sym not in _state["oi_0915"]:
                _state["oi_0915"][sym] = (fexp, dict(smap))
                oi_dirty = True
            elif cut_hm <= "09:25" and _state["oi_0915"][sym][0] == fexp:
                smap0 = _state["oi_0915"][sym][1]
                for k_leg, oi_v in smap.items():
                    if k_leg not in smap0:
                        smap0[k_leg] = oi_v
                        oi_dirty = True
        if oi_dirty:
            _atomic_write(ROOT / f"oi0915_{day}.json", _serialize_oi_0915(_state["oi_0915"]))

    new_sigs = evaluate_cut_bars(day, bar_hm, _state["live_bars"], live_chain)
    payload = _build_payload(day, cut_hm, bar_hm)
    save_doc = dict(payload)
    save_doc["checked_keys"] = [list(k) for k in sorted(_state["checked_keys"])]
    save_doc["o20"] = dict(_state["o20"])
    _atomic_write(ROOT / f"{day}.json", save_doc)

    # Publish to ORDS on every live cut (09:20..15:25) so the UI live badge stays fresh
    pub = False
    if new_sigs or _state["signals"] or ("09:20" <= cut_hm <= "15:25"):
        pub = await _publish_ords(client, cfg, ords_token, payload)

    return f"cut={cut_hm} bar={bar_hm} new={len(new_sigs)} tot={len(_state['signals'])} oi={len(_state['oi_0915'])} ords={pub}"


def _load_pallas_snap(fp: Path) -> dict[str, tuple[str, dict[tuple[float, str], float]]]:
    raw = json.loads(fp.read_text(encoding="utf-8")).get("quotes") or {}
    out: dict[str, tuple[str, dict[tuple[float, str], float]]] = {}
    for sym, rows in raw.items():
        if not isinstance(rows, list):
            continue
        exp = ""
        smap: dict[tuple[float, str], float] = {}
        for r in rows:
            if not isinstance(r, dict):
                continue
            k = float(r.get("strike") or 0)
            leg = str(r.get("leg") or "").upper()
            oi = float(r.get("oi") or 0)
            if not exp:
                exp = str(r.get("expiry") or "")[:10]
            if k > 0 and leg in ("CE", "PE") and oi >= 0:
                smap[(k, leg)] = oi
        if smap:
            out[str(sym).upper()] = (exp, smap)
    return out


async def _run_backfill(publish_ords: bool, export_seed: str | None) -> None:
    p_days = sorted({fp.name[:8] for fp in PALLAS_DIR.glob("2026*.json")})
    pb_days = {fp.name[3:13] for fp in PB_DIR.glob("v2_*.json")}
    eval_days = [
        (f"{y[:4]}-{y[4:6]}-{y[6:8]}", y)
        for y in p_days
        if f"{y[:4]}-{y[4:6]}-{y[6:8]}" in pb_days and (PALLAS_DIR / f"{y}-0915.json").exists()
    ]
    print(f"Backfilling Neo across {len(eval_days)} Pallas sessions: {[d for d, _ in eval_days]}")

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
            # Reset clean for backfill
            _state["checked_keys"] = set()
            _state["signal_keys"] = set()
            _state["signals"] = []
            _state["oi_0915"] = _load_pallas_snap(PALLAS_DIR / f"{ymd}-0915.json")
            raw_t = json.loads((PB_DIR / f"v2_{day}.json").read_text(encoding="utf-8")).get("bars") or {}
            full_day_bars = {str(s).upper(): parse_bars(v) for s, v in raw_t.items()}
            _state["live_bars"] = {}

            snaps_hm: dict[str, dict[str, tuple[str, dict[tuple[float, str], float]]]] = {}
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
    ap = argparse.ArgumentParser(description="Neo Live Scanner CLI")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--publish-ords", action="store_true")
    ap.add_argument("--export-seed")
    args = ap.parse_args()
    if args.backfill:
        asyncio.run(_run_backfill(args.publish_ords, args.export_seed))


if __name__ == "__main__":
    main()
