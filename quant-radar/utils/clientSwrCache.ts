"use client";

const PREFIX = "qr_swr_v1:";
const MAX_KEYS = 24;
const CHANNEL_NAME = "quant-radar-swr-v1";

type StoredEntry<T> = { at: number; data: T };

const inflightMap = new Map<string, Promise<unknown>>();
let bc: BroadcastChannel | null = null;

function getChannel(): BroadcastChannel | null {
  if (typeof window === "undefined" || typeof BroadcastChannel === "undefined") return null;
  if (!bc) {
    try {
      bc = new BroadcastChannel(CHANNEL_NAME);
    } catch {
      return null;
    }
  }
  return bc;
}

export function readSwrCache<T>(key: string, maxAgeMs = 10 * 60 * 1000): T | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(PREFIX + key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredEntry<T>;
    if (!parsed || typeof parsed.at !== "number" || Date.now() - parsed.at > maxAgeMs) return null;
    return parsed.data;
  } catch {
    return null;
  }
}

export function writeSwrCache<T>(key: string, data: T): void {
  if (typeof window === "undefined") return;
  try {
    const storage = window.sessionStorage;
    const fullKey = PREFIX + key;
    const payload = JSON.stringify({ at: Date.now(), data } satisfies StoredEntry<T>);
    if (payload.length > 512 * 1024) return;
    storage.setItem(fullKey, payload);

    const keys: { k: string; at: number }[] = [];
    for (let i = 0; i < storage.length; i++) {
      const k = storage.key(i);
      if (!k || !k.startsWith(PREFIX)) continue;
      try {
        const entry = JSON.parse(storage.getItem(k) || "{}") as { at?: number };
        keys.push({ k, at: Number(entry.at || 0) });
      } catch {
        keys.push({ k, at: 0 });
      }
    }
    if (keys.length > MAX_KEYS) {
      keys.sort((a, b) => a.at - b.at);
      for (const old of keys.slice(0, keys.length - MAX_KEYS)) {
        storage.removeItem(old.k);
      }
    }
  } catch {
    // Ignore storage quota / private-mode errors
  }
}

export function subscribeSwrBroadcast<T>(key: string, onData: (data: T) => void): () => void {
  const ch = getChannel();
  if (!ch) return () => {};
  const handler = (ev: MessageEvent) => {
    if (ev.data && ev.data.key === key && "data" in ev.data) {
      writeSwrCache(key, ev.data.data);
      onData(ev.data.data as T);
    }
  };
  ch.addEventListener("message", handler);
  return () => ch.removeEventListener("message", handler);
}

/** Deduplicate identical concurrent JSON fetches in-tab and broadcast updates to sibling tabs. */
export async function fetchJsonShared<T>(
  cacheKey: string,
  url: string,
  init: RequestInit = { cache: "default" },
): Promise<T> {
  const existing = inflightMap.get(url) as Promise<T> | undefined;
  if (existing) return existing;

  const p = (async () => {
    const res = await fetch(url, init);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = (await res.json()) as T;
    writeSwrCache(cacheKey, data);
    try {
      getChannel()?.postMessage({ key: cacheKey, data });
    } catch {
      // ignore broadcast errors
    }
    return data;
  })().finally(() => {
    inflightMap.delete(url);
  });

  inflightMap.set(url, p);
  return p;
}
