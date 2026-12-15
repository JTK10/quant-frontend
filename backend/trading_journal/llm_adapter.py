"""Zero-lock-in pluggable LLM adapter for Trading Journal (pure Python stdlib).

Supports:
  - LLM_PROVIDER=gemini     (default — works on Google AI Studio FREE tier, gemini-2.5-flash)
  - LLM_PROVIDER=openai     (gpt-4o-mini / gpt-4.1-mini)
  - LLM_PROVIDER=openrouter (any OpenRouter vision/text model)
  - LLM_PROVIDER=groq       (free tier Llama vision/text models)

Switching providers later requires changing ONLY 2 lines in .env (LLM_PROVIDER + LLM_API_KEY).
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_MODELS = {
    "gemini": "gemini-3.5-flash-lite",
    "openai": "gpt-4o-mini",
    "openrouter": "google/gemini-3.5-flash-lite",
    "groq": "meta-llama/llama-4-scout-17b-16e-instruct",
}

OPENAI_COMPAT_URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
}


def get_llm_config() -> Tuple[str, str, str]:
    provider = (os.environ.get("LLM_PROVIDER") or "gemini").strip().lower()
    if provider not in DEFAULT_MODELS:
        provider = "gemini"
    api_key = (
        os.environ.get("LLM_API_KEY")
        or os.environ.get("GEMINI_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    model = (os.environ.get("LLM_MODEL") or DEFAULT_MODELS[provider]).strip()
    return provider, model, api_key


def _http_post_json(url: str, payload: dict, headers: dict, timeout: int = 45) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read(2_000_000)
        return json.loads(raw.decode("utf-8"))


def _call_llm(prompt: str, image_bytes: Optional[bytes] = None, mime_type: str = "image/jpeg") -> Tuple[str, str]:
    """Call configured provider and return (text, provider_label). Raises RuntimeError if unconfigured."""
    provider, model, api_key = get_llm_config()
    if not api_key:
        raise RuntimeError("LLM_API_KEY / GEMINI_API_KEY not configured in .env")

    if provider == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        parts: List[dict] = [{"text": prompt}]
        if image_bytes:
            parts.append({
                "inline_data": {
                    "mime_type": mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii"),
                }
            })
        body = {
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048},
        }
        res = _http_post_json(url, body, {})
        cands = res.get("candidates") or []
        if not cands:
            raise RuntimeError("Empty Gemini response")
        out_parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text") or "") for p in out_parts).strip()
        return text, f"gemini:{model}"

    # OpenAI-compatible path (openai / openrouter / groq)
    url = OPENAI_COMPAT_URLS[provider]
    if image_bytes:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        content: Any = [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}},
        ]
    else:
        content = prompt
    body = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 2048,
        "messages": [{"role": "user", "content": content}],
    }
    res = _http_post_json(url, body, {"Authorization": f"Bearer {api_key}"})
    choices = res.get("choices") or []
    if not choices:
        raise RuntimeError(f"Empty {provider} response")
    text = str((choices[0].get("message") or {}).get("content") or "").strip()
    return text, f"{provider}:{model}"


def parse_json_block(text: str) -> dict:
    """Robustly extract a JSON object from raw or markdown-fenced LLM output."""
    s = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, flags=re.S)
    if m:
        s = m.group(1)
    else:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            s = s[start : end + 1]
    return json.loads(s)


def extract_trades_from_image(
    image_bytes: bytes,
    mime_type: str,
    caption: str,
    today_date: str,
) -> Tuple[Dict[str, Any], str]:
    """Use configured vision LLM to extract structured NSE trades & notes from a broker/chart snapshot."""
    prompt = (
        "You are an NSE India F&O trading journal extractor. Analyze the uploaded trading screenshot "
        f"(broker P&L, order book, contract note, or chart) and the user's caption.\n"
        f"Today's IST date: {today_date}\n"
        f"User caption: {caption or '(none)'}\n\n"
        "Return ONLY valid JSON with this exact schema (no prose outside JSON):\n"
        "{\n"
        '  "trades": [\n'
        "    {\n"
        f'      "trade_date": "{today_date}",\n'
        '      "symbol": "UNDERLYING_NSE_SYMBOL_UPPERCASE",\n'
        '      "segment": "FNO",\n'
        '      "side": "BULL or BEAR",\n'
        '      "instrument": "e.g. BOSCHLTD 3000 CE or NIFTY 25000 PE or RELIANCE EQ",\n'
        '      "qty": 0,\n'
        '      "entry_px": 0.0,\n'
        '      "exit_px": 0.0,\n'
        '      "gross_pnl": 0.0,\n'
        '      "charges": 0.0,\n'
        '      "net_pnl": 0.0,\n'
        '      "setup_tag": "H29 or R29 or MANUAL or SWING or OTHER",\n'
        '      "emotion_tag": "CALM or FOMO or REVENGE or DISCIPLINED or HESITANT or empty",\n'
        '      "mistake_tag": "short mistake label if any, else empty string",\n'
        '      "notes": "concise trade summary + user caption"\n'
        "    }\n"
        "  ],\n"
        '  "daily_note": {\n'
        '    "title": "short title if screenshot is a chart/note with no realized P&L, else empty",\n'
        '    "content": "key takeaway or observation if any, else empty",\n'
        '    "mood": "",\n'
        '    "lessons": ""\n'
        "  },\n"
        '  "reply_summary": "2-3 concise bullet lines summarizing what was logged"\n'
        "}\n"
        "Rules:\n"
        "- Extract EVERY closed/realized position shown. If charges aren't shown, set charges=0 and gross_pnl=net_pnl.\n"
        "- For PE buys or short futures, side is BEAR; for CE buys or long futures/equity, side is BULL.\n"
        "- Never invent numbers that aren't visible in the image or caption."
    )
    raw, prov = _call_llm(prompt, image_bytes=image_bytes, mime_type=mime_type)
    parsed = parse_json_block(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Extractor did not return JSON object")
    return parsed, prov


def summarize_morning_brief(
    brief_date: str,
    results: List[dict],
    news: List[dict],
    ban_list: List[str],
) -> Tuple[str, str]:
    """Synthesize a crisp pre-09:15 IST NSE F&O morning brief from scraped official NSE + RSS data."""
    payload_str = json.dumps(
        {
            "date": brief_date,
            "quarterly_results_and_board_meetings": results[:25],
            "fno_ban_list": ban_list[:20],
            "fno_news_headlines": news[:25],
        },
        ensure_ascii=False,
    )
    prompt = (
        f"You are an NSE F&O pre-market analyst preparing a concise 08:45 IST brief for {brief_date} (before 09:15 open).\n"
        "Using ONLY the verified data below (do not invent announcements or numbers), write a crisp Telegram-friendly brief in under 280 words with these sections:\n"
        "1. 📊 **Quarterly Results / Earnings (F&O)** — highlight stocks with Q-results announced after yesterday's close or scheduled today (flag as high-volatility / gap risk).\n"
        "2. 📰 **Key F&O Stock Catalysts** — top 5-8 actionable stock-specific news items (USFDA, RBI/SEBI, block deals, order wins, downgrades/upgrades).\n"
        "3. 🚫 **F&O Ban List** — list banned symbols if any.\n"
        "4. 🎯 **Pre-09:15 Trading Caution** — 1-2 lines on which F&O stocks to watch or avoid for gap/IV traps.\n\n"
        f"Verified Data:\n{payload_str}"
    )
    return _call_llm(prompt)


def get_bot_name() -> str:
    return (os.environ.get("BOT_NAME") or "RK Journal AI").strip()


RK_PROFILE = (
    "Trader name: RK (always address him as RK, never any other name).\n"
    "RK's personal guardrails & goals:\n"
    "- Monthly goal: ₹1,00,000 net realized P&L after fees (₹2,00,000 stretch).\n"
    "- Hard max daily loss: ₹2,000.\n"
    "- Discipline goal: max 1 trade per day (a no-trade day counts as good discipline).\n"
    "- Entry rule: after 10:00 AM IST, enter only on a valid pullback/setup (avoid pre-10AM rush & revenge trading to close green).\n"
)


def answer_journal_query(question: str, snapshot: Dict[str, Any], recent_chat: Optional[List[dict]] = None) -> Tuple[str, str]:
    """Answer RK's natural-language question using his real SQLite stats + recent chat memory."""
    compact = {
        "stats": snapshot.get("stats"),
        "by_setup": snapshot.get("by_setup"),
        "by_mistake": snapshot.get("by_mistake"),
        "recent_trades": (snapshot.get("trades") or [])[:25],
        "recent_notes": (snapshot.get("notes") or [])[:10],
        "recent_chat": (recent_chat or [])[-10:],
    }
    bot_name = get_bot_name()
    prompt = (
        f"You are {bot_name}, RK's personal NSE F&O trading journal assistant and coach.\n"
        f"{RK_PROFILE}\n"
        "Answer RK's message concisely (under 200 words) using ONLY his real SQLite trading journal stats and recent conversation memory below. "
        "Quote exact ₹ numbers, win rates, and setup/mistake patterns. Be direct, supportive, and practical.\n\n"
        f"RK says: {question}\n\n"
        f"Journal & Memory Data:\n{json.dumps(compact, ensure_ascii=False)}"
    )
    return _call_llm(prompt)
