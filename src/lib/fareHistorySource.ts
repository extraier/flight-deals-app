/**
 * Read one itinerary's recorded prices from historical_prices.
 * The table lives in fli_calendar.db on the NAS (FLI_DATA_DIR). This
 * module returns only rows that are actually stored. No sample series.
 */

import { promises as fs } from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { dataDirs } from './calendarSource';
import { addDays, hktToday } from './priceCalendar';
import type { FareHistoryPoint } from './fareHistory';

export interface FareHistoryResult {
  departure: 'HKG' | 'SZX';
  dest: string;
  depDate: string;
  retDate: string | null;
  source: 'historical_prices';
  points: FareHistoryPoint[];
  reason: null | 'no-pool' | 'no-rows';
}

const WINDOW_DAYS = 90;

export async function loadFareHistory(input: {
  departure: 'HKG' | 'SZX';
  dest: string;
  depDate: string;
  retDate?: string | null;
  today?: string;
}): Promise<FareHistoryResult> {
  const today = input.today || hktToday();
  const base: FareHistoryResult = {
    departure: input.departure,
    dest: input.dest,
    depDate: input.depDate,
    retDate: input.retDate || null,
    source: 'historical_prices',
    points: [],
    reason: 'no-pool',
  };
  let sawTable = false;
  for (const dir of dataDirs()) {
    const fp = path.join(dir, 'fli_calendar.db');
    try {
      await fs.access(fp);
    } catch {
      continue;
    }
    const points = readDb(fp, input, today);
    if (points == null) continue;
    sawTable = true;
    if (points.length > 0) {
      return { ...base, points, reason: null };
    }
  }
  return { ...base, reason: sawTable ? 'no-rows' : 'no-pool' };
}

function readDb(
  fp: string,
  input: { departure: 'HKG' | 'SZX'; dest: string; depDate: string; retDate?: string | null },
  today: string,
): FareHistoryPoint[] | null {
  let db: DatabaseSync | null = null;
  try {
    db = new DatabaseSync(fp, { readOnly: true });
    const tables = new Set(names(db, "SELECT name FROM sqlite_master WHERE type = 'table'"));
    if (!tables.has('historical_prices')) return null;
    const cols = new Set(names(db, 'PRAGMA table_info(historical_prices)'));
    if (!cols.has('route') || !cols.has('dep_date') || !cols.has('price') || !cols.has('recorded_date')) {
      return null;
    }
    const start = addDays(today, -(WINDOW_DAYS - 1));
    const retSelect = cols.has('ret_date') ? 'ret_date' : 'NULL AS ret_date';
    const departureSql = cols.has('departure') ? 'AND (departure = ? OR departure IS NULL OR departure = \'\')' : '';
    const params: Array<string> = [`${input.departure}→${input.dest}`, input.depDate, start, today];
    if (cols.has('departure')) params.push(input.departure);
    const rows = db.prepare(`
      SELECT recorded_date, price, ${retSelect}
      FROM historical_prices
      WHERE route = ?
        AND dep_date = ?
        AND substr(recorded_date, 1, 10) >= ?
        AND substr(recorded_date, 1, 10) <= ?
        ${departureSql}
      ORDER BY recorded_date
    `).all(...params) as Array<{ recorded_date: string; price: number; ret_date: string | null }>;
    return collapse(rows, input.retDate || null);
  } catch {
    return null;
  } finally {
    db?.close();
  }
}

function names(db: DatabaseSync, sql: string): string[] {
  const rows = db.prepare(sql).all() as Array<{ name: string }>;
  return rows.map((row) => row.name);
}

function collapse(
  rows: Array<{ recorded_date: string; price: number; ret_date: string | null }>,
  retDate: string | null,
): FareHistoryPoint[] {
  const wanted = retDate ? rows.filter((row) => dateOnly(row.ret_date) === retDate) : rows;
  const source = wanted.length > 0 ? wanted : rows.filter((row) => !dateOnly(row.ret_date));
  const byDate = new Map<string, number>();
  for (const row of source) {
    const date = dateOnly(row.recorded_date);
    const price = Number(row.price);
    if (!date || !Number.isFinite(price) || price <= 0) continue;
    byDate.set(date, price);
  }
  return [...byDate.entries()]
    .sort((a, b) => a[0].localeCompare(b[0]))
    .map(([date, price]) => ({ date, price }));
}

function dateOnly(value: string | null | undefined): string | null {
  if (!value) return null;
  const match = String(value).match(/\d{4}-\d{2}-\d{2}/);
  return match ? match[0] : null;
}
