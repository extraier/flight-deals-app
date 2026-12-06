'use client';

import { useState, useMemo, useEffect } from 'react';
import Link from 'next/link';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { fixCityName } from '@/lib/cityNames';
import { homeSavingsText, leadAirlineLabel, leadFareDateLabel } from '@/lib/homeCards';
import { OPEN_JAW_HOME_TITLE } from '@/lib/openJaw';
// Static JSONs are kept as the build-time fallback only — the live data comes
// from /api/deals which fetches directly from the NAS via Tailscale Funnel.
// See src/app/api/deals/route.ts.
import staticHkg from '@/data/all_dates.json';
import staticSzx from '@/data/all_dates_szx.json';

type SortOption = 'price' | 'discount';
type FilterMode = 'region' | 'country';
type Departure = 'HKG' | 'SZX';

const regionColors: Record<string, string> = {
  '東亞': 'bg-sky-500/10 text-sky-600 border-sky-500/30',
  '東南亞': 'bg-amber-500/10 text-amber-600 border-amber-500/30',
  '中國': 'bg-red-500/10 text-red-600 border-red-500/30',
  '大洋洲': 'bg-cyan-500/10 text-cyan-600 border-cyan-500/30',
  '北美洲': 'bg-orange-500/10 text-orange-600 border-orange-500/30',
  '南美洲': 'bg-orange-500/10 text-orange-500 border-orange-500/30',
  '歐洲': 'bg-violet-500/10 text-violet-600 border-violet-500/30',
  '南亞': 'bg-yellow-500/10 text-yellow-600 border-yellow-500/30',
  '中東': 'bg-emerald-500/10 text-emerald-600 border-emerald-500/30',
  '非洲': 'bg-yellow-500/10 text-yellow-500 border-yellow-500/30',
  '香港': 'bg-pink-500/10 text-pink-600 border-pink-500/30',
  '其他': 'bg-slate-500/10 text-slate-600 border-slate-500/30',
};

const regions = ['全部', '東亞', '東南亞', '中國', '大洋洲', '北美洲', '歐洲', '南亞', '中東', '非洲', '南美洲'];

// Hermes 2026-07-01: airline name map for the main-page filter chips.
// Mirrors the same map in src/app/deals/page.tsx so labels stay
// consistent across both pages.
const AIRLINE_NAMES: Record<string, string> = {
  'UO': '香港快運', 'CX': '國泰', 'KA': '國泰港龍', 'HK': '港航', 'HKE': '港航',
  'BX': '釜山航空', 'KE': '大韓', 'OZ': '韓亞',
  'NH': '全日空', 'JL': '日航', 'MM': '樂桃', 'TR': '酷航',
  'AK': '亞航', 'D7': 'AirAsia X', 'VJ': '越捷',
  'AI': '印度航空', 'SL': '獅航', 'PR': '菲律賓航空', '5J': 'Cebu Pacific',
  'TG': '泰航', 'UA': '聯合航空', 'AC': '加拿大航空', 'AA': '美國航空',
  'DL': '達美', 'BR': '長榮', 'CI': '中華',
  'EK': '阿聯酋', 'EY': '阿提哈德', 'QR': '卡塔爾', 'TK': '土耳其航空',
  'BA': '英航', 'AF': '法航', 'KL': '荷航', 'LH': '漢莎', 'LX': '瑞航',
  'QF': '澳航', 'BI': '汶萊皇家', 'GK': '日航春秋',
  'SC': '山東航空', 'HU': '海航', 'CZ': '南航', 'MU': '東航', 'CA': '國航', 'FM': '上航',
  'AY': '芬航', 'KQ': '肯亞航空', 'SK': '北歐航空',
};

function airlineLabel(code: string): string {
  const name = AIRLINE_NAMES[code];
  return name ? `${name} (${code})` : code;
}

