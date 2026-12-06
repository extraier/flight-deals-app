import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import type { Award, AsiaMilesFile } from '../asiaMiles.ts';
import './resolve-ts.mjs';

const {
  CATHAY_REDEEM_PAGE,
  MILES_ADJUSTMENT_NOTE,
  MILES_DISCLAIMER,
  MILES_INTRO,
  SEATS_AERO_AFFILIATE_ID,
  TAX_SURCHARGE_NOTE,
  buildMilesRows,
  cathayAwardSearchUrl,
  centsPerMile,
  checkedLine,
  formatCheckedAt,
  formatDepartureLabel,
  formatValuePerMile,
  milesRouteTeaser,
  parseAsiaMilesFile,
  routeAnchorId,
  seatsAeroSearchUrl,
} = await import('../asiaMiles.ts');

const BRIEF_CITIES = [
  '東京',
  '大阪',
  '札幌',
  '福岡',
  '首爾',
  '台北',
  '曼谷',
  '新加坡',
  '吉隆坡',
  '馬尼拉',
  '峇里島',
  '倫敦',
  '悉尼',
  '洛杉磯',
  '溫哥華',
];

const awardsJson = JSON.parse(
  readFileSync(new URL('../../data/asia-miles-awards.json', import.meta.url), 'utf8'),
);

function file(): AsiaMilesFile {
  return parseAsiaMilesFile(structuredClone(awardsJson));
}

function economyReturn(routeMiles: number | null, taxes: number | null = null, taxesShown = false): Award {
  return {
    cabin: 'economy',
    award_type: 'Standard',
    direction: 'return',
    miles: routeMiles,
    taxes_and_surcharges: taxes,
    taxes_currency: taxesShown ? 'HKD' : null,
    taxes_shown: taxesShown,
  };
}

test('intro and disclaimer are the brief sentences', () => {
  assert.equal(MILES_INTRO, '用 Asia Miles 換國泰機票要幾多里？同現金價比較，睇下抵唔抵。');
  assert.equal(
    MILES_DISCLAIMER,
    '里數以國泰計算機標準獎勵機票為準，可能隨時更改；機位有限，請先喺國泰網站確認有位，先好轉換或兌換里數。現金價係我哋掃描到嘅最平經濟艙來回票價。',
  );
  assert.equal(MILES_DISCLAIMER.includes('喺'), true);
  assert.equal(MILES_DISCLAIMER.includes('喧'), false);
  assert.equal(MILES_ADJUSTMENT_NOTE, '國泰官方頁面通知，飛行獎勵兌換將於2027年1月5日起調整。');
});

/** economy one-way, business one-way, economy return, business return. */
const CALCULATOR_MILES: Record<string, readonly [number, number, number, number]> = {
  東京: [13000, 33000, 26000, 66000],
  大阪: [13000, 33000, 26000, 66000],
  札幌: [13000, 33000, 26000, 66000],
  福岡: [13000, 33000, 26000, 66000],
  首爾: [9000, 27000, 18000, 54000],
  台北: [7000, 16000, 14000, 32000],
  曼谷: [9000, 27000, 18000, 54000],
  新加坡: [9000, 27000, 18000, 54000],
  吉隆坡: [9000, 27000, 18000, 54000],
  馬尼拉: [7000, 16000, 14000, 32000],
  峇里島: [13000, 33000, 26000, 66000],
  倫敦: [27000, 91000, 54000, 182000],
  悉尼: [20000, 60000, 40000, 120000],
  洛杉磯: [27000, 91000, 54000, 182000],
  溫哥華: [27000, 91000, 54000, 182000],
};

test('checked_at is formatted in Hong Kong time', () => {
  assert.equal(formatCheckedAt('2026-12-06T23:18:00+08:00'), '2026年12月6日');
  assert.equal(checkedLine('2026-12-06T23:18:00+08:00'), '里數資料於 2026年12月6日 核對');
  assert.equal(formatCheckedAt('2026-12-06T16:30:00Z'), '2026年12月7日');
  assert.equal(formatCheckedAt('not-a-date'), '—');
});

