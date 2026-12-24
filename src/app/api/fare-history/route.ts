/**
 * One itinerary's recorded fares for the route-page chart.
 *
 *   GET /api/fare-history?dep=HKG&dest=ICN&date=2026-12-09&ret=2026-12-16
 *
 * Reads historical_prices in FLI_DATA_DIR/fli_calendar.db. Returns the
 * stored points only. An empty points array with reason "no-pool" means
 * the database is not on this machine; "no-rows" means the database is
 * there and this itinerary has no recorded prices in the last 90 days.
 */

import { loadFareHistory } from '@/lib/fareHistorySource';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

const DATE = /^\d{4}-\d{2}-\d{2}$/;

export async function GET(req: Request) {
  const url = new URL(req.url);
  const dep = (url.searchParams.get('dep') || 'HKG').toUpperCase();
  const dest = (url.searchParams.get('dest') || '').toUpperCase();
  const date = url.searchParams.get('date') || '';
  const ret = url.searchParams.get('ret') || '';
  if ((dep !== 'HKG' && dep !== 'SZX') || !/^[A-Z]{3}$/.test(dest) || !DATE.test(date) || (ret && !DATE.test(ret))) {
    return Response.json(
      { error: 'expected dep=HKG|SZX, dest, date, and optional ret as YYYY-MM-DD' },
      { status: 400, headers: { 'Cache-Control': 'no-store' } },
    );
  }
  const body = await loadFareHistory({
    departure: dep,
    dest,
    depDate: date,
    retDate: ret || null,
  });
  return Response.json(body, { headers: { 'Cache-Control': 'no-store' } });
}
