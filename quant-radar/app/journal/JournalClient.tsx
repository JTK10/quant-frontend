"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity,
  AlertTriangle,
  BookOpen,
  Calendar,
  Download,
  ExternalLink,
  Lock,
  Newspaper,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  TrendingUp,
} from "lucide-react";
import { buildTradingChartsUrl } from "@/utils/tradingCharts";
import styles from "./journal.module.css";

type StatBlock = {
  trades: number;
  wins: number;
  losses: number;
  breakeven: number;
  win_rate: number;
  profit_factor: number;
  gross_pnl: number;
  charges: number;
  net_pnl: number;
  avg_win: number;
  avg_loss: number;
  best_trade: number;
  worst_trade: number;
  max_drawdown: number;
  streak: number;
};

type TradeRow = {
  id: number;
  trade_date: string;
  symbol: string;
  segment: string;
  side: string;
  instrument: string;
  qty: number;
  entry_px: number;
  exit_px: number;
  gross_pnl: number;
  charges: number;
  net_pnl: number;
  setup_tag: string;
  emotion_tag: string;
  mistake_tag: string;
  notes: string;
  source: string;
  created_at: string;
};

type NoteRow = {
  id: number;
  note_date: string;
  title: string;
  content: string;
  mood: string;
  lessons: string;
  created_at: string;
};

type BriefRow = {
  brief_date: string;
  generated_at: string;
  results: { symbol: string; date?: string; purpose?: string; detail?: string; kind?: string; source?: string }[];
  news: { symbol?: string; title: string; detail?: string; time?: string; source?: string }[];
  ban_list: string[];
  summary_md: string;
  provider: string;
};

type JournalSnapshot = {
  available: boolean;
  generated_at?: string;
  today_date?: string;
  stats?: { all: StatBlock; today: StatBlock; week: StatBlock; month: StatBlock };
  daily_series?: { date: string; net_pnl: number; gross_pnl: number; charges: number; trades: number; wins: number; cum_pnl: number }[];
  by_setup?: { setup: string; trades: number; win_rate: number; net_pnl: number; profit_factor: number }[];
  by_mistake?: { mistake: string; count: number; net_pnl: number }[];
  trades?: TradeRow[];
  notes?: NoteRow[];
  briefs?: BriefRow[];
};

const EMPTY_STAT: StatBlock = {
  trades: 0, wins: 0, losses: 0, breakeven: 0, win_rate: 0, profit_factor: 0,
  gross_pnl: 0, charges: 0, net_pnl: 0, avg_win: 0, avg_loss: 0,
  best_trade: 0, worst_trade: 0, max_drawdown: 0, streak: 0,
};

