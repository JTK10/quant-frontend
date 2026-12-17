"""Dynamic Cross-Sectional RVOL Surge + R29 Signals Engine (P >= 97, Log-MAD Z-score) for VM2 (ocelot.service).

Zero external dependencies (stdlib only, uses ocelot's existing httpx AsyncClient).
Fail-open, bounded atomic JSON state in rvol_surge_data/YYYY-MM-DD.json.

Two live modes:
  1. 5m Confirmed (`on_cut`): runs on every 5m cut (09:35..12:35 for bars 09:30..12:30,
     plus MTM/MFE/MAE tracking through 15:25). Computes all proven R29 Elite Runner
     filters (PDH/PDL Break, Anti-Top Run3 <= 0.80%, Green Channel EMA9 +/- 1.25*ATR14,
     5m Cash Turnover >= Rs 10Cr, Sector Mean R.Fac >= 0.40, live ATM Option Spread/OI/IV,
     Leading Sectors leaderboard, Coiling On-Deck watchboard), stamps inline badges onto
     the Rusty snapshot before publish_rusty, writes local state (read by
     telegram-signals.service and kairos_r29_live.py), and publishes compact ORDS doc
     `source="rvol_surge"`.
  2. Per-Tick Forming (`tick_forming`): runs inside ocelot's 15s idle loop (09:30..12:30)
     after 60s elapsed in the forming 5m bar (with Raw RVOL >= 2.5x noise guard).
     Polls VM1 chart-stream `/active-bars` (~10 KB), computes pace-projected
     cross-sectional P97 & Z_rvol + full R29 badges, updates local state, and publishes
     compact ORDS doc `source="rvol_surge_live"`.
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
PB_DIR = Path(os.environ.get("RUSTY_PB_DATA_DIR", "/home/ubuntu/ocelot/rusty_pullback_data"))
VM1_ACTIVE_BARS_URL = os.environ.get("VM1_ACTIVE_BARS_URL", "https://140.238.241.210.sslip.io/active-bars")

WINDOW_START = "09:30"
MORNING_END = "12:30"
WINDOW_END = "14:30"
PCT_THRESHOLD = 97.0
SURGE_MIN = 2.0
BODY_MIN = 0.60
BAR_RET_MIN_PCT = 0.30
DIST_EXT_MAX_PCT = 0.25
RFAC_MIN = 0.65

# Proven R29 Elite Runner structural filters (6-month walk-forward validated)
ANTI_TOP_MAX_RUN3_PCT = 0.80
PRIME_MIN_TURN_CR = 3.0
PRIME_MIN_SEC_SCORE = 0.40
GC_EMA_LEN = 9
GC_ATR_LEN = 14
GC_MULT = 1.25
OPT_TIGHT_SPREAD_PCT = 1.50

FORMING_MIN_ELAPSED = 60
FORMING_MAX_ELAPSED = 285
FORMING_RAW_RVOL_MIN = 2.5
FORMING_MIN_BARS = 30
MAX_CONFIRMED_PER_DAY = 60
MAX_FORMING_ITEMS = 12
MAX_ON_DECK_ITEMS = 10
SL_PCT = 0.75
T1_PCT = 1.00
T2_PCT = 2.00

BROAD_INDICES = frozenset({"NIFTY 50", "SENSEX", "NIFTY MID SELECT"})

# Fallback compact thematic sector map when running standalone tests outside VM2 /home/ubuntu/ocelot
_FALLBACK_SECTORS: dict[str, list[str]] = {
    "METAL": ["NMDC", "ADANIENT", "NATIONALUM", "TATASTEEL", "HINDZINC", "HINDALCO", "VEDL", "SAIL", "APLAPOLLO", "JINDALSTEL", "JSWSTEEL"],
    "PSU BANK": ["UNIONBANK", "CANBK", "PNB", "INDIANB", "BANKBARODA", "SBIN", "BANKINDIA"],
    "REALTY": ["NBCC", "GODREJPROP", "PRESTIGE", "DLF", "OBEROIRLTY", "PHOENIXLTD", "LODHA"],
    "ENERGY": ["OIL", "BLUESTARCO", "POWERGRID", "SUZLON", "ONGC", "IREDA", "INOXWIND", "PETRONET", "WAAREEENER", "BDL", "TATAPOWER", "ADANIENSOL", "MAZDOCK", "COALINDIA", "GAIL", "RELIANCE", "GVT&D", "IOC", "CGPOWER", "ABB", "GMRAIRPORT", "PREMIERENE", "BHEL", "BPCL", "NHPC", "JSWENERGY", "ADANIPOWER", "POWERINDIA", "HINDPETRO", "NTPC", "SOLARINDS", "ADANIGREEN", "SIEMENS"],
    "AUTO": ["FORCEMOT", "HYUNDAI", "SONACOMS", "BHARATFORG", "EICHERMOT", "MARUTI", "UNOMINDA", "HEROMOTOCO", "TMPV", "TVSMOTOR", "M&M", "BOSCHLTD", "MOTHERSON", "TIINDIA", "ASHOKLEY", "BAJAJ-AUTO"],
    "IT": ["TECHM", "PERSISTENT", "TATAELXSI", "KAYNES", "NAUKRI", "COFORGE", "HCLTECH", "WIPRO", "KPITTECH", "LTM", "CAMS", "MPHASIS", "INFY", "TCS", "OFSS"],
    "PHARMA": ["BIOCON", "SUNPHARMA", "LUPIN", "MANKIND", "FORTIS", "GLENMARK", "ZYDUSLIFE", "AUROPHARMA", "LAURUSLABS", "CIPLA", "TORNTPHARM", "ALKEM", "DRREDDY", "DIVISLAB"],
    "PVT BANK": ["RBLBANK", "ICICIBANK", "IDFCFIRSTB", "INDUSINDBK", "HDFCBANK", "BANDHANBNK", "AXISBANK", "KOTAKBANK", "FEDERALBNK", "YESBANK"],
    "BANK": ["UNIONBANK", "CANBK", "PNB", "ICICIBANK", "IDFCFIRSTB", "BANKBARODA", "INDUSINDBK", "HDFCBANK", "AUBANK", "SBIN", "AXISBANK", "KOTAKBANK", "FEDERALBNK", "YESBANK"],
    "FIN SERVICE": ["PNBHOUSING", "MANAPPURAM", "HDFCLIFE", "CHOLAFIN", "IRFC", "IEX", "SBILIFE", "ICICIBANK", "ICICIPRULI", "MFSL", "HDFCAMC", "SHRIRAMFIN", "HDFCBANK", "LICHSGFIN", "ABCAPITAL", "POLICYBZR", "BAJAJFINSV", "MUTHOOTFIN", "SBIN", "LICI", "PFC", "BAJFINANCE", "SBICARD", "KFINTECH", "AXISBANK", "CDSL", "ICICIGI", "MOTILALOFS", "PAYTM", "RECLTD", "KOTAKBANK", "ANGELONE", "BAJAJHLDNG", "JIOFIN", "MAXHEALTH", "BSE", "LTF", "MCX"],
    "FMCG": ["DABUR", "UNITDSPR", "VBL", "KALYANKJIL", "ITC", "DMART", "NESTLEIND", "RADICO", "TATACONSUM", "SWIGGY", "GODREJCP", "GODFRYPHLP", "PATANJALI", "MARICO", "NYKAA", "ETERNAL", "BRITANNIA", "COLPAL", "HINDUNILVR", "SUPREMEIND", "VMM"],
    "CEMENT": ["DALBHARAT", "ULTRACEMCO", "AMBUJACEM", "SHREECEM"],
}

_SECTOR_CACHE: tuple[dict[str, list[str]], dict[str, list[str]]] | None = None

_state: dict[str, Any] = {
    "day": None,
    "confirmed": [],
    "confirmed_syms": {},
    "forming": [],
    "forming_meta": {},
    "on_deck": [],
    "sectors": [],
    "squeeze": {"armed": [], "confirmed": []},
    "regime": {},
    "debug": {},
    "bar_hist": {},
    "opt_cache": {},
    "iv_open": {},
    "last_forming_pub_ts": 0.0,
    "last_forming_sig": "",
    "last_forming_poll_ts": 0.0,
}


def _finite(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _load_sectors() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Return (thematic_sec_to_syms, sym_to_thematic_secs)."""
    global _SECTOR_CACHE
    if _SECTOR_CACHE is not None:
        return _SECTOR_CACHE
    raw: dict[str, list[str]] | None = None
    try:
        import sectors as sec_mod  # VM2 /home/ubuntu/ocelot/sectors.py
        if isinstance(getattr(sec_mod, "SECTORS", None), dict):
            raw = sec_mod.SECTORS
    except Exception:
        raw = None
    if not raw:
        raw = _FALLBACK_SECTORS

    sec_to_syms: dict[str, list[str]] = {}
    sym_to_secs: dict[str, list[str]] = {}
    for sec, syms in raw.items():
        sec_u = str(sec).strip().upper()
        if sec_u in BROAD_INDICES:
            continue
        clean = [str(s).strip().upper() for s in (syms or []) if str(s).strip()]
        if not clean:
            continue
        sec_to_syms[sec_u] = clean
        for s in clean:
            sym_to_secs.setdefault(s, []).append(sec_u)
    _SECTOR_CACHE = (sec_to_syms, sym_to_secs)
    return _SECTOR_CACHE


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