test('the committed chart is the calculator file, with no Choice or taxes', () => {
  const chart = file();
  assert.equal(chart.checked_at, '2026-12-06T23:52:41+08:00');
  assert.equal(checkedLine(chart.checked_at), '里數資料於 2026年12月6日 核對');
  assert.deepEqual(chart.routes.map((route) => route.destination_city_zh), BRIEF_CITIES);
  const raw = JSON.stringify(awardsJson);
  assert.equal(raw.includes('洛李磯'), false);
  assert.equal(raw.includes('悅尼'), false);
  assert.equal(raw.includes('屒里島'), false);
  assert.equal(raw.includes('"Choice"'), false);
  const tokyo = chart.routes[0];
  assert.deepEqual(tokyo.destination_airports, ['NRT', 'HND']);
  for (const route of chart.routes) {
    assert.equal(route.origin, 'HKG');
    assert.equal(route.dropped, false);
    const expected = CALCULATOR_MILES[route.destination_city_zh];
    assert.ok(expected);
    assert.equal(route.awards.length, 4);
    const miles = (cabin: 'economy' | 'business', direction: 'one_way' | 'return') =>
      route.awards.find((award) => award.cabin === cabin && award.direction === direction)?.miles;
    assert.equal(miles('economy', 'one_way'), expected[0]);
    assert.equal(miles('business', 'one_way'), expected[1]);
    assert.equal(miles('economy', 'return'), expected[2]);
    assert.equal(miles('business', 'return'), expected[3]);
    assert.equal(miles('economy', 'return'), (miles('economy', 'one_way') ?? 0) * 2);
    assert.equal(miles('business', 'return'), (miles('business', 'one_way') ?? 0) * 2);
    for (const award of route.awards) {
      assert.equal(award.award_type, 'Standard');
      assert.equal(award.taxes_and_surcharges, null);
      assert.equal(award.taxes_shown, false);
    }
  }
});

test('Tokyo is one row and economy value uses the return Standard miles', () => {
  const now = new Date('2026-12-06T04:00:00Z');
  const rows = buildMilesRows(file(), [{
    destination: { code: 'NRT' },
    cheapestDates: [{ year: 2026, month: 12, day: 20, price: 1875, stay: 7 }],
  }], now);
  assert.deepEqual(rows.map((row) => row.label), BRIEF_CITIES);
  const tokyo = rows[0];
  assert.equal(tokyo.label, '東京');
  assert.equal(tokyo.cabins.length, 2);
  assert.deepEqual(tokyo.cabins.map((cabin) => cabin.label), ['經濟艙', '商務艙']);
  assert.equal(tokyo.cabins[0].oneWay.milesLabel, '13,000');
  assert.equal(tokyo.cabins[0].roundTrip.milesLabel, '26,000');
  assert.equal(tokyo.cabins[1].oneWay.milesLabel, '33,000');
  assert.equal(tokyo.cabins[1].roundTrip.milesLabel, '66,000');
  assert.equal(tokyo.surchargeNote, TAX_SURCHARGE_NOTE);
  assert.equal(tokyo.cashPriceLabel, 'HK$1,875');
  assert.equal(tokyo.cashDateLabel, '12月20日出發');
  assert.equal(tokyo.anchorId, 'tokyo');
  assert.equal(tokyo.valueLabel, '每里約值 7.2 仙');
  assert.equal(rows.some((row) => row.label.includes('Choice') || row.cabins.some((cabin) => cabin.label.includes('Choice'))), false);
  const labels = rows.map((row) => row.label).join(' ');
  assert.equal(/\b[A-Z]{3}\b/.test(labels), false);
});

test('Tokyo splits when Narita and Haneda miles differ, without IATA codes', () => {
  const chart = file();
  const index = chart.routes.findIndex((route) => route.destination_city_zh === '東京');
  const tokyo = chart.routes[index];
  assert.ok(tokyo);
  const narita = structuredClone(tokyo);
  const haneda = structuredClone(tokyo);
  narita.destination_airports = ['NRT'];
  narita.airport_label_zh = '成田';
  haneda.destination_airports = ['HND'];
  haneda.airport_label_zh = '羽田';
  const naritaReturn = narita.awards.find((award) => award.cabin === 'economy' && award.direction === 'return');
  const hanedaReturn = haneda.awards.find((award) => award.cabin === 'economy' && award.direction === 'return');
  assert.ok(naritaReturn && hanedaReturn);
  naritaReturn.miles = 15000;
  hanedaReturn.miles = 18000;
  chart.routes.splice(index, 1, narita, haneda);
  const rows = buildMilesRows(chart, [], new Date('2026-12-06T04:00:00Z'));
  const split = rows.filter((row) => row.label.startsWith('東京'));
  assert.deepEqual(split.map((row) => row.label), ['東京・成田', '東京・羽田']);
  assert.equal(split[0].cabins[0].roundTrip.milesLabel, '15,000');
  assert.equal(split[1].cabins[0].roundTrip.milesLabel, '18,000');
  assert.equal(split.some((row) => /NRT|HND/.test(row.label)), false);
});

