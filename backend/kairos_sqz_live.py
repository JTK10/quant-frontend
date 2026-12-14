#!/usr/bin/env python3
"""
Kairos SQZ (kairos_sqz_live.py) — Automated PAPER ATM Call Options Bot + Adaptive Fund Manager
==============================================================================================
Runs fail-open inside VM2 ocelot.py at every completed 5-minute cut (09:15 - 15:25 IST):
  - Zero extra processes, zero extra WebSockets, pure Python stdlib + Ocelot's httpx client.
  - Paper-only ATM Call execution with realistic 1.5% round-trip slippage/charges (0.75% each leg).
  - Combines the two 4-month validated high-conviction plays (Sep-Dec 2026: 3.71 PF, +₹2.49L at ₹50k/trade):
      1) 3D-SQZ:    2-Stage Squeeze Confirmed + Pre-Market 3-Day Coiled Trap
      2) BEAR-TRAP: Pre-Market Open Call-Wall Runway (>= +5.5%, PCR <= 0.75, 3D OvCE >= +15% & > 3D TotPE)
                    + Live 5m Price Action (PDH + ORB + VWAP + SuperTrend UP + CLV >= 0.65)
                    + Live Put-Write Dominance (Top-15 Vol/OI >= 0.70, NearPE >= +15%, PE LTP <= -10%, PE-CE >= +30%)
  - 10:00 AM Chop Guard: Checks India VIX (|chg| <= 1.5%) + Nifty 50 (Eff < 0.25 or 1stBar >= 65%);
    skips new entries when BOTH flags fire (2/2 chop day).
  - Adaptive Paper Fund Manager (durable in kairos_sqz_data/fund_manager.json):
      * Starts at ₹5,00,000 paper bankroll, ₹50,000 base allocation per trade (10%).
      * Automatically scales UP when profitable:
          - PROVEN_1.5X   (₹75,000):  Net P&L >= +₹25k,  PF >= 1.5, >= 3 trades, DD < 5%
          - COMPOUND_2X   (₹1,00,000): Net P&L >= +₹75k,  PF >= 2.0, >= 5 trades, DD < 5%
          - SCALE_MAX_3X  (₹1,50,000): Net P&L >= +₹1.5L, PF >= 2.5, >= 8 trades, DD < 5% (capped at 20% equity)
      * Automatically scales DOWN to DEFENSIVE_0.5X (₹25,000) if Drawdown >= 8% OR 3+ consecutive losses.
  - Publishes compact live state to ORDS: source="kairos_sqz", cap="KAIROS_SQZ".
"""

from __future__ import annotations

import glob
import json
import os
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

IST = timezone(timedelta(hours=5, minutes=30))
HOME = Path(os.path.expanduser("~/ocelot"))
DATA_DIR = HOME / "kairos_sqz_data"
PALLAS_INPUT_DIR = Path("/home/ubuntu/pallas/input")
TOKENS_PATH = HOME / "tokens.json"
INVEST_ENV_PATH = Path("/home/ubuntu/invest-committee/private.env")

SOURCE = "kairos_sqz"
CAP = "KAIROS_SQZ"

# Paper execution parameters (matches 4-month backtest)
INITIAL_BANKROLL_RS = 500_000.0
BASE_ALLOC_RS = 50_000.0
ENTRY_SLIPPAGE = 0.0075   # 0.75% entry slippage + impact
EXIT_SLIPPAGE = 0.0075    # 0.75% exit slippage + brokerage + STT (1.5% round-trip)
SPOT_SL_PCT = -0.75       # -0.75% cash spot stop-loss
OPT_HARD_SL_PCT = -30.0   # -30.0% hard option premium stop-loss
EOD_SQUARE_OFF = "15:20"
MAX_DAILY_TRADES = 2
MAX_CONCURRENT = 2


def _save_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _upstox_token() -> str:
    try:
        raw = json.loads(TOKENS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list) and raw:
            item = raw[0]
            return item if isinstance(item, str) else str(item.get("access_token") or item.get("token") or "")
        if isinstance(raw, dict):
            return str(raw.get("access_token") or raw.get("token") or "")
    except Exception:
        pass
    return ""


def _gemini_creds() -> tuple[str, str]:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest").strip() or "gemini-flash-lite-latest"
    if not key and INVEST_ENV_PATH.exists():
        try:
            for line in INVEST_ENV_PATH.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("GEMINI_API_KEY="):
                    key = line.split("=", 1)[1].strip().strip('"').strip("'")
                elif line.startswith("GEMINI_MODEL="):
                    m = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if m:
                        model = m
        except Exception:
            pass
    return key, model


async def _gemini_json_call(client: Any, prompt: str) -> Optional[dict[str, Any]]:
    key, model = _gemini_creds()
    if not key or client is None:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={urllib.parse.quote(key)}"
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.25, "responseMimeType": "application/json"},
    }
    try:
        r = await client.post(url, json=body, timeout=9)
        if r.status_code != 200:
            return None
        data = r.json()
        txt = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


