'use client';

import { useEffect, useState } from 'react';
import Link from 'next/link';
import { ArrowLeft, Clock, ExternalLink } from 'lucide-react';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import {
  EXTREME_SAVING_PCT,
  MIN_SAVING_HKD,
  formatSavingPct,
  visibleOpenJawCards,
  type OpenJawCard,
} from '@/lib/openJaw';

interface OpenJawResponse {
  date: string | null;
  searchedAt: string | null;
  deals: OpenJawCard[];
}

function hkd(amount: number): string {
  return `HK$${Math.round(amount).toLocaleString('en-HK')}`;
}

function formatReportDate(date: string | null, searchedAt: string | null): string {
  if (date && /^\d{4}-\d{2}-\d{2}$/.test(date)) {
    const [year, month, day] = date.split('-').map(Number);
    return `${year}年${month}月${day}日`;
  }
  if (!searchedAt) return '';
  const parsed = new Date(searchedAt);
  if (Number.isNaN(parsed.getTime())) return '';
  return parsed.toLocaleString('zh-HK', {
    timeZone: 'Asia/Hong_Kong',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
}

export default function OpenJawPage() {
  const [deals, setDeals] = useState<OpenJawCard[]>([]);
  const [reportDate, setReportDate] = useState<string | null>(null);
  const [searchedAt, setSearchedAt] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);

  async function load() {
    setFetchError(null);
    try {
      const res = await fetch('/api/open-jaw', { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const json = (await res.json()) as OpenJawResponse;
      setDeals(Array.isArray(json.deals) ? json.deals : []);
      setReportDate(json.date ?? null);
      setSearchedAt(json.searchedAt ?? null);
    } catch (err) {
      setFetchError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    Promise.resolve().then(() => {
      load();
    });
  }, []);

  const cards = visibleOpenJawCards(deals);
  const updated = formatReportDate(reportDate, searchedAt);

  return (
    <div className="min-h-screen bg-background py-8">
      <div className="mx-auto max-w-5xl px-4">
        <div className="mb-3">
          <Link
            href="/"
            className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground transition-colors"
          >
            <ArrowLeft className="h-4 w-4" />
            返回主頁
          </Link>
        </div>

        <div className="mb-6 text-center">
          <h1 className="text-3xl font-bold tracking-tight text-foreground">🎫 開口機票</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            先飛去另一個城市，再由嗰度買長途來回機票 · 連來回定位機票計，只顯示比香港出發平 {EXTREME_SAVING_PCT}% 及 {hkd(MIN_SAVING_HKD)} 或以上嘅組合
          </p>
          {updated && (
            <p className="mt-1 text-xs text-muted-foreground/80 inline-flex items-center gap-1">
              <Clock className="h-3 w-3" />
              最新報告：{updated}
            </p>
          )}
        </div>

        {loading && cards.length === 0 ? (
          <Card className="border-dashed">
            <CardContent className="py-16 text-center">
              <div className="text-4xl mb-3" aria-hidden>⏳</div>
              <p className="text-lg font-medium text-foreground">載入中…</p>
            </CardContent>
          </Card>
        ) : fetchError && cards.length === 0 ? (
          <Card className="border-dashed">
            <CardContent className="py-16 text-center">
              <div className="text-4xl mb-3" aria-hidden>⚠️</div>
              <p className="text-lg font-medium text-foreground">暫時讀唔到開口機票</p>
              <p className="text-sm text-muted-foreground mt-2">請稍後再試。</p>
            </CardContent>
          </Card>
        ) : cards.length === 0 ? (
          <Card className="border-dashed">
            <CardContent className="py-16 text-center">
              <div className="text-4xl mb-3" aria-hidden>🎫</div>
              <p className="text-lg font-medium text-foreground">暫時未有夠平嘅開口機票</p>
              <p className="text-sm text-muted-foreground mt-2 max-w-md mx-auto">
                每日會輪流搜尋唔同出發城市同目的地。連來回定位機票計，要比香港出發平 {EXTREME_SAVING_PCT}% 及 {hkd(MIN_SAVING_HKD)} 或以上先會顯示喺度。
              </p>
            </CardContent>
          </Card>
        ) : (
          <div className="space-y-3">
            {cards.map((card) => (
              <article key={card.id}>
                <Card className="border-border">
                  <CardContent className="p-4">
                    <div className="flex items-start gap-4">
                      <div className="shrink-0 text-2xl select-none pt-1" aria-hidden>🎫</div>
                      <div className="flex-1 min-w-0">
                        <div className="flex items-start justify-between gap-3 flex-wrap">
                          <div className="min-w-0">
                            <h2 className="text-lg font-bold text-foreground">{card.title}</h2>
                            {card.dateLabel && (
                              <p className="text-sm text-foreground mt-1">
                                {card.dateLabel}
                                {card.airline && (
                                  <span className="text-muted-foreground"> · {card.airline}</span>
                                )}
                              </p>
                            )}
                            {card.outboundSummary || card.returnSummary ? (
                              <ul className="mt-2 space-y-0.5 text-xs text-muted-foreground">
                                {card.outboundSummary && <li>去程定位：{card.outboundSummary}</li>}
                                {card.longhaulPrice != null && (
                                  <li>長途來回：{hkd(card.longhaulPrice)}</li>
                                )}
                                {card.returnSummary && <li>回程定位：{card.returnSummary}</li>}
                              </ul>
                            ) : card.positioningSummary ? (
                              <p className="text-xs text-muted-foreground mt-1">
                                {card.positioningSummary}
                              </p>
                            ) : null}
                          </div>
                          <div className="text-right shrink-0">
                            <div className="flex items-baseline gap-2 justify-end flex-wrap">
                              <span className="text-xs text-muted-foreground line-through">
                                {hkd(card.directPrice)}
                              </span>
                              <span className="text-xs text-muted-foreground">香港出發</span>
                              <span className="text-2xl font-bold text-emerald-600">
                                {hkd(card.packagePrice)}
                              </span>
                            </div>
                            <div className="mt-1 flex justify-end">
                              <Badge className="bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 font-bold">
                                平 {formatSavingPct(card.savingPct)}%
                              </Badge>
                            </div>
                            <p className="text-[10px] text-muted-foreground mt-1">
                              三張機票合共 · 慳 {hkd(card.savingHkd)}
                            </p>
                          </div>
                        </div>
                        {(card.itaUrl || card.googleFlightsUrl) && (
                          <div className="mt-3 flex flex-wrap gap-2">
                            {card.itaUrl && (
                              <a
                                href={card.itaUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex items-center gap-1 rounded-md border border-border px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors"
                              >
                                喺 ITA Matrix 查長途價
                                <ExternalLink className="h-3 w-3" aria-hidden />
                              </a>
                            )}
                            {card.googleFlightsUrl && (
                              <a
                                href={card.googleFlightsUrl}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex items-center gap-1 rounded-md border border-border px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted transition-colors"
                              >
                                喺 Google Flights 查價
                                <ExternalLink className="h-3 w-3" aria-hidden />
                              </a>
                            )}
                          </div>
                        )}
                        <p className="mt-2 pt-2 border-t border-border/50 text-[11px] text-muted-foreground">
                          要分開買三張機票（去程定位、長途來回、回程定位），航班延誤唔會互相保障，請預留轉機時間。價錢係搜尋當日價格，訂票前請再查。
                        </p>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              </article>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