test('a route marked dropped is omitted', () => {
  const chart = file();
  const bali = chart.routes.find((route) => route.destination_city_zh === '峇里島');
  assert.ok(bali);
  bali.dropped = true;
  bali.drop_reason = 'not priced';
  const rows = buildMilesRows(chart, [], new Date('2026-12-06T04:00:00Z'));
  assert.equal(rows.some((row) => row.label === '峇里島'), false);
  assert.equal(rows.length, BRIEF_CITIES.length - 1);
});

test('Choice stays hidden unless the JSON itself has a Choice figure', () => {
  const chart = file();
  const plain = buildMilesRows(chart, [], new Date('2026-12-06T04:00:00Z'));
  assert.equal(plain.some((row) => row.cabins.some((cabin) => cabin.label.includes('Choice'))), false);
  const osaka = chart.routes.find((route) => route.destination_city_zh === '大阪');
  assert.ok(osaka);
  osaka.awards.push({
    cabin: 'business',
    award_type: 'Choice',
    direction: 'one_way',
    miles: 50000,
    taxes_and_surcharges: null,
    taxes_currency: null,
    taxes_shown: false,
  });
  const row = buildMilesRows(chart, [], new Date('2026-12-06T04:00:00Z')).find((item) => item.label === '大阪');
  assert.ok(row);
  assert.deepEqual(row.cabins.map((cabin) => cabin.label), ['經濟艙・標準', '商務艙・標準', '商務艙 Choice']);
  assert.equal(row.cabins[2].oneWay.milesLabel, '50,000');
});

test('economy value per mile subtracts known HKD taxes and ignores business', () => {
  assert.equal(centsPerMile(2000, economyReturn(20000)), 10);
  assert.equal(formatValuePerMile(10), '每里約值 10 仙');
  assert.equal(centsPerMile(2134, economyReturn(25000, 134, true)), 8);
  assert.equal(formatValuePerMile(centsPerMile(1999, economyReturn(30000))), '每里約值 6.7 仙');
  assert.equal(centsPerMile(null, economyReturn(20000)), null);
  assert.equal(centsPerMile(2000, economyReturn(null)), null);
  assert.equal(centsPerMile(400, economyReturn(10000, 500, true)), null);
  const usd = economyReturn(10000, 50, true);
  usd.taxes_currency = 'USD';
  assert.equal(centsPerMile(2000, usd), null);
  assert.equal(formatValuePerMile(null), '每里約值 —');
});

test('known taxes render on the cell instead of the surcharge sentence', () => {
  const chart = file();
  const seoul = chart.routes.find((route) => route.destination_city_zh === '首爾');
  assert.ok(seoul);
  const oneWay = seoul.awards.find(
    (award) => award.cabin === 'economy' && award.award_type === 'Standard' && award.direction === 'one_way',
  );
  assert.ok(oneWay);
  oneWay.taxes_shown = true;
  oneWay.taxes_and_surcharges = 850;
  oneWay.taxes_currency = 'HKD';
  const row = buildMilesRows(chart, [], new Date('2026-12-06T04:00:00Z')).find((item) => item.label === '首爾');
  assert.ok(row);
  assert.equal(row.cabins[0].oneWay.taxLabel, 'HK$850');
  assert.equal(row.surchargeNote, null);
});

test('outbound links are prefilled and the affiliate id stays off while empty', () => {
  assert.equal(SEATS_AERO_AFFILIATE_ID, '');
  const seats = new URL(seatsAeroSearchUrl('LAX'));
  assert.equal(seats.origin + seats.pathname, 'https://seats.aero/search');
  assert.equal(seats.searchParams.get('departure_airport'), 'HKG');
  assert.equal(seats.searchParams.get('arrival_airport'), 'LAX');
  assert.equal(seats.searchParams.get('aid'), null);

  const withId = new URL(seatsAeroSearchUrl('LAX', 'later-id'));
  assert.equal(withId.searchParams.get('arrival_airport'), 'LAX');
  assert.equal(withId.searchParams.get('aid'), 'later-id');

  const cathay = new URL(cathayAwardSearchUrl({
    destination: 'SYD',
    depart: { year: 2026, month: 12, day: 20 },
    stayNights: 7,
  }));
  assert.equal(cathay.searchParams.get('ACTION'), 'RED_AWARD_SEARCH');
  assert.equal(cathay.searchParams.get('ORIGIN[1]'), 'HKG');
  assert.equal(cathay.searchParams.get('DESTINATION[1]'), 'SYD');
  assert.equal(cathay.searchParams.get('DEPARTUREDATE[1]'), '20261220');
  assert.equal(cathay.searchParams.get('ORIGIN[2]'), 'SYD');
  assert.equal(cathay.searchParams.get('DESTINATION[2]'), 'HKG');
  assert.equal(cathay.searchParams.get('DEPARTUREDATE[2]'), '20261227');
  assert.equal(cathayAwardSearchUrl({
    destination: '',
    depart: { year: 2026, month: 12, day: 20 },
    stayNights: 7,
  }), CATHAY_REDEEM_PAGE);
});

