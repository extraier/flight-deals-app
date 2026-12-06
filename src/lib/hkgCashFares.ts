/**
 * Cheapest Hong Kong round-trip cash fares for the miles page.
 *
 * Same file the deals API already serves. `src/app/api/deals/route.ts`
 * (`readJsonFile` / `readStaticFallback` / `NAS_FILE.HKG`) reads
 * `all_dates.json` from `FLI_DATA_DIR` (default `/volume1/flight-scanner`)
 * and falls back to the bundled `src/data/all_dates.json`. This module
 * reads that same `results` array at request time. It does not merge the
 * UO/CX drop sidecars and it does not start a scanner run.
 *
 * Those results are the round-trip economy fares the home, deals, and
 * route pages already show (the calendar is priced as 來回).
 */

import { promises as fs } from 'node:fs';
import path from 'node:path';

export const CASH_FARE_WINDOW_DAYS = 60;

export interface CashFareDate {
  year: number;
  month: number;
  day: number;
  price: number;
  stay?: number | null;
}

export interface CashFareDeal {
  destination?: { code?: string };
  cheapestDates?: CashFareDate[];
}

export interface CashFare {
  airport: string;
  priceHkd: number;
  year: number;
  month: number;
  day: number;
  stay: number | null;
}

export interface CalendarDate {
  year: number;
  month: number;
  day: number;
}

const DEFAULT_DATA_DIR = process.env.FLI_DATA_DIR || '/volume1/flight-scanner';

async function readResults(filePath: string): Promise<CashFareDeal[] | null> {
  try {
    const raw = await fs.readFile(filePath, 'utf-8');
    const json = JSON.parse(raw) as { results?: unknown };
    if (!json || !Array.isArray(json.results)) return null;
    return json.results as CashFareDeal[];
  } catch {
    return null;
  }
}

export async function loadHkgDealResults(options?: {
  dataDir?: string;
  staticPath?: string;
}): Promise<CashFareDeal[]> {
  const dataDir = options?.dataDir ?? DEFAULT_DATA_DIR;
  const fromDisk = await readResults(path.join(dataDir, 'all_dates.json'));
  if (fromDisk !== null) return fromDisk;

  const staticPath =
    options?.staticPath ?? path.join(process.cwd(), 'src', 'data', 'all_dates.json');
  const bundled = await readResults(staticPath);
  return bundled ?? [];
}

export function ymdNumber(year: number, month: number, day: number): number {
  return year * 10000 + month * 100 + day;
}

export function addCalendarDays(date: CalendarDate, days: number): CalendarDate {
  const next = new Date(Date.UTC(date.year, date.month - 1, date.day));
  next.setUTCDate(next.getUTCDate() + days);
  return {
    year: next.getUTCFullYear(),
    month: next.getUTCMonth() + 1,
    day: next.getUTCDate(),
  };
}

/** Calendar date in Hong Kong, independent of the server's zone. */
export function hktCalendarDate(now: Date): CalendarDate {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Hong_Kong',
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
  }).formatToParts(now);
  const num = (type: Intl.DateTimeFormatPartTypes) =>
    Number(parts.find((part) => part.type === type)?.value);
  return { year: num('year'), month: num('month'), day: num('day') };
}

/**
 * Cheapest round trip whose departure falls on `today` or within the
 * following `windowDays` days, among the given airports.
 */
export function pickCashFare(
  deals: readonly CashFareDeal[],
  airports: readonly string[],
  today: CalendarDate,
  windowDays = CASH_FARE_WINDOW_DAYS,
): CashFare | null {
  const wanted = new Set(airports.map((code) => code.toUpperCase()));
  const start = ymdNumber(today.year, today.month, today.day);
  const endDate = addCalendarDays(today, windowDays);
  const end = ymdNumber(endDate.year, endDate.month, endDate.day);
  const preference = new Map(airports.map((code, index) => [code.toUpperCase(), index]));

  let best: CashFare | null = null;
  for (const deal of deals) {
    const code = (deal.destination?.code || '').toUpperCase();
    if (!wanted.has(code)) continue;
    for (const date of deal.cheapestDates || []) {
      if (!date || typeof date.price !== 'number' || !(date.price > 0)) continue;
      if (!Number.isFinite(date.price)) continue;
      if (!date.year || !date.month || !date.day) continue;
      const key = ymdNumber(date.year, date.month, date.day);
      if (key < start || key > end) continue;
      const candidate: CashFare = {
        airport: code,
        priceHkd: date.price,
        year: date.year,
        month: date.month,
        day: date.day,
        stay: typeof date.stay === 'number' && date.stay > 0 ? Math.round(date.stay) : null,
      };
      if (best === null || isBetterFare(candidate, best, preference)) best = candidate;
    }
  }
  return best;
}

function isBetterFare(
  candidate: CashFare,
  best: CashFare,
  preference: ReadonlyMap<string, number>,
): boolean {
  if (candidate.priceHkd !== best.priceHkd) return candidate.priceHkd < best.priceHkd;
  const candidateKey = ymdNumber(candidate.year, candidate.month, candidate.day);
  const bestKey = ymdNumber(best.year, best.month, best.day);
  if (candidateKey !== bestKey) return candidateKey < bestKey;
  const candidateRank = preference.get(candidate.airport) ?? Number.MAX_SAFE_INTEGER;
  const bestRank = preference.get(best.airport) ?? Number.MAX_SAFE_INTEGER;
  return candidateRank < bestRank;
}
