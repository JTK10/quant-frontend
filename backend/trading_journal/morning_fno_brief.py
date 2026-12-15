"""Pre-09:15 IST Daily NSE F&O News, Quarterly Results & Ban List Collector (pure stdlib).

Runs automatically every weekday at 08:45 IST via systemd timer (or on demand via `/brief` in Telegram).
Pulls 100% free public sources — no paid news API required:
  1. Official NSE Corporate Announcements & Board Meetings (Quarterly Results / Financial Results)
  2. Official NSE F&O Security Ban List (fo_secban.csv)
  3. Indian Market RSS feeds (Economic Times, Moneycontrol, Livemint) filtered strictly to NSE F&O stocks

Summarizes via pluggable llm_adapter (Gemini free tier / OpenAI / Groq / OpenRouter) with
clean deterministic fallback if offline or API key not yet added.
"""
from __future__ import annotations

import csv
import gzip
import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from journal_db import DEFAULT_ROOT, JournalDB, now_ist, today_ist
import llm_adapter

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
)

RSS_FEEDS = [
    ("ET Markets", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms"),
    ("Moneycontrol", "https://www.moneycontrol.com/rss/marketreports.xml"),
    ("Livemint", "https://www.livemint.com/rss/markets"),
]

CATALYST_RE = re.compile(
    r"\b(q[1-4]|quarter(?:ly)?|results?|earnings?|profit|pat|ebitda|revenue|margin|"
    r"usfda|rbi|sebi|block deal|bulk deal|order win|contract|dividend|bonus|split|"
    r"demerger|merger|acquisition|stake|downgrade|upgrade|target price|nifty|gift nifty|"
    r"fed|cpi|crude|guidance|penalty|ban|f&o)\b",
    re.I,
)

RESULT_RE = re.compile(
    r"\b(financial results?|quarterly results?|unaudited|audited|q[1-4]\s*(?:results?|fy|earnings?|profit|pat|numbers?)|earnings?)\b",
    re.I,
)

FALLBACK_FNO_SYMS = frozenset({
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL", "ITC", "LT",
    "AXISBANK", "KOTAKBANK", "BAJFINANCE", "MARUTI", "SUNPHARMA", "M&M", "HCLTECH", "TITAN",
    "ULTRACEMCO", "NTPC", "ONGC", "POWERGRID", "TATASTEEL", "HINDALCO", "JSWSTEEL", "ADANIENT",
    "ADANIPORTS", "BEL", "HAL", "BHEL", "BPCL", "IOC", "HINDPETRO", "COALINDIA", "WIPRO",
    "TECHM", "PERSISTENT", "COFORGE", "LUPIN", "CIPLA", "DRREDDY", "DIVISLAB", "AUROPHARMA",
    "BIOCON", "DMART", "TRENT", "INDIGO", "BSE", "CDSL", "MCX", "ANGELONE", "DLF", "GODREJPROP",
    "OBEROIRLTY", "LODHA", "SRF", "BOSCHLTD", "BHARATFORG", "EICHERMOT", "TVSMOTOR", "BAJAJ-AUTO",
    "HEROMOTOCO", "MOTHERSON", "ASHOKLEY", "TATAPOWER", "SIEMENS", "ABB", "CGPOWER", "POLYCAB",
    "DIXON", "ETERNAL", "SWIGGY", "PAYTM", "POLICYBZR", "JIOFIN", "SHRIRAMFIN", "CHOLAFIN",
    "MUTHOOTFIN", "PFC", "RECLTD", "IRFC", "RVNL", "MAZDOCK", "BDL", "SOLARINDS", "UPL",
})


def load_fno_universe() -> Set[str]:
    """Load the exact active NSE F&O universe from VM1 caracal daily CSV (218 symbols) or fallback."""
    syms: Set[str] = set()
    for p in (
        Path("/home/ubuntu/caracal/all_stocks_daily_data2.csv"),
        Path("/home/ubuntu/h29_swing/data/fno_symbols.txt"),
    ):
        if not p.exists():
            continue
        try:
            if p.suffix == ".csv":
                with p.open("r", encoding="utf-8", errors="ignore") as f:
                    rdr = csv.reader(f)
                    hdr = next(rdr, [])
                    sym_idx = 0
                    for i, c in enumerate(hdr):
                        if str(c).strip().lower() in ("symbol", "sym", "ticker", "name"):
                            sym_idx = i
                            break
                    for row in rdr:
                        if len(row) > sym_idx and row[sym_idx]:
                            s = str(row[sym_idx]).strip().upper()
                            if s and s.isascii():
                                syms.add(s)
            else:
                for line in p.read_text(encoding="utf-8").splitlines():
                    s = line.strip().upper()
                    if s:
                        syms.add(s)
            if len(syms) >= 50:
                return syms
        except Exception:
            pass
    return set(FALLBACK_FNO_SYMS)


def _make_nse_opener() -> urllib.request.OpenerDirector:
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [
        ("User-Agent", BROWSER_UA),
        ("Accept", "application/json, text/plain, */*"),
        ("Accept-Language", "en-US,en;q=0.9"),
        ("Referer", "https://www.nseindia.com/"),
    ]
    try:
        opener.open("https://www.nseindia.com/", timeout=8).read(1024)
    except Exception:
        pass
    return opener


def _read_maybe_gzip(resp) -> bytes:
    raw = resp.read(2_500_000)
    if resp.headers.get("Content-Encoding", "").lower() == "gzip":
        return gzip.decompress(raw)
    return raw


def fetch_nse_fno_results_and_announcements(fno_syms: Set[str], brief_date: str) -> Tuple[List[dict], List[dict]]:
    """Fetch official NSE event-calendar (quarterly results) & recent corporate announcements for F&O stocks."""
    results: List[dict] = []
    ann_news: List[dict] = []
    try:
        opener = _make_nse_opener()
    except Exception:
        return results, ann_news

    dt = datetime.strptime(brief_date, "%Y-%m-%d")
    d_from = (dt - timedelta(days=1)).strftime("%d-%m-%Y")
    d_to = (dt + timedelta(days=1)).strftime("%d-%m-%Y")

    # 1. NSE Event Calendar (upcoming/today's board meetings & quarterly financial results)
    try:
        url = f"https://www.nseindia.com/api/event-calendar?index=equities&from_date={d_from}&to_date={d_to}"
        with opener.open(url, timeout=10) as resp:
            items = json.loads(_read_maybe_gzip(resp).decode("utf-8", errors="ignore"))
        if isinstance(items, list):
            for it in items:
                sym = str(it.get("symbol") or "").strip().upper()
                if sym not in fno_syms:
                    continue
                purpose = str(it.get("purpose") or "").strip()
                desc = str(it.get("bm_desc") or "").strip()
                edate = str(it.get("date") or "").strip()
                blob = f"{purpose} {desc}"
                if RESULT_RE.search(blob) or "dividend" in blob.lower() or "split" in blob.lower():
                    results.append({
                        "symbol": sym,
                        "date": edate,
                        "purpose": purpose[:120],
                        "detail": desc[:200],
                        "kind": "QUARTERLY_RESULT" if RESULT_RE.search(blob) else "CORP_EVENT",
                        "source": "NSE Event Calendar",
                    })
    except Exception:
        pass

    # 2. NSE Corporate Announcements (yesterday after-hours + today pre-open)
    try:
        url = f"https://www.nseindia.com/api/corporate-announcements?index=equities&from_date={d_from}&to_date={d_to}"
        with opener.open(url, timeout=10) as resp:
            items = json.loads(_read_maybe_gzip(resp).decode("utf-8", errors="ignore"))
        if isinstance(items, list):
            seen_keys = set()
            for it in items:
                sym = str(it.get("symbol") or "").strip().upper()
                if sym not in fno_syms:
                    continue
                desc = str(it.get("desc") or "").strip()
                att = str(it.get("attchmntText") or "").strip()
                ts_s = str(it.get("an_dt") or "").strip()
                blob = f"{desc} {att}"
                key = f"{sym}|{desc[:50]}"
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                if RESULT_RE.search(blob):
                    results.append({
                        "symbol": sym,
                        "date": ts_s,
                        "purpose": desc[:120],
                        "detail": att[:200],
                        "kind": "RESULT_ANNOUNCED",
                        "source": "NSE Filing",
                    })
                elif CATALYST_RE.search(blob):
                    ann_news.append({
                        "symbol": sym,
                        "title": f"{sym}: {desc[:120]}",
                        "detail": att[:180],
                        "time": ts_s,
                        "source": "NSE Filing",
                    })
    except Exception:
        pass

    return results[:30], ann_news[:20]


def fetch_nse_fno_ban_list() -> List[str]:
    """Fetch official NSE F&O security ban list CSV."""
    url = "https://nsearchives.nseindia.com/content/fo/fo_secban.csv"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
        with urllib.request.urlopen(req, timeout=10) as resp:
            txt = resp.read(200_000).decode("utf-8", errors="ignore")
        banned: List[str] = []
        for line in txt.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit():
                sym = parts[1].upper()
                if sym and sym.isascii():
                    banned.append(sym)
        return banned[:30]
    except Exception:
        return []


def filter_rss_for_fno(xml_text: str, source_name: str, fno_syms: Set[str]) -> List[dict]:
    """Parse an RSS feed XML and keep only F&O stock-specific or high-impact market items."""
    out: List[dict] = []
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return out
    for item in root.findall(".//item")[:45]:
        title = (item.findtext("title") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", (item.findtext("description") or "")).strip()
        pub = (item.findtext("pubDate") or "").strip()
        if not title:
            continue
        blob = f"{title} {desc}"
        upper_tokens = set(re.findall(r"\b[A-Z][A-Z0-9&-]{2,14}\b", blob.upper()))
        matched_syms = sorted(s for s in upper_tokens if s in fno_syms and len(s) >= 3)
        is_catalyst = bool(CATALYST_RE.search(blob))
        if matched_syms or (is_catalyst and any(k in blob.lower() for k in ("gift nifty", "nifty", "rbi", "fed", "fii", "results", "q1", "q2", "q3", "q4"))):
            out.append({
                "symbol": matched_syms[0] if matched_syms else "MARKET",
                "symbols": matched_syms[:4],
                "title": title[:180],
                "detail": desc[:180],
                "time": pub[:32],
                "source": source_name,
                "is_result": bool(RESULT_RE.search(blob)),
            })
    return out


def fetch_rss_fno_news(fno_syms: Set[str]) -> List[dict]:
    collected: List[dict] = []
    seen: Set[str] = set()
    for name, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
            with urllib.request.urlopen(req, timeout=10) as resp:
                xml_txt = resp.read(1_000_000).decode("utf-8", errors="ignore")
            for item in filter_rss_for_fno(xml_txt, name, fno_syms):
                k = item["title"][:60].lower()
                if k not in seen:
                    seen.add(k)
                    collected.append(item)
        except Exception:
            continue
    return collected[:30]


def format_fallback_brief(brief_date: str, results: List[dict], news: List[dict], ban_list: List[str]) -> str:
    lines = [f"📊 F&O Pre-Market Brief · {brief_date} (Before 09:15 IST)"]
    if results:
        lines.append("\n🧾 Quarterly Results & Corp Events (F&O):")
        for r in results[:10]:
            lines.append(f"• {r['symbol']} ({r.get('kind', 'EVENT')}): {r.get('purpose', '')}")
    else:
        lines.append("\n🧾 Quarterly Results (F&O): No major F&O quarterly results flagged on NSE calendar.")
    if ban_list:
        lines.append(f"\n🚫 F&O Ban List ({len(ban_list)}): " + ", ".join(ban_list))
    if news:
        lines.append("\n📰 Key F&O News:")
        for n in news[:8]:
            lines.append(f"• [{n.get('symbol', 'MKT')}] {n['title']}")
    lines.append("\nhttps://quant-radar-ai.vercel.app/journal")
    return "\n".join(lines)


def generate_and_store_brief(db: JournalDB, brief_date: str | None = None) -> Dict[str, Any]:
    bdate = brief_date or today_ist()
    fno_syms = load_fno_universe()
    results, ann_news = fetch_nse_fno_results_and_announcements(fno_syms, bdate)
    ban_list = fetch_nse_fno_ban_list()
    rss_news = fetch_rss_fno_news(fno_syms)

    # Promote any RSS earnings headlines into results if not already present
    res_syms = {r["symbol"] for r in results}
    for n in rss_news:
        if n.get("is_result") and n.get("symbol") != "MARKET" and n["symbol"] not in res_syms:
            results.append({
                "symbol": n["symbol"],
                "date": bdate,
                "purpose": n["title"][:120],
                "detail": n.get("detail", ""),
                "kind": "RESULT_NEWS",
                "source": n["source"],
            })
            res_syms.add(n["symbol"])

    all_news = (ann_news + rss_news)[:30]

    provider = "fallback"
    try:
        summary_md, provider = llm_adapter.summarize_morning_brief(bdate, results, all_news, ban_list)
        if not summary_md:
            raise ValueError("Empty summary")
    except Exception:
        summary_md = format_fallback_brief(bdate, results, all_news, ban_list)
        provider = "deterministic-fallback"

    db.save_morning_brief(bdate, results, all_news, ban_list, summary_md, provider=provider)
    return {
        "brief_date": bdate,
        "results": results,
        "news": all_news,
        "ban_list": ban_list,
        "summary_md": summary_md,
        "provider": provider,
    }


def _load_env_files() -> None:
    for p in (DEFAULT_ROOT / ".env", Path("/home/ubuntu/footprint/.panther_env")):
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


if __name__ == "__main__":
    _load_env_files()
    db = JournalDB(DEFAULT_ROOT)
    brief = generate_and_store_brief(db)
    print(f"Morning brief saved for {brief['brief_date']} via {brief['provider']} (results={len(brief['results'])}, news={len(brief['news'])}, ban={len(brief['ban_list'])})")
    # Publish to ORDS + send Telegram message via journal_bot helpers
    try:
        import journal_bot
        journal_bot.publish_snapshot_to_ords(db)
        journal_bot.send_telegram_text(brief["summary_md"])
    except Exception as exc:
        print(f"Post-brief delivery warning: {type(exc).__name__}: {exc}")
