"use client";

import { useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { subscribeCandles } from "@/utils/candleStream";

type MiniBar = {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
};

type CachedBars = {
  at: number;
  day: string;
  bars: MiniBar[];
  pdh: number | null;
  pdl: number | null;
  prevClose: number | null;
};

const STREAM_URL = process.env.NEXT_PUBLIC_CHART_STREAM_URL ?? "wss://140.238.241.210.sslip.io";
const HOVER_DELAY_MS = 220;
const CACHE_TTL_MS = 120_000;
const MAX_CACHE_ENTRIES = 40;
const TICKER_RE = /^[A-Z][A-Z0-9&-]{1,14}$/;
const IGNORED_WORDS = new Set(["CHART", "CHARTS", "OPEN", "LIVE", "BULL", "BEAR", "ALL", "PRIME", "STD", "PICK", "NEW", "VIEW", "MORE", "BACK", "NEXT", "PREV", "SIGN", "OUT", "EDIT", "SAVE", "CLOSE"]);

const barCache = new Map<string, CachedBars>();
const istDateFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Asia/Kolkata",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const istTimeFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Kolkata",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

function istDay(sec: number): string {
  return istDateFmt.format(new Date(sec * 1000));
}

function parseBarsFromSnapshot(symbol: string, rawBars: unknown[]): CachedBars | null {
  const valid: MiniBar[] = [];
  for (const raw of rawBars) {
    if (!raw || typeof raw !== "object") continue;
    const b = raw as Record<string, unknown>;
    if (String(b.symbol || "").toUpperCase() !== symbol) continue;
    const t = Number(b.time), o = Number(b.open), h = Number(b.high), l = Number(b.low), c = Number(b.close);
    if (![t, o, h, l, c].every(Number.isFinite) || o <= 0 || c <= 0) continue;
    valid.push({ time: Math.floor(t / 300) * 300, open: o, high: h, low: l, close: c });
  }
  if (!valid.length) return null;

  // Deduplicate 5m buckets and group by IST day
  const byTime = new Map<number, MiniBar>();
  for (const b of valid) {
    const prev = byTime.get(b.time);
    if (!prev) byTime.set(b.time, b);
    else byTime.set(b.time, { time: b.time, open: prev.open, high: Math.max(prev.high, b.high), low: Math.min(prev.low, b.low), close: b.close });
  }
  const sorted = [...byTime.values()].sort((a, b) => a.time - b.time);
  const byDay = new Map<string, MiniBar[]>();
  for (const b of sorted) {
    const d = istDay(b.time);
    const arr = byDay.get(d);
    if (arr) arr.push(b);
    else byDay.set(d, [b]);
  }
  const days = [...byDay.keys()].sort();
  const latestDay = days[days.length - 1];
  const latestBars = byDay.get(latestDay) ?? [];
  const priorDay = days.length >= 2 ? days[days.length - 2] : null;
  const priorBars = priorDay ? byDay.get(priorDay) ?? [] : [];

  const pdh = priorBars.length ? Math.max(...priorBars.map((b) => b.high)) : null;
  const pdl = priorBars.length ? Math.min(...priorBars.map((b) => b.low)) : null;
  const prevClose = priorBars.length ? priorBars[priorBars.length - 1].close : null;

  return {
    at: Date.now(),
    day: latestDay,
    bars: latestBars,
    pdh,
    pdl,
    prevClose,
  };
}

function cleanTickerParam(raw: string | null): string | null {
  if (!raw) return null;
  const s = raw
    .trim()
    .toUpperCase()
    .replace(/^(NSE|BSE):/, "")
    .replace(/-(EQ|BE|BZ|SM|ST|INDEX)$/, "");
  if (TICKER_RE.test(s) && !IGNORED_WORDS.has(s)) return s;
  return null;
}

function extractSymbolFromElement(target: EventTarget | null): { symbol: string; el: HTMLElement } | null {
  if (!(target instanceof Element)) return null;
  const explicit = target.closest<HTMLElement>("[data-mini-chart]");
  if (explicit) {
    const s = cleanTickerParam(explicit.dataset.miniChart || "");
    if (s) return { symbol: s, el: explicit };
  }
  const stockSpan = target.closest<HTMLElement>(".stock-name");
  if (stockSpan) {
    const s = cleanTickerParam((stockSpan.textContent || "").replace(/[^A-Za-z0-9&-]/g, ""));
    if (s) return { symbol: s, el: stockSpan };
  }
  const link = target.closest<HTMLAnchorElement>("a[href]");
  if (!link) return null;
  const href = link.getAttribute("href") || "";
  if (href.includes("/chart-link?symbol=") || href.includes("/charts?symbol=")) {
    try {
      const u = new URL(href, window.location.origin);
      const s = cleanTickerParam(u.searchParams.get("symbol"));
      if (s) return { symbol: s, el: link };
    } catch {
      return null;
    }
  }
  if (href.includes("tradingcharts.co/terminal")) {
    try {
      const u = new URL(href, window.location.origin);
      const fromParam = cleanTickerParam(u.searchParams.get("symbol"));
      if (fromParam) return { symbol: fromParam, el: link };
    } catch {
      // fall through to textContent
    }
    const txt = cleanTickerParam((link.textContent || "").replace(/[^A-Za-z0-9&-]/g, ""));
    if (txt) return { symbol: txt, el: link };
  }
  return null;
}

function renderCandleSvg(data: CachedBars) {
  const W = 580, H = 244, padL = 10, padR = 58, padT = 14, padB = 20;
  const bars = data.bars;
  if (!bars.length) return null;

  const prices = bars.flatMap((b) => [b.high, b.low]);
  if (data.pdh !== null && data.pdh <= Math.max(...prices) * 1.03 && data.pdh >= Math.min(...prices) * 0.97) prices.push(data.pdh);
  if (data.pdl !== null && data.pdl <= Math.max(...prices) * 1.03 && data.pdl >= Math.min(...prices) * 0.97) prices.push(data.pdl);

  const minP = Math.min(...prices);
  const maxP = Math.max(...prices);
  const span = Math.max(0.01, maxP - minP);
  const y = (p: number) => padT + ((maxP - p) / span) * (H - padT - padB);
  const plotW = W - padL - padR;
  const step = plotW / Math.max(bars.length, 1);
  const bodyW = Math.max(2.5, Math.min(8, step * 0.68));

  // EMA9
  const k = 2 / (9 + 1);
  let ema = bars[0].close;
  const emaPts: string[] = [];
  bars.forEach((b, i) => {
    ema = i === 0 ? b.close : b.close * k + ema * (1 - k);
    emaPts.push(`${(padL + i * step + step / 2).toFixed(1)},${y(ema).toFixed(1)}`);
  });

  const last = bars[bars.length - 1];
  const lastY = y(last.close);
  const midBar = bars.length >= 6 ? bars[Math.floor(bars.length / 2)] : null;
  const midX = midBar ? padL + Math.floor(bars.length / 2) * step + step / 2 : 0;
  const gridLevels = [0.25, 0.5, 0.75].map((f) => minP + span * f);

  return (
    <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} className="block h-auto w-full rounded-md border border-slate-800 bg-[#070c14]">
      {gridLevels.map((lvl, idx) => (
        <line key={idx} x1={padL} x2={W - padR} y1={y(lvl)} y2={y(lvl)} stroke="#1e293b" strokeWidth={0.75} strokeDasharray="2 4" />
      ))}
      {data.pdh !== null && data.pdh >= minP && data.pdh <= maxP && (
        <>
          <line x1={padL} x2={W - padR} y1={y(data.pdh)} y2={y(data.pdh)} stroke="#fbbf24" strokeDasharray="4 3" strokeOpacity={0.8} />
          <text x={W - padR + 4} y={y(data.pdh) + 3.5} fill="#fbbf24" fontSize="10" fontWeight="600">PDH</text>
        </>
      )}
      {data.pdl !== null && data.pdl >= minP && data.pdl <= maxP && (
        <>
          <line x1={padL} x2={W - padR} y1={y(data.pdl)} y2={y(data.pdl)} stroke="#fb7185" strokeDasharray="4 3" strokeOpacity={0.8} />
          <text x={W - padR + 4} y={y(data.pdl) + 3.5} fill="#fb7185" fontSize="10" fontWeight="600">PDL</text>
        </>
      )}
      {bars.map((b, i) => {
        const cx = padL + i * step + step / 2;
        const up = b.close >= b.open;
        const col = up ? "#34d399" : "#fb7185";
        const top = y(Math.max(b.open, b.close));
        const bot = y(Math.min(b.open, b.close));
        return (
          <g key={b.time}>
            <line x1={cx} x2={cx} y1={y(b.high)} y2={y(b.low)} stroke={col} strokeWidth={1.15} />
            <rect x={cx - bodyW / 2} y={top} width={bodyW} height={Math.max(1.5, bot - top)} fill={col} rx={0.8} />
          </g>
        );
      })}
      <polyline fill="none" stroke="#22d3ee" strokeWidth={1.6} points={emaPts.join(" ")} opacity={0.9} />
      <line x1={padL} x2={W - padR} y1={lastY} y2={lastY} stroke="#94a3b8" strokeDasharray="2 3" strokeOpacity={0.5} />
      <text x={W - 5} y={lastY + 3.5} textAnchor="end" fill="#e2e8f0" fontSize="10.5" fontWeight="600">
        {last.close >= 1000 ? last.close.toFixed(0) : last.close.toFixed(1)}
      </text>
      <text x={padL + 2} y={H - 5} fill="#64748b" fontSize="10">{istTimeFmt.format(new Date(bars[0].time * 1000))}</text>
      {midBar && (
        <text x={midX} y={H - 5} textAnchor="middle" fill="#64748b" fontSize="10">{istTimeFmt.format(new Date(midBar.time * 1000))}</text>
      )}
      <text x={W - padR - 2} y={H - 5} textAnchor="end" fill="#64748b" fontSize="10">{istTimeFmt.format(new Date(last.time * 1000))} IST</text>
    </svg>
  );
}

