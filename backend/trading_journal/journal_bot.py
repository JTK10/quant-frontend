"""Personal Trading Journal Telegram Bot + ORDS Sync Service for VM1 (pure Python stdlib).

Security & Privacy:
  - Strictly locked to JOURNAL_TELEGRAM_CHAT_ID (ignores all messages from any other chat_id).
  - Secrets read from /home/ubuntu/trading-journal/.env (chmod 600) + /home/ubuntu/footprint/.panther_env.
  - Zero open inbound ports on VM1; publishes gzip+base64 snapshot to ORDS (source="rk_journal")
    and polls authenticated web commands (source="rk_journal_cmd") every 30s.

Telegram Commands:
  - Send any Broker P&L / Chart screenshot (+ optional caption) -> Gemini Vision logs trades & notes!
  - /summary or /pnl  -> Today / Week / Month Net P&L, WR, PF, Streak
  - /add SYM BULL|BEAR NET_PNL [SETUP] [NOTES] -> Instant manual trade log (zero LLM call)
  - /note <text>      -> Save a daily trading note / lesson
  - /undo             -> Delete the last logged trade
  - /brief            -> Run & send today's NSE F&O News & Quarterly Results brief now
  - /export           -> Send portable journal.csv right into Telegram
  - Any natural text  -> Answered via pluggable LLM using your real SQLite stats
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from journal_db import DEFAULT_ROOT, JournalDB, build_ords_envelope, now_ist, today_ist
import llm_adapter
import morning_fno_brief


_ORDS_TOK: Dict[str, Any] = {"token": None, "exp": 0.0}


def load_env_files(root: Path = DEFAULT_ROOT) -> None:
    for p in (root / ".env", Path("/home/ubuntu/footprint/.panther_env")):
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _tg_token() -> str:
    return (os.environ.get("JOURNAL_TELEGRAM_BOT_TOKEN") or "").strip()


def _tg_chat_id() -> str:
    return (os.environ.get("JOURNAL_TELEGRAM_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()


def _http_json(url: str, data: Optional[bytes] = None, headers: Optional[dict] = None, timeout: int = 20) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(4_000_000).decode("utf-8"))


def send_telegram_text(text: str, chat_id: Optional[str] = None) -> bool:
    tok = _tg_token()
    cid = str(chat_id or _tg_chat_id()).strip()
    if not tok or not cid:
        return False
    msg = text[:3900]
    payload = json.dumps({
        "chat_id": cid,
        "text": msg,
        "disable_web_page_preview": True,
    }).encode("utf-8")
    try:
        res = _http_json(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            data=payload,
            headers={"Content-Type": "application/json"},
            timeout=15,
        )
        return bool(res.get("ok"))
    except Exception as exc:
        print(f"Telegram send error: {type(exc).__name__}", flush=True)
        return False


def send_telegram_csv(csv_path: Path, chat_id: Optional[str] = None) -> bool:
    tok = _tg_token()
    cid = str(chat_id or _tg_chat_id()).strip()
    if not tok or not cid or not csv_path.exists():
        return False
    boundary = "----RKJournalBoundary73ab"
    file_bytes = csv_path.read_bytes()
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{cid}\r\n".encode(),
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{csv_path.name}\"\r\n"
            f"Content-Type: text/csv\r\n\r\n"
        ).encode(),
        file_bytes,
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    body = b"".join(parts)
    try:
        res = _http_json(
            f"https://api.telegram.org/bot{tok}/sendDocument",
            data=body,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=25,
        )
        return bool(res.get("ok"))
    except Exception:
        return False


def _ords_cfg() -> Optional[dict]:
    cid = (os.environ.get("PANTHER_CLIENT_ID") or "").strip()
    csec = (os.environ.get("PANTHER_CLIENT_SECRET") or "").strip()
    base = (os.environ.get("PANTHER_ORDS_BASE") or "").strip().rstrip("/")
    spath = (os.environ.get("PANTHER_SIGNALS_PATH") or "/api/signals").strip()
    turl = (os.environ.get("PANTHER_TOKEN_URL") or (f"{base}/oauth/token" if base else "")).strip()
    surl = (os.environ.get("PANTHER_SIGNALS_URL") or (f"{base}{spath}" if base else "")).strip()
    if not (cid and csec and turl and surl):
        return None
    return {"cid": cid, "csec": csec, "turl": turl, "surl": surl}


def _get_ords_token(cfg: dict) -> str:
    now = time.time()
    if _ORDS_TOK["token"] and now < float(_ORDS_TOK["exp"]):
        return str(_ORDS_TOK["token"])
    basic = base64.b64encode(f"{cfg['cid']}:{cfg['csec']}".encode()).decode()
    res = _http_json(
        cfg["turl"],
        data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
        timeout=12,
    )
    tok = str(res["access_token"])
    _ORDS_TOK["token"] = tok
    _ORDS_TOK["exp"] = now + max(60, int(res.get("expires_in") or 3600) - 60)
    return tok


def publish_snapshot_to_ords(db: JournalDB) -> bool:
    cfg = _ords_cfg()
    if not cfg:
        return False
    try:
        snap = db.build_snapshot()
        env = build_ords_envelope(snap)
        body = json.dumps(env, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        tok = _get_ords_token(cfg)
        req = urllib.request.Request(
            cfg["surl"],
            data=body,
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            ok = resp.status in (200, 201)
            if ok:
                print(f"Published rk_journal snapshot ({len(body):,}B)", flush=True)
            return ok
    except Exception as exc:
        print(f"ORDS journal publish failed: {type(exc).__name__}", flush=True)
        return False


def poll_web_commands(db: JournalDB) -> int:
    """Poll ORDS source='rk_journal_cmd' for manual entries/deletes submitted from locked /journal page."""
    cfg = _ords_cfg()
    if not cfg:
        return 0
    try:
        tok = _get_ords_token(cfg)
        sig_date = today_ist().replace("-", "")
        url = f"{cfg['surl']}?sig_date={sig_date}&src=rk_journal_cmd"
        data = _http_json(url, headers={"Authorization": f"Bearer {tok}"}, timeout=10)
        items = data.get("items") or []
    except Exception:
        return 0

    seen_raw = db.get_meta("processed_web_cmds", "[]")
    try:
        seen = set(json.loads(seen_raw))
    except Exception:
        seen = set()

    cmds: List[dict] = []
    for it in items:
        doc = it
        if isinstance(it.get("doc"), str):
            try:
                doc = json.loads(it["doc"])
            except Exception:
                continue
        if isinstance(doc, dict) and doc.get("source") == "rk_journal_cmd" and doc.get("kind") == "COMMAND":
            cmds.append(doc)
    cmds.sort(key=lambda d: float(d.get("ts") or 0.0))

    applied = 0
    for cmd in cmds:
        cid = str(cmd.get("cmd_id") or "")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        act = str(cmd.get("action") or "").upper()
        if act == "ADD_TRADE" and isinstance(cmd.get("trade"), dict):
            t = dict(cmd["trade"])
            t["source"] = "web"
            db.add_trade(t)
            applied += 1
        elif act == "DELETE_TRADE" and cmd.get("trade_id"):
            if db.delete_trade(int(cmd["trade_id"])):
                applied += 1
        elif act == "ADD_NOTE" and cmd.get("content"):
            db.add_note(
                content=str(cmd["content"]),
                note_date=str(cmd.get("note_date") or today_ist()),
                title=str(cmd.get("title") or ""),
                mood=str(cmd.get("mood") or ""),
                lessons=str(cmd.get("lessons") or ""),
            )
            applied += 1
        elif act == "DELETE_NOTE" and cmd.get("note_id"):
            if db.delete_note(int(cmd["note_id"])):
                applied += 1
        elif act == "REFRESH_BRIEF":
            morning_fno_brief.generate_and_store_brief(db)
            applied += 1

    if applied > 0:
        db.set_meta("processed_web_cmds", json.dumps(sorted(seen)[-300:]))
        publish_snapshot_to_ords(db)
    return applied


def format_pnl_summary(db: JournalDB) -> str:
    snap = db.build_snapshot()
    st = snap["stats"]
    t, w, m, a = st["today"], st["week"], st["month"], st["all"]
    lines = [
        f"📒 Trading Journal P&L ({snap['today_date']})",
        f"• Today: ₹{t['net_pnl']:+,.0f} ({t['trades']} trades, {t['wins']}W/{t['losses']}L)",
        f"• This Week: ₹{w['net_pnl']:+,.0f} ({w['trades']} trades, {w['win_rate']}% WR)",
        f"• This Month: ₹{m['net_pnl']:+,.0f} ({m['trades']} trades, {m['win_rate']}% WR, PF {m['profit_factor']})",
        f"• All-Time: ₹{a['net_pnl']:+,.0f} ({a['trades']} trades, {a['win_rate']}% WR, PF {a['profit_factor']}, MDD ₹{a['max_drawdown']:,.0f})",
    ]
    if snap["by_setup"]:
        top_s = ", ".join(f"{x['setup']} ₹{x['net_pnl']:+,.0f}" for x in snap["by_setup"][:4])
        lines.append(f"• Setups: {top_s}")
    lines.append("https://quant-radar-ai.vercel.app/journal")
    return "\n".join(lines)


def _download_tg_file(file_id: str) -> Optional[bytes]:
    tok = _tg_token()
    if not tok or not file_id:
        return None
    meta = _http_json(f"https://api.telegram.org/bot{tok}/getFile?file_id={urllib.parse.quote(file_id)}", timeout=12)
    fpath = (meta.get("result") or {}).get("file_path")
    if not fpath:
        return None
    req = urllib.request.Request(f"https://api.telegram.org/file/bot{tok}/{fpath}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read(10_000_000)


def handle_message(db: JournalDB, msg: dict, allowed_chat_id: str) -> Optional[str]:
    """Process one Telegram message strictly from allowed_chat_id. Returns reply text (or None)."""
    chat_id = str((msg.get("chat") or {}).get("id") or "").strip()
    if not allowed_chat_id or chat_id != allowed_chat_id:
        return None

    # 1. Handle Photo or Image Document (Screenshot upload!)
    photo_list = msg.get("photo")
    doc_obj = msg.get("document")
    file_id = None
    mime_type = "image/jpeg"
    if isinstance(photo_list, list) and photo_list:
        file_id = str(photo_list[-1].get("file_id") or "")
    elif isinstance(doc_obj, dict) and str(doc_obj.get("mime_type") or "").startswith("image/"):
        file_id = str(doc_obj.get("file_id") or "")
        mime_type = str(doc_obj.get("mime_type") or "image/jpeg")

    if file_id:
        caption = str(msg.get("caption") or "").strip()
        img_bytes = _download_tg_file(file_id)
        if not img_bytes:
            return "Could not download the screenshot from Telegram. Please resend."
        day_dir = db.screens_dir / today_ist()
        day_dir.mkdir(parents=True, exist_ok=True)
        ext = ".png" if "png" in mime_type else ".jpg"
        spath = day_dir / f"{now_ist().strftime('%H%M%S')}_{file_id[:8]}{ext}"
        spath.write_bytes(img_bytes)
        try:
            extracted, prov = llm_adapter.extract_trades_from_image(img_bytes, mime_type, caption, today_ist())
        except Exception as exc:
            return f"Screenshot saved locally ({spath.name}), but AI extractor failed: {type(exc).__name__}: {str(exc)[:140]}"

        added_ids: List[int] = []
        for tr in extracted.get("trades") or []:
            if not isinstance(tr, dict):
                continue
            tr["screenshot_path"] = str(spath)
            tr["source"] = "telegram"
            added_ids.append(db.add_trade(tr))

        note_obj = extracted.get("daily_note")
        note_added = False
        if isinstance(note_obj, dict) and str(note_obj.get("content") or "").strip():
            db.add_note(
                content=str(note_obj["content"]),
                title=str(note_obj.get("title") or ""),
                mood=str(note_obj.get("mood") or ""),
                lessons=str(note_obj.get("lessons") or ""),
            )
            note_added = True

        publish_snapshot_to_ords(db)
        st_today = db.build_snapshot()["stats"]["today"]
        summary_txt = str(extracted.get("reply_summary") or "").strip()
        return (
            f"✅ Logged {len(added_ids)} trade(s)" + (" + 1 note" if note_added else "") + f" ({prov})\n"
            + (f"{summary_txt}\n" if summary_txt else "")
            + f"Today Net P&L: ₹{st_today['net_pnl']:+,.0f} ({st_today['trades']} trades · {st_today['wins']}W/{st_today['losses']}L)\n"
            + "Reply /undo if anything looks wrong."
        )

    # 2. Handle Text Commands & Natural Q&A
    text = str(msg.get("text") or "").strip()
    if not text:
        return None
    low = text.lower()

    if low in ("/start", "/help"):
        bname = llm_adapter.get_bot_name()
        return (
            f"📒 {bname} — RK's Personal Trading Journal (Owner-Locked)\n"
            "• Send any Broker P&L or Chart screenshot (+ optional caption) to auto-log trades & notes\n"
            "• /pnl or /summary — Today / Week / Month Net P&L & Win Rate\n"
            "• /add SYM BULL|BEAR NET_PNL [SETUP] [NOTES] — Quick manual trade\n"
            "• /note <text> — Save a daily note or lesson\n"
            "• /undo — Remove last logged trade\n"
            "• /brief — Run NSE F&O Quarterly Results & News brief now\n"
            "• /export — Download journal.csv\n"
            "• Or chat naturally — I remember your trades, notes, and recent messages!"
        )

    if low in ("/pnl", "/summary", "/stats"):
        return format_pnl_summary(db)

    if low == "/undo":
        removed = db.delete_last_trade()
        if not removed:
            return "No trades to undo."
        publish_snapshot_to_ords(db)
        return f"↩️ Removed trade #{removed['id']}: {removed['instrument']} (₹{float(removed['net_pnl']):+,.0f})"

    if low.startswith("/note"):
        body = text[5:].strip()
        if not body:
            return "Usage: /note <your trading note or lesson>"
        nid = db.add_note(content=body)
        publish_snapshot_to_ords(db)
        return f"📝 Saved note #{nid} for {today_ist()}."

    if low.startswith("/add"):
        # /add BOSCHLTD BULL 4250 R29 Clean prime breakout
        parts = text.split(None, 5)
        if len(parts) < 4:
            return "Usage: /add SYMBOL BULL|BEAR NET_PNL [SETUP] [NOTES]\nExample: /add BOSCHLTD BULL 4250 R29 Clean prime breakout"
        sym = parts[1].upper()
        side = parts[2].upper()
        try:
            pnl = float(parts[3].replace(",", "").replace("₹", ""))
        except ValueError:
            return "Invalid NET_PNL number. Example: /add BOSCHLTD BULL 4250 R29"
        setup = parts[4].upper() if len(parts) >= 5 else "MANUAL"
        notes = parts[5] if len(parts) >= 6 else ""
        tid = db.add_trade({
            "symbol": sym,
            "side": side,
            "instrument": f"{sym} ({side})",
            "net_pnl": pnl,
            "setup_tag": setup,
            "notes": notes,
            "source": "telegram",
        })
        publish_snapshot_to_ords(db)
        return f"✅ Logged #{tid}: {sym} {side} ₹{pnl:+,.0f} [{setup}]\n" + format_pnl_summary(db)

    if low == "/brief":
        brief = morning_fno_brief.generate_and_store_brief(db)
        publish_snapshot_to_ords(db)
        return brief["summary_md"]

    if low == "/export":
        db.export_portable_files()
        ok = send_telegram_csv(db.csv_path, chat_id=allowed_chat_id)
        return "📤 Sent journal.csv above." if ok else "Failed to send journal.csv."

    # Natural question about your journal (with persistent multi-turn chat memory)
    try:
        recent = db.recent_chat(limit=10)
        ans, _ = llm_adapter.answer_journal_query(text, db.build_snapshot(), recent_chat=recent)
        db.append_chat("RK", text)
        db.append_chat("assistant", ans)
        return ans
    except Exception as exc:
        return f"AI chat unavailable ({type(exc).__name__}). Use /pnl, /add, /note, /brief, or /export."


def run_daemon(root: Path = DEFAULT_ROOT) -> None:
    load_env_files(root)
    db = JournalDB(root)
    tok = _tg_token()
    allowed_chat = _tg_chat_id()

    # Initial ORDS publish so /journal page always has the latest snapshot
    publish_snapshot_to_ords(db)

    lock_path = root / "journal.lock"
    import fcntl
    with lock_path.open("a") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        offset = int(db.get_meta("tg_offset", "0") or 0)
        last_web_poll = 0.0
        print(f"Trading Journal daemon ready (tg_configured={bool(tok and allowed_chat)})", flush=True)
        while True:
            now = time.time()
            # 1. Poll web commands from /journal every 30s
            if now - last_web_poll >= 30.0:
                last_web_poll = now
                try:
                    poll_web_commands(db)
                except Exception as exc:
                    print(f"Web cmd poll error: {type(exc).__name__}", flush=True)

            # 2. Long-poll Telegram updates (25s timeout -> near-instant reply, ~0 CPU)
            if tok and allowed_chat:
                try:
                    url = f"https://api.telegram.org/bot{tok}/getUpdates?timeout=25&offset={offset}"
                    res = _http_json(url, timeout=35)
                    for upd in res.get("result") or []:
                        uid = int(upd.get("update_id") or 0)
                        if uid >= offset:
                            offset = uid + 1
                            db.set_meta("tg_offset", str(offset))
                        msg = upd.get("message")
                        if isinstance(msg, dict):
                            reply = handle_message(db, msg, allowed_chat)
                            if reply:
                                send_telegram_text(reply, chat_id=allowed_chat)
                except Exception as exc:
                    print(f"TG poll error: {type(exc).__name__}", flush=True)
                    time.sleep(5)
            else:
                time.sleep(15)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish-only", action="store_true", help="Publish current SQLite snapshot to ORDS and exit")
    parser.add_argument("--probe", action="store_true", help="Verify config without sending messages")
    args = parser.parse_args()
    load_env_files(DEFAULT_ROOT)
    db = JournalDB(DEFAULT_ROOT)
    if args.probe:
        prov, model, key = llm_adapter.get_llm_config()
        print(json.dumps({
            "db_path": str(db.db_path),
            "ords_ready": bool(_ords_cfg()),
            "tg_token_set": bool(_tg_token()),
            "tg_chat_set": bool(_tg_chat_id()),
            "llm_provider": prov,
            "llm_model": model,
            "llm_key_set": bool(key),
        }, indent=2))
        return
    if args.publish_only:
        ok = publish_snapshot_to_ords(db)
        print(f"publish_only ok={ok}")
        return
    run_daemon(DEFAULT_ROOT)


if __name__ == "__main__":
    main()
