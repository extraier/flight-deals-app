/**
 * Asia Miles award chart for /miles.
 *
 * Numbers come only from src/data/asia-miles-awards.json. A missing mile
 * or tax is rendered as 「—」. Nothing in here invents a chart value.
 */

import {
  addCalendarDays,
  hktCalendarDate,
  pickCashFare,
  type CalendarDate,
  type CashFareDeal,
} from './hkgCashFares';

export const MISSING = '—';

export const MILES_INTRO = '用 Asia Miles 換國泰機票要幾多里？同現金價比較，睇下抵唔抵。';

export const MILES_DISCLAIMER =
  '里數以國泰計算機標準獎勵機票為準，可能隨時更改；機位有限，請先喺國泰網站確認有位，先好轉換或兌換里數。現金價係我哋掃描到嘅最平經濟艙來回票價。';

export const TAX_SURCHARGE_NOTE = '另加稅項及附加費';

/** Official redeem-page notice. Dated fact only; not part of the disclaimer. */
export const MILES_ADJUSTMENT_NOTE = '國泰官方頁面通知，飛行獎勵兌換將於2027年1月5日起調整。';

export const CATHAY_LINK_LABEL = '國泰查里數機位';

export const SEATS_LINK_LABEL = 'seats.aero 查機位';

/**
 * Empty until an affiliate id is issued. Search links omit it while blank,
 * so they keep working. When set, it is appended as the `aid` query
 * parameter — confirm that name with seats.aero before filling this in.
 */
export const SEATS_AERO_AFFILIATE_ID = '';

export const CATHAY_REDEEM_PAGE =
  'https://www.cathaypacific.com/cx/zh_HK/book-a-trip/redeem-flights/redeem-flight-awards.html';

/** Used only when the route has no scanned cash-fare date to borrow. */
const SEARCH_FALLBACK_DAYS = 21;
const DEFAULT_STAY_NIGHTS = 7;

export type Cabin = 'economy' | 'business';
export type AwardType = 'Standard' | 'Choice';
export type Direction = 'one_way' | 'return';

export interface Award {
  cabin: Cabin;
  award_type: AwardType;
  direction: Direction;
  miles: number | null;
  taxes_and_surcharges: number | null;
  taxes_currency: string | null;
  taxes_shown: boolean;
  source_url?: string;
  checked_at?: string;
}

export interface MilesRoute {
  origin: string;
  destination_city_zh: string;
  destination_airports: string[];
  airport_label_zh?: string | null;
  dropped?: boolean;
  drop_reason?: string | null;
  awards: Award[];
}

export interface AsiaMilesFile {
  checked_at: string;
  source_url?: string;
  source_tool?: string;
  routes: MilesRoute[];
}

export interface MilesCellView {
  milesLabel: string;
  taxLabel: string | null;
}

export interface MilesCabinView {
  label: string;
  oneWay: MilesCellView;
  roundTrip: MilesCellView;
}

export interface MilesRowView {
  label: string;
  /** Stable /miles#anchor. Only the first card for a city gets one. */
  anchorId: string | null;
  cabins: MilesCabinView[];
  surchargeNote: string | null;
  cashPriceLabel: string;
  cashDateLabel: string | null;
  valueLabel: string;
  cathayUrl: string;
  seatsUrl: string;
}

export interface MilesTeaser {
  href: string;
  text: string;
}

/** English fragment ids. Visible city names stay Cantonese. */
export const ROUTE_ANCHORS: Record<string, string> = {
  東京: 'tokyo',
  大阪: 'osaka',
  札幌: 'sapporo',
  福岡: 'fukuoka',
  首爾: 'seoul',
  台北: 'taipei',
  曼谷: 'bangkok',
  新加坡: 'singapore',
  吉隆坡: 'kuala-lumpur',
  馬尼拉: 'manila',
  峇里島: 'bali',
  倫敦: 'london',
  悉尼: 'sydney',
  洛杉磯: 'los-angeles',
  溫哥華: 'vancouver',
};

export function routeAnchorId(cityZh: string): string | null {
  return ROUTE_ANCHORS[cityZh] ?? null;
}

/** Departure date under a cash fare: 「12月8日出發」, with no year. */
export function formatDepartureLabel(month: number, day: number): string {
  return `${month}月${day}日出發`;
}

const CABINS: readonly Cabin[] = ['economy', 'business'];
const AWARD_TYPES: readonly AwardType[] = ['Standard', 'Choice'];
const DIRECTIONS: readonly Direction[] = ['one_way', 'return'];