def _seed_bar_hist_from_pb(day: str, pb_dir: Path = PB_DIR) -> dict[str, dict[str, tuple[float, float, float, float, float]]]:
    """Fail-open seed of today's completed 5m bars on midday restart from rusty_pullback_data."""
    out: dict[str, dict[str, tuple[float, float, float, float, float]]] = {}
    p = pb_dir / f"v2_{day}.json"
    if not p.exists():
        return out
    try:
        if p.stat().st_size > 15_000_000:
            return out
        raw = json.loads(p.read_text(encoding="utf-8"))
        bars_map = raw.get("bars") if isinstance(raw, dict) else None
        if not isinstance(bars_map, dict):
            return out
        for sym, blist in bars_map.items():
            if not isinstance(blist, list):
                continue
            sym_u = str(sym).strip().upper()
            bdict: dict[str, tuple[float, float, float, float, float]] = {}
            for b in blist:
                if isinstance(b, (list, tuple)) and len(b) >= 5:
                    hm = str(b[0])[:5]
                    o, h, l, c = b[1], b[2], b[3], b[4]
                    v = b[5] if len(b) > 5 and _finite(b[5]) else 0.0
                    if "09:15" <= hm <= "15:25" and all(_finite(x) and float(x) > 0 for x in (o, h, l, c)):
                        bdict[hm] = (float(o), float(h), float(l), float(c), float(v))
            if bdict:
                out[sym_u] = bdict
    except Exception:
        return {}
    return out