const money = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}₹${Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

function EquityCurveSvg({ series }: { series: { date: string; cum_pnl: number; net_pnl: number }[] }) {
  if (!series.length) {
    return <div className={styles.emptyChart}>Log your first trade via Telegram screenshot or + Log Trade to plot your equity curve.</div>;
  }
  const vals = [0, ...series.map((s) => s.cum_pnl)];
  const minV = Math.min(...vals);
  const maxV = Math.max(...vals);
  const span = Math.max(1, maxV - minV);
  const W = 680;
  const H = 180;
  const padX = 16;
  const padY = 18;
  const pts = vals.map((v, i) => {
    const x = padX + (i / Math.max(1, vals.length - 1)) * (W - padX * 2);
    const y = H - padY - ((v - minV) / span) * (H - padY * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const zeroY = H - padY - ((0 - minV) / span) * (H - padY * 2);
  const lastVal = vals[vals.length - 1];
  const stroke = lastVal >= 0 ? "#34d399" : "#fb7185";
  const areaPts = `${padX},${zeroY.toFixed(1)} ${pts.join(" ")} ${(W - padX).toFixed(1)},${zeroY.toFixed(1)}`;

  return (
    <svg viewBox={`0 0 ${W} ${H}`} className={styles.equitySvg} role="img" aria-label="Cumulative Net P&L curve">
      <line x1={padX} y1={zeroY} x2={W - padX} y2={zeroY} stroke="rgba(148,163,184,0.28)" strokeDasharray="4 4" />
      <polygon points={areaPts} fill={lastVal >= 0 ? "rgba(16,185,129,0.14)" : "rgba(244,63,94,0.14)"} />
      <polyline points={pts.join(" ")} fill="none" stroke={stroke} strokeWidth="2.5" strokeLinejoin="round" />
      <text x={padX} y={13} fill="#94a3b8" fontSize="10">Peak {money(maxV)}</text>
      <text x={W - padX} y={13} fill={stroke} fontSize="11" fontWeight="700" textAnchor="end">Net {money(lastVal)}</text>
    </svg>
  );
}

export default function JournalClient({
  initialConfigured,
  initialUnlocked,
}: {
  initialConfigured: boolean;
  initialUnlocked: boolean;
}) {
  const [configured, setConfigured] = useState(initialConfigured);
  const [unlocked, setUnlocked] = useState(initialUnlocked);
  const [passcode, setPasscode] = useState("");
  const [lockErr, setLockErr] = useState<string | null>(null);
  const [unlockBusy, setUnlockBusy] = useState(false);

  const [snap, setSnap] = useState<JournalSnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [period, setPeriod] = useState<"today" | "week" | "month" | "all">("month");
  const [search, setSearch] = useState("");
  const [setupFilter, setSetupFilter] = useState("ALL");
  const [outcomeFilter, setOutcomeFilter] = useState<"ALL" | "WIN" | "LOSS">("ALL");
  const [briefIdx, setBriefIdx] = useState(0);

  const [showAddTrade, setShowAddTrade] = useState(false);
  const [showAddNote, setShowAddNote] = useState(false);
  const [busyAct, setBusyAct] = useState<string | null>(null);
  const [toast, setToast] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  // Add Trade form state
  const [tSym, setTSym] = useState("");
  const [tSide, setTSide] = useState<"BULL" | "BEAR">("BULL");
  const [tInst, setTInst] = useState("");
  const [tQty, setTQty] = useState("");
  const [tNet, setTNet] = useState("");
  const [tChg, setTChg] = useState("");
  const [tSetup, setTSetup] = useState("R29");
  const [tEmo, setTEmo] = useState("DISCIPLINED");
  const [tMistake, setTMistake] = useState("");
  const [tNotes, setTNotes] = useState("");

  // Add Note form state
  const [nTitle, setNTitle] = useState("");
  const [nMood, setNMood] = useState("Calm");
  const [nContent, setNContent] = useState("");
  const [nLessons, setNLessons] = useState("");

  const loadJournal = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch("/api/journal", { cache: "no-store" });
      if (res.status === 423) {
        const j = await res.json().catch(() => ({}));
        setUnlocked(false);
        if (typeof j.configured === "boolean") setConfigured(j.configured);
        return;
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const j = await res.json();
      setSnap(j);
    } catch (err) {
      setToast({ kind: "err", text: err instanceof Error ? err.message : "Failed to load journal" });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (unlocked) loadJournal();
  }, [unlocked, loadJournal]);

  async function handleUnlock(e: React.FormEvent) {
    e.preventDefault();
    if (unlockBusy || !passcode.trim()) return;
    setUnlockBusy(true);
    setLockErr(null);
    try {
      const res = await fetch("/api/journal/lock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ passcode }),
      });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) {
        setLockErr(j.error || "Invalid passcode");
        return;
      }
      setPasscode("");
      setUnlocked(true);
    } catch {
      setLockErr("Could not verify passcode");
    } finally {
      setUnlockBusy(false);
    }
  }

  async function handleLockNow() {
    await fetch("/api/journal/lock", { method: "DELETE" });
    setUnlocked(false);
    setSnap(null);
    setPasscode("");
  }

  async function dispatchJournalAction(payload: Record<string, unknown>, okMsg: string) {
    if (busyAct) return;
    setBusyAct(String(payload.action || "BUSY"));
    setToast(null);
    try {
      const res = await fetch("/api/journal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const j = await res.json().catch(() => ({}));
      if (res.status === 423) {
        setUnlocked(false);
        return;
      }
      if (!res.ok) throw new Error(j.error || `HTTP ${res.status}`);
      setToast({ kind: "ok", text: `${okMsg} (syncs with VM1 SQLite within ~30s)` });
      setTimeout(() => { loadJournal(); }, 4000);
    } catch (err) {
      setToast({ kind: "err", text: err instanceof Error ? err.message : "Action failed" });
    } finally {
      setBusyAct(null);
    }
  }

  async function submitTrade(e: React.FormEvent) {
    e.preventDefault();
    if (!tSym.trim() || tNet.trim() === "") return;
    await dispatchJournalAction(
      {
        action: "ADD_TRADE",
        trade: {
          symbol: tSym.trim().toUpperCase(),
          side: tSide,
          instrument: tInst.trim() || `${tSym.trim().toUpperCase()} (${tSide})`,
          qty: Number(tQty) || 0,
          net_pnl: Number(tNet) || 0,
          charges: Number(tChg) || 0,
          setup_tag: tSetup,
          emotion_tag: tEmo,
          mistake_tag: tMistake.trim(),
          notes: tNotes.trim(),
        },
      },
      `Trade ${tSym.toUpperCase()} queued`,
    );
    setTSym("");
    setTInst("");
    setTQty("");
    setTNet("");
    setTChg("");
    setTMistake("");
    setTNotes("");
    setShowAddTrade(false);
  }

  async function submitNote(e: React.FormEvent) {
    e.preventDefault();
    if (!nContent.trim()) return;
    await dispatchJournalAction(
      {
        action: "ADD_NOTE",
        title: nTitle.trim(),
        mood: nMood,
        content: nContent.trim(),
        lessons: nLessons.trim(),
      },
      "Daily note queued",
    );
    setNTitle("");
    setNContent("");
    setNLessons("");
    setShowAddNote(false);
  }

  function exportCsv() {
    const rows = snap?.trades || [];
    if (!rows.length) return;
    const cols: (keyof TradeRow)[] = [
      "trade_date", "symbol", "side", "instrument", "qty", "entry_px", "exit_px",
      "gross_pnl", "charges", "net_pnl", "setup_tag", "emotion_tag", "mistake_tag", "notes", "source",
    ];
    const esc = (v: unknown) => `"${String(v ?? "").replaceAll('"', '""')}"`;
    const csv = [cols.join(","), ...rows.map((r) => cols.map((c) => esc(r[c])).join(","))].join("\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `trading_journal_${snap?.today_date || "export"}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  }

  const activeStat = snap?.stats?.[period] ?? EMPTY_STAT;
  const briefs = snap?.briefs ?? [];
  const activeBrief = briefs[briefIdx] ?? briefs[0] ?? null;

  const filteredTrades = useMemo(() => {
    const q = search.trim().toLowerCase();
    return (snap?.trades || []).filter((t) => {
      if (setupFilter !== "ALL" && t.setup_tag !== setupFilter) return false;
      if (outcomeFilter === "WIN" && t.net_pnl <= 0) return false;
      if (outcomeFilter === "LOSS" && t.net_pnl >= 0) return false;
      if (q && !`${t.symbol} ${t.instrument} ${t.notes} ${t.mistake_tag} ${t.setup_tag}`.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [snap?.trades, search, setupFilter, outcomeFilter]);

  if (!unlocked) {
    return (
      <div className={styles.lockWrap}>
        <div className={styles.lockCard}>
          <div className={styles.lockIcon}><Lock size={28} /></div>
          <h1>Personal Trading Journal</h1>
          <p className={styles.lockSub}>Strictly locked for personal use only. Enter your private journal passcode to unlock trades, P&amp;L, notes, and pre-9:15 F&amp;O briefs.</p>
          {!configured ? (
            <div className={styles.setupNotice}>
              <AlertTriangle size={16} />
              <div>
                <b>Personal Lock Not Configured Yet</b>
                <p>Add <code>JOURNAL_LOCK_PASSCODE</code> (min 4 chars) in Vercel Project Environment Variables and redeploy. The journal stays fail-closed until configured.</p>
              </div>
            </div>
          ) : (
            <form onSubmit={handleUnlock} className={styles.lockForm}>
              <input
                type="password"
                autoFocus
                autoComplete="current-password"
                className={styles.lockInput}
                placeholder="Enter personal passcode"
                value={passcode}
                onChange={(e) => setPasscode(e.target.value)}
                disabled={unlockBusy}
              />
              <button type="submit" className={styles.lockBtn} disabled={unlockBusy || !passcode.trim()}>
                {unlockBusy ? "Verifying..." : "Unlock Journal"}
              </button>
              {lockErr && <p className={styles.lockErr} role="alert">{lockErr}</p>}
            </form>
          )}
          <div className={styles.lockFoot}>
            <ShieldCheck size={13} /> HttpOnly signed cookie · 12h auto-lock · private no-store API
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.brand}>
          <div className={styles.iconBox}><BookOpen size={22} /></div>
          <div>
            <div className={styles.eyebrow}>STRICTLY PERSONAL · VM1 SQLITE + TELEGRAM VISION + PRE-09:15 F&amp;O BRIEF</div>
            <h1>Trading <span>Journal</span></h1>
          </div>
          <span className={styles.lockPill}><ShieldCheck size={12} /> UNLOCKED</span>
        </div>
        <div className={styles.headerActions}>
          <button type="button" className={styles.btnPrimary} onClick={() => { setShowAddTrade((v) => !v); setShowAddNote(false); }}>
            <Plus size={14} /> Log Trade
          </button>
          <button type="button" className={styles.btnSecondary} onClick={() => { setShowAddNote((v) => !v); setShowAddTrade(false); }}>
            <Plus size={14} /> Add Note
          </button>
          <button type="button" className={styles.btnSecondary} onClick={exportCsv} disabled={!(snap?.trades?.length)}>
            <Download size={14} /> CSV
          </button>
          <button type="button" className={styles.btnSecondary} onClick={loadJournal} disabled={loading}>
            <RefreshCw size={14} /> {loading ? "..." : "Refresh"}
          </button>
          <button type="button" className={styles.btnLock} onClick={handleLockNow}>
            <Lock size={14} /> Lock
          </button>
        </div>
      </header>

      {toast && <div className={toast.kind === "ok" ? styles.toastOk : styles.toastErr} role="status">{toast.text}</div>}

      {showAddTrade && (
        <form className={styles.formPanel} onSubmit={submitTrade}>
          <h3>Log Trade Manually (or drop any screenshot in your Telegram Journal Bot)</h3>
          <div className={styles.formGrid}>
            <input required placeholder="Symbol (e.g. BOSCHLTD)" value={tSym} onChange={(e) => setTSym(e.target.value.toUpperCase())} />
            <select value={tSide} onChange={(e) => setTSide(e.target.value as "BULL" | "BEAR")}>
              <option value="BULL">BULL (CE / Long)</option>
              <option value="BEAR">BEAR (PE / Short)</option>
            </select>
            <input placeholder="Instrument (e.g. BOSCHLTD 3000 CE)" value={tInst} onChange={(e) => setTInst(e.target.value)} />
            <input type="number" placeholder="Qty" value={tQty} onChange={(e) => setTQty(e.target.value)} />
            <input required type="number" step="0.01" placeholder="Net P&L (₹, e.g. 4250 or -1800)" value={tNet} onChange={(e) => setTNet(e.target.value)} />
            <input type="number" step="0.01" placeholder="Charges (₹)" value={tChg} onChange={(e) => setTChg(e.target.value)} />
            <select value={tSetup} onChange={(e) => setTSetup(e.target.value)}>
              <option value="R29">Setup: R29</option>
              <option value="H29">Setup: H29</option>
              <option value="MANUAL">Setup: MANUAL</option>
              <option value="SWING">Setup: SWING</option>
              <option value="OTHER">Setup: OTHER</option>
            </select>
            <input placeholder="Emotion (Disciplined / FOMO / Calm)" value={tEmo} onChange={(e) => setTEmo(e.target.value)} />
            <input placeholder="Mistake tag (optional, e.g. Chased top)" value={tMistake} onChange={(e) => setTMistake(e.target.value)} />
            <input placeholder="Notes / what worked" value={tNotes} onChange={(e) => setTNotes(e.target.value)} className={styles.span2} />
          </div>
          <div className={styles.formFoot}>
            <button type="submit" className={styles.btnPrimary} disabled={busyAct !== null}>Save Trade</button>
            <button type="button" className={styles.btnSecondary} onClick={() => setShowAddTrade(false)}>Cancel</button>
          </div>
        </form>
      )}

      {showAddNote && (
        <form className={styles.formPanel} onSubmit={submitNote}>
          <h3>Add Daily Trading Note / Lesson</h3>
          <div className={styles.formGrid}>
            <input placeholder="Title (e.g. Post-market review)" value={nTitle} onChange={(e) => setNTitle(e.target.value)} />
            <input placeholder="Mood (Calm / Focused / Frustrated)" value={nMood} onChange={(e) => setNMood(e.target.value)} />
            <textarea required rows={3} placeholder="What happened today? Market regime, execution quality..." value={nContent} onChange={(e) => setNContent(e.target.value)} className={styles.spanFull} />
            <input placeholder="Key lesson for tomorrow" value={nLessons} onChange={(e) => setNLessons(e.target.value)} className={styles.spanFull} />
          </div>
          <div className={styles.formFoot}>
            <button type="submit" className={styles.btnPrimary} disabled={busyAct !== null}>Save Note</button>
            <button type="button" className={styles.btnSecondary} onClick={() => setShowAddNote(false)}>Cancel</button>
          </div>
        </form>
      )}

      {/* Period Switcher + KPI Grid */}
      <div className={styles.periodBar}>
        <div className={styles.periodTabs} role="tablist">
          {([
            ["today", "Today"],
            ["week", "This Week"],
            ["month", "This Month"],
            ["all", "All-Time"],
          ] as const).map(([k, lbl]) => (
            <button key={k} type="button" className={period === k ? styles.tabActive : styles.tabBtn} onClick={() => setPeriod(k)}>
              {lbl}
            </button>
          ))}
        </div>
        <span className={styles.metaNote}>
          {snap?.generated_at ? `Synced ${snap.generated_at.replace("T", " ").slice(0, 19)} IST` : "Waiting for first VM1 journal sync"}
        </span>
      </div>

      <section className={styles.kpis} aria-label="Journal performance KPIs">
        <div className={styles.kpi}>
          <span><Activity size={12} /> NET P&amp;L</span>
          <strong className={activeStat.net_pnl > 0 ? styles.pos : activeStat.net_pnl < 0 ? styles.neg : ""}>{money(activeStat.net_pnl)}</strong>
          <small>Gross {money(activeStat.gross_pnl)} · Chg ₹{Math.round(activeStat.charges).toLocaleString("en-IN")}</small>
        </div>
        <div className={styles.kpi}>
          <span><TrendingUp size={12} /> WIN RATE</span>
          <strong>{activeStat.win_rate.toFixed(1)}%</strong>
          <small>{activeStat.wins}W / {activeStat.losses}L ({activeStat.trades} trades)</small>
        </div>
        <div className={styles.kpi}>
          <span>PROFIT FACTOR</span>
          <strong>{activeStat.profit_factor.toFixed(2)}</strong>
          <small>Streak {activeStat.streak > 0 ? `+${activeStat.streak}W` : activeStat.streak < 0 ? `${activeStat.streak}L` : "0"}</small>
        </div>
        <div className={styles.kpi}>
          <span>AVG WIN / LOSS</span>
          <strong className={styles.pos}>{money(activeStat.avg_win)}</strong>
          <small className={styles.neg}>Avg Loss {money(activeStat.avg_loss)}</small>
        </div>
        <div className={styles.kpi}>
          <span>BEST / WORST</span>
          <strong className={styles.pos}>{money(activeStat.best_trade)}</strong>
          <small className={styles.neg}>Worst {money(activeStat.worst_trade)}</small>
        </div>
        <div className={styles.kpi}>
          <span>MAX DRAWDOWN</span>
          <strong className={styles.neg}>{money(activeStat.max_drawdown)}</strong>
          <small>Realized peak-to-trough</small>
        </div>
      </section>

      {/* Pre-09:15 F&O Morning Brief & Quarterly Results */}
      <section className={styles.briefPanel} aria-label="Pre-09:15 F&O Morning Brief">
        <div className={styles.sectionHead}>
          <h2><Newspaper size={15} /> Pre-09:15 IST F&amp;O News &amp; Quarterly Results Brief</h2>
          <div className={styles.briefControls}>
            {briefs.length > 1 && (
              <select className={styles.selectSmall} value={briefIdx} onChange={(e) => setBriefIdx(Number(e.target.value))}>
                {briefs.map((b, i) => <option key={b.brief_date} value={i}>{b.brief_date}</option>)}
              </select>
            )}
            <button
              type="button"
              className={styles.btnSecondary}
              disabled={busyAct !== null}
              onClick={() => dispatchJournalAction({ action: "REFRESH_BRIEF" }, "Pre-market F&O brief refresh queued")}
            >
              <RefreshCw size={12} /> Refresh Brief Now
            </button>
          </div>
        </div>
        {activeBrief ? (
          <div className={styles.briefGrid}>
            <div className={styles.briefSummary}>
              <div className={styles.briefMeta}>Date: <b>{activeBrief.brief_date}</b> · Provider: {activeBrief.provider || "auto"} · Auto runs 08:45 IST Mon–Fri</div>
              <pre className={styles.briefPre}>{activeBrief.summary_md}</pre>
            </div>
            <div className={styles.briefSide}>
              <div className={styles.subCard}>
                <h4>Quarterly Results / Corp Events ({activeBrief.results.length})</h4>
                {activeBrief.results.length ? (
                  <ul className={styles.compactList}>
                    {activeBrief.results.slice(0, 8).map((r, idx) => (
                      <li key={`${r.symbol}-${idx}`}>
                        <b>{r.symbol}</b> <span className={styles.tagAmber}>{r.kind || "RESULT"}</span> — {r.purpose}
                      </li>
                    ))}
                  </ul>
                ) : <p className={styles.muted}>No F&amp;O quarterly results flagged on NSE calendar.</p>}
              </div>
              <div className={styles.subCard}>
                <h4>F&amp;O Ban List ({activeBrief.ban_list.length})</h4>
                {activeBrief.ban_list.length ? (
                  <div className={styles.banChips}>
                    {activeBrief.ban_list.map((s) => <span key={s} className={styles.banChip}>{s}</span>)}
                  </div>
                ) : <p className={styles.muted}>No stocks in F&amp;O ban.</p>}
              </div>
            </div>
          </div>
        ) : (
          <p className={styles.muted}>No F&amp;O morning brief saved yet. Click <b>Refresh Brief Now</b> or send <code>/brief</code> to your Telegram Journal Bot (auto-runs 08:45 IST Mon–Fri).</p>
        )}
      </section>

      {/* Equity Curve + Daily P&L Calendar */}
      <div className={styles.twoCol}>
        <section className={styles.panel}>
          <div className={styles.sectionHead}>
            <h2><TrendingUp size={15} /> Cumulative Net P&amp;L Curve</h2>
          </div>
          <EquityCurveSvg series={snap?.daily_series || []} />
        </section>

        <section className={styles.panel}>
          <div className={styles.sectionHead}>
            <h2><Calendar size={15} /> Daily P&amp;L Calendar</h2>
            <span className={styles.metaNote}>Last {(snap?.daily_series || []).length} trading days</span>
          </div>
          {(snap?.daily_series || []).length ? (
            <div className={styles.calGrid}>
              {[...(snap?.daily_series || [])].reverse().slice(0, 28).map((d) => (
                <div key={d.date} className={`${styles.calTile} ${d.net_pnl > 0 ? styles.calWin : d.net_pnl < 0 ? styles.calLoss : styles.calFlat}`}>
                  <span className={styles.calDate}>{d.date.slice(5)}</span>
                  <b>{money(d.net_pnl)}</b>
                  <small>{d.trades}t · {d.wins}W</small>
                </div>
              ))}
            </div>
          ) : (
            <div className={styles.emptyChart}>Daily P&amp;L heatmap appears once trades are logged.</div>
          )}
        </section>
      </div>

      {/* Setup & Mistake Breakdown */}
      <div className={styles.twoCol}>
        <section className={styles.panel}>
          <div className={styles.sectionHead}><h2>Performance by Setup</h2></div>
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead><tr><th>SETUP</th><th>TRADES</th><th>WIN RATE</th><th>PF</th><th>NET P&amp;L</th></tr></thead>
              <tbody>
                {(snap?.by_setup || []).length === 0 ? (
                  <tr><td colSpan={5} className={styles.empty}>No setups logged yet.</td></tr>
                ) : (snap?.by_setup || []).map((s) => (
                  <tr key={s.setup}>
                    <td><span className={styles.tagBlue}>{s.setup}</span></td>
                    <td>{s.trades}</td>
                    <td>{s.win_rate.toFixed(1)}%</td>
                    <td>{s.profit_factor.toFixed(2)}</td>
                    <td className={s.net_pnl >= 0 ? styles.pos : styles.neg}><b>{money(s.net_pnl)}</b></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section className={styles.panel}>
          <div className={styles.sectionHead}><h2>Costliest Mistakes</h2></div>
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead><tr><th>MISTAKE TAG</th><th>COUNT</th><th>NET IMPACT</th></tr></thead>
              <tbody>
                {(snap?.by_mistake || []).length === 0 ? (
                  <tr><td colSpan={3} className={styles.empty}>No mistake tags logged — keep executing clean!</td></tr>
                ) : (snap?.by_mistake || []).map((m) => (
                  <tr key={m.mistake}>
                    <td><span className={styles.tagRed}>{m.mistake}</span></td>
                    <td>{m.count}</td>
                    <td className={m.net_pnl >= 0 ? styles.pos : styles.neg}><b>{money(m.net_pnl)}</b></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* Trade Ledger */}
      <section className={styles.panel}>
        <div className={styles.sectionHead}>
          <h2>Trade Ledger <span>{filteredTrades.length}</span></h2>
          <div className={styles.filters}>
            <input className={styles.searchInput} placeholder="Search symbol, notes, mistake..." value={search} onChange={(e) => setSearch(e.target.value)} />
            <select className={styles.selectSmall} value={setupFilter} onChange={(e) => setSetupFilter(e.target.value)}>
              <option value="ALL">All Setups</option>
              <option value="R29">R29</option>
              <option value="H29">H29</option>
              <option value="MANUAL">MANUAL</option>
              <option value="SWING">SWING</option>
              <option value="OTHER">OTHER</option>
            </select>
            <select className={styles.selectSmall} value={outcomeFilter} onChange={(e) => setOutcomeFilter(e.target.value as "ALL" | "WIN" | "LOSS")}>
              <option value="ALL">All Outcomes</option>
              <option value="WIN">Winners</option>
              <option value="LOSS">Losers</option>
            </select>
          </div>
        </div>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>DATE</th>
                <th>INSTRUMENT</th>
                <th>SIDE</th>
                <th>QTY</th>
                <th>NET P&amp;L</th>
                <th>SETUP</th>
                <th>EMOTION / MISTAKE</th>
                <th>NOTES</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {filteredTrades.length === 0 ? (
                <tr><td colSpan={9} className={styles.empty}>No trades logged yet. Send a broker P&amp;L screenshot to your Telegram Journal Bot or click + Log Trade.</td></tr>
              ) : filteredTrades.map((t) => (
                <tr key={t.id}>
                  <td>{t.trade_date}</td>
                  <td>
                    <a href={buildTradingChartsUrl(t.symbol)} target="_blank" rel="noreferrer" className={styles.symLink}>
                      {t.instrument} <ExternalLink size={11} />
                    </a>
                  </td>
                  <td className={t.side === "BULL" ? styles.pos : styles.neg}><b>{t.side}</b></td>
                  <td>{t.qty || "—"}</td>
                  <td className={t.net_pnl > 0 ? styles.pos : t.net_pnl < 0 ? styles.neg : ""}>
                    <b>{money(t.net_pnl)}</b>
                    {t.charges > 0 && <small>Chg ₹{Math.round(t.charges)}</small>}
                  </td>
                  <td><span className={styles.tagBlue}>{t.setup_tag}</span></td>
                  <td>
                    {t.emotion_tag && <span className={styles.tagMuted}>{t.emotion_tag}</span>}
                    {t.mistake_tag && <span className={styles.tagRed}>{t.mistake_tag}</span>}
                  </td>
                  <td className={styles.notesCell}>{t.notes || "—"}</td>
                  <td>
                    <button
                      type="button"
                      className={styles.delBtn}
                      title="Delete trade"
                      onClick={() => {
                        if (window.confirm(`Delete trade #${t.id} (${t.instrument})?`)) {
                          dispatchJournalAction({ action: "DELETE_TRADE", trade_id: t.id }, `Deleted trade #${t.id}`);
                        }
                      }}
                    >
                      <Trash2 size={13} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Daily Notes & Lessons */}
      <section className={styles.panel}>
        <div className={styles.sectionHead}>
          <h2>Daily Notes &amp; Lessons <span>{(snap?.notes || []).length}</span></h2>
        </div>
        {(snap?.notes || []).length === 0 ? (
          <p className={styles.muted}>No notes yet. Send <code>/note ...</code> in Telegram or click <b>+ Add Note</b>.</p>
        ) : (
          <div className={styles.notesGrid}>
            {(snap?.notes || []).map((n) => (
              <div key={n.id} className={styles.noteCard}>
                <div className={styles.noteHead}>
                  <span><b>{n.note_date}</b> {n.title && `· ${n.title}`}</span>
                  <div className={styles.noteRight}>
                    {n.mood && <span className={styles.tagAmber}>{n.mood}</span>}
                    <button
                      type="button"
                      className={styles.delBtn}
                      onClick={() => {
                        if (window.confirm("Delete this note?")) {
                          dispatchJournalAction({ action: "DELETE_NOTE", note_id: n.id }, "Note deleted");
                        }
                      }}
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                </div>
                <p className={styles.noteBody}>{n.content}</p>
                {n.lessons && <div className={styles.noteLesson}>Lesson: {n.lessons}</div>}
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