export function parseAsiaMilesFile(value: unknown): AsiaMilesFile {
  if (!value || typeof value !== 'object') {
    throw new Error('asia-miles-awards.json is not an object');
  }
  const record = value as { checked_at?: unknown; routes?: unknown; source_url?: unknown; source_tool?: unknown };
  if (typeof record.checked_at !== 'string' || !Array.isArray(record.routes)) {
    throw new Error('asia-miles-awards.json is missing checked_at or routes');
  }
  return {
    checked_at: record.checked_at,
    source_url: typeof record.source_url === 'string' ? record.source_url : undefined,
    source_tool: typeof record.source_tool === 'string' ? record.source_tool : undefined,
    routes: record.routes.map(parseRoute),
  };
}

function parseRoute(value: unknown): MilesRoute {
  const route = (value ?? {}) as MilesRoute;
  return {
    origin: typeof route.origin === 'string' ? route.origin : '',
    destination_city_zh: typeof route.destination_city_zh === 'string' ? route.destination_city_zh : '',
    destination_airports: Array.isArray(route.destination_airports)
      ? route.destination_airports.filter((code): code is string => typeof code === 'string' && code.length > 0)
      : [],
    airport_label_zh: typeof route.airport_label_zh === 'string' ? route.airport_label_zh : null,
    dropped: route.dropped === true,
    drop_reason: typeof route.drop_reason === 'string' ? route.drop_reason : null,
    awards: Array.isArray(route.awards) ? route.awards.map(parseAward).filter((award): award is Award => award !== null) : [],
  };
}

function parseAward(value: unknown): Award | null {
  if (!value || typeof value !== 'object') return null;
  const award = value as Award;
  if (!CABINS.includes(award.cabin)) return null;
  if (!AWARD_TYPES.includes(award.award_type)) return null;
  if (!DIRECTIONS.includes(award.direction)) return null;
  return {
    cabin: award.cabin,
    award_type: award.award_type,
    direction: award.direction,
    miles: finiteOrNull(award.miles),
    taxes_and_surcharges: finiteOrNull(award.taxes_and_surcharges),
    taxes_currency: typeof award.taxes_currency === 'string' ? award.taxes_currency : null,
    taxes_shown: award.taxes_shown === true,
    source_url: typeof award.source_url === 'string' ? award.source_url : undefined,
    checked_at: typeof award.checked_at === 'string' ? award.checked_at : undefined,
  };
}

function finiteOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

export function formatCheckedAt(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return MISSING;
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'Asia/Hong_Kong',
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
  }).formatToParts(date);
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((item) => item.type === type)?.value;
  const year = part('year');
  const month = part('month');
  const day = part('day');
  if (!year || !month || !day) return MISSING;
  return `${year}年${month}月${day}日`;
}

export function checkedLine(checkedAt: string): string {
  return `里數資料於 ${formatCheckedAt(checkedAt)} 核對`;
}

export function formatMiles(miles: number | null): string {
  if (miles == null) return MISSING;
  return Math.round(miles).toLocaleString('en-HK');
}

export function formatHkd(amount: number): string {
  return `HK$${Math.round(amount).toLocaleString('en-HK')}`;
}

/**
 * (cash fare − award taxes, when the tax is a known HKD amount) ÷ return
 * economy Standard miles, in Hong Kong cents. Business is not priced here.
 */
export function centsPerMile(cashHkd: number | null, returnEconomy: Award | undefined): number | null {
  if (cashHkd == null || !(cashHkd > 0)) return null;
  if (!returnEconomy || returnEconomy.miles == null || !(returnEconomy.miles > 0)) return null;
  let net = cashHkd;
  if (returnEconomy.taxes_shown && returnEconomy.taxes_and_surcharges != null) {
    const currency = (returnEconomy.taxes_currency || 'HKD').toUpperCase();
    if (currency !== 'HKD') return null;
    net = cashHkd - returnEconomy.taxes_and_surcharges;
  }
  if (!(net > 0)) return null;
  return (net / returnEconomy.miles) * 100;
}

export function formatValuePerMile(cents: number | null): string {
  if (cents == null || !Number.isFinite(cents) || cents <= 0) return '每里約值 —';
  const rounded = Math.round(cents * 10) / 10;
  if (rounded <= 0) return '每里約值 —';
  const text = Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
  return `每里約值 ${text} 仙`;
}

/**
 * Cathay's redeem-flights form submits RED_AWARD_SEARCH on IBEFacade with
 * ORIGIN[n] / DESTINATION[n] / DEPARTUREDATE[n]. That is the prefilled
 * award search. A route with no airport falls back to the redeem page.
 */
