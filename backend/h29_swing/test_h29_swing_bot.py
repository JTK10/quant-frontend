"""Unit tests for H29 SWING TRADE bot ledger, sizing, running P&L, closed P&L, and DynExit."""
from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

import h29_swing_bot as bot


def test_full_lifecycle() -> None:
    with tempfile.TemporaryDirectory() as td:
        db = Path(td) / "test.db"
        con = sqlite3.connect(str(db))
        con.execute(
            "CREATE TABLE instruments (symbol TEXT PRIMARY KEY, instrument_key TEXT, name TEXT, isin TEXT, series TEXT, sector TEXT, is_nifty_tm INT, is_benchmark INT, listing_date TEXT, updated_at TEXT)"
        )
        con.execute(
            "CREATE TABLE daily_bars (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, PRIMARY KEY (symbol, date))"
        )
        bot.init_bot_tables(con)

        # 1. Verify initial portfolio state
        eq, cash, inv, unreal = bot.portfolio_equity(con)
        assert eq == 1_000_000.0 and cash == 1_000_000.0 and inv == 0.0 and unreal == 0.0

        # 2. Open a paper position (S9 sizing: 1.5% risk / 16% max cap)
        cand = {
            "symbol": "BEL",
            "name": "Bharat Electronics",
            "sector": "Capital Goods",
            "pivot": 300.0,
            "base_low": 280.0,
            "ema21": 282.0,
            "ema50": 265.0,
            "rs_rating": 92.0,
            "vcp_score": 84.0,
        }
        entry = bot.open_position(con, cand, raw_entry_px=305.0, source_tag="TEST")
        assert entry is not None
        assert entry["sl"] >= entry["entry_px"] * 0.92 - 0.02
        assert entry["sl"] <= entry["entry_px"] * 0.955 + 0.02
        assert entry["cost"] <= 160_000.0 + 500.0

        # Duplicate entry blocked
        assert bot.open_position(con, cand, raw_entry_px=305.0) is None

        # 3. Simulate running profit (+12%) & verify dashboard snapshot
        con.execute("UPDATE bot_positions SET last_ltp=342.0, last_ltp_ts='12:30:00' WHERE symbol='BEL'")
        con.commit()
        snap = bot.build_dashboard_snapshot(con, "mtm", {"gate_ok": True, "label": "GO"}, [], [], [])
        assert snap["brand"] == "H29 SWING TRADE"
        assert snap["portfolio"]["open_count"] == 1
        assert snap["portfolio"]["unrealized_pnl"] > 0
        assert snap["open_positions"][0]["running_pnl"] > 0
        assert snap["open_positions"][0]["running_r"] > 1.0

        # 4. Close position & verify realized P&L + closed trade log
        closed = bot.close_position(con, "BEL", raw_exit_px=350.0, reason="TRAIL_EMA50")
        assert closed is not None and closed["pnl_rs"] > 0
        snap2 = bot.build_dashboard_snapshot(con, "open", {"gate_ok": True, "label": "GO"}, [], [], [])
        assert snap2["portfolio"]["open_count"] == 0
        assert snap2["portfolio"]["closed_count"] == 1
        assert snap2["portfolio"]["realized_pnl"] > 0
        assert snap2["portfolio"]["win_rate_pct"] == 100.0
        assert snap2["closed_trades"][0]["exit_reason"] == "TRAIL_EMA50"
        assert abs(snap2["portfolio"]["equity"] - (1_000_000.0 + snap2["portfolio"]["realized_pnl"])) < 1.0

        # 5. Enforce max 3 positions per sector
        for idx, s in enumerate(["S1", "S2", "S3", "S4"]):
            c2 = {**cand, "symbol": s}
            r = bot.open_position(con, c2, raw_entry_px=200.0)
            if idx < 3:
                assert r is not None, f"Should allow sector slot {idx+1}"
            else:
                assert r is None, "Must block 4th position in same sector (max_per_sector=3)"

        con.close()
    print("PASS: test_h29_swing_bot (initial state, S9 sizing, running P&L, closed P&L, sector cap=3 ALL PASS)")


if __name__ == "__main__":
    test_full_lifecycle()