const DEPARTURE_LABELS: Record<Departure, { label: string; subtitle: string }> = {
  HKG: { label: '香港國際機場', subtitle: '香港國際機場 ✈️ 最低機票' },
  SZX: { label: '深圳寶安機場', subtitle: '深圳寶安機場 ✈️ 最低機票' },
};

interface Deal {
  route: string;
  destination: { name: string; code: string; region: string };
  price: number;
  currency?: string;
  badge?: { carryOn?: boolean; cheapDays?: number };
  typicalPrice: number;
  cheapestDates: Array<{
    day: number; month: number; year: number;
    price: number; stay?: number | null;
    history?: Record<string, { price: number; diff: number; pct: number }>;
    flight?: unknown;
  }>;
  totalDestinations: number;
  totalDates?: number;
}


interface FlightData {
  results?: Deal[];
  generated?: string;
  source?: string;
  departure?: string;
}

type ComparePeriod = 'now' | '1d' | '4d' | '7d';
const COMPARE_LABELS: Record<ComparePeriod, string> = {
  now: '今日',
  '1d': '1日前',
  '4d': '4日前',
  '7d': '7日前',
};

const CITY_TO_COUNTRY: Record<string, string> = {
  TPE: '台灣', KHH: '台灣', RMQ: '台灣',
  NRT: '日本', NGO: '日本', KIX: '日本', FUK: '日本', CTS: '日本', OKA: '日本',
  ICN: '韓國', PUS: '韓國',
  PVG: '中國', PEK: '中國', CAN: '中國', SZX: '中國', CTU: '中國', XIY: '中國',
  BKK: '泰國', MNL: '菲律賓', SIN: '新加坡', KUL: '馬來西亞', HAN: '越南', SGN: '越南',
  CGK: '印尼', DPS: '印尼', RGN: '緬甸', PEN: '馬來西亞',
  BOM: '印度', DEL: '印度', CMB: '斯里蘭卡',
  DOH: '卡塔爾', DXB: '阿聯酋', CAI: '埃及',
  LHR: '英國', CDG: '法國', AMS: '荷蘭', BCN: '西班牙', MAD: '西班牙',
  FCO: '意大利', FRA: '德國',
  LAX: '美國', SFO: '美國', ORD: '美國', SEA: '美國', JFK: '美國', YVR: '加拿大',
  SYD: '澳洲', MEL: '澳洲', AKL: '新西蘭',
};

function getCountry(deal: Deal): string {
  return CITY_TO_COUNTRY[deal.destination.code] || deal.destination.region;
}

// Hermes 2026-07-01: return ALL airline codes that operate any of this
// deal's cheapest dates. A single route can be flown by multiple carriers
// (e.g. HKG→NRT is JL + NH + TR + UO) and a route that has a UO flight
// even at a non-lead-in price should still surface under the UO filter.
function dealAirlines(deal: Deal): Set<string> {
  const codes = new Set<string>();
  const dates = deal.cheapestDates || [];
  for (const cd of dates) {
    const f = cd?.flight as { airline?: string } | undefined;
    const code = (f?.airline || '').replace(/^_/, '').toUpperCase();
    if (code) codes.add(code);
  }
  return codes;
}

