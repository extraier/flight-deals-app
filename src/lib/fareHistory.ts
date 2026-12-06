/**
 * Shape a real historical_prices series for the 30/90-day chart.
 * Missing days stay null. Nothing here invents a price.
 */

import { addDays } from './priceCalendar';

export interface FareHistoryPoint {
  date: string;
  price: number;
}

export interface HistorySummary {
  high: number;
  low: number;
  avg: number;
  tone: 'expensive' | 'cheap' | 'fair';
  status: '偏貴' | '偏平' | '近均價';
  sentence: string;
  gaps: number;
  window: number;
}

export function buildHistorySeries(
  points: FareHistoryPoint[],
  today: string,
  days: number,
  currentPrice: number,
): Array<number | null> {
  const byDate = new Map<string, number>();
  for (const point of points) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(point.date) || point.date >= today) continue;
    if (!Number.isFinite(point.price) || point.price <= 0) continue;
    byDate.set(point.date, point.price);
  }
  const series: Array<number | null> = [];
  for (let ago = days - 1; ago >= 1; ago -= 1) {
    series.push(byDate.get(addDays(today, -ago)) ?? null);
  }
  series.push(Number.isFinite(currentPrice) && currentPrice > 0 ? currentPrice : null);
  return series;
}

export function summarizeSeries(
  series: Array<number | null>,
  current: number,
): HistorySummary | null {
  const nums = series.filter((value): value is number => value != null && Number.isFinite(value) && value > 0);
  if (nums.length < 2 || !Number.isFinite(current) || current <= 0) return null;
  const high = Math.max(...nums);
  const low = Math.min(...nums);
  const avg = nums.reduce((sum, value) => sum + value, 0) / nums.length;
  const diff = current - avg;
  const pct = avg > 0 ? (diff / avg) * 100 : 0;
  const vsLow = current - low;
  const window = series.length > 40 ? 90 : 30;
  const money = (value: number) => Math.round(Math.abs(value)).toLocaleString('en-HK');
  let tone: HistorySummary['tone'];
  let status: HistorySummary['status'];
  let sentence: string;
  if (pct >= 5) {
    tone = 'expensive';
    status = '偏貴';
    sentence = `而家比近 ${window} 日均價貴 HK$${money(diff)}（${Math.abs(pct).toFixed(1)}%），比最低價高 HK$${money(vsLow)}。`;
  } else if (pct <= -5) {
    tone = 'cheap';
    status = '偏平';
    sentence = `而家比近 ${window} 日均價平 HK$${money(diff)}（${Math.abs(pct).toFixed(1)}%），比最低價高 HK$${money(vsLow)}。`;
  } else {
    tone = 'fair';
    status = '近均價';
    const side = diff >= 0 ? '貴少少' : '平少少';
    sentence = `而家同近 ${window} 日均價差不多，只${side} HK$${money(diff)}（${Math.abs(pct).toFixed(1)}%），比最低價高 HK$${money(vsLow)}。`;
  }
  return {
    high,
    low,
    avg,
    tone,
    status,
    sentence,
    gaps: series.filter((value) => value == null).length,
    window,
  };
}
