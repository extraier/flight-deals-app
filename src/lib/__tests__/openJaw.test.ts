// 開口機票 thresholds (v2, 6 Dec 2026): >= 35% AND >= HK$1,500 cheaper, both positioning legs counted.
//
// Run with:
//   node --experimental-strip-types --no-warnings --test src/lib/__tests__/openJaw.test.ts

import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  bareCityName,
  formatOpenJawAlertBody,
  formatSavingPct,
  hasIataLeak,
  isExtremeOpenJawDeal,
  isExtremeOpenJawSaving,
  itaMatrixUrl,
  selectExtremeOpenJawDeals,
  visibleOpenJawCards,
  OPEN_JAW_HOME_TITLE,
  type OpenJawCard,
} from '../openJaw.ts';

/** The live sample: 潞州–巴黎, 16–26 Dec 2026, package HK$6,253 vs direct HK$7,125 (12.2%). */
function luzhouParisSample(overrides: Record<string, unknown> = {}) {
  return {
    origin: { code: 'LZO', name: '潞州 (LZO)' },
    destination: { code: 'CDG', name: '巴黎 (CDG)' },
    depart_date: '2026-12-16',
    return_date: '2026-12-26',
    ita: { price: 4913, origin: 'LZO', destination: 'CDG' },
    positioning: {
      from: 'HKG',
      to: 'LZO',
      airline: 'CX',
      date: '2026-12-16',
      price: 1340,
    },
    package_total: 6253,
    hkg_direct_baseline: { price: 7125 },
    // Scanner's own 10% / HK$500 flag would mark this. The page must not.
    flag: { saving_pct: 12.2, saving_hkd: 872, flagged: true },
    ...overrides,
  };
}

function report(rows: unknown[]) {
  return {
    date: '2026-11-26',
    searchedAt: '2026-11-26T02:00:00+08:00',
    timezone: 'Asia/Hong_Kong',
    windows: [],
    stay_nights: 10,
    currency: 'HKD',
    kill_switch: false,
    ita_stats: {},
    flag_rule: { min_saving_pct: 10, min_saving_hkd: 500 },
    caveats: [],
    rows,
  };
}

function assertNoIata(card: OpenJawCard) {
  for (const value of [
    card.title, card.originCity, card.destinationCity, card.dateLabel, card.positioningSummary || '',
    card.airline, card.outboundSummary || '', card.returnSummary || '',
  ]) {
    assert.equal(hasIataLeak(value), false, value);
  }
}

test('under 35% is hidden and 35% or more is shown', () => {
  assert.equal(isExtremeOpenJawSaving(12.2), false);
  assert.equal(isExtremeOpenJawSaving(34.99), false);
  assert.equal(isExtremeOpenJawSaving(35), true);
  assert.equal(isExtremeOpenJawSaving(60), true);
  assert.equal(isExtremeOpenJawSaving(81.25), true);
});

test('a deal needs both 35% and HK$1,500', () => {
  assert.equal(isExtremeOpenJawDeal(40, 1499), false);
  assert.equal(isExtremeOpenJawDeal(34.9, 5000), false);
  assert.equal(isExtremeOpenJawDeal(35, 1500), true);
});

test('the 潞州–巴黎 12.2% sample does not become a card', () => {
  const view = selectExtremeOpenJawDeals(report([luzhouParisSample()]));
  assert.equal(view.scanned, 1);
  assert.equal(view.deals.length, 0);
  assert.equal(visibleOpenJawCards(view.deals).length, 0);
});