def _load_day_state(day: str, root: Path = ROOT) -> None:
    if _state["day"] == day:
        return
    _state["day"] = day
    _state["confirmed"] = []
    _state["confirmed_syms"] = {}
    _state["forming"] = []
    _state["forming_meta"] = {}
    _state["on_deck"] = []
    _state["sectors"] = []
    _state["regime"] = {}
    _state["debug"] = {}
    _state["bar_hist"] = _seed_bar_hist_from_pb(day)
    _state["opt_cache"] = {}
    _state["iv_open"] = {}
    _state["last_forming_pub_ts"] = 0.0
    _state["last_forming_sig"] = ""
    _state["last_forming_poll_ts"] = 0.0

    p = root / f"{day}.json"
    if p.exists() and p.stat().st_size <= 800_000:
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
                if isinstance(saved.get("on_deck"), list):
                    _state["on_deck"] = saved["on_deck"][:MAX_ON_DECK_ITEMS]
                if isinstance(saved.get("sectors"), list):
                    _state["sectors"] = saved["sectors"][:15]
                if isinstance(saved.get("squeeze"), dict):
                    _state["squeeze"] = saved["squeeze"]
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
        "on_deck": _state["on_deck"],
        "sectors": _state["sectors"],
        "squeeze": _state["squeeze"],
        "debug": _state["debug"],
    }


def _record_bar_hist(candles: dict | None, expected_hm: str) -> None:
    if not isinstance(candles, dict):
        return
    bh = _state["bar_hist"]
    for sym, cnd in candles.items():
        if not isinstance(cnd, dict):
            continue
        hm = str(cnd.get("time") or expected_hm)[:5]
        if not ("09:15" <= hm <= "15:25"):
            continue
        o, h, l, c = cnd.get("open"), cnd.get("high"), cnd.get("low"), cnd.get("close")
        v = cnd.get("volume", 0.0)
        if not all(_finite(x) and float(x) > 0 for x in (o, h, l, c)):
            continue
        sym_u = str(sym).strip().upper()
        bh.setdefault(sym_u, {})[hm] = (float(o), float(h), float(l), float(c), float(v) if _finite(v) else 0.0)


def _compute_run3(bar_hist: dict, sym: str, bar_hm: str, cur_open: float, side: str) -> float:
    """Causal prior 3-bar directional run (%) strictly before bar_hm."""
    sbars = bar_hist.get(sym)
    if not isinstance(sbars, dict) or cur_open <= 0:
        return 0.0
    prior_hms = sorted(hm for hm in sbars.keys() if "09:15" <= hm < bar_hm)[-3:]
    if not prior_hms:
        return 0.0
    base_o = float(sbars[prior_hms[0]][0])
    if base_o <= 0:
        return 0.0
    sgn = 1.0 if side == "BULL" else -1.0
    return round(sgn * (cur_open - base_o) / base_o * 100.0, 2)


def _compute_green_channel(
    bar_hist: dict,
    sym: str,
    bar_hm: str,
    o: float,
    h: float,
    l: float,
    c: float,
    side: str,
) -> tuple[float | None, float | None, float | None, bool]:
    """Compute RK's TradingCharts Green Channel: EMA(9) +/- 1.25 * ATR(14) on 5m bars.

    Returns (ema9, atr14, touch_atr, gc_in).
    `touch_atr` = directional distance of bar's pullback/launch edge (low for BULL, high for BEAR)
    from EMA(9) in units of ATR(14). `gc_in = touch_atr <= 1.25` means launched FROM inside the channel.
    """
    sbars = bar_hist.get(sym) or {}
    seq: list[tuple[float, float, float, float]] = []
    for hm in sorted(sbars.keys()):
        if "09:15" <= hm < bar_hm:
            bo, bh, bl, bc = sbars[hm][:4]
            seq.append((bo, bh, bl, bc))
    seq.append((o, h, l, c))
    if len(seq) < 2:
        return round(c, 2), None, 0.0, True

    alpha = 2.0 / (GC_EMA_LEN + 1.0)
    ema = seq[0][3]
    trs: list[float] = [max(seq[0][1] - seq[0][2], 1e-6)]
    prev_c = seq[0][3]
    for _, bh, bl, bc in seq[1:]:
        ema = alpha * bc + (1.0 - alpha) * ema
        tr = max(bh - bl, abs(bh - prev_c), abs(bl - prev_c))
        trs.append(max(tr, 1e-6))
        prev_c = bc

    # Wilder ATR(14) over available intraday bars
    if len(trs) <= GC_ATR_LEN:
        atr = sum(trs) / len(trs)
    else:
        atr = sum(trs[:GC_ATR_LEN]) / GC_ATR_LEN
        for tr in trs[GC_ATR_LEN:]:
            atr = ((GC_ATR_LEN - 1) * atr + tr) / GC_ATR_LEN

    if atr <= 0:
        return round(ema, 2), None, 0.0, True

    sgn = 1.0 if side == "BULL" else -1.0
    touch = l if side == "BULL" else h
    touch_atr = sgn * (touch - ema) / atr
    return round(ema, 2), round(atr, 2), round(touch_atr, 2), (touch_atr <= GC_MULT)