class PaperFundManager:
    """Durable, self-compounding paper capital manager that scales allocation up on proven edge and down on drawdown."""

    def __init__(self, root: Path = DATA_DIR) -> None:
        self.path = root / "fund_manager.json"
        self.state = self._load()

    def _default_state(self) -> dict[str, Any]:
        return {
            "mode": "PAPER",
            "initial_capital_rs": INITIAL_BANKROLL_RS,
            "equity_rs": INITIAL_BANKROLL_RS,
            "peak_equity_rs": INITIAL_BANKROLL_RS,
            "realized_pnl_rs": 0.0,
            "gross_profit_rs": 0.0,
            "gross_loss_rs": 0.0,
            "total_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_streak": 0,
            "loss_streak": 0,
            "profit_factor": 0.0,
            "drawdown_pct": 0.0,
            "tier": "BASE_1X",
            "current_alloc_rs": BASE_ALLOC_RS,
            "ai_enabled": bool(_gemini_creds()[0]),
            "ai_model": _gemini_creds()[1],
            "ai_stance": "CAUTIOUS_BASE",
            "ai_memo": "Gemini AI Fund Manager armed — starts at ₹50,000/trade and dynamically scales up or down based on live trade edge and market regime.",
            "last_decision": "Initialized at ₹50,000/trade (10% of ₹5,00,000 paper bankroll).",
            "updated_at": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
            "decisions": [],
            "history": [],
        }

    def _load(self) -> dict[str, Any]:
        saved = _read_json(self.path)
        if saved and "equity_rs" in saved:
            return saved
        st = self._default_state()
        _save_atomic(self.path, st)
        return st

    def save(self) -> None:
        self.state["updated_at"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        _save_atomic(self.path, self.state)

    def current_allocation(self) -> float:
        return float(self.state.get("current_alloc_rs") or BASE_ALLOC_RS)

    def evaluate_allocation(self, trigger_note: str) -> None:
        st = self.state
        eq = float(st["equity_rs"])
        peak = max(float(st["peak_equity_rs"]), eq, INITIAL_BANKROLL_RS)
        st["peak_equity_rs"] = round(peak, 2)
        dd_pct = ((peak - eq) / peak * 100.0) if peak > 0 else 0.0
        st["drawdown_pct"] = round(dd_pct, 2)

        gp = float(st["gross_profit_rs"])
        gl = float(st["gross_loss_rs"])
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        st["profit_factor"] = round(pf, 2)

        pnl = float(st["realized_pnl_rs"])
        n_tr = int(st["total_trades"])
        l_streak = int(st["loss_streak"])

        prev_tier = st.get("tier", "BASE_1X")
        prev_alloc = float(st.get("current_alloc_rs") or BASE_ALLOC_RS)

        if dd_pct >= 8.0 or l_streak >= 3:
            tier = "DEFENSIVE_0.5X"
            alloc = min(25_000.0, round(eq * 0.08, -2))
            reason = f"Defensive cut to ₹{alloc:,.0f}: DD {dd_pct:.1f}% / LossStreak {l_streak}"
        elif pnl >= 150_000.0 and pf >= 2.5 and n_tr >= 8 and dd_pct < 5.0:
            tier = "SCALE_MAX_3X"
            alloc = min(150_000.0, round(eq * 0.20, -2))
            reason = f"Scaled to ₹{alloc:,.0f} (3x): Net P&L +₹{pnl:,.0f}, PF {pf:.2f}, DD {dd_pct:.1f}%"
        elif pnl >= 75_000.0 and pf >= 2.0 and n_tr >= 5 and dd_pct < 5.0:
            tier = "COMPOUND_2X"
            alloc = min(100_000.0, round(eq * 0.18, -2))
            reason = f"Scaled to ₹{alloc:,.0f} (2x): Net P&L +₹{pnl:,.0f}, PF {pf:.2f}, DD {dd_pct:.1f}%"
        elif pnl >= 25_000.0 and pf >= 1.5 and n_tr >= 3 and dd_pct < 5.0:
            tier = "PROVEN_1.5X"
            alloc = min(75_000.0, round(eq * 0.15, -2))
            reason = f"Scaled to ₹{alloc:,.0f} (1.5x): Net P&L +₹{pnl:,.0f}, PF {pf:.2f}, DD {dd_pct:.1f}%"
        else:
            tier = "BASE_1X"
            alloc = min(BASE_ALLOC_RS, round(eq * 0.12, -2))
            reason = f"Base ₹{alloc:,.0f} (1x): Net P&L ₹{pnl:+,.0f}, {n_tr} trades, PF {pf:.2f}"

        alloc = max(15_000.0, round(alloc, 0))
        st["tier"] = tier
        st["current_alloc_rs"] = alloc
        st["last_decision"] = reason

        if tier != prev_tier or abs(alloc - prev_alloc) >= 1000.0 or trigger_note:
            decs = st.setdefault("decisions", [])
            decs.insert(0, {
                "ts": datetime.now(IST).strftime("%Y-%m-%d %H:%M"),
                "tier": tier,
                "alloc_rs": alloc,
                "equity_rs": round(eq, 2),
                "pf": st["profit_factor"],
                "dd_pct": st["drawdown_pct"],
                "note": f"{trigger_note} -> {reason}" if trigger_note else reason,
            })
            st["decisions"] = decs[:20]

    def record_closed_trade(self, trade: dict[str, Any]) -> None:
        pnl = float(trade.get("pnl_rs") or 0.0)
        st = self.state
        st["equity_rs"] = round(float(st["equity_rs"]) + pnl, 2)
        st["realized_pnl_rs"] = round(float(st["realized_pnl_rs"]) + pnl, 2)
        st["total_trades"] = int(st["total_trades"]) + 1
        if pnl > 0:
            st["wins"] = int(st["wins"]) + 1
            st["gross_profit_rs"] = round(float(st["gross_profit_rs"]) + pnl, 2)
            st["win_streak"] = int(st["win_streak"]) + 1
            st["loss_streak"] = 0
        else:
            st["losses"] = int(st["losses"]) + 1
            st["gross_loss_rs"] = round(float(st["gross_loss_rs"]) + abs(pnl), 2)
            st["loss_streak"] = int(st["loss_streak"]) + 1
            st["win_streak"] = 0

        hist = st.setdefault("history", [])
        hist.insert(0, trade)
        st["history"] = hist[:40]
        self.evaluate_allocation(f"Closed {trade.get('sym')} ({trade.get('play')}) ₹{pnl:+,.0f}")
        self.save()

    def _clamp_alloc(self, proposed_rs: float) -> float:
        eq = float(self.state["equity_rs"])
        dd = float(self.state.get("drawdown_pct") or 0.0)
        l_streak = int(self.state.get("loss_streak") or 0)
        max_cap = 25_000.0 if (dd >= 8.0 or l_streak >= 3) else min(150_000.0, round(eq * 0.20, -2))
        clamped = max(15_000.0, min(max_cap, float(proposed_rs)))
        return float(round(clamped / 1000.0) * 1000.0)

    async def ai_review_portfolio(self, client: Any, regime: Optional[dict], trigger_note: str) -> None:
        """Gemini AI Fund Manager reviews live performance ledger & market regime to set next-trade capital allocation."""
        key, model = _gemini_creds()
        self.state["ai_enabled"] = bool(key)
        self.state["ai_model"] = model
        if not key or client is None:
            return
        st = self.state
        prompt = (
            "You are the Chief Fund Manager AI for an automated NSE F&O intraday ATM Call option paper-trading bot "
            "(strategies: 3D-SQZ + BEAR-TRAP; base size ₹50,000 on ₹5,00,000 paper bankroll; hard risk range ₹15,000 to ₹1,50,000 per trade, max 20% of equity).\n"
            "Review the bot's live ledger and today's 10:00 AM market regime, then decide the next per-trade paper capital allocation.\n"
            "Scale UP (₹60k-₹1.5L) ONLY when realized P&L and profit factor prove live edge with low drawdown; keep ₹40k-₹50k when starting or mixed; cut to ₹20k-₹30k on chop/drawdown/losing streaks.\n"
            "Return STRICT JSON with keys: "
            "{\"alloc_rs\": number, \"stance\": \"AGGRESSIVE_SCALE\"|\"STEADY_COMPOUND\"|\"CAUTIOUS_BASE\"|\"DEFENSIVE_CUT\", \"memo\": \"concise 1-sentence fund manager rationale (max 140 chars)\"}.\n\n"
            f"Trigger: {trigger_note}\n"
            f"Ledger: equity=₹{st['equity_rs']:,.0f}, realized_pnl=₹{st['realized_pnl_rs']:+,.0f}, "
            f"trades={st['total_trades']} (wins={st['wins']}, losses={st['losses']}), "
            f"profit_factor={st['profit_factor']}, drawdown={st['drawdown_pct']}%, "
            f"win_streak={st['win_streak']}, loss_streak={st['loss_streak']}\n"
            f"Recent closed trades: {json.dumps(st.get('history', [])[:6])}\n"
            f"Today 10AM Regime: {json.dumps(regime or {})}"
        )
        res = await _gemini_json_call(client, prompt)
        if not res:
            return
        try:
            raw_alloc = float(res.get("alloc_rs") or self.current_allocation())
            alloc = self._clamp_alloc(raw_alloc)
            stance = str(res.get("stance") or "CAUTIOUS_BASE").upper()[:24]
            memo = str(res.get("memo") or "").strip()[:180]
            st["current_alloc_rs"] = alloc
            st["tier"] = f"AI:{stance}"
            st["ai_stance"] = stance
            if memo:
                st["ai_memo"] = memo
                st["last_decision"] = f"[Gemini AI] {memo}"
            decs = st.setdefault("decisions", [])
            decs.insert(0, {
                "ts": datetime.now(IST).strftime("%Y-%m-%d %H:%M"),
                "tier": st["tier"],
                "alloc_rs": alloc,
                "equity_rs": round(float(st["equity_rs"]), 2),
                "pf": st["profit_factor"],
                "dd_pct": st["drawdown_pct"],
                "note": f"[Gemini AI] {memo or trigger_note}",
            })
            st["decisions"] = decs[:20]
            self.save()
        except Exception:
            pass

    async def ai_size_trade(
        self,
        client: Any,
        sym: str,
        play: str,
        spot_px: float,
        strike: float,
        opt_ltp: float,
        p_info: dict[str, Any],
        m: dict[str, float],
        regime: Optional[dict],
    ) -> tuple[bool, float, str]:
        """Pre-entry Gemini AI Fund Manager sizing & approval with hard risk guardrails (fails open to current_alloc_rs)."""
        fallback_alloc = self.current_allocation()
        key, _ = _gemini_creds()
        if not key or client is None:
            return True, fallback_alloc, "Quant baseline sizing"
        st = self.state
        prompt = (
            "You are the Chief Fund Manager AI approving and sizing a single live PAPER ATM Call Option trade on NSE.\n"
            "Decide whether to ALLOCATE or SKIP, and choose exact alloc_rs (between ₹15,000 and ₹1,50,000, max 20% equity).\n"
            "Return STRICT JSON: {\"action\": \"ALLOCATE\"|\"SKIP\", \"alloc_rs\": number, \"reason\": \"1 short sentence (max 110 chars)\"}.\n\n"
            f"Candidate: {sym} | Play={play} | Spot=₹{spot_px:.2f} | ATM Strike={strike}CE @ ₹{opt_ltp:.2f}\n"
            f"Pre-Market 3D OI: CallWall=+{p_info.get('cw_dist')}% | PCR={p_info.get('pcr1')} | 3D_OvCE={p_info.get('d3_ov_ce')}% | 3D_PDH_CE={p_info.get('ce3_pdh')}% | 3D_PDH_PE={p_info.get('pe3_pdh')}%\n"
            f"Live Intraday Flow: Vol/OI={m.get('vo', 0):.2f} | NearCE={m.get('nce_chg', 0):+.1f}% | NearPE={m.get('npe_chg', 0):+.1f}%\n"
            f"10AM Regime: {json.dumps(regime or {})}\n"
            f"Fund Ledger: equity=₹{st['equity_rs']:,.0f}, pnl=₹{st['realized_pnl_rs']:+,.0f}, PF={st['profit_factor']}, DD={st['drawdown_pct']}%, current_base=₹{fallback_alloc:,.0f}"
        )
        res = await _gemini_json_call(client, prompt)
        if not res:
            return True, fallback_alloc, "AI timeout — used base allocation"
        action = str(res.get("action") or "ALLOCATE").upper()
        reason = str(res.get("reason") or "AI approved").strip()[:120]
        if action == "SKIP":
            return False, 0.0, f"[Gemini AI SKIP] {reason}"
        alloc = self._clamp_alloc(float(res.get("alloc_rs") or fallback_alloc))
        return True, alloc, f"[Gemini AI] {reason}"

    def public_summary(self) -> dict[str, Any]:
        st = self.state
        n = int(st["total_trades"])
        wr = round((int(st["wins"]) / n * 100.0), 1) if n > 0 else 0.0
        return {
            "mode": st["mode"],
            "ai_enabled": bool(st.get("ai_enabled", bool(_gemini_creds()[0]))),
            "ai_model": st.get("ai_model") or _gemini_creds()[1],
            "ai_stance": st.get("ai_stance") or "CAUTIOUS_BASE",
            "ai_memo": st.get("ai_memo") or st.get("last_decision") or "",
            "initial_capital_rs": st["initial_capital_rs"],
            "equity_rs": st["equity_rs"],
            "realized_pnl_rs": st["realized_pnl_rs"],
            "total_trades": n,
            "wins": st["wins"],
            "losses": st["losses"],
            "win_rate_pct": wr,
            "profit_factor": st["profit_factor"],
            "drawdown_pct": st["drawdown_pct"],
            "win_streak": st["win_streak"],
            "loss_streak": st["loss_streak"],
            "tier": st["tier"],
            "current_alloc_rs": st["current_alloc_rs"],
            "last_decision": st["last_decision"],
            "decisions": st.get("decisions", [])[:8],
            "history": st.get("history", [])[:15],
        }


def _compute_supertrend_bull(bars: list[tuple[str, float, float, float, float, float]], period: int = 10, mult: float = 3.0) -> bool:
    if len(bars) < 3:
        return False
    trs: list[float] = []
    for i, b in enumerate(bars):
        h, l = b[2], b[3]
        if i == 0:
            trs.append(h - l)
        else:
            pc = bars[i - 1][4]
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    fub = [0.0] * len(bars)
    flb = [0.0] * len(bars)
    st_bull = [True] * len(bars)
    atr = 0.0
    for i, b in enumerate(bars):
        h, l, c = b[2], b[3], b[4]
        atr = (sum(trs[: i + 1]) / (i + 1)) if i < period else ((atr * (period - 1) + trs[i]) / period)
        hl2 = 0.5 * (h + l)
        ub, lb = hl2 + mult * atr, hl2 - mult * atr
        if i == 0:
            fub[i], flb[i], st_bull[i] = ub, lb, True
        else:
            pc = bars[i - 1][4]
            fub[i] = ub if (ub < fub[i - 1] or pc > fub[i - 1]) else fub[i - 1]
            flb[i] = lb if (lb > flb[i - 1] or pc < flb[i - 1]) else flb[i - 1]
            if st_bull[i - 1] and c < flb[i]:
                st_bull[i] = False
            elif (not st_bull[i - 1]) and c > fub[i]:
                st_bull[i] = True
            else:
                st_bull[i] = st_bull[i - 1]
    return st_bull[-1]


def _load_eod_ladder_from_pallas(ymd_compact: str) -> dict[str, list[tuple[float, str, float]]]:
    for hhmm in ("1525", "1520", "1530", "1540"):
        p = PALLAS_INPUT_DIR / f"{ymd_compact}-{hhmm}.json"
        if p.exists():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
                out: dict[str, list[tuple[float, str, float]]] = {}
                for sym, rows in (doc.get("chains") or {}).items():
                    out[str(sym).upper()] = [(float(r[0]), str(r[1]).upper(), float(r[3] or 0)) for r in rows]
                return out
            except Exception:
                continue
    return {}


def _build_premarket_3d_from_pallas(day_iso: str, levels: dict[str, tuple[float, float]]) -> dict[str, dict[str, Any]]:
    """
    Strictly causal 3-day pre-market strike OI check from local VM2 /home/ubuntu/pallas/input/
    (zero extra network calls, <0.3s, uses d-1 vs d-4 EOD ladders).
    """
    day_compact = day_iso.replace("-", "")
    if not PALLAS_INPUT_DIR.exists():
        return {}
    avail_dates = sorted({
        os.path.basename(f).split("-")[0]
        for f in glob.glob(str(PALLAS_INPUT_DIR / "*-152*.json"))
        if os.path.basename(f).split("-")[0] < day_compact
    })
    if len(avail_dates) < 4:
        return {}

    d_m1 = avail_dates[-1]
    d_m4 = avail_dates[-4]
    l1_map = _load_eod_ladder_from_pallas(d_m1)
    l0_map = _load_eod_ladder_from_pallas(d_m4)
    if not l1_map or not l0_map:
        return {}

    out: dict[str, dict[str, Any]] = {}
    for sym, (pdh, pdc) in levels.items():
        if pdh <= 0 or pdc <= 0:
            continue
        l1 = l1_map.get(sym)
        l0 = l0_map.get(sym)
        if not l1 or not l0:
            continue
        tce1 = sum(oi for _, leg, oi in l1 if leg == "CE")
        tpe1 = sum(oi for _, leg, oi in l1 if leg == "PE")
        tpe0 = sum(oi for _, leg, oi in l0 if leg == "PE")
        if tce1 < 5000 or tpe1 < 2000 or tpe0 <= 0:
            continue
        pcr1 = tpe1 / tce1
        c_abv = [(k, oi) for k, leg, oi in l1 if leg == "CE" and k >= pdc * 0.99]
        if not c_abv:
            continue
        cwall_k = max(c_abv, key=lambda x: x[1])[0]
        cw_dist = (cwall_k / pdc - 1.0) * 100.0

        ov_ce1 = sum(oi for k, leg, oi in l1 if leg == "CE" and pdc <= k <= pdc * 1.08)
        ov_ce0 = sum(oi for k, leg, oi in l0 if leg == "CE" and pdc <= k <= pdc * 1.08)
        d3_ov_ce = ((ov_ce1 / ov_ce0 - 1.0) * 100.0) if ov_ce0 > 0 else -999.0
        d3_tot_pe = (tpe1 / tpe0 - 1.0) * 100.0

        pdh_ce1 = sum(oi for k, leg, oi in l1 if leg == "CE" and pdh * 0.98 <= k <= pdh * 1.06)
        pdh_pe1 = sum(oi for k, leg, oi in l1 if leg == "PE" and pdh * 0.98 <= k <= pdh * 1.06)
        pdh_ce0 = sum(oi for k, leg, oi in l0 if leg == "CE" and pdh * 0.98 <= k <= pdh * 1.06)
        pdh_pe0 = sum(oi for k, leg, oi in l0 if leg == "PE" and pdh * 0.98 <= k <= pdh * 1.06)
        ce3_pdh = ((pdh_ce1 / pdh_ce0 - 1.0) * 100.0) if pdh_ce0 > 0 else -999.0
        pe3_pdh = ((pdh_pe1 / pdh_pe0 - 1.0) * 100.0) if pdh_pe0 > 0 else -999.0
        wall_pdh = pdh_ce1 / max(1.0, pdh_pe1)

        out[sym] = {
            "d_m1": d_m1,
            "d_m4": d_m4,
            "cwall_k": cwall_k,
            "cw_dist": round(cw_dist, 1),
            "pcr1": round(pcr1, 2),
            "d3_ov_ce": round(d3_ov_ce, 1),
            "d3_tot_pe": round(d3_tot_pe, 1),
            "ce3_pdh": round(ce3_pdh, 1),
            "pe3_pdh": round(pe3_pdh, 1),
            "coiled_3d": bool(ce3_pdh > 0.0 and pe3_pdh >= 5.0 and wall_pdh >= 1.5),
            "bear_trap": bool(cw_dist >= 5.5 and pcr1 <= 0.75 and d3_ov_ce >= 15.0 and d3_ov_ce > d3_tot_pe),
        }
    return out


async def _fetch_10am_chop_regime(client: Any, day_iso: str) -> dict[str, Any]:
    """2 tiny Upstox REST calls once at 10:00 IST to detect 2/2 VIX-Pinned + Nifty-Chop days."""
    tok = _upstox_token()
    if not tok or client is None:
        return {"checked": False, "chop_skip": False, "note": "No Upstox token"}
    hdr = {"Accept": "application/json", "Authorization": f"Bearer {tok}"}
    try:
        async def fetch_pair(ikey: str):
            q_ik = urllib.parse.quote(ikey, safe="")
            u_in = f"https://api.upstox.com/v3/historical-candle/intraday/{q_ik}/minutes/5"
            prev_to = (datetime.strptime(day_iso, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
            prev_fr = (datetime.strptime(day_iso, "%Y-%m-%d") - timedelta(days=10)).strftime("%Y-%m-%d")
            u_dy = f"https://api.upstox.com/v3/historical-candle/{q_ik}/days/1/{prev_to}/{prev_fr}"
            r1 = await client.get(u_in, headers=hdr, timeout=6)
            r2 = await client.get(u_dy, headers=hdr, timeout=6)
            c_in = list(reversed(r1.json().get("data", {}).get("candles", []))) if r1.status_code == 200 else []
            c_dy = r2.json().get("data", {}).get("candles", []) if r2.status_code == 200 else []
            prev_c = float(c_dy[0][4]) if c_dy else None
            return c_in, prev_c

        v_bars, v_prev = await fetch_pair("NSE_INDEX|India VIX")
        n_bars, _ = await fetch_pair("NSE_INDEX|Nifty 50")
        v_am = [b for b in v_bars if str(b[0])[11:16] <= "09:55"]
        n_am = [b for b in n_bars if str(b[0])[11:16] <= "09:55"]
        if len(v_am) < 5 or len(n_am) < 5 or not v_prev:
            return {"checked": False, "chop_skip": False, "note": "Insufficient 09:15-10:00 bars"}

        v10 = float(v_am[-1][4])
        v_chg = (v10 / v_prev - 1.0) * 100.0
        v_pin = abs(v_chg) <= 1.5

        am_hi = max(float(b[2]) for b in n_am)
        am_lo = min(float(b[3]) for b in n_am)
        am_rng = am_hi - am_lo
        bar0_rng = float(n_am[0][2]) - float(n_am[0][3])
        first_share = (bar0_rng / am_rng * 100.0) if am_rng > 0 else 0.0
        sum_rng = sum(max(0.0, float(b[2]) - float(b[3])) for b in n_am)
        eff = abs(float(n_am[-1][4]) - float(n_am[0][1])) / sum_rng if sum_rng > 0 else 0.0
        n_chop = (eff < 0.25) or (first_share >= 65.0)
        chop_skip = bool(v_pin and n_chop)
        return {
            "checked": True,
            "vix_10am": round(v10, 2),
            "vix_chg_10am_pct": round(v_chg, 2),
            "vix_pinned": v_pin,
            "nifty_eff": round(eff, 2),
            "nifty_1stbar_pct": round(first_share, 1),
            "nifty_chop": n_chop,
            "chop_skip": chop_skip,
            "note": "CHOP 2/2 — new entries paused" if chop_skip else "OK — trading active",
        }
    except Exception as exc:
        return {"checked": False, "chop_skip": False, "note": f"err:{type(exc).__name__}"}


def _extract_levels(doc: dict | None) -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    if not isinstance(doc, dict):
        return out
    baselines = doc.get("baselines")
    if isinstance(baselines, dict):
        for s, b in baselines.items():
            if isinstance(b, dict):
                pdh = float(b.get("pdh") or 0.0)
                pdc = float(b.get("pdc") or b.get("prev_close") or 0.0)
                if pdh > 0 and pdc > 0:
                    out[str(s).upper()] = (pdh, pdc)
    for key in ("bulls", "bears", "rows", "stocks"):
        arr = doc.get(key)
        if not isinstance(arr, list):
            continue
        for r in arr:
            if not isinstance(r, dict):
                continue
            sym = str(r.get("sym") or r.get("symbol") or "").strip().upper()
            if not sym or sym in out:
                continue
            pdh = float(r.get("pdh") or r.get("prev_high") or 0.0)
            pdc = float(r.get("pdc") or r.get("prev_close") or 0.0)
            if pdc <= 0:
                ltp = float(r.get("ltp") or r.get("close") or r.get("price") or 0.0)
                chg = r.get("chg") if r.get("chg") is not None else r.get("pct")
                if ltp > 0 and chg is not None:
                    try:
                        pdc = ltp / (1.0 + float(chg) / 100.0)
                    except Exception:
                        pdc = 0.0
            if pdh > 0 and pdc > 0:
                out[sym] = (pdh, pdc)
    return out


def _parse_chain(chain_rows: list | None) -> dict[str, dict[str, Any]]:
    by_sym: dict[str, dict[str, Any]] = {}
    if not chain_rows:
        return by_sym
    for row in chain_rows:
        if isinstance(row, dict):
            sym = str(row.get("symbol") or "").strip().upper()
            if not sym:
                continue
            k, leg = float(row.get("strike") or 0.0), str(row.get("leg") or "").upper()
            sp, ltp = float(row.get("spot") or 0.0), float(row.get("ltp") or 0.0)
            oi, vol = float(row.get("oi") or 0.0), float(row.get("volume") or 0.0)
        elif isinstance(row, (list, tuple)) and len(row) >= 11:
            sym = str(row[1] or "").strip().upper()
            if not sym:
                continue
            k, leg = float(row[3] or 0.0), str(row[4] or "").upper()
            sp, ltp = float(row[5] or 0.0), float(row[6] or 0.0)
            oi, vol = float(row[8] or 0.0), float(row[10] or 0.0)
        else:
            continue
        if k <= 0 or leg not in ("CE", "PE"):
            continue
        e = by_sym.setdefault(sym, {"spot": 0.0, "rows": []})
        if sp > 0:
            e["spot"] = sp
        e["rows"].append((k, leg, ltp, oi, vol))
    return by_sym


class KairosSqzEngine:
    def __init__(self, root: Path = DATA_DIR) -> None:
        self.root = root
        self.fm = PaperFundManager(root)
        self.day: Optional[str] = None
        self.state: dict[str, Any] = {}

    def _day_path(self, day_iso: str) -> Path:
        return self.root / f"session_{day_iso}.json"

    def _load_day(self, day_iso: str) -> None:
        if self.day == day_iso and self.state:
            return
        self.day = day_iso
        saved = _read_json(self._day_path(day_iso))
        if saved and saved.get("date") == day_iso:
            self.state = saved
            return
        self.state = {
            "date": day_iso,
            "premarket": {},
            "premarket_loaded": False,
            "regime": {"checked": False, "chop_skip": False, "note": "Waiting for 10:00 IST"},
            "open_meta": {},
            "ce_hist": {},
            "bars": {},
            "armed_sqz": {},
            "open_positions": {},
            "closed_today": [],
            "taken_syms": [],
            "skips_today": [],
        }

    def _save_day(self) -> None:
        if self.day:
            _save_atomic(self._day_path(self.day), self.state)

    def _find_atm_ce(self, rows: list[tuple], spot: float) -> Optional[tuple[float, float]]:
        ces = [(k, ltp) for k, leg, ltp, _, _ in rows if leg == "CE" and ltp >= 1.0]
        if not ces:
            return None
        return min(ces, key=lambda x: abs(x[0] - spot))

    def _get_ce_ltp(self, rows: list[tuple], strike: float) -> Optional[float]:
        for k, leg, ltp, _, _ in rows:
            if leg == "CE" and abs(k - strike) < 0.01 and ltp > 0:
                return ltp
        return None

    async def on_cut(
        self,
        client: Any,
        cut_ts: datetime,
        doc: Optional[dict],
        candles: Optional[dict],
        chain_rows: Optional[list],
        expiry: Optional[str],
        cfg: Optional[dict],
        ords_token_fn: Optional[Callable],
    ) -> dict[str, Any]:
        day_iso = cut_ts.strftime("%Y-%m-%d")
        cut_hm = cut_ts.strftime("%H:%M")
        self._load_day(day_iso)

        if not ("09:15" <= cut_hm <= "15:25") or not chain_rows:
            return {"status": "idle", "cut": cut_hm}

        levels = _extract_levels(doc)
        by_sym = _parse_chain(chain_rows)

        # 1. Load pre-market 3D Strike OI once per morning (from local pallas/input, 0 network calls)
        if not self.state["premarket_loaded"] and levels:
            pm = _build_premarket_3d_from_pallas(day_iso, levels)
            self.state["premarket"] = pm
            self.state["premarket_loaded"] = True

        # 2. Check 10:00 AM Chop Guard once at >= 10:00 IST
        if cut_hm >= "10:00" and not self.state["regime"].get("checked"):
            self.state["regime"] = await _fetch_10am_chop_regime(client, day_iso)

        # 3. Record 5m bars cleanly per symbol
        bars_map: dict[str, list] = self.state["bars"]
        if isinstance(candles, dict):
            for sym, c in candles.items():
                if not isinstance(c, dict) or not c.get("close"):
                    continue
                s_up = str(sym).upper()
                b_hm = str(c.get("time") or cut_hm)[:5]
                cl = float(c["close"])
                arr = bars_map.setdefault(s_up, [])
                if not arr or arr[-1][0] != b_hm:
                    arr.append([
                        b_hm,
                        float(c.get("open") or cl),
                        float(c.get("high") or cl),
                        float(c.get("low") or cl),
                        cl,
                        float(c.get("volume") or 0.0),
                    ])
                    if len(arr) > 80:
                        bars_map[s_up] = arr[-80:]

        # 4. Capture 09:15 opening option baseline
        open_meta = self.state["open_meta"]
        if cut_hm <= "09:20" or not open_meta:
            for sym, info in by_sym.items():
                if sym in open_meta or info["spot"] <= 0:
                    continue
                sp = info["spot"]
                rows = info["rows"]
                ce0 = sum(r[3] for r in rows if r[1] == "CE")
                pe0 = sum(r[3] for r in rows if r[1] == "PE")
                nce0 = sum(r[3] for r in rows if r[1] == "CE" and sp * 0.94 <= r[0] <= sp * 1.06)
                npe0 = sum(r[3] for r in rows if r[1] == "PE" and sp * 0.94 <= r[0] <= sp * 1.06)
                if min(ce0, pe0, nce0, npe0) <= 0:
                    continue
                p_num = sum(r[2] * r[3] for r in rows if r[1] == "PE" and sp * 0.95 <= r[0] <= sp * 1.03)
                p_den = sum(r[3] for r in rows if r[1] == "PE" and sp * 0.95 <= r[0] <= sp * 1.03)
                pdh, pdc = levels.get(sym, (0.0, 0.0))
                open_meta[sym] = {
                    "sp0": sp, "pdh": pdh, "pdc": pdc, "oi0": ce0 + pe0, "pcr0": pe0 / ce0,
                    "nce0": nce0, "npe0": npe0, "npe_ltp0": (p_num / p_den) if p_den > 0 else 0.0,
                }
        for sym, (pdh, pdc) in levels.items():
            if sym in open_meta and open_meta[sym].get("pdh", 0.0) <= 0:
                open_meta[sym]["pdh"] = pdh
                open_meta[sym]["pdc"] = pdc

        # 5. Manage OPEN paper positions (MTM + Stop-Loss + 15:20 Square-Off)
        open_pos = self.state["open_positions"]
        for sym in list(open_pos.keys()):
            pos = open_pos[sym]
            info = by_sym.get(sym)
            if not info:
                continue
            cur_spot = info["spot"]
            cur_opt = self._get_ce_ltp(info["rows"], float(pos["strike"]))
            if cur_opt is None or cur_opt <= 0:
                continue

            ent_spot = float(pos["entry_spot"])
            ent_opt = float(pos["entry_opt_px"])
            spot_ret = (cur_spot / ent_spot - 1.0) * 100.0
            opt_ret = (cur_opt / ent_opt - 1.0) * 100.0
            pos["last_spot"] = round(cur_spot, 2)
            pos["last_opt_px"] = round(cur_opt, 2)
            pos["mtm_pct"] = round(opt_ret, 1)
            pos["mtm_rs"] = round((cur_opt * (1.0 - EXIT_SLIPPAGE) - ent_opt) * float(pos["qty"]), 0)
            pos["max_mtm_pct"] = round(max(float(pos.get("max_mtm_pct", opt_ret)), opt_ret), 1)

            exit_reason = None
            if spot_ret <= SPOT_SL_PCT:
                exit_reason = "SPOT_SL_-0.75%"
            elif opt_ret <= OPT_HARD_SL_PCT:
                exit_reason = "OPT_SL_-30%"
            elif cut_hm >= EOD_SQUARE_OFF:
                exit_reason = "EOD_1520"

            if exit_reason:
                exit_px = round(cur_opt * (1.0 - EXIT_SLIPPAGE), 2)
                pnl_rs = round((exit_px - ent_opt) * float(pos["qty"]), 0)
                closed = {
                    **pos,
                    "exit_hm": cut_hm,
                    "exit_spot": round(cur_spot, 2),
                    "exit_opt_px": exit_px,
                    "exit_reason": exit_reason,
                    "pnl_rs": pnl_rs,
                    "pnl_pct": round((exit_px / ent_opt - 1.0) * 100.0, 1),
                    "status": "CLOSED",
                }
                del open_pos[sym]
                self.state["closed_today"].append(closed)
                self.fm.record_closed_trade(closed)
                await self.fm.ai_review_portfolio(
                    client,
                    self.state.get("regime"),
                    f"Closed {sym} ({closed['play']}) ₹{pnl_rs:+,.0f} ({exit_reason})",
                )

        # 6. Compute current-cut option metrics & cross-sectional Vol/OI ranks
        cur_m: dict[str, dict[str, float]] = {}
        vol_arr: list[tuple[float, str]] = []
        ce_hist = self.state["ce_hist"]
        for sym, om in open_meta.items():
            info = by_sym.get(sym)
            if not info or info["spot"] <= 0:
                continue
            s0 = float(om["sp0"])
            rows = info["rows"]
            tvol = sum(r[4] for r in rows)
            nce = sum(r[3] for r in rows if r[1] == "CE" and s0 * 0.94 <= r[0] <= s0 * 1.06)
            npe = sum(r[3] for r in rows if r[1] == "PE" and s0 * 0.94 <= r[0] <= s0 * 1.06)
            p_num = sum(r[2] * r[3] for r in rows if r[1] == "PE" and s0 * 0.95 <= r[0] <= s0 * 1.03)
            p_den = sum(r[3] for r in rows if r[1] == "PE" and s0 * 0.95 <= r[0] <= s0 * 1.03)
            npe_ltp = (p_num / p_den) if p_den > 0 else 0.0
            vo = tvol / max(1.0, float(om["oi0"]))
            vol_arr.append((vo, sym))

            h_arr = ce_hist.setdefault(sym, [])
            prev15 = h_arr[-3][1] if len(h_arr) >= 3 else float(om["nce0"])
            if not h_arr or h_arr[-1][0] != cut_hm:
                h_arr.append([cut_hm, nce])
                if len(h_arr) > 6:
                    ce_hist[sym] = h_arr[-6:]

            cur_m[sym] = {
                "sp": info["spot"], "vo": vo,
                "nce_chg": (nce / float(om["nce0"]) - 1.0) * 100.0,
                "npe_chg": (npe / float(om["npe0"]) - 1.0) * 100.0,
                "ce15_chg": (nce / max(1.0, float(prev15)) - 1.0) * 100.0,
                "npe_ltp_chg": ((npe_ltp / float(om["npe_ltp0"]) - 1.0) * 100.0) if float(om["npe_ltp0"]) > 0 else 0.0,
            }

        vol_arr.sort(reverse=True)
        vrank = {s: i for i, (_, s) in enumerate(vol_arr, 1)}

        # 7. Stage 1 Arming for 3D-SQZ (09:30-12:30)
        pm_map = self.state["premarket"]
        armed_sqz = self.state["armed_sqz"]
        if "09:30" <= cut_hm <= "12:30":
            for sym, m in cur_m.items():
                if sym in armed_sqz or sym in self.state["taken_syms"]:
                    continue
                om = open_meta[sym]
                pdh, pdc = float(om.get("pdh") or 0.0), float(om.get("pdc") or 0.0)
                if pdh <= 0 or pdc <= 0 or m["sp"] <= pdh or float(om["pcr0"]) > 1.0:
                    continue
                ret_pdc = (m["sp"] / pdc - 1.0) * 100.0
                if not (0.5 <= ret_pdc <= 4.3):
                    continue
                if (
                    m["nce_chg"] <= -3.0 and m["ce15_chg"] <= 0.0
                    and m["npe_chg"] >= 15.0 and m["npe_ltp_chg"] <= -10.0
                    and vrank.get(sym, 999) <= 10 and m["vo"] >= 0.8
                ):
                    armed_sqz[sym] = {"arm_hm": cut_hm, "vo": round(m["vo"], 2)}

        # 8. Evaluate NEW Paper Entries (09:45 - 13:30 IST, honoring 10:00 AM Chop Guard & Daily Cap)
        total_today = len(open_pos) + len(self.state["closed_today"])
        if "09:45" <= cut_hm <= "13:30" and total_today < MAX_DAILY_TRADES and len(open_pos) < MAX_CONCURRENT:
            candidates: list[tuple[float, str, str, float, dict]] = []
            for sym, m in cur_m.items():
                if sym in self.state["taken_syms"] or sym in open_pos:
                    continue
                p_info = pm_map.get(sym)
                if not p_info:
                    continue
                is_coiled = bool(p_info.get("coiled_3d"))
                is_beartrap = bool(p_info.get("bear_trap"))
                if not (is_coiled or is_beartrap):
                    continue

                raw_bars = bars_map.get(sym) or []
                if len(raw_bars) < 7:
                    continue
                bars = [(str(b[0]), float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])) for b in raw_bars]
                last_hm, o, h, l, cl, _ = bars[-1]
                om = open_meta[sym]
                pdh, pdc = float(om.get("pdh") or 0.0), float(om.get("pdc") or cl)
                if pdh <= 0 or pdc <= 0:
                    continue
                ret_pdc = (cl / pdc - 1.0) * 100.0
                clv = ((cl - l) / (h - l)) if (h - l) > 0 else 0.5
                cum_pv = sum(((b[2] + b[3] + b[4]) / 3.0) * max(1.0, b[5]) for b in bars)
                cum_v = sum(max(1.0, b[5]) for b in bars)
                vwap = cum_pv / cum_v
                prev6_hi = max(b[2] for b in bars[-7:-1])
                day_hi_prev = max(b[2] for b in bars[:-1])
                orb_b = [b for b in bars if b[0] <= "09:30"]
                orb_hi = max(b[2] for b in orb_b) if orb_b else pdh

                pa_ok = (
                    cl > pdh and cl > vwap and cl > o and clv >= 0.65
                    and (cl > prev6_hi or cl > day_hi_prev)
                    and _compute_supertrend_bull(bars)
                )
                if not pa_ok:
                    continue

                play = None
                if is_coiled and sym in armed_sqz and m["nce_chg"] <= -2.0 and m["npe_chg"] >= 15.0 and ret_pdc <= 5.5:
                    play = "3D-SQZ"
                elif (
                    is_beartrap and cl > orb_hi and 0.8 <= ret_pdc <= 4.8
                    and vrank.get(sym, 999) <= 15 and m["vo"] >= 0.70
                    and m["npe_chg"] >= 15.0 and m["npe_ltp_chg"] <= -10.0
                    and (m["npe_chg"] - m["nce_chg"]) >= 30.0
                ):
                    play = "BEAR-TRAP"

                if play:
                    candidates.append((m["vo"], sym, play, cl, p_info))

            candidates.sort(reverse=True)
            for vo, sym, play, spot_px, p_info in candidates:
                if len(open_pos) + len(self.state["closed_today"]) >= MAX_DAILY_TRADES:
                    break
                if self.state["regime"].get("chop_skip"):
                    self.state["skips_today"].append({
                        "hm": cut_hm, "sym": sym, "play": play, "reason": "10AM_CHOP_2OF2"
                    })
                    self.state["taken_syms"].append(sym)
                    continue

                atm = self._find_atm_ce(by_sym[sym]["rows"], spot_px)
                if not atm:
                    continue
                strike, raw_ltp = atm
                approved, alloc_rs, ai_reason = await self.fm.ai_size_trade(
                    client, sym, play, spot_px, strike, raw_ltp, p_info, cur_m[sym], self.state.get("regime")
                )
                if not approved or alloc_rs <= 0:
                    self.state["skips_today"].append({
                        "hm": cut_hm, "sym": sym, "play": play, "reason": ai_reason
                    })
                    self.state["taken_syms"].append(sym)
                    continue
                entry_opt_px = round(raw_ltp * (1.0 + ENTRY_SLIPPAGE), 2)
                qty = max(1, int(alloc_rs / entry_opt_px))
                deployed_rs = round(qty * entry_opt_px, 0)

                open_pos[sym] = {
                    "date": day_iso,
                    "sym": sym,
                    "play": play,
                    "expiry": expiry or "",
                    "entry_hm": cut_hm,
                    "entry_spot": round(spot_px, 2),
                    "strike": strike,
                    "entry_opt_px": entry_opt_px,
                    "qty": qty,
                    "alloc_rs": alloc_rs,
                    "deployed_rs": deployed_rs,
                    "fm_tier": self.fm.state["tier"],
                    "ai_reason": ai_reason,
                    "cw_dist": p_info.get("cw_dist"),
                    "last_spot": round(spot_px, 2),
                    "last_opt_px": raw_ltp,
                    "mtm_pct": 0.0,
                    "mtm_rs": 0.0,
                    "max_mtm_pct": 0.0,
                    "status": "OPEN",
                }
                self.state["taken_syms"].append(sym)

        self._save_day()

        # 9. Publish compact live snapshot to ORDS (same pattern as kairos_r29 / rvol_surge)
        pub_doc = self.public_doc(day_iso, cut_hm)
        if cfg and client is not None and ords_token_fn is not None:
            try:
                tok = await ords_token_fn(client, cfg)
                await client.post(
                    cfg["base"] + cfg["path"],
                    headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"},
                    json=pub_doc,
                    timeout=8,
                )
            except Exception:
                pass

        return {
            "cut": cut_hm,
            "open": len(open_pos),
            "closed": len(self.state["closed_today"]),
            "alloc": self.fm.current_allocation(),
            "tier": self.fm.state["tier"],
            "chop_skip": self.state["regime"].get("chop_skip"),
        }

    def public_doc(self, day_iso: str, cut_hm: str) -> dict[str, Any]:
        pm = self.state.get("premarket") or {}
        return {
            "source": SOURCE,
            "cap": CAP,
            "sig_date": day_iso.replace("-", ""),
            "date": day_iso,
            "cut": cut_hm,
            "ts": time.time(),
            "regime": self.state.get("regime"),
            "watchlist": {
                "coiled_3d_count": sum(1 for v in pm.values() if v.get("coiled_3d")),
                "bear_trap_count": sum(1 for v in pm.values() if v.get("bear_trap")),
                "armed_sqz": list((self.state.get("armed_sqz") or {}).keys()),
            },
            "open_positions": list((self.state.get("open_positions") or {}).values()),
            "closed_today": self.state.get("closed_today") or [],
            "skips_today": self.state.get("skips_today") or [],
            "fund_manager": self.fm.public_summary(),
        }


_ENGINE: Optional[KairosSqzEngine] = None


async def on_cut(
    client: Any,
    cut_ts: datetime,
    doc: Optional[dict],
    candles: Optional[dict],
    chain_rows: Optional[list],
    expiry: Optional[str],
    cfg: Optional[dict],
    ords_token_fn: Optional[Callable],
) -> dict[str, Any]:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = KairosSqzEngine(DATA_DIR)
    return await _ENGINE.on_cut(client, cut_ts, doc, candles, chain_rows, expiry, cfg, ords_token_fn)