export function cathayAwardSearchUrl(input: {
  destination: string;
  depart: CalendarDate;
  stayNights: number | null;
}): string {
  if (!/^[A-Z]{3}$/.test(input.destination)) return CATHAY_REDEEM_PAGE;
  const stay = input.stayNights && input.stayNights > 0 ? input.stayNights : DEFAULT_STAY_NIGHTS;
  const ret = addCalendarDays(input.depart, stay);
  const params = new URLSearchParams();
  params.set('ACTION', 'RED_AWARD_SEARCH');
  params.set('ENTRYPOINT', CATHAY_REDEEM_PAGE);
  params.set('ENTRYLANGUAGE', 'zh');
  params.set('ENTRYCOUNTRY', 'HK');
  params.set('RETURNURL', CATHAY_REDEEM_PAGE);
  params.set('ERRORURL', CATHAY_REDEEM_PAGE);
  params.set('CABINCLASS', 'Y');
  params.set('BRAND', 'CX');
  params.set('ADULT', '1');
  params.set('CHILD', '0');
  params.set('FLEXIBLEDATE', 'false');
  params.set('ORIGIN[1]', 'HKG');
  params.set('DESTINATION[1]', input.destination);
  params.set('DEPARTUREDATE[1]', compactDate(input.depart));
  params.set('ORIGIN[2]', input.destination);
  params.set('DESTINATION[2]', 'HKG');
  params.set('DEPARTUREDATE[2]', compactDate(ret));
  return `https://api.cathaypacific.com/redibe/IBEFacade?${params.toString()}`;
}

export function seatsAeroSearchUrl(destination: string, affiliateId = SEATS_AERO_AFFILIATE_ID): string {
  const url = new URL('https://seats.aero/search');
  url.searchParams.set('departure_airport', 'HKG');
  url.searchParams.set('arrival_airport', destination);
  const id = affiliateId.trim();
  if (id) url.searchParams.set('aid', id);
  return url.toString();
}

export function awardRouteForAirport(file: AsiaMilesFile, airport: string): MilesRoute | null {
  const code = airport.trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(code)) return null;
  return file.routes.find((route) =>
    route.origin === 'HKG'
    && route.dropped !== true
    && route.destination_airports.some((item) => item.toUpperCase() === code)
  ) ?? null;
}

/**
 * One line for an HKG route page covered by the award chart.
 * Value uses the same cash-fare window as /miles. Omit that clause when
 * there is no fare. Other departures and uncovered airports get nothing.
 */
export function milesRouteTeaser(input: {
  departure: string;
  airport: string;
  file: AsiaMilesFile;
  deals: readonly CashFareDeal[];
  now: Date;
}): MilesTeaser | null {
  if (input.departure.toUpperCase() !== 'HKG') return null;
  const route = awardRouteForAirport(input.file, input.airport);
  if (!route) return null;
  const anchor = routeAnchorId(route.destination_city_zh);
  if (!anchor) return null;
  const award = findAward(route.awards, 'economy', 'Standard', 'return');
  const milesLabel = formatMiles(award?.miles ?? null);
  const fare = pickCashFare(input.deals, route.destination_airports, hktCalendarDate(input.now));
  const cents = centsPerMile(fare?.priceHkd ?? null, award);
  const value = formatValuePerMile(cents);
  const base = `用里數換？${route.destination_city_zh}來回經濟艙 ${milesLabel} 里`;
  const text = value === '每里約值 —' ? `${base} →` : `${base} · ${value} →`;
  return { href: `/miles#${anchor}`, text };
}

export function buildMilesRows(
  file: AsiaMilesFile,
  deals: readonly CashFareDeal[],
  now: Date,
): MilesRowView[] {
  const today = hktCalendarDate(now);
  const active = file.routes.filter((route) => route.origin === 'HKG' && route.dropped !== true && route.destination_city_zh);
  const order: string[] = [];
  const groups = new Map<string, MilesRoute[]>();
  for (const route of active) {
    const city = route.destination_city_zh;
    if (!groups.has(city)) {
      groups.set(city, []);
      order.push(city);
    }
    groups.get(city)!.push(route);
  }

  const rows: MilesRowView[] = [];
  for (const city of order) {
    const group = groups.get(city);
    if (!group) continue;
    const signatures = new Set(group.map(awardSignature));
    const split = group.length > 1 && signatures.size > 1;
    const chunks = split ? group.map((route) => [route]) : [group];
    chunks.forEach((chunk, index) => {
      rows.push(toRow(city, chunk, split, deals, today, index === 0 ? routeAnchorId(city) : null));
    });
  }
  return rows;
}