def _build_option_microstructure(chain_rows: list | None) -> dict[str, dict[str, Any]]:
    """Extract per-symbol ATM spread%, OI flow, ATM IV & IV change% from Ocelot 17-col chain_rows."""
    if not chain_rows:
        return {}
    by_sym: dict[str, dict[str, Any]] = {}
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
            poi = float(row.get("prev_oi") or 0.0)
            bid = row.get("bid")
            ask = row.get("ask")
            iv = row.get("iv")
        elif isinstance(row, (list, tuple)) and len(row) >= 13:
            sym = str(row[1] or "").strip().upper()
            if not sym:
                continue
            k = float(row[3] or 0.0)
            leg = str(row[4] or "").upper()
            sp = float(row[5] or 0.0)
            ltp = float(row[6] or 0.0)
            oi = float(row[8] or 0.0)
            poi = float(row[9] or 0.0)
            bid = row[11]
            ask = row[12]
            iv = row[16] if len(row) > 16 else None
        else:
            continue
        if leg not in ("CE", "PE") or k <= 0:
            continue
        ent = by_sym.setdefault(sym, {
            "spot": sp,
            "ce_oi": 0.0, "ce_prev": 0.0,
            "pe_oi": 0.0, "pe_prev": 0.0,
            "CE": None, "PE": None,
        })
        if sp > 0:
            ent["spot"] = sp
        if oi > 0:
            if leg == "CE":
                ent["ce_oi"] += oi
                ent["ce_prev"] += poi
            else:
                ent["pe_oi"] += oi
                ent["pe_prev"] += poi
        ref_spot = ent["spot"]
        if ref_spot > 0 and ltp > 0:
            dist = abs(k - ref_spot)
            cur = ent[leg]
            if cur is None or dist < cur["dist"]:
                bid_f = float(bid) if (_finite(bid) and float(bid) > 0) else None
                ask_f = float(ask) if (_finite(ask) and float(ask) > 0) else None
                sp_pct = None
                if bid_f is not None and ask_f is not None and ask_f >= bid_f:
                    mid = 0.5 * (bid_f + ask_f)
                    if mid > 0:
                        sp_pct = round((ask_f - bid_f) / mid * 100.0, 2)
                iv_f = float(iv) if (_finite(iv) and float(iv) > 0) else None
                ent[leg] = {
                    "dist": dist,
                    "strike": k,
                    "ltp": round(ltp, 2),
                    "bid": bid_f,
                    "ask": ask_f,
                    "spread_pct": sp_pct,
                    "iv": round(iv_f, 2) if iv_f is not None else None,
                }

    out: dict[str, dict[str, Any]] = {}
    iv_open = _state["iv_open"]
    for sym, ent in by_sym.items():
        ce_chg = ((ent["ce_oi"] - ent["ce_prev"]) / ent["ce_prev"] * 100.0) if ent["ce_prev"] > 0 else 0.0
        pe_chg = ((ent["pe_oi"] - ent["pe_prev"]) / ent["pe_prev"] * 100.0) if ent["pe_prev"] > 0 else 0.0
        oi_flow_bull = round(pe_chg - ce_chg, 1)
        oi_flow_bear = round(ce_chg - pe_chg, 1)

        # Track morning baseline ATM IV per sym+leg for intraday IV expansion%
        for leg in ("CE", "PE"):
            atm = ent[leg]
            if atm and atm.get("iv") is not None:
                key = f"{sym}|{leg}"
                if key not in iv_open:
                    iv_open[key] = float(atm["iv"])
                base_iv = float(iv_open[key])
                atm["iv_chg_pct"] = round((float(atm["iv"]) / base_iv - 1.0) * 100.0, 1) if base_iv > 0 else 0.0
            elif atm:
                atm["iv_chg_pct"] = None

        out[sym] = {
            "CE": ent["CE"],
            "PE": ent["PE"],
            "oi_flow_bull": oi_flow_bull,
            "oi_flow_bear": oi_flow_bear,
        }
    return out


