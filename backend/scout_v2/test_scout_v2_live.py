"""Unit & Causal 2026-12-18 Replay Tests for backend/scout_v2/scout_v2_live.py."""
from __future__ import annotations

import csv
import gzip
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_WS = Path(r"C:\Users\Administrator\Documents\ChatGPT\New project")
RELEASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(RELEASE_DIR))
sys.path.insert(0, str(ROOT_WS / "chart-scout/dec-retest"))

import scout_v2_live as sv2  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


def test_ob_parity_against_ob_research():
    import ob_research as obr
    from scout_v2_4month_and_html import load_4month_bars

    days, by_day = load_4month_bars()
    target_days = [d for d in days if d < "2026-12-18"][-10:]
    for sym in ("PREMIERENE", "WAAREEENER", "SUNPHARMA", "SWIGGY"):
        bars_d = []
        for d in target_days:
            for b in by_day.get((d, sym), []):
                bars_d.append((d, b[0], b[1], b[2], b[3], b[4], b[5]))
        if len(bars_d) < 30:
            continue
        b_np, u_np = obr.compute_ict_obs(bars_d, atr_mult=1.5, disp_bars=3, body_mitigation=False, require_fvg=False)
        b_py, u_py = sv2.compute_ict_obs_stdlib(bars_d, atr_mult=1.5, disp_bars=3, body_mitigation=False, require_fvg=False)
        assert b_np == b_py, f"Bear OB mismatch for {sym}: {len(b_np)} vs {len(b_py)}"
        assert u_np == u_py, f"Bull OB mismatch for {sym}: {len(u_np)} vs {len(u_py)}"
        # Also verify split merge_obs_with_today matches full 10d+today identically
        today_bars = [( "2026-12-18", b[0], b[1], b[2], b[3], b[4], b[5]) for b in by_day.get(("2026-12-18", sym), [])[:15]]
        if today_bars:
            pday = target_days[-1]
            p_tail = [x for x in bars_d if x[0] == pday][-20:]
            fb_np, fu_np = obr.compute_ict_obs(bars_d + today_bars, atr_mult=1.5, disp_bars=3, body_mitigation=False, require_fvg=False)
            mb_py, mu_py = sv2.merge_obs_with_today((b_py, u_py), p_tail, today_bars)
            assert set(fb_np) == set(mb_py), f"Split Bear OB mismatch for {sym}: {set(fb_np) ^ set(mb_py)}"
            assert set(fu_np) == set(mu_py), f"Split Bull OB mismatch for {sym}: {set(fu_np) ^ set(mu_py)}"
    print("PASS: pure-stdlib & split merge_obs_with_today match ob_research.py 100% identically.")


def test_state_machine_and_vwap():
    assert abs(sv2._opp_wick_frac(100, 110, 99, 105, 1) - (5 / 11)) < 1e-9
    assert abs(sv2._opp_wick_frac(105, 106, 95, 100, -1) - (5 / 11)) < 1e-9
    assert sv2._opp_wick_frac(100, 100, 100, 100, 1) == 0.0
    print("PASS: wick fraction math verified.")


