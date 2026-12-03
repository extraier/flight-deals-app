'use client';

import { useEffect, useState } from 'react';
import { buildHistorySeries, summarizeSeries, type FareHistoryPoint, type HistorySummary } from '@/lib/fareHistory';
import { hktToday } from '@/lib/priceCalendar';
import { ORIGIN_AIRPORTS, type OriginCode } from '@/lib/destinationStyle';

type Load =
  | { status: 'loading' }
  | { status: 'ready'; points: FareHistoryPoint[]; reason: 'no-pool' | 'no-rows' | null };

export function FareHistoryChart({
  departure,
  dest,
  cityZh,
  depDate,
  retDate,
  price,
  nights,
}: {
  departure: OriginCode;
  dest: string;
  cityZh: string;
  depDate: string;
  retDate: string | null;
  price: number;
  nights: number;
}) {
  const [range, setRange] = useState<30 | 90>(30);
  const requestKey = `${departure}|${dest}|${depDate}|${retDate ?? ''}`;
  const [load, setLoad] = useState<Load & { key: string }>({ status: 'loading', key: requestKey });
  if (load.key !== requestKey) {
    setLoad({ status: 'loading', key: requestKey });
  }

  useEffect(() => {
    const ac = new AbortController();
    const params = new URLSearchParams({
      dep: departure,
      dest,
      date: depDate,
    });
    if (retDate) params.set('ret', retDate);
    fetch(`/api/fare-history?${params}`, { cache: 'no-store', signal: ac.signal })
      .then(async (res) => {
        if (!res.ok) throw new Error(String(res.status));
        return res.json() as Promise<{ points?: FareHistoryPoint[]; reason?: Load extends { status: 'ready' } ? Load['reason'] : never }>;
      })
      .then((body) => {
        const points = Array.isArray(body.points) ? body.points.filter(isPoint) : [];
        const reason = body.reason === 'no-pool' || body.reason === 'no-rows' ? body.reason : (points.length ? null : 'no-rows');
        setLoad({ status: 'ready', key: requestKey, points, reason });
      })
      .catch((error: unknown) => {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        setLoad({ status: 'ready', key: requestKey, points: [], reason: 'no-pool' });
      });
    return () => ac.abort();
  }, [departure, dest, depDate, retDate, requestKey]);

  const origin = ORIGIN_AIRPORTS[departure];
  const today = hktToday();
  const series = load.status === 'ready'
    ? buildHistorySeries(load.points, today, range, price)
    : null;
  const summary = series ? summarizeSeries(series, price) : null;
  const retLabel = retDate ? `–${formatLong(retDate)}` : '';

  return (
    <div className="mt-5 border-t border-border pt-5">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h3 className="mt-1 text-base font-bold text-card-foreground">呢段行程嘅票價走勢</h3>
          <p className="mt-0.5 text-xs text-muted-foreground">
            {origin.zh} → {cityZh} · {formatLong(depDate)}{retLabel} · {nights}日來回
          </p>
        </div>
        <div className="inline-flex rounded-full border border-border bg-card p-[3px]" role="group" aria-label="走勢區間">
          {([30, 90] as const).map((days) => (
            <button
              key={days}
              type="button"
              aria-pressed={range === days}
              onClick={() => setRange(days)}
              className={`rounded-full px-3.5 py-1 text-[13px] font-semibold ${
                range === days
                  ? 'bg-sky-600 text-white dark:bg-primary dark:text-primary-foreground'
                  : 'text-muted-foreground'
              }`}
            >
              {days} 天
            </button>
          ))}
        </div>
      </div>

      {load.status === 'loading' && (
        <p className="mt-4 text-sm text-muted-foreground">載入掃描紀錄…</p>
      )}
      {load.status === 'ready' && !summary && (
        <p className="mt-4 text-sm text-muted-foreground">
          {load.reason === 'no-pool'
            ? '未接到歷史價資料庫，所以唔顯示走勢。'
            : '呢段行程未有足夠掃描紀錄，所以唔顯示走勢。'}
        </p>
      )}
      {summary && series && (
        <ChartBody
          series={series}
          summary={summary}
          price={price}
          range={range}
          departure={departure}
        />
      )}
    </div>
  );
}

function ChartBody({
  series,
  summary,
  price,
  range,
  departure,
}: {
  series: Array<number | null>;
  summary: HistorySummary;
  price: number;
  range: 30 | 90;
  departure: OriginCode;
}) {
  const tone = summary.tone === 'expensive'
    ? 'text-rose-700 dark:text-rose-400'
    : summary.tone === 'cheap'
      ? 'text-emerald-700 dark:text-emerald-400'
      : 'text-muted-foreground';
  const tip = summary.tone === 'expensive'
    ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/40 dark:text-rose-300'
    : summary.tone === 'cheap'
      ? 'bg-emerald-50 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300'
      : 'bg-muted text-foreground';
  return (
    <>
      <div className="mt-3 flex flex-wrap items-baseline gap-x-3 gap-y-2">
        <span className="text-[0.8rem] font-semibold text-muted-foreground">HK$</span>
        <span className="text-[2rem] font-bold leading-none tracking-tight text-card-foreground">
          {fmt(price)}
        </span>
        <span className={`text-[13px] font-semibold ${tone}`}>{summary.status}</span>
      </div>
      <ChartSvg series={series} summary={summary} current={price} range={range} />
      {summary.gaps > 0 && (
        <p className="mt-1 text-[11px] text-muted-foreground">
          圖上嘅斷位代表未有掃描紀錄。{departure === 'SZX' ? '深圳出發有機會更疏。' : ''}
        </p>
      )}
      <div className={`mt-3 rounded-lg px-3 py-2.5 text-sm font-medium leading-relaxed ${tip}`}>
        {summary.sentence}
      </div>
      <p className="mt-2 text-xs text-muted-foreground">
        區間 HK${fmt(summary.low)} – HK${fmt(summary.high)} · 均價 HK${fmt(summary.avg)}
      </p>
    </>
  );
}