def _attach_opt_fields(item: dict, opt_cache: dict[str, dict[str, Any]], sym: str, side: str) -> None:
    info = opt_cache.get(sym)
    leg = "CE" if side == "BULL" else "PE"
    item["opt_type"] = leg
    if not info:
        item["atm_strike"] = None
        item["atm_ltp"] = None
        item["atm_spread_pct"] = None
        item["oi_flow"] = None
        item["iv_chg_pct"] = None
        item["opt_ok"] = None
        return
    atm = info.get(leg)
    oi_flow = info.get("oi_flow_bull") if side == "BULL" else info.get("oi_flow_bear")
    sp_pct = atm.get("spread_pct") if isinstance(atm, dict) else None
    iv_chg = atm.get("iv_chg_pct") if isinstance(atm, dict) else None
    item["atm_strike"] = atm.get("strike") if isinstance(atm, dict) else None
    item["atm_ltp"] = atm.get("ltp") if isinstance(atm, dict) else None
    item["atm_spread_pct"] = sp_pct
    item["oi_flow"] = oi_flow
    item["iv_chg_pct"] = iv_chg
    if sp_pct is not None and oi_flow is not None:
        item["opt_ok"] = (sp_pct <= OPT_TIGHT_SPREAD_PCT) and (oi_flow > 0.0)
    elif sp_pct is not None:
        item["opt_ok"] = sp_pct <= OPT_TIGHT_SPREAD_PCT
    else:
        item["opt_ok"] = None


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


def _compute_rfac_snapshot(
    rfac_store,
    live_closes: dict[str, float] | None = None,
) -> tuple[dict[str, int], dict[str, float], list[dict[str, Any]], dict[str, tuple[str, float, float]]]:
    """Compute (rank_map, signed_rfac_by_sym, sector_leaderboard, best_sector_by_sym)."""
    denoms = getattr(rfac_store, "denoms", None) or {}
    today = getattr(rfac_store, "today", None) or {}
    pairs: list[tuple[float, str]] = []
    signed_rfac: dict[str, float] = {}
    for sym, rec in today.items():
        if not isinstance(rec, dict):
            continue
        den = denoms.get(sym)
        o20 = rec.get("o20")
        if not (_finite(den) and den > 0 and _finite(o20) and o20 > 0):
            continue
        o20_f, den_f = float(o20), float(den)
        pk = float(rec.get("pk") or 0.0)
        cur_c = None
        if live_closes and sym in live_closes:
            cur_c = float(live_closes[sym])
        elif _finite(rec.get("last_c")):
            cur_c = float(rec["last_c"])
        if cur_c is not None:
            mv = abs(cur_c - o20_f)
            if mv > pk:
                pk = mv
            signed_rfac[sym] = (cur_c - o20_f) / den_f
        pairs.append((pk / den_f, sym))
    pairs.sort(key=lambda x: x[0], reverse=True)
    rank_map = {sym: rk for rk, (_, sym) in enumerate(pairs, 1)}

    sec_to_syms, sym_to_secs = _load_sectors()
    sec_means: dict[str, float] = {}
    sec_counts: dict[str, int] = {}
    for sec, syms in sec_to_syms.items():
        vals = [signed_rfac[s] for s in syms if s in signed_rfac]
        if vals:
            sec_means[sec] = sum(vals) / len(vals)
            sec_counts[sec] = len(vals)

    leaderboard = [
        {
            "name": sec,
            "score": round(sc, 2),
            "n": sec_counts[sec],
            "dir": "BULL" if sc >= 0 else "BEAR",
        }
        for sec, sc in sorted(sec_means.items(), key=lambda x: abs(x[1]), reverse=True)[:12]
    ]

    # Map each symbol to its primary thematic sector & raw signed mean (store both bull & bear aligned)
    sym_sec_info: dict[str, tuple[str, float, float]] = {}
    for sym, secs in sym_to_secs.items():
        avail = [(sec, sec_means[sec]) for sec in secs if sec in sec_means]
        if not avail:
            sym_sec_info[sym] = (secs[0], 0.0, 0.0)
            continue
        # Best bullish aligned & best bearish aligned
        best_bull = max(avail, key=lambda x: x[1])
        best_bear = min(avail, key=lambda x: x[1])
        sym_sec_info[sym] = (best_bull[0], best_bull[1], -best_bear[1])
    return rank_map, signed_rfac, leaderboard, sym_sec_info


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


def _pd_status(rfac_store, sym: str, side: str, close_px: float) -> tuple[bool | None, float | None, float | None, float | None]:
    """Return (pd_broken, pdh, pdl, pd_dist_pct)."""
    pdhl_map = getattr(rfac_store, "pdhl", None) or {}
    pair = pdhl_map.get(sym)
    if not pair or not isinstance(pair, (list, tuple)) or len(pair) < 2:
        return None, None, None, None
    pdh, pdl = pair[0], pair[1]
    if not (_finite(pdh) and _finite(pdl) and float(pdh) > 0 and float(pdl) > 0):
        return None, None, None, None
    pdh_f, pdl_f = round(float(pdh), 2), round(float(pdl), 2)
    if side == "BULL":
        broken = close_px > pdh_f
        dist = round((close_px - pdh_f) / pdh_f * 100.0, 2)
    else:
        broken = close_px < pdl_f
        dist = round((pdl_f - close_px) / pdl_f * 100.0, 2)
    return broken, pdh_f, pdl_f, dist