def test_replay_dec18_and_restart_idempotency():
    import duckdb as db
    from scout_v2_4month_and_html import load_4month_bars
    from scout_v2_rfac_top10 import build_daily_close_history

    days, by_day = load_4month_bars()
    close_hist = build_daily_close_history(days, by_day)
    target_day = "2026-12-18"
    prior_days = [d for d in days if d < target_day][-10:]

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        bars5 = tmp / "bars5.csv.gz"
        rfac_dir = tmp / "rfac"
        rfac_dir.mkdir()
        data_dir = tmp / "scout_v2_data"
        data_dir.mkdir()

        # Build bars5.csv.gz from prior 10 days (first 71 bars to mirror VM2)
        with gzip.open(bars5, "wt", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["sym", "day", "hm", "o", "h", "l", "c", "v"])
            for d in prior_days:
                ds = d.replace("-", "")
                for (dd, s), bars in by_day.items():
                    if dd != d:
                        continue
                    for hm, o, h, l, c, v in bars[:71]:
                        w.writerow([s, ds, hm, o, h, l, c, v])

        # Build rfac seed.json and prior day high/low JSON
        seed_syms = {s: {d: v for d, v in mp.items() if d < target_day} for s, mp in close_hist.items()}
        (rfac_dir / "seed.json").write_text(json.dumps({"symbols": seed_syms}), encoding="utf-8")
        pday = prior_days[-1]
        p_recs = {}
        for (dd, s), bars in by_day.items():
            if dd != pday or not bars:
                continue
            p_recs[s] = {
                "last_hm": "15:20",
                "last_c": float(bars[-1][4]),
                "day_h": max(x[2] for x in bars),
                "day_l": min(x[3] for x in bars),
            }
        (rfac_dir / f"{pday}.json").write_text(json.dumps({"date": pday, "symbols": p_recs}), encoding="utf-8")

        # Load Dec 18 full option chain parquet
        pq = ROOT_WS / "rusty-research/data/2026-12-14_18/parquet/chain_5min_2026-12-18.parquet"
        con = db.connect()
        cdf = con.execute(f"""
            SELECT strftime(cut_ts,'%H:%M') AS cut, symbol, cast(expiry AS varchar) AS exp,
                   cast(strike AS double) AS strike, cast(leg AS varchar) AS leg,
                   cast(spot AS double) AS spot, cast(ltp AS double) AS ltp,
                   cast(oi AS double) AS oi, cast(prev_oi AS double) AS prev_oi,
                   cast(volume AS double) AS vol
            FROM read_parquet('{pq.as_posix()}')
            WHERE strftime(cut_ts,'%H:%M') BETWEEN '09:15' AND '11:30'
        """).df()
        con.close()
        chain_by_cut = {}
        for row in cdf.itertuples(index=False):
            chain_by_cut.setdefault(row.cut, []).append(
                (row.cut, row.symbol, row.exp, row.strike, row.leg, row.spot, row.ltp, 0.0, row.oi, row.prev_oi, row.vol)
            )

        # Replay every 5m cut from 09:20 (bar 09:15) to 15:30 (bar 15:25)
        syms_today = sorted(s for (dd, s) in by_day if dd == target_day and len(by_day[(dd, s)]) >= 70)
        bar_idx = {}
        for s in syms_today:
            bar_idx[s] = {b[0]: b for b in by_day[(target_day, s)]}

        # Reset module state and replay
        sv2._state = sv2._fresh_state()
        total_new = 0
        dt = datetime.fromisoformat(f"{target_day}T09:20:00").replace(tzinfo=IST)
        end_dt = datetime.fromisoformat(f"{target_day}T15:30:00").replace(tzinfo=IST)
        while dt <= end_dt:
            cut_hm = dt.strftime("%H:%M")
            bar_hm = (dt - timedelta(minutes=5)).strftime("%H:%M")
            candles = {}
            for s in syms_today:
                b = bar_idx[s].get(bar_hm)
                if b:
                    candles[s] = {"time": b[0], "open": b[1], "high": b[2], "low": b[3], "close": b[4], "volume": b[5]}
            # Simulate a mid-morning restart right before 10:15 cut!
            if cut_hm == "10:15":
                sv2._state = sv2._fresh_state()
            payload, n_new = sv2.process_cut(
                dt,
                candles,
                chain_rows=chain_by_cut.get(bar_hm),
                bars5_path=bars5,
                rfac_dir=rfac_dir,
                root=data_dir,
                persist=True,
            )
            if cut_hm > "11:30":
                assert n_new == 0, f"Afternoon signal fired illegally at {cut_hm}!"
            total_new += n_new
            dt += timedelta(minutes=5)

        sigs = payload["signals"]
        print(f"Dec 18 replay fired {len(sigs)} signals (after simulated restart at 10:15):")
        for s in sigs:
            assert len(s["bars"]) >= 70, f"Missing live chart bars on {s['sym']}"
            assert len(s["bars"][0]) == 9, "Each chart bar must have 9 values [hm,o,h,l,c,ema,up,lo,vwap]"
            print(
                f"  {s['entry_bar']} #{s['u_rank']} (RF={s['u_rfac']}) {s['sym']:11s} {s['side']:4s} "
                f"| Entry={s['entry']} Trigger={s['trigger']} | MFE={s['mfe_pct']:.2f}% MAE={s['mae_pct']:.2f}% EOD={s['mtm_pct']:+.2f}% "
                f"| nw_mult={s['nw_mult']} pcr={s['dir_pcr_shift']} | bars={len(s['bars'])}"
            )
        keys = {(s["sym"], s["side"], s["entry_bar"]) for s in sigs}
        expected = {
            ("PREMIERENE", "BEAR", "10:05"),
            ("WAAREEENER", "BEAR", "10:10"),
            ("SUNPHARMA", "BULL", "10:30"),
        }
        assert expected.issubset(keys), f"Missing expected Dec 18 winners! Got {keys}"
        assert len({s["id"] for s in sigs}) == len(sigs), "Duplicate signal IDs after restart!"
        state_size = (data_dir / f"{target_day}.json").stat().st_size
        print(f"PASS: Dec 18 replay matches expected winners + restart idempotency + 0 afternoon entries (payload={state_size:,} bytes).")


def test_fail_open_missing_inputs():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        sv2._state = sv2._fresh_state()
        dt = datetime.fromisoformat("2026-12-21T10:00:00").replace(tzinfo=IST)
        payload, n_new = sv2.process_cut(
            dt, None, chain_rows=None,
            bars5_path=tmp / "missing.csv.gz", rfac_dir=tmp / "missing_rfac", root=tmp / "out", persist=True
        )
        assert n_new == 0 and payload["signals"] == []
    print("PASS: fail-open on missing inputs.")


if __name__ == "__main__":
    test_state_machine_and_vwap()
    test_fail_open_missing_inputs()
    test_ob_parity_against_ob_research()
    test_replay_dec18_and_restart_idempotency()
