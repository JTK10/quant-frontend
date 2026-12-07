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


def test_regression_guards() -> None:
    import json
    from datetime import datetime
    from unittest.mock import patch

    today_iso = datetime.now(bot.IST).date().isoformat()
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        db = td_p / "reg.db"
        state_path = td_p / "state.json"
        con = sqlite3.connect(str(db))
        con.execute(
            "CREATE TABLE instruments (symbol TEXT PRIMARY KEY, instrument_key TEXT, name TEXT, isin TEXT, series TEXT, sector TEXT, is_nifty_tm INT, is_benchmark INT, listing_date TEXT, updated_at TEXT)"
        )
        con.execute(
            "CREATE TABLE daily_bars (symbol TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL, PRIMARY KEY (symbol, date))"
        )
        con.execute("INSERT INTO instruments VALUES ('BEL','NSE_EQ|INE263A01024','BEL','INE263A01024','EQ','Capital Goods',1,0,'2020-01-01','2026-12-07')")
        bot.init_bot_tables(con)

        cand = {
            "symbol": "BEL", "name": "BEL", "sector": "Capital Goods",
            "pivot": 300.0, "base_low": 280.0, "ema21": 282.0, "ema50": 265.0,
            "rs_rating": 92.0, "vcp_score": 84.0,
        }
        entry = bot.open_position(con, cand, raw_entry_px=305.0, source_tag="AUTO_1518")
        assert entry is not None

        # 1. Same-day MTM with morning low <= cur_sl must NOT stop out a brand-new 15:18 entry
        fake_same_day = {"BEL": (today_iso, 290.0, 310.0, 270.0, 306.0, 500000.0)}
        with patch.object(bot, "fetch_today_bars_parallel", return_value=fake_same_day):
            stopped = bot.refresh_open_positions_mtm(con, check_hard_stops=True)
        assert stopped == [], f"Same-day morning dip must not stop out entry-day position: {stopped}"
        assert con.execute("SELECT COUNT(*) FROM bot_positions WHERE symbol='BEL'").fetchone()[0] == 1

        # 2. Holiday / missing bar at 09:16 open must NOT execute queued exit at stale fallback_px
        con.execute("UPDATE bot_positions SET queued_exit_reason='TRAIL_EMA50' WHERE symbol='BEL'")
        con.commit()
        state_path.write_text(
            json.dumps({
                "updated_at_ist": f"{today_iso} 15:18:10 IST",
                "regime": {"as_of": today_iso, "gate_ok": True, "label": "GO", "nifty500": {"above50": True, "close": 24000}},
                "sectors": [],
                "ready_watchlist": [],
                "today_breakouts": [{"symbol": "BEL", "action_status": "ENTERED"}],
            }),
            encoding="utf-8",
        )
        con.close()

        with (
            patch.object(bot, "STATE_JSON", state_path),
            patch.object(bot, "process_ords_commands", return_value=0),
            patch.object(bot, "fetch_today_bars_parallel", return_value={}),
        ):
            snap_open = bot.run_phase("open", db_path=db, publish=False)
        assert snap_open["portfolio"]["open_count"] == 1, "Queued exit must be deferred when today's bar is absent (holiday)"
        assert len(snap_open["today_breakouts"]) == 1, "Same-date today_breakouts must be preserved across phases"

        # 3. Same-day EOD with morning low <= cur_sl must NOT stop out entry-day position, and preserves today_breakouts
        fake_meta = {
            "as_of_date": today_iso,
            "regime": {"as_of": today_iso, "gate_ok": True, "label": "GO", "nifty500": {"above50": True, "close": 24000}},
            "sectors": [],
            "sec_lookup": {"Capital Goods": {"idx_above50": True}},
            "ready": [],
            "idx_metrics": {},
            "summaries_by_sym": {
                "BEL": {"date": today_iso, "open": 290.0, "high": 310.0, "low": 270.0, "close": 307.0, "ema21": 285.0, "ema50": 270.0},
            },
        }
        with (
            patch.object(bot, "STATE_JSON", state_path),
            patch.object(bot, "process_ords_commands", return_value=0),
            patch.object(bot, "sync_eod_bhavcopy_and_indices", return_value=today_iso),
            patch.object(bot, "compute_full_market_snapshot", return_value=fake_meta),
        ):
            snap_eod = bot.run_phase("eod", db_path=db, publish=False)
        assert snap_eod["portfolio"]["open_count"] == 1, "EOD must not stop out entry-day position on pre-entry morning low"
        assert len(snap_eod["today_breakouts"]) == 1, "EOD must preserve same-date today_breakouts"

        # 4. Next-day MTM with low <= cur_sl MUST trigger INIT_SL
        con2 = sqlite3.connect(str(db))
        con2.execute("UPDATE bot_positions SET entry_date='2026-12-01' WHERE symbol='BEL'")
        con2.commit()
        with patch.object(bot, "fetch_today_bars_parallel", return_value=fake_same_day):
            stopped2 = bot.refresh_open_positions_mtm(con2, check_hard_stops=True)
        assert len(stopped2) == 1 and stopped2[0]["reason"] == "INIT_SL"
        con2.close()

        # 5. fetch_upstox_today_bar rejects prior-day candle when expected_date is set
        stale_json = json.dumps({"data": {"candles": [["2026-12-04T00:00:00+05:30", 100, 105, 99, 104, 1000]]}}).encode()
        with patch.object(bot, "http_get_bytes", return_value=(200, stale_json)):
            assert bot.fetch_upstox_today_bar("NSE_EQ|TEST", expected_date="2026-12-07") is None
            assert bot.fetch_upstox_today_bar("NSE_EQ|TEST", expected_date="2026-12-04") is not None

    print("PASS: test_regression_guards (same-day SL guard, holiday exit defer, EOD breakout preserve, next-day SL, stale bar reject ALL PASS)")


if __name__ == "__main__":
    test_full_lifecycle()
    test_regression_guards()