def _dynamic_limits(bars, today, denoms, pace):
    turnovers, moves = [], []
    for sym, bar in bars.items():
        c, volume = bar.get("close"), bar.get("volume")
        if not (_finite(c) and c > 0 and _finite(volume) and volume > 0):
            continue
        turnovers.append(c * volume * pace / 1e7)
        anchor = (today.get(sym) or {}).get("o20")
        den = denoms.get(sym)
        if _finite(anchor) and anchor > 0 and _finite(den) and den > 0:
            moves.append(abs(c - anchor) / den)

    def percentile(values, fraction, floor):
        values.sort()
        return max(floor, values[int(fraction * (len(values) - 1))]) if values else floor

    return percentile(turnovers, 0.80, PRIME_MIN_TURN_CR), percentile(moves, 0.90, RFAC_MIN)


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
    bar_hist: dict | None = None,
    opt_cache: dict[str, dict[str, Any]] | None = None,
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

    rank_map, _, leaderboard, sym_sec_info = _compute_rfac_snapshot(rfac_store, live_closes=live_closes)
    denoms = getattr(rfac_store, "denoms", None) or {}
    today_map = getattr(rfac_store, "today", None) or {}
    from intraday_blast_live import daily_context
    min_turn, min_rf = _dynamic_limits(bars, today_map, denoms, pace_factor)
    regime.update(turn_p80_floor=min_turn, rfac_p90_floor=min_rf)
    bh = bar_hist if bar_hist is not None else _state["bar_hist"]
    oc = opt_cache if opt_cache is not None else _state["opt_cache"]
    _, sym_to_secs = _load_sectors()
    sec_mean_lookup = {s["name"]: float(s["score"]) for s in leaderboard}

    matches: list[dict] = []
    on_deck_cands: list[dict] = []
    top_rvol_syms = sorted(rvol_map.items(), key=lambda x: x[1], reverse=True)[:10]
    rejects: list[dict] = []

    for sym, rv in sorted(rvol_map.items(), key=lambda x: x[1], reverse=True):
        pct, z = score_rvol_against_cs(rv, cs)
        raw_rv = raw_rvol_map.get(sym, rv)
        b = bars[sym]
        o, h, l, c = b.get("open"), b.get("high"), b.get("low"), b.get("close")
        vol = float(b.get("volume") or 0.0)

        # Evaluate On-Deck coiling candidates even below P97 (only on 5m confirmed cut)
        if not is_forming and sym not in already_confirmed and pct < PCT_THRESHOLD and all(_finite(x) and float(x) > 0 for x in (o, h, l, c)):
            o_f, h_f, l_f, c_f = float(o), float(h), float(l), float(c)
            rec = today_map.get(sym) or {}
            o20, den = rec.get("o20"), denoms.get(sym)
            if _finite(o20) and float(o20) > 0 and _finite(den) and float(den) > 0:
                rfac_c = abs(c_f - float(o20)) / float(den)
                turn_cr = round(c_f * vol / 1e7, 2)
                if rfac_c >= min_rf and c_f * vol * pace_factor / 1e7 >= min_turn:
                    side = "BULL" if c_f >= float(o20) else "BEAR"
                    day_h = max(float(rec.get("day_h") or h_f), h_f)
                    day_l = min(float(rec.get("day_l") or l_f), l_f)
                    ob_cnt, _ = _ob_count(rfac_store, sym, side, c_f, day_h, day_l)
                    if ob_cnt == 0:
                        run3 = _compute_run3(bh, sym, bar_hm, o_f, side)
                        if run3 <= ANTI_TOP_MAX_RUN3_PCT:
                            _, _, gc_touch, gc_in = _compute_green_channel(bh, sym, bar_hm, o_f, h_f, l_f, c_f, side)
                            if gc_in:
                                pd_broken, pdh, pdl, pd_dist = _pd_status(rfac_store, sym, side, c_f)
                                secs = sym_to_secs.get(sym) or []
                                sgn = 1.0 if side == "BULL" else -1.0
                                best_sec = max(
                                    ((s, sgn * sec_mean_lookup.get(s, 0.0)) for s in secs),
                                    key=lambda x: x[1],
                                    default=("OTHER", 0.0),
                                )
                                od_item = {
                                    "sym": sym,
                                    "side": side,
                                    "ltp": round(c_f, 2),
                                    "rvol": round(rv, 1),
                                    "pct": round(pct, 1),
                                    "rfac": round(rfac_c, 2),
                                    "rfac_rank": rank_map.get(sym, 999),
                                    "turn_cr": turn_cr,
                                    "run3": run3,
                                    "gc_touch_atr": gc_touch,
                                    "gc_in": gc_in,
                                    "pd_broken": pd_broken,
                                    "pd_dist_pct": pd_dist,
                                    "sec_name": best_sec[0],
                                    "sec_score": round(best_sec[1], 2),
                                    "bar_hm": bar_hm,
                                }
                                _attach_opt_fields(od_item, oc, sym, side)
                                on_deck_cands.append(od_item)
            continue

        if pct < PCT_THRESHOLD:
            continue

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

                adr = daily_context(day, sym, den)["true_adr"]
                clv = (c - l if side == "BULL" else h - c) / rng
                if rfac_c < min_rf:
                    reason = f"rfac_c={rfac_c:.2f}<{min_rf:.2f}"
                elif (side == "BULL" and c <= o) or (side == "BEAR" and c >= o):
                    reason = "candle_against_o20"
                elif clv < 0.85:
                    reason = f"clv={clv:.2f}<0.85"
                elif abs(c - o) > 0.45 * adr:
                    reason = "body exceeds 45% of ADR"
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
                    a_plus = ob_cnt == 0
                    super_ap = (ob_cnt == 0) and (z >= 3.0)

                    # Proven R29 Elite Runner features
                    raw_turn_cr = round(c * vol / 1e7, 2)
                    turn_cr = round(c * vol * pace_factor / 1e7, 2)
                    pd_broken, pdh, pdl, pd_dist = _pd_status(rfac_store, sym, side, c)
                    run3 = _compute_run3(bh, sym, bar_hm, o, side)
                    anti_top = run3 <= ANTI_TOP_MAX_RUN3_PCT
                    gc_ema, gc_atr, gc_touch, gc_in = _compute_green_channel(bh, sym, bar_hm, o, h, l, c, side)
                    is_chase = (not anti_top) or (gc_in is False)

                    secs = sym_to_secs.get(sym) or []
                    sgn = 1.0 if side == "BULL" else -1.0
                    best_sec = max(
                        ((s, sgn * sec_mean_lookup.get(s, 0.0)) for s in secs),
                        key=lambda x: x[1],
                        default=("OTHER", 0.0),
                    )
                    sec_name = best_sec[0]
                    sec_score = round(best_sec[1], 2)

                    pd_ok = pd_broken is True
                    prime_10cr = (
                        (ob_cnt == 0)
                        and pd_ok
                        and anti_top
                        and (c * vol * pace_factor / 1e7 >= min_turn)
                        and (sec_score >= PRIME_MIN_SEC_SCORE)
                    )
                    aplus_10cr = (
                        (ob_cnt == 0)
                        and pd_ok
                        and anti_top
                        and (c * vol * pace_factor / 1e7 >= min_turn)
                    )
                    if prime_10cr:
                        tier = "PRIME_10CR"
                    elif aplus_10cr:
                        tier = "APLUS_10CR"
                    elif is_chase:
                        tier = "CHASE"
                    elif a_plus:
                        tier = "A_PLUS"
                    else:
                        tier = "WATCH"

                    sl_px = round(c * (1.0 - SL_PCT / 100.0) if side == "BULL" else c * (1.0 + SL_PCT / 100.0), 2)
                    t1_px = round(c * (1.0 + T1_PCT / 100.0) if side == "BULL" else c * (1.0 - T1_PCT / 100.0), 2)
                    t2_px = round(c * (1.0 + T2_PCT / 100.0) if side == "BULL" else c * (1.0 - T2_PCT / 100.0), 2)

                    item = {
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
                        "turn_cr": turn_cr,
                        "raw_turn_cr": raw_turn_cr,
                        "turn_p80_floor": min_turn,
                        "rfac_p90_floor": min_rf,
                        "clv": round(clv, 4),
                        "true_adr": round(adr, 4),
                        "pd_broken": pd_broken,
                        "pdh": pdh,
                        "pdl": pdl,
                        "pd_dist_pct": pd_dist,
                        "run3": run3,
                        "anti_top": anti_top,
                        "gc_ema": gc_ema,
                        "gc_atr": gc_atr,
                        "gc_touch_atr": gc_touch,
                        "gc_in": gc_in,
                        "is_chase": is_chase,
                        "sec_name": sec_name,
                        "sec_score": sec_score,
                        "prime_10cr": prime_10cr,
                        "aplus_10cr": aplus_10cr,
                        "pm_bonus": bar_hm > MORNING_END,
                        "tier": tier,
                        "sl_px": sl_px,
                        "t1_px": t1_px,
                        "t2_px": t2_px,
                        "ret_pct": 0.0,
                        "mfe_pct": 0.0,
                        "mae_pct": 0.0,
                        "mfe_hm": bar_hm,
                        "status": "FORMING" if is_forming else "CONFIRMED",
                    }
                    _attach_opt_fields(item, oc, sym, side)
                    matches.append(item)
        if reason and len(rejects) < 8:
            rejects.append({"sym": sym, "rvol": round(rv, 1), "z": round(z, 2), "reason": reason})

    if not is_forming:
        on_deck_cands.sort(key=lambda x: (1 if x.get("pd_broken") else 0, float(x.get("rvol") or 0), float(x.get("turn_cr") or 0)), reverse=True)
        _state["on_deck"] = on_deck_cands[:MAX_ON_DECK_ITEMS]
        _state["sectors"] = leaderboard

    debug = {
        "bar_hm": bar_hm,
        "cut": cut_hm,
        "n_rvol": cs["n"],
        "live_p97": round(cs["p97"], 2),
        "mkt_med": round(cs["med"], 2),
        "top_rvol": [[s, round(v, 1)] for s, v in top_rvol_syms[:5]],
        "p97_rejects": rejects,
        "matched": [m["sym"] for m in matches],
        "prime_10cr": [m["sym"] for m in matches if m.get("prime_10cr")],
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
            if sig.get("prime_10cr"):
                row["rs_pr"] = 1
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
    chain_rows: list | None = None,
    levels: dict | None = None,
) -> tuple[dict, int]:
    """Synchronous core of on_cut (easy to unit test without network). Returns (state_doc, new_count)."""
    day = cut_ts.strftime("%Y-%m-%d")
    cut_hm = cut_ts.strftime("%H:%M")
    expected_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")
    _load_day_state(day, root=root)

    candles = candles or {}
    # Refresh cached option microstructure from current 5m chain_rows
    if chain_rows:
        _state["opt_cache"] = _build_option_microstructure(chain_rows)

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

    # Record completed 5m bars into intraday bar_hist AFTER evaluating expected_hm (strictly causal)
    _record_bar_hist(candles, expected_hm)

    # Clear forming strip on completed 5m cut (new bar just started)
    _state["forming"] = []
    _state["last_forming_sig"] = ""

    # 2b. Fail-open 2-Stage Options Squeeze Runner (Armed -> 5m PA Breakout Confirmed)
    try:
        from squeeze_runner_live import on_5m_cut as _sqz_on_cut
        _sqz_doc = {"baselines": levels, **(doc if isinstance(doc, dict) else {})} if levels else doc
        _state["squeeze"] = _sqz_on_cut(day, cut_hm, _sqz_doc, candles, _state.get("bar_hist"), chain_rows, root)
    except Exception:
        pass

    # 3. Stamp inline badges onto Rusty snapshot rows before publish_rusty
    stamp_doc_rows(doc, _state["confirmed_syms"])

    # 4. Atomically persist local state (read by telegram-signals.service & kairos_r29_live.py)
    sdoc = _state_doc(day)
    _save_atomic(root / f"{day}.json", sdoc)
    return sdoc, new_count