export default function StockHoverMiniChart() {
  const pathname = usePathname();
  const [popup, setPopup] = useState<{ symbol: string; x: number; y: number } | null>(null);
  const [state, setState] = useState<{ symbol: string; status: "loading" | "ready" | "empty"; data: CachedBars | null }>({
    symbol: "",
    status: "loading",
    data: null,
  });

  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const unsubRef = useRef<(() => void) | null>(null);
  const activeElRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    // Do not show hover popups on the full-screen chart or login pages
    if (pathname === "/charts" || pathname === "/login") return;

    const clearHover = () => {
      if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
      activeElRef.current = null;
      if (unsubRef.current) {
        unsubRef.current();
        unsubRef.current = null;
      }
      setPopup(null);
    };

    const showFor = (symbol: string, rect: { right: number; top: number; left: number; bottom: number }) => {
      const W = Math.min(604, window.innerWidth - 20);
      const H = 316;
      const x =
        rect.right + 14 + W <= window.innerWidth
          ? rect.right + 14
          : Math.max(10, Math.min(window.innerWidth - W - 10, rect.left - W - 14));
      const y = Math.min(window.innerHeight - H - 10, Math.max(10, rect.top - 40));
      setPopup({ symbol, x, y });

      const hit = barCache.get(symbol);
      if (hit && Date.now() - hit.at < CACHE_TTL_MS) {
        setState({ symbol, status: "ready", data: hit });
        return;
      }

      setState({ symbol, status: "loading", data: null });
      if (unsubRef.current) unsubRef.current();
      let settled = false;
      const timeout = setTimeout(() => {
        if (!settled) {
          settled = true;
          unsubRef.current?.();
          unsubRef.current = null;
          setState((cur) => (cur.symbol === symbol && cur.status === "loading" ? { symbol, status: "empty", data: null } : cur));
        }
      }, 3500);

      unsubRef.current = subscribeCandles(
        STREAM_URL,
        symbol,
        (msg) => {
          const m = msg as { type?: string; bars?: unknown[] };
          if (m?.type !== "snapshot" || !Array.isArray(m.bars)) return;
          settled = true;
          clearTimeout(timeout);
          const parsed = parseBarsFromSnapshot(symbol, m.bars);
          if (parsed) {
            barCache.set(symbol, parsed);
            while (barCache.size > MAX_CACHE_ENTRIES) {
              barCache.delete(barCache.keys().next().value!);
            }
            setState({ symbol, status: "ready", data: parsed });
          } else {
            setState({ symbol, status: "empty", data: null });
          }
        },
        () => { },
        true, // ONE-SHOT snapshot directly from VM1 (auto-closes, 0 Vercel calls!)
      );
    };

    const onMouseOver = (e: MouseEvent) => {
      const hit = extractSymbolFromElement(e.target);
      if (!hit) return;
      if (activeElRef.current === hit.el) return;
      activeElRef.current = hit.el;
      if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = setTimeout(() => {
        if (activeElRef.current !== hit.el) return;
        showFor(hit.symbol, hit.el.getBoundingClientRect());
      }, HOVER_DELAY_MS);
    };

    const onMouseOut = (e: MouseEvent) => {
      if (!activeElRef.current) return;
      const related = e.relatedTarget as Node | null;
      if (related && activeElRef.current.contains(related)) return;
      clearHover();
    };

    const onCustomHover = (e: Event) => {
      const detail = (e as CustomEvent<{ symbol: string | null; rect?: { right: number; top: number; left: number; bottom: number } }>).detail;
      if (!detail?.symbol || !detail.rect) {
        clearHover();
        return;
      }
      if (hoverTimerRef.current) clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = setTimeout(() => {
        showFor(detail.symbol!, detail.rect!);
      }, HOVER_DELAY_MS);
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") clearHover();
    };

    document.addEventListener("mouseover", onMouseOver);
    document.addEventListener("mouseout", onMouseOut);
    window.addEventListener("scroll", clearHover, true);
    window.addEventListener("mousedown", clearHover, true);
    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("quant-mini-chart-hover", onCustomHover);
    return () => {
      clearHover();
      document.removeEventListener("mouseover", onMouseOver);
      document.removeEventListener("mouseout", onMouseOut);
      window.removeEventListener("scroll", clearHover, true);
      window.removeEventListener("mousedown", clearHover, true);
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("quant-mini-chart-hover", onCustomHover);
    };
  }, [pathname]);

  if (!popup) return null;

  const lastBar = state.data?.bars[state.data.bars.length - 1];
  const basePx = state.data?.prevClose ?? state.data?.bars[0]?.open ?? null;
  const chgPct = lastBar && basePx && basePx > 0 ? ((lastBar.close / basePx) - 1) * 100 : null;

  return (
    <div
      style={{
        position: "fixed",
        left: popup.x,
        top: popup.y,
        width: 604,
        maxWidth: "calc(100vw - 20px)",
        zIndex: 9999,
        pointerEvents: "none",
      }}
      className="rounded-xl border border-cyan-800/70 bg-[#0b121d]/95 p-3 shadow-2xl backdrop-blur-sm"
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <strong className="text-sm font-bold tracking-wide text-slate-100">{popup.symbol}</strong>
          <span className="text-[11px] text-slate-400">5m · {state.data?.day || "Intraday"}</span>
        </div>
        {chgPct !== null && (
          <span className={`rounded px-2 py-0.5 text-[11px] font-bold tabular-nums ${chgPct >= 0 ? "bg-emerald-950 text-emerald-300" : "bg-rose-950 text-rose-300"}`}>
            {chgPct >= 0 ? "+" : ""}{chgPct.toFixed(2)}%
          </span>
        )}
      </div>

      {state.status === "loading" && (
        <div className="flex h-[244px] items-center justify-center rounded-md border border-slate-800 bg-[#070c14] text-xs text-slate-400">
          Loading 5m candles…
        </div>
      )}
      {state.status === "empty" && (
        <div className="flex h-[244px] items-center justify-center rounded-md border border-slate-800 bg-[#070c14] text-xs text-slate-500">
          No intraday candles available
        </div>
      )}
      {state.status === "ready" && state.data && renderCandleSvg(state.data)}

      <div className="mt-2 flex items-center justify-between text-[10.5px] text-slate-400">
        <span><span className="text-cyan-400">━</span> EMA9 · <span className="text-amber-400">┄</span> PDH · <span className="text-rose-400">┄</span> PDL</span>
        <span>Click to open chart</span>
      </div>
    </div>
  );
}