test('a scanner flag cannot promote a 12.2% fare or hide an 80% fare', () => {
  const view = selectExtremeOpenJawDeals(report([
    luzhouParisSample(),
    {
      origin: { code: 'LIS', name: '里斯本 (LIS)' },
      destination: { code: 'FCO', name: '羅馬 (FCO)' },
      depart_date: '2026-12-01',
      return_date: '2026-12-11',
      ita: { price: 900, origin: 'LIS', destination: 'FCO' },
      positioning: { from: 'SZX', to: 'LIS', airline: 'CX', date: '2026-12-01', price: 600 },
      package_total: 1500,
      hkg_direct_baseline: { price: 8000 },
      // Contradicts the prices. Prices win: (8000 - 1500) / 8000 = 81.25%.
      flag: { saving_pct: 12.2, saving_hkd: 100, flagged: false },
    },
  ]));

  assert.equal(view.deals.length, 1);
  const card = view.deals[0];
  assert.equal(card.originCity, '里斯本');
  assert.equal(card.destinationCity, '羅馬');
  assert.equal(card.title, '里斯本 → 羅馬');
  assert.equal(card.dateLabel, '2026年12月1日至11日');
  assert.equal(card.packagePrice, 1500);
  assert.equal(card.directPrice, 8000);
  assert.ok(card.savingPct > 70);
  assert.equal(formatSavingPct(card.savingPct), '81.3');
  assert.match(card.positioningSummary || '', /深圳 → 里斯本/);
  assert.match(card.positioningSummary || '', /國泰/);
  assert.match(card.positioningSummary || '', /HK\$600/);
  assertNoIata(card);
  assert.equal(card.title.includes('LIS'), false);
  assert.equal(card.title.includes('FCO'), false);
  assert.equal((card.positioningSummary || '').includes('SZX'), false);
  assert.equal((card.positioningSummary || '').includes('CX'), false);
});

test('34% is excluded and both 35% and 70% are included', () => {
  const at59 = luzhouParisSample({
    origin: { name: '里斯本' },
    destination: { name: '巴黎' },
    ita: { price: 5600, origin: 'LIS', destination: 'CDG' },
    positioning: { from: 'HKG', to: 'LIS', price: 1000 },
    package_total: 6600,
    hkg_direct_baseline: { price: 10000 },
    flag: { saving_pct: 34, flagged: true },
  });
  const at60 = luzhouParisSample({
    origin: { name: '馬德里' },
    destination: { name: '羅馬' },
    ita: { price: 5500, origin: 'MAD', destination: 'FCO' },
    positioning: { from: 'HKG', to: 'MAD', price: 1000 },
    package_total: 6500,
    hkg_direct_baseline: { price: 10000 },
    flag: { saving_pct: 10, flagged: false },
  });
  const at70 = luzhouParisSample({
    origin: { name: '巴塞羅那' },
    destination: { name: '巴黎' },
    ita: { price: 2000, origin: 'BCN', destination: 'CDG' },
    positioning: { from: 'HKG', to: 'BCN', price: 1000 },
    package_total: 3000,
    hkg_direct_baseline: { price: 10000 },
    flag: { saving_pct: 70, saving_hkd: 7000, flagged: true },
  });
  const view = selectExtremeOpenJawDeals(report([at59, at60, at70]));
  assert.deepEqual(view.deals.map((card) => card.originCity), ['巴塞羅那', '馬德里']);
  assert.equal(view.deals[0].savingPct, 70);
  assert.equal(view.deals[1].savingPct, 35);
  assert.equal(view.deals.some((card) => card.originCity === '里斯本'), false);
});

test('ita.price + positioning.price is the package, not a stale package_total', () => {
  const view = selectExtremeOpenJawDeals(report([
    luzhouParisSample({ package_total: 1000 }),
  ]));
  assert.equal(view.deals.length, 0);
});

test('bare Chinese names only, including when the report has codes alone', () => {
  const view = selectExtremeOpenJawDeals(report([
    {
      ita: { price: 100, origin: 'LIS', destination: 'CDG' },
      positioning: { from: 'HKG', to: 'LIS', airline: 'TP', price: 100, date: '2026-12-16' },
      hkg_direct_baseline: { price: 3000 },
      date_range: '16–26 Dec 2026',
      flag: { saving_pct: 10, flagged: false },
    },
    {
      ita: { price: 100, origin: 'XYZ', destination: 'CDG' },
      positioning: { from: 'SZX', to: 'XYZ', price: 50 },
      package_total: 150,
      hkg_direct_baseline: { price: 3000 },
      depart_date: '2026-12-16',
      return_date: '2026-12-26',
    },
  ]));
  assert.equal(view.deals.length, 2);
  const lisbon = view.deals.find((card) => card.originCity === '里斯本');
  const unknown = view.deals.find((card) => card.originCity === '未知城市');
  assert.ok(lisbon);
  assert.equal(lisbon.title, '里斯本 → 巴黎');
  assert.equal(lisbon.dateLabel, '2026年12月16日至26日');
  assert.match(lisbon.positioningSummary || '', /香港 → 里斯本/);
  assert.equal((lisbon.positioningSummary || '').includes('TP'), false);
  assert.equal(unknown?.destinationCity, '巴黎');
  for (const card of view.deals) assertNoIata(card);
  // Codes may only appear inside the two search URLs, never in displayed text.
  const textOnly = view.deals.map(({ itaUrl: _i, googleFlightsUrl: _g, ...rest }) => rest);
  assert.equal(JSON.stringify(textOnly).includes('XYZ'), false);
  assert.equal(JSON.stringify(textOnly).includes('HKG'), false);
  assert.equal(JSON.stringify(textOnly).includes('CDG'), false);
});