function ChartSvg({
  series,
  summary,
  current,
  range,
}: {
  series: Array<number | null>;
  summary: HistorySummary;
  current: number;
  range: number;
}) {
  const width = 720;
  const height = 280;
  const padL = 48;
  const padR = 64;
  const padT = 22;
  const padB = 28;
  const innerW = width - padL - padR;
  const innerH = height - padT - padB;
  const padY = Math.max((summary.high - summary.low) * 0.12, 40);
  const yMin = summary.low - padY;
  const yMax = summary.high + padY || summary.low + 1;
  const xOf = (index: number) => padL + (series.length === 1 ? innerW : (innerW * index) / (series.length - 1));
  const yOf = (value: number) => padT + innerH * (1 - (value - yMin) / (yMax - yMin));
  const segs: Array<Array<[number, number]>> = [];
  let cur: Array<[number, number]> = [];
  series.forEach((value, index) => {
    if (typeof value !== 'number') {
      if (cur.length) segs.push(cur);
      cur = [];
      return;
    }
    cur.push([xOf(index), yOf(value)]);
  });
  if (cur.length) segs.push(cur);
  const path = segs.map((seg) => seg.map((point, index) => `${index === 0 ? 'M' : 'L'}${point[0].toFixed(1)},${point[1].toFixed(1)}`).join(' ')).join(' ');
  const base = padT + innerH;
  const areas = segs.map((seg) => {
    if (seg.length < 2) return '';
    return `M${seg[0][0].toFixed(1)},${base} ${seg.map((point) => `L${point[0].toFixed(1)},${point[1].toFixed(1)}`).join(' ')} L${seg[seg.length - 1][0].toFixed(1)},${base} Z`;
  }).join(' ');
  let lastIdx = 0;
  series.forEach((value, index) => {
    if (typeof value === 'number') lastIdx = index;
  });
  const lastX = xOf(lastIdx);
  const lastY = yOf(current);
  const refs = [
    { label: '最高', value: summary.high },
    { label: '均價', value: summary.avg },
    { label: '最低', value: summary.low },
  ];
  const clash = refs.some((ref) => Math.abs(yOf(ref.value) - lastY) < 12);
  const tagY = clash ? lastY - 14 : lastY;

  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      className="mt-2 block h-auto w-full overflow-visible text-sky-700 dark:text-[#c5d4ea]"
      role="img"
      aria-label="票價走勢圖"
    >
      {refs.map((ref) => {
        const y = yOf(ref.value);
        return (
          <g key={ref.label}>
            <line
              x1={padL}
              x2={width - padR}
              y1={y}
              y2={y}
              className="stroke-foreground/15"
              strokeWidth="1"
              strokeDasharray="3 3"
            />
            <text x={padL - 8} y={y} textAnchor="end" dominantBaseline="middle" className="fill-muted-foreground text-[10px]">
              {ref.label}
            </text>
            <text x={width - padR + 8} y={y} dominantBaseline="middle" className="fill-muted-foreground text-[11px] font-semibold">
              {fmt(ref.value)}
            </text>
          </g>
        );
      })}
      <path d={areas} className="fill-sky-600/10 dark:fill-[#659dfb]/15" />
      <path d={path} fill="none" className="stroke-sky-700 dark:stroke-[#c5d4ea]" strokeWidth="2.25" strokeLinejoin="round" strokeLinecap="round" />
      <circle cx={lastX} cy={lastY} r="3.6" className="fill-sky-700 stroke-card dark:fill-[#c5d4ea]" strokeWidth="1.5" />
      <text x={lastX - 8} y={tagY} textAnchor="end" dominantBaseline="middle" className="fill-card-foreground text-[11px] font-bold">
        {fmt(current)}
      </text>
      <text x={padL} y={height - 8} className="fill-muted-foreground text-[10px]">{range}日前</text>
      <text x={width - padR} y={height - 8} textAnchor="end" className="fill-muted-foreground text-[10px]">今天</text>
    </svg>
  );
}

function isPoint(value: unknown): value is FareHistoryPoint {
  if (!value || typeof value !== 'object') return false;
  const point = value as FareHistoryPoint;
  return typeof point.date === 'string' && typeof point.price === 'number' && point.price > 0;
}

function formatLong(iso: string): string {
  const [year, month, day] = iso.split('-').map(Number);
  return `${year}年${month}月${day}日`;
}

function fmt(value: number): string {
  return Math.round(value).toLocaleString('en-HK');
}
