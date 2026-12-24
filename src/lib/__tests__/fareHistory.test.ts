import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { buildHistorySeries, summarizeSeries } from '../fareHistory.ts';
import { loadFareHistory } from '../fareHistorySource.ts';

const TODAY = '2026-12-03';

test('gaps stay empty and no price is invented', () => {
  const series = buildHistorySeries(
    [
      { date: '2026-11-20', price: 1800 },
      { date: '2026-12-01', price: 1600 },
      { date: '2026-12-03', price: 9999 },
      { date: '2026-12-09', price: 1111 },
    ],
    TODAY,
    30,
    1535,
  );
  assert.equal(series.length, 30);
  assert.equal(series[series.length - 1], 1535);
  assert.equal(series.at(-3), 1600);
  assert.equal(series.includes(9999), false);
  assert.equal(series.includes(1111), false);
  assert.equal(series.includes(1800), true);
  const gap = series[series.length - 2];
  assert.equal(gap, null);
  const summary = summarizeSeries(series, 1535);
  assert.ok(summary);
  assert.ok(summary.gaps > 0);
  assert.equal(summary.low <= 1535 && summary.high >= 1800, true);
});

test('one stored price is not enough to draw a trend', () => {
  const series = buildHistorySeries([{ date: '2026-12-01', price: 1600 }], TODAY, 30, 1535);
  assert.equal(summarizeSeries([1535], 1535), null);
  assert.ok(summarizeSeries(series, 1535));
});

test('sqlite historical_prices returns only that itinerary', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'hist-'));
  const db = new DatabaseSync(path.join(dir, 'fli_calendar.db'));
  db.exec(`
    CREATE TABLE historical_prices (
      route TEXT, departure TEXT, dep_date TEXT, ret_date TEXT, price REAL, recorded_date TEXT
    );
  `);
  const insert = db.prepare('INSERT INTO historical_prices VALUES (?, ?, ?, ?, ?, ?)');
  insert.run('HKG→ICN', 'HKG', '2026-12-09', '2026-12-16', 1700, '2026-11-20');
  insert.run('HKG→ICN', 'HKG', '2026-12-09', '2026-12-16', 1535, '2026-12-02 21:18:14');
  insert.run('HKG→ICN', 'HKG', '2026-12-09', '2026-12-20', 2400, '2026-12-02');
  insert.run('HKG→NRT', 'HKG', '2026-12-09', '2026-12-16', 3200, '2026-12-01');
  insert.run('SZX→ICN', 'SZX', '2026-12-09', '2026-12-16', 900, '2026-12-01');
  db.close();

  const previous = process.env.FLI_DATA_DIR;
  process.env.FLI_DATA_DIR = dir;
  try {
    const body = await loadFareHistory({
      departure: 'HKG',
      dest: 'ICN',
      depDate: '2026-12-09',
      retDate: '2026-12-16',
      today: TODAY,
    });
    assert.equal(body.reason, null);
    assert.deepEqual(body.points, [
      { date: '2026-11-20', price: 1700 },
      { date: '2026-12-02', price: 1535 },
    ]);
    const missing = await loadFareHistory({
      departure: 'HKG',
      dest: 'CDG',
      depDate: '2026-12-09',
      retDate: '2026-12-16',
      today: TODAY,
    });
    assert.equal(missing.reason, 'no-rows');
    assert.deepEqual(missing.points, []);
  } finally {
    if (previous === undefined) delete process.env.FLI_DATA_DIR;
    else process.env.FLI_DATA_DIR = previous;
  }
});

test('no database is an honest empty pool', async () => {
  const dir = await mkdtemp(path.join(tmpdir(), 'hist-empty-'));
  const previous = process.env.FLI_DATA_DIR;
  process.env.FLI_DATA_DIR = dir;
  try {
    const body = await loadFareHistory({
      departure: 'HKG',
      dest: 'ICN',
      depDate: '2026-12-09',
      retDate: '2026-12-16',
      today: TODAY,
    });
    assert.equal(body.reason, 'no-pool');
    assert.deepEqual(body.points, []);
  } finally {
    if (previous === undefined) delete process.env.FLI_DATA_DIR;
    else process.env.FLI_DATA_DIR = previous;
  }
});