test('home-page hover text matches the 35% and HK$1,500 rule', () => {
  assert.equal(OPEN_JAW_HOME_TITLE, '比香港來回平三成半及 HK$1,500 或以上先顯示');
});

test('深圳 can be the open-jaw city, not only the home airport', () => {
  const view = selectExtremeOpenJawDeals(report([
    {
      ita: { price: 200, origin: 'SZX', destination: 'NRT' },
      positioning: { from: 'HKG', to: 'SZX', price: 100 },
      hkg_direct_baseline: { price: 3000 },
      depart_date: '2026-12-02',
      return_date: '2026-12-09',
    },
  ]));
  assert.equal(view.deals.length, 1);
  assert.equal(view.deals[0].title, '深圳 → 東京');
  assert.match(view.deals[0].positioningSummary || '', /香港 → 深圳/);
  assertNoIata(view.deals[0]);
});

test('city helper strips parenthetical codes and translates known names', () => {
  assert.equal(bareCityName('潞州 (LZO)'), '潞州');
  assert.equal(bareCityName('巴黎 (CDG)'), '巴黎');
  assert.equal(bareCityName('HKG'), '香港');
  assert.equal(bareCityName('Hong Kong'), '香港');
  assert.equal(bareCityName('Paris'), '巴黎');
  assert.equal(bareCityName({ code: 'CDG', name: '巴黎 (CDG)' }), '巴黎');
});

test('alert text lists passing deals and does not send or link a booking', () => {
  const view = selectExtremeOpenJawDeals(report([
    luzhouParisSample(),
    luzhouParisSample({
      origin: { name: '馬德里' },
      destination: { name: '羅馬' },
      ita: { price: 3000 },
      positioning: { from: '香港', to: '馬德里', airline: 'CX', price: 1000 },
      package_total: 4000,
      hkg_direct_baseline: { price: 10000 },
    }),
  ]));
  const body = formatOpenJawAlertBody(view);
  assert.match(body, /馬德里 → 羅馬/);
  assert.match(body, /平 60%/);
  assert.match(body, /比香港出發平 35% 及 HK\$1,500 或以上/);
  assert.equal(body.includes('潞州'), false);
  assert.equal(body.includes('http'), false);
  assert.equal(body.includes('t.me'), false);
  assert.equal(formatOpenJawAlertBody(selectExtremeOpenJawDeals(report([luzhouParisSample()]))), '');
});

test('a hand-built 12.2% card is not visible and an 80% card is', () => {
  const mild: OpenJawCard = {
    id: 'mild',
    title: '潞州 → 巴黎',
    originCity: '潞州',
    destinationCity: '巴黎',
    dateLabel: '2026年12月16日至26日',
    positioningSummary: '定位：香港 → 潞州 · HK$1,340',
    airline: '',
    outboundSummary: null,
    returnSummary: null,
    longhaulPrice: 4913,
    positioningPrice: 1340,
    itaUrl: null,
    googleFlightsUrl: null,
    packagePrice: 6253,
    directPrice: 7125,
    savingPct: 12.2,
    savingHkd: 872,
  };
  const extreme: OpenJawCard = { ...mild, id: 'extreme', savingPct: 80, packagePrice: 1425, savingHkd: 5700 };
  const visible = visibleOpenJawCards([mild, extreme]);
  assert.deepEqual(visible.map((card) => card.id), ['extreme']);
});