async def on_cut(
    client,
    cut_ts: datetime,
    doc: dict,
    candles: dict | None,
    cfg: dict,
    ords_token_fn,
    chain_rows: list | None = None,
    levels: dict | None = None,
) -> str:
    """Fail-open 5m cut hook called from ocelot.py right BEFORE publish_rusty."""
    day = cut_ts.strftime("%Y-%m-%d")
    rvol_store, rfac_store = _get_stores(day)
    sdoc, new_count = enrich_and_record(cut_ts, doc, candles, rvol_store, rfac_store, root=ROOT, chain_rows=chain_rows, levels=levels)

    expected_hm = (cut_ts - timedelta(minutes=5)).strftime("%H:%M")
    pub = "skip"
    sqz = sdoc.get("squeeze") or {}
    if (WINDOW_START <= expected_hm <= WINDOW_END) or sdoc["confirmed"] or sqz.get("armed") or sqz.get("confirmed"):
        pub = await _publish_ords(client, cfg, ords_token_fn, sdoc)
    n_prime = sum(1 for c in sdoc["confirmed"] if c.get("prime_10cr"))
    return f"ok(bar={expected_hm},new={new_count},tot={len(sdoc['confirmed'])},prime={n_prime},p97={sdoc['regime'].get('live_p97')},ords={pub})"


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
    if hm < WINDOW_START or hm > "14:34":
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
    sig = "|".join(f"{m['sym']}:{m['side']}:{m['bar_hm']}:{m.get('tier', '')}" for m in matches)
    prev_sig = _state["last_forming_sig"]
    should_pub = (sig != prev_sig) or (bool(matches) and (now_ts - float(_state["last_forming_pub_ts"] or 0.0) >= 30.0))
    if not should_pub:
        return None

    bkt = f"{now.hour:02d}{(now.minute // 5) * 5:02d}"
    live_doc = {
        "source": f"rvol_surge_live_{bkt}",
        "cap": "RVOL_SURGE_LIVE",
        "sig_date": day.replace("-", ""),
        "date": day,
        "bucket": bkt,
        "ts": round(now_ts, 3),
        "forming": matches,
        "forming_meta": meta,
    }
    pub = await _publish_ords(client, cfg, ords_token_fn, live_doc)
    _state["last_forming_sig"] = sig
    _state["last_forming_pub_ts"] = now_ts
    return f"forming({meta.get('bar_hm')}+{elapsed}s,n={len(matches)},p97={meta.get('live_p97')},ords={pub})"
