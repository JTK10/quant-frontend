export type KairosEngine = "kairos_h29" | "kairos_r29" | "manual";
export type KairosEvent = Record<string, unknown>;
export type KairosTrade = { sid: string; engine?: "kairos_h29" | "kairos_r29"; entry?: KairosEvent; mtm?: KairosEvent; exit?: KairosEvent };

export function kairosNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "" || typeof value === "boolean") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

export function kairosSource(e: KairosEvent): "kairos_h29" | "kairos_r29" | null {
  if (e.source === "kairos_r29" || e.cap === "KAIROS_R29") return "kairos_r29";
  if (e.source === "kairos_h29" || e.cap === "KAIROS_H29") return "kairos_h29";
  return null;
}

export function isManualEvent(e: KairosEvent): boolean {
  if (String(e.origin ?? "").toLowerCase() === "manual") return true;
  const sid = String(e.signal_id ?? "").toLowerCase();
  if (sid.includes("-manual-")) return true;
  if (e.kind === "SKIP" && String(e.reason ?? "").toLowerCase().includes("manual")) return true;
  return false;
}

export function resolveKairosEngine(value: unknown): KairosEngine {
  return value === "kairos_h29" || value === "kairos_r29" || value === "manual" ? value : "kairos_h29";
}

function matchesEngine(e: KairosEvent, engine: KairosEngine): boolean {
  const src = kairosSource(e);
  if (!src) return false;
  if (engine === "manual") {
    return e.kind === "HEALTH" || isManualEvent(e);
  }
  return src === engine;
}

// The page needs each entry/exit and latest mark, not every superseded mark or
// heartbeat. This bounds serialized browser data without changing the ledger.
export function compactKairosEvents(events: KairosEvent[], engine: KairosEngine): KairosEvent[] {
  const latest = new Map<string, KairosEvent>();
  const skips = new Map<string, KairosEvent>();
  for (const e of events) {
    if (!matchesEngine(e, engine)) continue;
    const src = kairosSource(e) ?? "kairos_h29";
    const kind = String(e.kind ?? "");
    if (kind === "SKIP") {
      skips.set(String(e.Doc_ID ?? `${src}|${e.ts}|${e.name}|${e.reason}`), e);
      continue;
    }
    if (!["HEALTH", "ENTRY", "MTM", "EXIT"].includes(kind)) continue;
    const id = e.signal_id || e.name;
    if (kind !== "HEALTH" && !id) continue;
    const key = kind === "HEALTH" ? `HEALTH|${src}` : `${src}|${String(id)}|${kind}`;
    const previous = latest.get(key);
    if (!previous || (kairosNumber(e.ts) ?? 0) >= (kairosNumber(previous.ts) ?? 0)) latest.set(key, e);
  }
  return [...latest.values(), ...[...skips.values()].sort((a, b) => (kairosNumber(b.ts) ?? 0) - (kairosNumber(a.ts) ?? 0)).slice(0, 50)]
    .sort((a, b) => (kairosNumber(a.ts) ?? 0) - (kairosNumber(b.ts) ?? 0));
}

export type KairosFeedState = { key: string; asOf: number; events: KairosEvent[]; error: string | null; lastSuccess: number | null };
export function updateKairosFeed(previous: KairosFeedState | null, incoming: { key: string; asOf: number; events: KairosEvent[]; error: string | null }, engine: KairosEngine): KairosFeedState {
  const same = previous?.key === incoming.key;
  if (incoming.error) return { ...incoming, events: same ? previous.events : [], lastSuccess: same ? previous.lastSuccess : null };
  return { ...incoming, events: compactKairosEvents([...(same ? previous.events : []), ...incoming.events], engine), lastSuccess: incoming.asOf };
}

export function kairosSummary(events: KairosEvent[], engine: KairosEngine) {
  const groups = new Map<string, KairosTrade>();
  let health: KairosEvent | undefined;
  const skips: KairosEvent[] = [];
  for (const e of events) {
    if (!matchesEngine(e, engine)) continue;
    const src = kairosSource(e);
    if (!src) continue;
    if (e.kind === "HEALTH") {
      if (!health || (kairosNumber(e.ts) ?? 0) > (kairosNumber(health.ts) ?? 0)) health = e;
      continue;
    }
    if (e.kind === "SKIP") { skips.push(e); continue; }
    const id = e.signal_id || e.name;
    if (!id) continue;
    const sid = `${src}|${String(id)}`;
    const group = groups.get(sid) ?? { sid, engine: src };
    const field = e.kind === "ENTRY" ? "entry" : e.kind === "MTM" ? "mtm" : e.kind === "EXIT" ? "exit" : null;
    if (!field) continue;
    if (!group[field] || (kairosNumber(e.ts) ?? 0) > (kairosNumber(group[field]?.ts) ?? 0)) group[field] = e;
    groups.set(sid, group);
  }
  const open: KairosTrade[] = [], closed: KairosTrade[] = [];
  let realized = 0, unrealized = 0;
  for (const group of groups.values()) {
    if (group.exit) {
      closed.push(group); realized += kairosNumber(group.exit.pnl) ?? 0;
    } else if (group.entry) {
      open.push(group); unrealized += kairosNumber(group.mtm?.pnl) ?? 0;
    }
  }
  open.sort((a, b) => String(a.entry?.time ?? "").localeCompare(String(b.entry?.time ?? "")));
  closed.sort((a, b) => String(b.exit?.time ?? "").localeCompare(String(a.exit?.time ?? "")));
  return { open, closed, realized, unrealized, health, skips };
}