test('departure dates read as 12月8日出發 and anchors stay stable', () => {
  assert.equal(formatDepartureLabel(12, 8), '12月8日出發');
  assert.equal(formatDepartureLabel(1, 5), '1月5日出發');
  assert.equal(routeAnchorId('東京'), 'tokyo');
  assert.equal(routeAnchorId('洛杉磯'), 'los-angeles');
  assert.equal(routeAnchorId('峇里島'), 'bali');
  assert.equal(routeAnchorId('悉尼'), 'sydney');
  assert.equal(routeAnchorId('倫敦'), 'london');
  const rows = buildMilesRows(file(), [], new Date('2026-12-06T04:00:00Z'));
  assert.equal(rows.find((row) => row.label === '洛杉磯')?.anchorId, 'los-angeles');
  assert.equal(rows.find((row) => row.label === '東京')?.anchorId, 'tokyo');
  assert.equal(rows.some((row) => row.label.includes('洛李磯')), false);
});

test('route teasers only cover chart airports and share the Tokyo anchor', () => {
  const now = new Date('2026-12-06T04:00:00Z');
  const deals = [{
    destination: { code: 'NRT' },
    cheapestDates: [{ year: 2026, month: 12, day: 20, price: 1875, stay: 7 }],
  }];
  const withFare = milesRouteTeaser({
    departure: 'HKG',
    airport: 'nrt',
    file: file(),
    deals,
    now,
  });
  assert.ok(withFare);
  assert.equal(withFare.href, '/miles#tokyo');
  assert.equal(withFare.text, '用里數換？東京來回經濟艙 26,000 里 · 每里約值 7.2 仙 →');
  const haneda = milesRouteTeaser({ departure: 'HKG', airport: 'HND', file: file(), deals: [], now });
  assert.equal(haneda?.href, '/miles#tokyo');
  assert.equal(haneda?.text, '用里數換？東京來回經濟艙 26,000 里 →');
  assert.equal(haneda?.text.includes('每里約值'), false);
  assert.equal(milesRouteTeaser({ departure: 'HKG', airport: 'JFK', file: file(), deals: [], now }), null);
  assert.equal(milesRouteTeaser({ departure: 'SZX', airport: 'NRT', file: file(), deals, now }), null);
  const lax = milesRouteTeaser({ departure: 'HKG', airport: 'LAX', file: file(), deals: [], now });
  assert.equal(lax?.text.startsWith('用里數換？洛杉磯來回經濟艙 54,000 里'), true);
  assert.equal(lax?.text.includes('洛李磯'), false);
});

test('the home page links to /miles and the other pages do not', () => {
  const page = readFileSync(new URL('../../app/miles/page.tsx', import.meta.url), 'utf8');
  assert.match(page, /MILES_INTRO/);
  assert.match(page, /MILES_DISCLAIMER/);
  assert.match(page, /MILES_ADJUSTMENT_NOTE/);
  assert.match(page, /row.anchorId/);
  assert.equal(page.includes('洛李磯'), false);
  assert.equal(page.includes('localStorage'), false);
  const home = readFileSync(new URL('../../app/page.tsx', import.meta.url), 'utf8');
  assert.match(home, /href="\/miles"/);
  assert.match(home, /✈️ 里數換機票/);
  assert.match(home, /title=\{OPEN_JAW_HOME_TITLE\}/);
  assert.equal(home.includes('比香港直飛平常價平六成或以上先顯示'), false);
  const deals = readFileSync(new URL('../../app/deals/page.tsx', import.meta.url), 'utf8');
  const openJaw = readFileSync(new URL('../../app/open-jaw/page.tsx', import.meta.url), 'utf8');
  assert.equal(deals.includes('/miles'), false);
  assert.equal(openJaw.includes('/miles'), false);
});
