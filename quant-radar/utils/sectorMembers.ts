import tradefinderSectors from '@/app/rusty/sectors.json';

// Canonical TradeFinder Sector Scope mapping (12 pure sectors + 3 broad indices)
// shared across Sector Scope, Intraday Boost, Rusty, Sol, and Sector OI.
export const SECTOR_MEMBERS: Record<string, string[]> = Object.fromEntries(
  Object.entries(tradefinderSectors as Record<string, string[]>).map(([sector, symbols]) => [
    sector,
    [...new Set(symbols.map((s) => s.trim().toUpperCase()).filter(Boolean))],
  ]),
);

export const TRADEFINDER_INDEX_SECTORS = new Set(['NIFTY 50', 'NIFTY MID SELECT', 'SENSEX']);