function toRow(
  city: string,
  chunk: MilesRoute[],
  split: boolean,
  deals: readonly CashFareDeal[],
  today: CalendarDate,
  anchorId: string | null,
): MilesRowView {
  const awards = chunk[0]?.awards ?? [];
  const airports = chunk.flatMap((route) => route.destination_airports.map((code) => code.toUpperCase()));
  const fare = airports.length > 0 ? pickCashFare(deals, airports, today) : null;
  const linkAirport = fare?.airport ?? airports[0] ?? '';
  const showChoice = CABINS.some((cabin) => choiceHasData(awards, cabin));
  const cabins = cabinRows(awards, showChoice);
  const anyTax = cabins.some((cabin) => cabin.oneWay.taxLabel || cabin.roundTrip.taxLabel);
  const depart = fare
    ? { year: fare.year, month: fare.month, day: fare.day }
    : addCalendarDays(today, SEARCH_FALLBACK_DAYS);

  return {
    label: rowLabel(city, chunk, split),
    anchorId,
    cabins,
    surchargeNote: anyTax ? null : TAX_SURCHARGE_NOTE,
    cashPriceLabel: fare ? formatHkd(fare.priceHkd) : MISSING,
    cashDateLabel: fare ? formatDepartureLabel(fare.month, fare.day) : null,
    valueLabel: formatValuePerMile(centsPerMile(fare?.priceHkd ?? null, findAward(awards, 'economy', 'Standard', 'return'))),
    cathayUrl: cathayAwardSearchUrl({
      destination: linkAirport,
      depart,
      stayNights: fare?.stay ?? null,
    }),
    seatsUrl: linkAirport ? seatsAeroSearchUrl(linkAirport) : 'https://seats.aero/search',
  };
}

function rowLabel(city: string, chunk: MilesRoute[], split: boolean): string {
  if (!split) return city;
  const airportLabel = (chunk[0]?.airport_label_zh || '').trim();
  if (!airportLabel) return city;
  return `${city}・${airportLabel}`;
}

function cabinRows(awards: readonly Award[], showChoice: boolean): MilesCabinView[] {
  const rows: MilesCabinView[] = [
    cabinRow(awards, 'economy', 'Standard', showChoice ? '經濟艙・標準' : '經濟艙'),
    cabinRow(awards, 'business', 'Standard', showChoice ? '商務艙・標準' : '商務艙'),
  ];
  if (showChoice) {
    if (choiceHasData(awards, 'economy')) rows.push(cabinRow(awards, 'economy', 'Choice', '經濟艙 Choice'));
    if (choiceHasData(awards, 'business')) rows.push(cabinRow(awards, 'business', 'Choice', '商務艙 Choice'));
  }
  return rows;
}

function cabinRow(awards: readonly Award[], cabin: Cabin, awardType: AwardType, label: string): MilesCabinView {
  return {
    label,
    oneWay: cell(findAward(awards, cabin, awardType, 'one_way')),
    roundTrip: cell(findAward(awards, cabin, awardType, 'return')),
  };
}

function cell(award: Award | undefined): MilesCellView {
  return {
    milesLabel: formatMiles(award?.miles ?? null),
    taxLabel: taxAmount(award),
  };
}

function taxAmount(award: Award | undefined): string | null {
  if (!award || !award.taxes_shown || award.taxes_and_surcharges == null) return null;
  const currency = (award.taxes_currency || 'HKD').toUpperCase();
  const amount = Math.round(award.taxes_and_surcharges).toLocaleString('en-HK');
  if (currency === 'HKD') return `HK$${amount}`;
  return `${currency} ${amount}`;
}

function choiceHasData(awards: readonly Award[], cabin: Cabin): boolean {
  return DIRECTIONS.some((direction) => awardHasFigure(findAward(awards, cabin, 'Choice', direction)));
}

function awardHasFigure(award: Award | undefined): boolean {
  if (!award) return false;
  if (award.miles != null) return true;
  return award.taxes_shown && award.taxes_and_surcharges != null;
}

function findAward(
  awards: readonly Award[],
  cabin: Cabin,
  awardType: AwardType,
  direction: Direction,
): Award | undefined {
  return awards.find((award) => award.cabin === cabin && award.award_type === awardType && award.direction === direction);
}

function awardSignature(route: MilesRoute): string {
  const rows = [...route.awards]
    .map((award) => ({
      cabin: award.cabin,
      award_type: award.award_type,
      direction: award.direction,
      miles: award.miles,
      taxes_and_surcharges: award.taxes_and_surcharges,
      taxes_currency: award.taxes_currency,
      taxes_shown: award.taxes_shown,
    }))
    .sort((a, b) => `${a.cabin}|${a.award_type}|${a.direction}`.localeCompare(`${b.cabin}|${b.award_type}|${b.direction}`));
  return JSON.stringify(rows);
}

function compactDate(date: CalendarDate): string {
  const month = String(date.month).padStart(2, '0');
  const day = String(date.day).padStart(2, '0');
  return `${date.year}${month}${day}`;
}
