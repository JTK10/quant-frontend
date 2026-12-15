"""Portable SQLite Trading Journal store, P&L analytics, and CSV/Markdown auto-exporter.

Pure Python stdlib (sqlite3, csv, json, gzip). Zero vendor lock-in: all trades,
notes, and pre-9:15 F&O morning briefs live in journal.db + auto-exported
journal.csv & journal.md on VM1.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import csv
import gzip
import hashlib
import json
import math
import os
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_ROOT = Path(os.environ.get("TRADING_JOURNAL_DIR", "/home/ubuntu/trading-journal"))


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> str:
    return now_ist().strftime("%Y-%m-%d")


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return default


class JournalDB:
    def __init__(self, root: Path = DEFAULT_ROOT):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "journal.db"
        self.csv_path = self.root / "journal.csv"
        self.md_path = self.root / "journal.md"
        self.screens_dir = self.root / "screenshots"
        self.screens_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(str(self.db_path), timeout=15)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA journal_mode=WAL;")
            con.execute("PRAGMA synchronous=NORMAL;")
            with con:
                yield con
        finally:
            con.close()

    def _init_schema(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trade_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    segment TEXT NOT NULL DEFAULT 'FNO',
                    side TEXT NOT NULL DEFAULT 'BULL',
                    instrument TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL DEFAULT 0,
                    entry_px REAL NOT NULL DEFAULT 0,
                    exit_px REAL NOT NULL DEFAULT 0,
                    gross_pnl REAL NOT NULL DEFAULT 0,
                    charges REAL NOT NULL DEFAULT 0,
                    net_pnl REAL NOT NULL DEFAULT 0,
                    setup_tag TEXT NOT NULL DEFAULT 'MANUAL',
                    emotion_tag TEXT NOT NULL DEFAULT '',
                    mistake_tag TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    screenshot_path TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'telegram',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(trade_date DESC, id DESC);

                CREATE TABLE IF NOT EXISTS daily_notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    note_date TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    mood TEXT NOT NULL DEFAULT '',
                    lessons TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_notes_date ON daily_notes(note_date DESC, id DESC);

                CREATE TABLE IF NOT EXISTS morning_briefs (
                    brief_date TEXT PRIMARY KEY,
                    generated_at TEXT NOT NULL,
                    results_json TEXT NOT NULL DEFAULT '[]',
                    news_json TEXT NOT NULL DEFAULT '[]',
                    ban_list_json TEXT NOT NULL DEFAULT '[]',
                    summary_md TEXT NOT NULL DEFAULT '',
                    provider TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def get_meta(self, key: str, default: str = "") -> str:
        with self._connect() as con:
            row = con.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
            return str(row["v"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as con:
            con.execute(
                "INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                (key, str(value)),
            )

    def append_chat(self, role: str, text: str) -> None:
        with self._connect() as con:
            con.execute(
                "INSERT INTO chat_history(role, text, created_at) VALUES(?, ?, ?)",
                (role[:16], text[:1500], now_ist().isoformat(timespec="seconds")),
            )
            con.execute(
                "DELETE FROM chat_history WHERE id NOT IN (SELECT id FROM chat_history ORDER BY id DESC LIMIT 20)"
            )

    def recent_chat(self, limit: int = 10) -> List[dict]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT role, text, created_at FROM chat_history ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def add_trade(self, item: Dict[str, Any]) -> int:
        trade_date = str(item.get("trade_date") or today_ist())[:10]
        symbol = str(item.get("symbol") or "UNKNOWN").strip().upper()[:32]
        segment = str(item.get("segment") or "FNO").strip().upper()[:12]
        side = str(item.get("side") or "BULL").strip().upper()[:8]
        if side in ("LONG", "BUY", "CE"):
            side = "BULL"
        elif side in ("SHORT", "SELL", "PE"):
            side = "BEAR"
        instrument = str(item.get("instrument") or symbol).strip()[:64]
        qty = _safe_int(item.get("qty"), 0)
        entry_px = round(_safe_float(item.get("entry_px"), 0.0), 2)
        exit_px = round(_safe_float(item.get("exit_px"), 0.0), 2)
        charges = round(abs(_safe_float(item.get("charges"), 0.0)), 2)

        raw_gross = item.get("gross_pnl")
        raw_net = item.get("net_pnl")
        if raw_net is not None and raw_gross is None:
            net_pnl = round(_safe_float(raw_net), 2)
            gross_pnl = round(net_pnl + charges, 2)
        elif raw_gross is not None and raw_net is None:
            gross_pnl = round(_safe_float(raw_gross), 2)
            net_pnl = round(gross_pnl - charges, 2)
        elif raw_gross is not None and raw_net is not None:
            gross_pnl = round(_safe_float(raw_gross), 2)
            net_pnl = round(_safe_float(raw_net), 2)
        else:
            sgn = 1.0 if side == "BULL" else -1.0
            gross_pnl = round(sgn * (exit_px - entry_px) * qty, 2) if (qty > 0 and entry_px > 0 and exit_px > 0) else 0.0
            net_pnl = round(gross_pnl - charges, 2)

        setup_tag = str(item.get("setup_tag") or "MANUAL").strip().upper()[:24]
        emotion_tag = str(item.get("emotion_tag") or "").strip()[:32]
        mistake_tag = str(item.get("mistake_tag") or "").strip()[:48]
        notes = str(item.get("notes") or "").strip()[:1000]
        screenshot_path = str(item.get("screenshot_path") or "").strip()[:260]
        source = str(item.get("source") or "telegram").strip()[:24]
        created_at = str(item.get("created_at") or now_ist().isoformat(timespec="seconds"))

        with self._connect() as con:
            cur = con.execute(
                """
                INSERT INTO trades(
                    trade_date, symbol, segment, side, instrument, qty, entry_px, exit_px,
                    gross_pnl, charges, net_pnl, setup_tag, emotion_tag, mistake_tag,
                    notes, screenshot_path, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade_date, symbol, segment, side, instrument, qty, entry_px, exit_px,
                    gross_pnl, charges, net_pnl, setup_tag, emotion_tag, mistake_tag,
                    notes, screenshot_path, source, created_at,
                ),
            )
            tid = int(cur.lastrowid)
        self.export_portable_files()
        return tid

    def delete_trade(self, trade_id: int) -> bool:
        with self._connect() as con:
            cur = con.execute("DELETE FROM trades WHERE id = ?", (int(trade_id),))
            deleted = cur.rowcount > 0
        if deleted:
            self.export_portable_files()
        return deleted

    def delete_last_trade(self) -> Optional[dict]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 1").fetchone()
            if not row:
                return None
            rec = dict(row)
            con.execute("DELETE FROM trades WHERE id = ?", (rec["id"],))
        self.export_portable_files()
        return rec

    def add_note(
        self,
        content: str,
        note_date: Optional[str] = None,
        title: str = "",
        mood: str = "",
        lessons: str = "",
    ) -> int:
        nd = str(note_date or today_ist())[:10]
        created_at = now_ist().isoformat(timespec="seconds")
        with self._connect() as con:
            cur = con.execute(
                "INSERT INTO daily_notes(note_date, title, content, mood, lessons, created_at) VALUES(?, ?, ?, ?, ?, ?)",
                (nd, title.strip()[:120], content.strip()[:2500], mood.strip()[:32], lessons.strip()[:600], created_at),
            )
            nid = int(cur.lastrowid)
        self.export_portable_files()
        return nid

    def delete_note(self, note_id: int) -> bool:
        with self._connect() as con:
            cur = con.execute("DELETE FROM daily_notes WHERE id = ?", (int(note_id),))
            deleted = cur.rowcount > 0
        if deleted:
            self.export_portable_files()
        return deleted

    def save_morning_brief(
        self,
        brief_date: str,
        results: List[dict],
        news: List[dict],
        ban_list: List[str],
        summary_md: str,
        provider: str = "",
    ) -> None:
        gen_at = now_ist().isoformat(timespec="seconds")
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO morning_briefs(brief_date, generated_at, results_json, news_json, ban_list_json, summary_md, provider)
                VALUES(?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(brief_date) DO UPDATE SET
                    generated_at=excluded.generated_at,
                    results_json=excluded.results_json,
                    news_json=excluded.news_json,
                    ban_list_json=excluded.ban_list_json,
                    summary_md=excluded.summary_md,
                    provider=excluded.provider
                """,
                (
                    brief_date[:10],
                    gen_at,
                    json.dumps(results[:40], ensure_ascii=False),
                    json.dumps(news[:40], ensure_ascii=False),
                    json.dumps(ban_list[:40], ensure_ascii=False),
                    summary_md[:6000],
                    provider[:32],
                ),
            )

    def list_trades(self, limit: int = 200) -> List[dict]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM trades ORDER BY trade_date DESC, id DESC LIMIT ?", (int(limit),)).fetchall()
            return [dict(r) for r in rows]

    def list_notes(self, limit: int = 40) -> List[dict]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM daily_notes ORDER BY note_date DESC, id DESC LIMIT ?", (int(limit),)).fetchall()
            return [dict(r) for r in rows]

    def list_briefs(self, limit: int = 7) -> List[dict]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM morning_briefs ORDER BY brief_date DESC LIMIT ?", (int(limit),)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                out.append({
                    "brief_date": d["brief_date"],
                    "generated_at": d["generated_at"],
                    "results": json.loads(d["results_json"] or "[]"),
                    "news": json.loads(d["news_json"] or "[]"),
                    "ban_list": json.loads(d["ban_list_json"] or "[]"),
                    "summary_md": d["summary_md"],
                    "provider": d["provider"],
                })
            return out

    @staticmethod
    def _calc_stats(rows: List[dict]) -> Dict[str, Any]:
        n = len(rows)
        if n == 0:
            return {
                "trades": 0, "wins": 0, "losses": 0, "breakeven": 0,
                "win_rate": 0.0, "profit_factor": 0.0,
                "gross_pnl": 0.0, "charges": 0.0, "net_pnl": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0,
                "best_trade": 0.0, "worst_trade": 0.0,
                "max_drawdown": 0.0, "streak": 0,
            }
        nets = [float(r["net_pnl"]) for r in rows]
        gross = sum(float(r["gross_pnl"]) for r in rows)
        chg = sum(float(r["charges"]) for r in rows)
        net = sum(nets)
        wins = [x for x in nets if x > 0]
        losses = [x for x in nets if x < 0]
        be = n - len(wins) - len(losses)
        sum_w = sum(wins)
        sum_l = abs(sum(losses))
        pf = round(sum_w / sum_l, 2) if sum_l > 0 else (99.0 if sum_w > 0 else 0.0)

        # Equity curve & drawdown in chronological order
        chron = list(reversed(rows))
        eq = 0.0
        peak = 0.0
        mdd = 0.0
        streak = 0
        for r in chron:
            x = float(r["net_pnl"])
            eq += x
            if eq > peak:
                peak = eq
            dd = eq - peak
            if dd < mdd:
                mdd = dd
            if x > 0:
                streak = streak + 1 if streak >= 0 else 1
            elif x < 0:
                streak = streak - 1 if streak <= 0 else -1

        return {
            "trades": n,
            "wins": len(wins),
            "losses": len(losses),
            "breakeven": be,
            "win_rate": round(len(wins) / n * 100.0, 1),
            "profit_factor": pf,
            "gross_pnl": round(gross, 2),
            "charges": round(chg, 2),
            "net_pnl": round(net, 2),
            "avg_win": round(sum_w / len(wins), 2) if wins else 0.0,
            "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
            "best_trade": round(max(nets), 2),
            "worst_trade": round(min(nets), 2),
            "max_drawdown": round(mdd, 2),
            "streak": streak,
        }

    def build_snapshot(self) -> Dict[str, Any]:
        all_trades = self.list_trades(limit=500)
        today = today_ist()
        today_dt = date.fromisoformat(today)
        week_start = (today_dt - timedelta(days=today_dt.weekday())).isoformat()
        month_start = today[:8] + "01"

        today_rows = [r for r in all_trades if r["trade_date"] == today]
        week_rows = [r for r in all_trades if r["trade_date"] >= week_start]
        month_rows = [r for r in all_trades if r["trade_date"] >= month_start]

        # Daily P&L calendar & equity curve
        by_day: Dict[str, Dict[str, Any]] = {}
        for r in reversed(all_trades):
            d = r["trade_date"]
            ent = by_day.setdefault(d, {"date": d, "net_pnl": 0.0, "gross_pnl": 0.0, "charges": 0.0, "trades": 0, "wins": 0})
            ent["net_pnl"] = round(ent["net_pnl"] + float(r["net_pnl"]), 2)
            ent["gross_pnl"] = round(ent["gross_pnl"] + float(r["gross_pnl"]), 2)
            ent["charges"] = round(ent["charges"] + float(r["charges"]), 2)
            ent["trades"] += 1
            if float(r["net_pnl"]) > 0:
                ent["wins"] += 1

        daily_series: List[dict] = []
        cum = 0.0
        for d in sorted(by_day.keys()):
            ent = by_day[d]
            cum = round(cum + ent["net_pnl"], 2)
            ent["cum_pnl"] = cum
            daily_series.append(ent)

        # Setup breakdown
        setup_map: Dict[str, List[dict]] = {}
        mistake_map: Dict[str, List[dict]] = {}
        for r in all_trades:
            st = (r.get("setup_tag") or "MANUAL").upper()
            setup_map.setdefault(st, []).append(r)
            mt = (r.get("mistake_tag") or "").strip()
            if mt:
                mistake_map.setdefault(mt, []).append(r)

        by_setup = []
        for st, srows in setup_map.items():
            ss = self._calc_stats(srows)
            by_setup.append({"setup": st, "trades": ss["trades"], "win_rate": ss["win_rate"], "net_pnl": ss["net_pnl"], "profit_factor": ss["profit_factor"]})
        by_setup.sort(key=lambda x: x["net_pnl"], reverse=True)

        by_mistake = []
        for mt, mrows in mistake_map.items():
            ms = self._calc_stats(mrows)
            by_mistake.append({"mistake": mt, "count": ms["trades"], "net_pnl": ms["net_pnl"]})
        by_mistake.sort(key=lambda x: x["net_pnl"])

        return {
            "generated_at": now_ist().isoformat(timespec="seconds"),
            "today_date": today,
            "stats": {
                "all": self._calc_stats(all_trades),
                "today": self._calc_stats(today_rows),
                "week": self._calc_stats(week_rows),
                "month": self._calc_stats(month_rows),
            },
            "daily_series": daily_series[-90:],
            "by_setup": by_setup[:15],
            "by_mistake": by_mistake[:12],
            "trades": all_trades[:150],
            "notes": self.list_notes(limit=35),
            "briefs": self.list_briefs(limit=7),
        }

    def export_portable_files(self) -> None:
        """Auto-export human-readable journal.csv and journal.md for zero vendor lock-in."""
        trades = self.list_trades(limit=2000)
        notes = self.list_notes(limit=100)

        # 1. Atomic CSV export
        csv_tmp = self.csv_path.with_suffix(".csv.tmp")
        cols = [
            "id", "trade_date", "symbol", "segment", "side", "instrument",
            "qty", "entry_px", "exit_px", "gross_pnl", "charges", "net_pnl",
            "setup_tag", "emotion_tag", "mistake_tag", "notes", "source", "created_at",
        ]
        with csv_tmp.open("w", encoding="utf-8", newline="") as f:
            try:
                os.chmod(csv_tmp, 0o600)
            except OSError:
                pass
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in trades:
                w.writerow(r)
            f.flush()
            os.fsync(f.fileno())
        os.replace(csv_tmp, self.csv_path)

        # 2. Atomic Markdown export
        md_tmp = self.md_path.with_suffix(".md.tmp")
        st = self._calc_stats(trades)
        lines = [
            "# Personal Trading Journal",
            f"_Updated: {now_ist().strftime('%Y-%m-%d %H:%M IST')}_",
            "",
            f"- **Trades:** {st['trades']} ({st['wins']}W / {st['losses']}L, **{st['win_rate']}% WR**, PF **{st['profit_factor']}**)",
            f"- **Net P&L:** ₹{st['net_pnl']:,.2f} (Gross ₹{st['gross_pnl']:,.2f}, Charges ₹{st['charges']:,.2f})",
            "",
            "## Recent Trades",
            "| Date | Instrument | Side | Qty | Net P&L | Setup | Mistake | Notes |",
            "|---|---|---|---:|---:|---|---|---|",
        ]
        for r in trades[:100]:
            note_s = str(r.get("notes") or "").replace("|", "/").replace("\n", " ")[:120]
            lines.append(
                f"| {r['trade_date']} | {r['instrument']} | {r['side']} | {r['qty']} | ₹{float(r['net_pnl']):,.0f} | {r['setup_tag']} | {r['mistake_tag']} | {note_s} |"
            )
        if notes:
            lines.extend(["", "## Daily Notes & Lessons"])
            for n in notes[:30]:
                lines.append(f"- **{n['note_date']}** {('[' + n['mood'] + '] ') if n['mood'] else ''}{n['title'] + ': ' if n['title'] else ''}{n['content']}")
        with md_tmp.open("w", encoding="utf-8") as f:
            try:
                os.chmod(md_tmp, 0o600)
            except OSError:
                pass
            f.write("\n".join(lines) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(md_tmp, self.md_path)


def build_ords_envelope(snap: Dict[str, Any], source: str = "rk_journal", cap: str = "RK_JOURNAL") -> Dict[str, Any]:
    raw_bytes = json.dumps(snap, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    gz_b64 = base64.b64encode(gzip.compress(raw_bytes, compresslevel=6)).decode("ascii")
    ts_val = round(time.time(), 3)
    day_iso = snap.get("today_date") or today_ist()
    sig_date = day_iso.replace("-", "")
    doc_id = hashlib.sha1(f"{source}|{day_iso}|{int(ts_val)}".encode("utf-8")).hexdigest()[:24]
    return {
        "Doc_ID": doc_id,
        "sig_date": sig_date,
        "source": source,
        "cap": cap,
        "kind": "SNAPSHOT",
        "encoding": "gzip+base64",
        "ts": ts_val,
        "time": now_ist().strftime("%H:%M:%S"),
        "payload": gz_b64,
    }