export default function Home() {
  const [departure, setDeparture] = useState<Departure>('HKG');
  const [sortBy, setSortBy] = useState<SortOption>('price');
  const [filterMode, setFilterMode] = useState<FilterMode>('region');
  const [selectedRegion, setSelectedRegion] = useState<string>('全部');
  const [selectedCountry, setSelectedCountry] = useState<string>('全部');
  const [comparePeriod, setComparePeriod] = useState<ComparePeriod>('now');
  // Hermes 2026-07-01: airline filter (multi-airline, like deals page).
  // null = show all airlines. When set to an IATA code, only deals whose
  // cheapestDate.flight.airline matches are kept.
  const [airlineFilter, setAirlineFilter] = useState<string | null>(null);

  // Live data state — fetched from /api/deals which proxies to the NAS.
  // We seed with the static JSON so the first paint isn't empty; then refresh.
  // Hermes 2026-08-11: default dataSource to 'live' (optimistic) so users
  // don't see "🟡 顯示靜態備份資料 (NAS 連線中斷)" during the initial 1-2s
  // before the first fetch resolves. The "static" message should only
  // appear when a fetch HAS actually failed — not during the gap before
  // the first fetch even tries. Was: dataSource starts as 'static' so
  // every page load briefly showed the warning even though everything
  // was working fine.
  const [liveData, setLiveData] = useState<FlightData>(staticHkg as unknown as FlightData);
  const [dataAge, setDataAge] = useState<number>(0);
  const [dataSource, setDataSource] = useState<'live' | 'static' | 'loading'>('loading');
  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const res = await fetch(`/api/deals?dep=${departure}`, { cache: 'no-store' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const json: FlightData = await res.json();
        if (cancelled) return;
        setLiveData(json);
        const ageHeader = res.headers.get('x-data-age-ms');
        setDataAge(ageHeader ? Number(ageHeader) : 0);
        setDataSource(res.headers.get('x-data-source') === 'static-fallback' ? 'static' : 'live');
      } catch (err) {
        console.warn('Failed to fetch live deals, using static:', err);
        if (!cancelled) {
          setLiveData((departure === 'HKG' ? staticHkg : staticSzx) as unknown as FlightData);
          setDataSource('static');
        }
      }
    };
    load();
    // Hermes 2026-07-09: dropped 90s → 20s so drops appear on the home
    // page within ~30 s of the export cycle (was 5+ min). Combined with
    // the deals page's on-focus refresh, opening the app from a Telegram
    // notification now shows the matching alert immediately.
    //
    // Hermes 2026-10-23: poll only while the tab is actually visible.
    // A hidden tab cannot show the result, so polling it is pure waste
    // against the 1,000,000/month Hobby function-invocation allowance.
    let timer: ReturnType<typeof setInterval> | null = null;
    const startPolling = () => {
      if (timer === null) timer = setInterval(load, 20_000);
    };
    const stopPolling = () => {
      if (timer !== null) {
        clearInterval(timer);
        timer = null;
      }
    };
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        load();
        startPolling();
      } else {
        stopPolling();
      }
    };
    if (document.visibilityState === 'visible') startPolling();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      cancelled = true;
      stopPolling();
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [departure]);

  const allData = liveData;
  const deals = (allData.results || []) as Deal[];
  const szxLoading = departure === 'SZX' && deals.length === 0;

  const countries = useMemo(() => {
    const uniqueCountries = [...new Set(deals.map((d) => getCountry(d)))];
    return ['全部', ...uniqueCountries.sort()];
  }, [deals]);

  // Hermes 2026-07-01: airline options for the multi-airline filter.
  // Build from ALL cheapestDates' flight.airline, not just [0] — a route
  // can be operated by multiple airlines (e.g. NRT has JL/NH/TR/UO) and
  // the user expects the count to reflect any deal that airline flies.
  const airlineOptions = useMemo(() => {
    const counts = new Map<string, number>();
    for (const d of deals) {
      for (const code of dealAirlines(d)) {
        if (code === 'UNKNOWN') continue;
        counts.set(code, (counts.get(code) || 0) + 1);
      }
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [deals]);

  const filteredAndSortedDeals = useMemo(() => {
    let result = [...deals];
    if (filterMode === 'region') {
      if (selectedRegion !== '全部') {
        result = result.filter((d) => d.destination.region === selectedRegion);
      }
    } else {
      if (selectedCountry !== '全部') {
        result = result.filter((d) => getCountry(d) === selectedCountry);
      }
    }
    // Hermes 2026-07-01: airline filter — keep a deal if ANY of its
    // cheapestDates was operated by the selected airline. Previously we
    // only checked cheapestDates[0], which hid routes that the airline
    // flies but at a slightly higher price than the lead-in fare.
    if (airlineFilter) {
      result = result.filter((d) => dealAirlines(d).has(airlineFilter));
    }
    if (sortBy === 'price') {
      result.sort((a, b) => a.price - b.price);
    } else if (sortBy === 'discount') {
      result.sort((a, b) => {
        const discountA = a.typicalPrice > 0 ? ((a.typicalPrice - a.price) / a.typicalPrice) * 100 : 0;
        const discountB = b.typicalPrice > 0 ? ((b.typicalPrice - b.price) / b.typicalPrice) * 100 : 0;
        return discountB - discountA;
      });
    }
    return result;
  }, [deals, sortBy, filterMode, selectedRegion, selectedCountry, airlineFilter]);

  // Get comparison price for a deal (based on selected period)
  const getComparePrice = (deal: Deal): number | null => {
    if (comparePeriod === 'now') return null;
    // Use the cheapest date's history for the comparison period
    const cd = deal.cheapestDates[0];
    if (!cd?.history?.[comparePeriod]) return null;
    return cd.history[comparePeriod].price;
  };

  const getCompareDiff = (deal: Deal): { diff: number; pct: number } | null => {
    if (comparePeriod === 'now') return null;
    const cd = deal.cheapestDates[0];
    if (!cd?.history?.[comparePeriod]) return null;
    const old = cd.history[comparePeriod].price;
    const diff = deal.price - old;
    const pct = old > 0 ? Math.round((diff / old) * 100) : 0;
    return { diff, pct };
  };

  return (
    <div className="min-h-screen bg-background py-12">
      <div className="mx-auto max-w-5xl px-4">
        {/* Header */}
        <div className="mb-6 text-center">
          <h1 className="text-4xl font-bold tracking-tight text-foreground">CompareTiger</h1>
          <p className="mt-2 text-lg text-muted-foreground">{DEPARTURE_LABELS[departure].subtitle}</p>
          <p className="mt-1 text-xs text-muted-foreground/70">
            {dataSource === 'loading' ? (
              <>⏳ 載入中…</>
            ) : dataSource === 'live' ? (
              <>🟢 即時資料 · 更新於 {Math.max(1, Math.round(dataAge / 1000))} 秒前</>
            ) : (
              <>🟡 顯示靜態備份資料（NAS 連線中斷）</>
            )}
          </p>
        </div>

        {/* Departure Selector */}
        <div className="mb-3 flex justify-center">
          <div className="inline-flex w-full max-w-xs rounded-lg border border-border bg-card p-0.5 gap-0.5 sm:w-auto sm:max-w-none">
            <button
              onClick={() => setDeparture('HKG')}
              className={`flex-1 sm:flex-none px-3 py-1.5 rounded-md text-sm font-medium transition-all whitespace-nowrap ${
                departure === 'HKG'
                  ? 'bg-primary text-primary-foreground shadow-sm'
                  : 'text-muted-foreground hover:text-foreground hover:bg-muted'
              }`}
            >
              香港 (HKG)
            </button>
            <button
              onClick={() => setDeparture('SZX')}
              className={`flex-1 sm:flex-none px-3 py-1.5 rounded-md text-sm font-medium transition-all whitespace-nowrap ${
                departure === 'SZX'
                  ? 'bg-primary text-primary-foreground shadow-sm'
                  : 'text-muted-foreground hover:text-foreground hover:bg-muted'
              }`}
            >
              深圳 (SZX)
            </button>
          </div>
        </div>

        {/* Loading state for SZX */}
        {szxLoading ? (
          <div className="flex flex-col items-center justify-center py-20">
            <div className="text-4xl mb-4">🔄</div>
            <p className="text-lg text-muted-foreground">深圳航班資料載入中...</p>
            <p className="text-sm text-muted-foreground mt-1">預計 1-2 分鐘後可見數據</p>
          </div>
        ) : (
          <>
            {/* Stats */}
            <div className="mb-4 flex justify-center flex-wrap items-end gap-x-8 gap-y-4">
              <div className="text-center">
                <div className="text-2xl font-bold text-emerald-600">{deals.length}</div>
                <div className="text-xs text-muted-foreground">個目的地</div>
              </div>
              <div className="text-center">
                <div className="text-2xl font-bold text-emerald-600">
                  {deals.length > 0 ? `$${Math.min(...deals.map(d => d.price)).toLocaleString()}` : '—'}
                </div>
                <div className="text-xs text-muted-foreground">最低價</div>
              </div>
              {/* Hermes 2026-08-14 (screenshot 12): iOS-style segmented control.
                  The two CTAs (today's deals + couple mode picker) used to be
                  two side-by-side buttons, but the second one's "一起揀目的地"
                  text was 6 chars + emoji and was wrapping to 2 rows on the
                  50/50 flex-1 split. Wrapping them in a single rounded pill
                  with a vertical divider lets each segment claim more width
                  with horizontal padding, and the shared pill container
                  visually unifies them as "two ways to browse prices".

                  Both segments are still <Link> tags so they navigate; the
                  matching pattern is also used below for the region/country
                  filter (按地區 / 按國家). */}
              {/* Hermes 2026-10-17: third segment — Google Flights digest toggle.
                  - A link to /gflights (separate page), not a toggle
                  - Violet to distinguish from the orange/pink existing segments
                  - Count badge so the user sees there's fresh mail at a glance
                  - Default collapsed so the main grid stays clean; user
                    toggles by clicking the button */}
              {/* Hermes 2026-10-18: 3 separate pill buttons (not a single
                  segmented control). The user prefers distinct pills
                  so each CTA reads as its own action. flex-wrap lets
                  them sit on one row on wide viewports, and stack
                  cleanly on mobile. justify-center keeps the row
                  centered. */}
              <div className="flex flex-wrap items-center justify-center gap-2">
                <Link
                  href="/deals"
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-border bg-card px-3 sm:px-4 py-2 text-sm font-bold text-orange-600 dark:text-orange-400 transition-all hover:bg-orange-500/10 whitespace-nowrap shadow-sm"
                >
                  🔥 今日劈價
                </Link>
                <Link
                  href="/match"
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-border bg-card px-3 sm:px-4 py-2 text-sm font-bold text-pink-600 dark:text-pink-400 transition-all hover:bg-pink-500/10 whitespace-nowrap shadow-sm"
                >
                  🗺 一起揀目的地
                </Link>
                <Link
                  href="/gflights"
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-border bg-card px-3 sm:px-4 py-2 text-sm font-bold transition-all text-violet-600 dark:text-violet-400 hover:bg-violet-500/10 whitespace-nowrap shadow-sm"
                  title="Google Flights 推介（過去 24 小時）"
                >
                  ✉️ Google Flights
                </Link>
                <Link
                  href="/open-jaw"
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-border bg-card px-3 sm:px-4 py-2 text-sm font-bold transition-all text-teal-600 dark:text-teal-400 hover:bg-teal-500/10 whitespace-nowrap shadow-sm"
                  title={OPEN_JAW_HOME_TITLE}
                >
                  🎫 開口機票
                </Link>
                <Link
                  href="/miles"
                  className="inline-flex items-center justify-center gap-1.5 rounded-xl border border-border bg-card px-3 sm:px-4 py-2 text-sm font-bold transition-all text-sky-600 dark:text-sky-400 hover:bg-sky-500/10 whitespace-nowrap shadow-sm"
                >
                  ✈️ 里數換機票
                </Link>
              </div>
            </div>

            {/* Filters & Sort. One compact bar, then a single scrolling chip row. */}
            <div className="mb-3 space-y-1.5">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
                <div className="inline-flex rounded-md border border-border bg-card p-0.5 gap-0.5" role="group" aria-label="篩選方式">
                  <button
                    type="button"
                    onClick={() => { setFilterMode('region'); setSelectedRegion('全部'); }}
                    className={`px-2 py-1 rounded text-xs font-medium transition-all ${
                      filterMode === 'region' ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:text-foreground hover:bg-muted'
                    }`}
                  >
                    按地區
                  </button>
                  <button
                    type="button"
                    onClick={() => { setFilterMode('country'); setSelectedCountry('全部'); }}
                    className={`px-2 py-1 rounded text-xs font-medium transition-all ${
                      filterMode === 'country' ? 'bg-primary text-primary-foreground' : 'text-muted-foreground hover:text-foreground hover:bg-muted'
                    }`}
                  >
                    按國家
                  </button>
                </div>

                <div className="flex items-center gap-1">
                  <span className="text-xs text-muted-foreground">比較</span>
                  <div className="inline-flex rounded-md border border-border bg-card p-0.5 gap-0.5" role="group" aria-label="比較">
                    {(Object.keys(COMPARE_LABELS) as ComparePeriod[]).map((p) => {
                      const hasData = deals.some(d => p === 'now' || d.cheapestDates[0]?.history?.[p]);
                      return (
                        <button
                          key={p}
                          type="button"
                          onClick={() => setComparePeriod(p)}
                          disabled={!hasData && p !== 'now'}
                          className={`px-1.5 py-1 rounded text-xs font-medium transition-all ${
                            comparePeriod === p
                              ? 'bg-sky-600 text-white'
                              : hasData
                                ? 'text-muted-foreground hover:text-foreground hover:bg-muted'
                                : 'text-muted-foreground/40 cursor-not-allowed'
                          }`}
                        >
                          {COMPARE_LABELS[p]}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="flex items-center gap-1">
                  <span className="text-xs text-muted-foreground">排序</span>
                  <div className="inline-flex rounded-md border border-border bg-card p-0.5 gap-0.5" role="group" aria-label="排序">
                    <button
                      type="button"
                      onClick={() => setSortBy('price')}
                      className={`px-1.5 py-1 rounded text-xs font-medium transition-all ${
                        sortBy === 'price' ? 'bg-sky-600 text-white' : 'text-muted-foreground hover:text-foreground hover:bg-muted'
                      }`}
                    >
                      最低價
                    </button>
                    <button
                      type="button"
                      onClick={() => setSortBy('discount')}
                      className={`px-1.5 py-1 rounded text-xs font-medium transition-all ${
                        sortBy === 'discount' ? 'bg-sky-600 text-white' : 'text-muted-foreground hover:text-foreground hover:bg-muted'
                      }`}
                    >
                      最抵
                    </button>
                  </div>
                </div>
              </div>

              {filterMode === 'region' && (
                <div className="-mx-4 overflow-x-auto px-4 sm:mx-0 sm:px-0 [scrollbar-width:thin]">
                  <div className="flex w-max gap-1 sm:w-auto sm:flex-wrap">
                    {regions.map((region) => (
                      <button
                        key={region}
                        type="button"
                        onClick={() => setSelectedRegion(region)}
                        className={`shrink-0 rounded-md border px-2 py-1 text-xs font-medium transition-all ${
                          selectedRegion === region
                            ? 'border-transparent bg-primary text-primary-foreground'
                            : 'border-border bg-card text-muted-foreground hover:text-foreground'
                        }`}
                      >
                        {region}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {filterMode === 'country' && (
                <select
                  value={selectedCountry}
                  onChange={(e) => setSelectedCountry(e.target.value)}
                  className="h-8 w-full max-w-xs rounded-md border border-input bg-background px-2 text-xs"
                  aria-label="國家"
                >
                  {countries.map((country) => (
                    <option key={country} value={country}>{country}</option>
                  ))}
                </select>
              )}

              {/* Hermes 2026-07-01: multi-airline filter as a dropdown. Replaces
                  the previous chip-row layout which got unwieldy with 20+
                  airlines. Native <select> for accessibility + zero deps. */}
              {airlineOptions.length > 0 && (
                <div className="flex items-center gap-2">
                  <label
                    htmlFor="airline-filter"
                    className="text-sm text-muted-foreground shrink-0"
                  >
                    ✈️ 航空公司:
                  </label>
                  <select
                    id="airline-filter"
                    value={airlineFilter ?? '__all__'}
                    onChange={(e) =>
                      setAirlineFilter(
                        e.target.value === '__all__' ? null : e.target.value,
                      )
                    }
                    className="h-8 max-w-xs flex-1 rounded-md border border-input bg-background px-2 text-xs shadow-sm focus:outline-none focus:ring-2 focus:ring-sky-500/40"
                  >
                    <option value="__all__">全部 ({deals.length})</option>
                    {airlineOptions.map(([code, count]) => (
                      <option key={code} value={code}>
                        {airlineLabel(code)} ({code}) · {count}
                      </option>
                    ))}
                  </select>
                </div>
              )}
            </div>

            {/* Results count */}
            <p className="mb-2 text-sm text-muted-foreground">
              顯示 {filteredAndSortedDeals.length} 個目的地
            </p>

            {/* Destinations Grid */}
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {filteredAndSortedDeals.map((dest) => {
                const diff = getCompareDiff(dest);
                const leadDate = dest.cheapestDates?.[0];
                const dateLabel = leadFareDateLabel(leadDate);
                const airlineName = leadAirlineLabel(leadDate, AIRLINE_NAMES);
                const cityName = fixCityName(dest.destination.name);
                const savings = homeSavingsText(
                  dest.price,
                  dest.typicalPrice,
                  comparePeriod,
                  comparePeriod === 'now' ? null : leadDate?.history?.[comparePeriod]?.price,
                );
                return (
                  <Link
                    key={dest.route}
                    href={`/route/${dest.destination.code}?dep=${departure}`}
                    className="group block h-full rounded-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-sky-500"
                  >
                    <span className="sr-only">查看詳情</span>
                    <Card className="h-full transition-all duration-200 group-hover:border-sky-500/50 group-hover:shadow-lg group-hover:shadow-sky-500/10">
                      <CardHeader className="pb-2">
                        <div className="flex items-start justify-between">
                          <div className="min-w-0">
                            <CardTitle className="text-xl">{cityName}</CardTitle>
                            {(dateLabel || airlineName) && (
                              <p className="text-sm text-muted-foreground">
                                {dateLabel}
                                {dateLabel && airlineName ? ' · ' : ''}
                                {airlineName}
                              </p>
                            )}
                          </div>
                          <div className="text-right">
                            <div className="text-xl font-bold text-emerald-600">${dest.price.toLocaleString()}</div>
                            {diff !== null && (
                              <div className={`text-xs font-medium ${
                                diff.diff < 0 ? 'text-emerald-600' : diff.diff > 0 ? 'text-red-500' : 'text-muted-foreground'
                              }`}>
                                {diff.diff < 0 ? '↓' : '↑'}{Math.abs(diff.diff).toLocaleString()} ({diff.diff < 0 ? '-' : '+'}{Math.abs(diff.pct)}%)
                              </div>
                            )}
                            <div className="text-xs text-muted-foreground">起</div>
                          </div>
                        </div>
                      </CardHeader>
                      <CardContent>
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2 flex-wrap">
                            <Badge
                              variant="outline"
                              className={`${regionColors[dest.destination.region] || 'bg-slate-500/10 text-slate-600 border-slate-500/30'}`}
                            >
                              {dest.destination.region}
                            </Badge>
                            {savings && (
                              <Badge variant="destructive" className="text-xs">
                                {savings}
                              </Badge>
                            )}
                          </div>
                        </div>
                      </CardContent>
                    </Card>
                  </Link>
                );
              })}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