/** A v2 scanner row: both positioning legs, real long-haul dates, like-for-like ITA baseline. */
function v2Row(overrides: Record<string, unknown> = {}) {
  return {
    id: 'rt-CJU-LON-2027-01-06',
    shape: 'round-trip',
    origin: 'CJU',
    destination: 'LON',
    window_depart: '2027-01-06',
    window_return: '2027-01-13',
    depart_date: '2027-01-06',
    return_date: '2027-01-13',
    ita: {
      price: 4500,
      airline: 'MU',
      legs: [
        { origin: 'CJU', destination: 'LHR', departure: '2027-01-06 18:00', arrival: '2027-01-07 06:00' },
        { origin: 'LHR', destination: 'CJU', departure: '2027-01-13 12:00', arrival: '2027-01-14 12:50' },
      ],
    },
    positioning: [
      { direction: 'out', from: 'HKG', to: 'CJU', date: '2027-01-05', price: 1000, airline: 'UO' },
      { direction: 'back', from: 'CJU', to: 'HKG', date: '2027-01-15', price: 1200, airline: '7C' },
    ],
    package_complete: true,
    package_total: 6700,
    hkg_direct_baseline: { price: 12000, source: 'ita', like_for_like: true },
    ...overrides,
  };
}

test('v2 row: both positioning legs count, airline and both legs are shown', () => {
  const view = selectExtremeOpenJawDeals(report([v2Row()]));
  assert.equal(view.deals.length, 1);
  const card = view.deals[0];
  assert.equal(card.title, '濟州 → 倫敦');
  assert.equal(card.packagePrice, 6700);
  assert.equal(card.longhaulPrice, 4500);
  assert.equal(card.positioningPrice, 2200);
  assert.equal(card.savingHkd, 5300);
  assert.equal(card.airline, '中國東方航空');
  assert.equal(card.dateLabel, '2027年1月6日至13日');
  assert.equal(card.outboundSummary, '香港 → 濟州 · 香港快運 · 1月5日 · HK$1,000');
  assert.equal(card.returnSummary, '濟州 → 香港 · 濟州航空 · 1月15日 · HK$1,200');
  assert.ok(card.itaUrl?.startsWith('https://matrix.itasoftware.com/flights?search='));
  assert.ok(card.googleFlightsUrl?.includes('Flights%20from%20CJU%20to%20LON'));
  assertNoIata(card);
});

test('v2 row without the return positioning leg is never a card', () => {
  const view = selectExtremeOpenJawDeals(report([
    v2Row({ package_complete: false, positioning: [], package_total: null }),
  ]));
  assert.equal(view.deals.length, 0);
});

test('v2 row: the back leg is not mistaken for the origin city', () => {
  const view = selectExtremeOpenJawDeals(report([v2Row({ origin: 'TYO', positioning: [
    { direction: 'out', from: 'HKG', to: 'NRT', date: '2027-01-05', price: 1000 },
    { direction: 'back', from: 'HND', to: 'HKG', date: '2027-01-15', price: 1200 },
  ] })]));
  assert.equal(view.deals[0].originCity, '東京');
  assert.equal(view.deals[0].returnSummary, '東京 → 香港 · 1月15日 · HK$1,200');
});

test('ITA Matrix URL decodes to the right round trip', () => {
  const url = itaMatrixUrl('CJU', 'LON', '2027-01-06', '2027-01-13');
  const b64 = decodeURIComponent(url.split('search=')[1]);
  const search = JSON.parse(Buffer.from(b64, 'base64').toString('utf-8'));
  assert.equal(search.type, 'round-trip');
  assert.deepEqual(search.slices[0].origin, ['CJU']);
  assert.deepEqual(search.slices[0].dest, ['LON']);
  assert.equal(search.slices[0].dates.departureDate, '2027-01-06');
  assert.equal(search.slices[0].dates.returnDate, '2027-01-13');
});

test('an estimated return leg is shown with 約', () => {
  const view = selectExtremeOpenJawDeals(report([v2Row({ positioning: [
    { direction: 'out', from: 'HKG', to: 'CJU', date: '2027-01-05', price: 1000, airline: 'UO' },
    { direction: 'back', from: 'CJU', to: 'HKG', date: '2027-01-15', price: 1100, airline: 'UO', estimated: true },
  ] })]));
  assert.equal(view.deals[0].returnSummary, '濟州 → 香港 · 香港快運 · 1月15日 · 約 HK$1,100');
});
