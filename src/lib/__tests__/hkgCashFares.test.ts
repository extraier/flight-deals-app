import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import {
  addCalendarDays,
  hktCalendarDate,
  loadHkgDealResults,
  pickCashFare,
  type CashFareDeal,
} from '../hkgCashFares.ts';

const today = { year: 2026, month: 12, day: 6 };

function deals(): CashFareDeal[] {
  return [
    {
      destination: { code: 'NRT' },
      cheapestDates: [
        { year: 2026, month: 10, day: 1, price: 100, stay: 7 },
        { year: 2026, month: 12, day: 20, price: 2000, stay: 7 },
        { year: 2026, month: 12, day: 10, price: 2500, stay: 7 },
        { year: 2027, month: 3, day: 1, price: 500, stay: 7 },
      ],
    },
    {
      destination: { code: 'HND' },
      cheapestDates: [
        { year: 2026, month: 12, day: 15, price: 1800, stay: 7 },
      ],
    },
    {
      destination: { code: 'LAX' },
      cheapestDates: [
        { year: 2026, month: 12, day: 6, price: 4200, stay: 14 },
        { year: 2027, month: 2, day: 4, price: 3900, stay: 7 },
        { year: 2027, month: 2, day: 5, price: 1000, stay: 7 },
      ],
    },
  ];
}

test('the cash window is today through 60 days, cheapest round trip', () => {
  assert.deepEqual(addCalendarDays(today, 60), { year: 2027, month: 2, day: 4 });
  const tokyo = pickCashFare(deals(), ['NRT', 'HND'], today);
  assert.ok(tokyo);
  assert.equal(tokyo.airport, 'HND');
  assert.equal(tokyo.priceHkd, 1800);
  assert.equal(tokyo.day, 15);
  assert.equal(tokyo.stay, 7);

  const lax = pickCashFare(deals(), ['LAX'], today);
  assert.ok(lax);
  assert.equal(lax.priceHkd, 3900);
  assert.equal(lax.month, 2);
  assert.equal(lax.day, 4);

  assert.equal(pickCashFare(deals(), ['SYD'], today), null);
});

test('the same price keeps the earlier date, then the earlier airport', () => {
  const tied: CashFareDeal[] = [
    {
      destination: { code: 'HND' },
      cheapestDates: [{ year: 2026, month: 12, day: 20, price: 1500, stay: 7 }],
    },
    {
      destination: { code: 'NRT' },
      cheapestDates: [
        { year: 2026, month: 12, day: 20, price: 1500, stay: 7 },
        { year: 2026, month: 12, day: 18, price: 1500, stay: 7 },
      ],
    },
  ];
  const earlier = pickCashFare(tied, ['NRT', 'HND'], today);
  assert.ok(earlier);
  assert.equal(earlier.airport, 'NRT');
  assert.equal(earlier.day, 18);

  const sameDay: CashFareDeal[] = [
    {
      destination: { code: 'HND' },
      cheapestDates: [{ year: 2026, month: 12, day: 20, price: 1500, stay: 7 }],
    },
    {
      destination: { code: 'NRT' },
      cheapestDates: [{ year: 2026, month: 12, day: 20, price: 1500, stay: 7 }],
    },
  ];
  const preferred = pickCashFare(sameDay, ['NRT', 'HND'], today);
  assert.equal(preferred?.airport, 'NRT');
});

test('Hong Kong calendar date does not follow UTC', () => {
  assert.deepEqual(hktCalendarDate(new Date('2026-12-06T16:30:00Z')), {
    year: 2026,
    month: 12,
    day: 7,
  });
  assert.deepEqual(hktCalendarDate(new Date('2026-12-06T15:30:00Z')), {
    year: 2026,
    month: 12,
    day: 6,
  });
});

test('live scanner file wins, and a missing file falls back to the bundled deals JSON', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'miles-fares-'));
  await writeFile(
    path.join(dir, 'all_dates.json'),
    JSON.stringify({
      results: [
        {
          destination: { code: 'FUK' },
          cheapestDates: [{ year: 2026, month: 12, day: 12, price: 999, stay: 7 }],
        },
      ],
    }),
  );
  const live = await loadHkgDealResults({ dataDir: dir });
  assert.equal(live.length, 1);
  assert.equal(live[0]?.destination?.code, 'FUK');

  const bundled = await loadHkgDealResults({ dataDir: path.join(dir, 'missing') });
  assert.equal(bundled.some((deal) => deal.destination?.code === 'NRT'), true);
  assert.equal(bundled.some((deal) => deal.destination?.code === 'LAX'), true);
});
