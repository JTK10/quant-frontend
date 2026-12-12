import datetime as dt
import json
import sqlite3
from pathlib import Path
import duckdb
import pandas as pd

PARQUET = Path(r"c:\Users\Administrator\Documents\ChatGPT\New project\nse-investment-research\data\nse_eq_daily_2023_2026.parquet")
FUND_CSV = Path(r"c:\Users\Administrator\Documents\ChatGPT\New project\nse-investment-research\results\final_investment_shortlist_2026-12-11.csv")
OUT_DB = Path(r"c:\Users\Administrator\Documents\ChatGPT\New project\flow-band-break\backend\invest_committee\invest_nse.db")

import sys
sys.path.insert(0, str(OUT_DB.parent))
from invest_bot import init_db


def main():
    if OUT_DB.exists():
        OUT_DB.unlink()
    con_d = duckdb.connect()
    # Keep last 290 trading dates (~14 months — plenty for 252-day 52W High + 220-day 200-DMA slope)
    dates = [r[0] for r in con_d.execute(f"SELECT DISTINCT date FROM read_parquet('{PARQUET.as_posix()}') ORDER BY date DESC LIMIT 290").fetchall()]
    min_d = min(dates)
    print(f"Seeding {len(dates)} trading dates from {min_d} to {max(dates)}...", flush=True)
    df = con_d.execute(
        f"SELECT date, symbol, prev_close, open, high, low, close, volume, turnover_lacs, trades, deliv_qty, deliv_pct "
        f"FROM read_parquet('{PARQUET.as_posix()}') WHERE date >= '{min_d}'"
    ).df()
    con_d.close()

    conn = sqlite3.connect(str(OUT_DB))
    init_db(conn)
    conn.executemany(
        "INSERT OR REPLACE INTO eq_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        df.itertuples(index=False, name=None),
    )

    # Pre-seed fund_cache from our already-verified Dec 11 Screener scan
    if FUND_CSV.exists():
        fdf = pd.read_csv(FUND_CSV)
        seeded = 0
        for r in fdf[fdf["ok"] == True].itertuples():
            rec = {
                "symbol": r.symbol,
                "ok": True,
                "screener_url": "" if pd.isna(r.screener_url) else str(r.screener_url),
                "sector": "General" if pd.isna(r.sector) else str(r.sector).split("·")[0].strip(),
                "industry": "" if pd.isna(r.sector) else str(r.sector),
                "is_financial": bool(r.is_financial),
                "mcap_cr": None if pd.isna(r.mcap_cr) else float(r.mcap_cr),
                "pe": None if pd.isna(r.pe) else float(r.pe),
                "peg": None if pd.isna(r.peg) else float(r.peg),
                "roce": None if pd.isna(r.roce) else float(r.roce),
                "roe": None if pd.isna(r.roe) else float(r.roe),
                "sales_ttm": None if pd.isna(r.sales_ttm) else float(r.sales_ttm),
                "profit_ttm": None if pd.isna(r.profit_ttm) else float(r.profit_ttm),
                "q_pat_yoy": None if pd.isna(r.q_yoy_pat) else float(r.q_yoy_pat),
                "opm_chg": None if pd.isna(r.opm_yoy_chg) else float(r.opm_yoy_chg),
                "de_ratio": None if pd.isna(r.de_ratio) else float(r.de_ratio),
                "prom_pct": None if pd.isna(r.prom_pct) else float(r.prom_pct),
                "inst_pct": None if pd.isna(r.inst_pct) else float(r.inst_pct),
                "inst_chg": None if pd.isna(r.inst_chg) else float(r.inst_chg),
                "fund_score": float(r.fund_score),
                "grade": str(r.grade),
                "notes": "—" if pd.isna(r.notes) else str(r.notes),
            }
            conn.execute(
                "INSERT OR REPLACE INTO fund_cache VALUES (?,?,?)",
                (r.symbol, dt.date.today().isoformat(), json.dumps(rec)),
            )
            seeded += 1
        print(f"Pre-seeded {seeded} Screener fundamental cache entries.", flush=True)

    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    print(f"Created {OUT_DB} ({OUT_DB.stat().st_size / (1024*1024):.1f} MiB, {len(df):,} rows)", flush=True)


if __name__ == "__main__":
    main()
