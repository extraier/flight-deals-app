import type { Metadata } from 'next';
import Link from 'next/link';
import { connection } from 'next/server';
import { ArrowLeft, ExternalLink } from 'lucide-react';
import { Card, CardContent } from '@/components/ui/card';
import awardsJson from '@/data/asia-miles-awards.json';
import {
  CATHAY_LINK_LABEL,
  MILES_ADJUSTMENT_NOTE,
  MILES_DISCLAIMER,
  MILES_INTRO,
  MISSING,
  SEATS_LINK_LABEL,
  buildMilesRows,
  checkedLine,
  parseAsiaMilesFile,
} from '@/lib/asiaMiles';
import { loadHkgDealResults } from '@/lib/hkgCashFares';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

export const metadata: Metadata = {
  title: '里數換機票 - CompareTiger',
  description: MILES_INTRO,
};

export default async function MilesPage() {
  // Cash fares depend on today's date and the scanner file, so this render
  // waits for the request. The award chart itself is the bundled JSON.
  await connection();
  const file = parseAsiaMilesFile(awardsJson);
  const deals = await loadHkgDealResults();
  const rows = buildMilesRows(file, deals, new Date());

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
          <h1 className="text-3xl font-bold tracking-tight text-foreground">里數換機票</h1>
          <p className="mt-1 text-sm text-muted-foreground">{MILES_INTRO}</p>
          <p className="mt-1 text-xs text-muted-foreground/80">{checkedLine(file.checked_at)}</p>
          <p className="mt-1 text-xs text-muted-foreground/80">{MILES_ADJUSTMENT_NOTE}</p>
        </div>

        <div className="space-y-3">
          {rows.map((row, index) => (
            <article id={row.anchorId ?? undefined} key={`${row.label}-${index}`}>
              <Card className="border-border">
                <CardContent className="p-4">
                  <h2 className="text-xl font-bold text-foreground">{row.label}</h2>
                  <table className="mt-3 w-full text-sm">
                    <caption className="sr-only">{row.label}里數</caption>
                    <thead>
                      <tr className="text-xs text-muted-foreground">
                        <th scope="col" className="py-1 text-left font-medium">艙等</th>
                        <th scope="col" className="py-1 text-right font-medium">單程</th>
                        <th scope="col" className="py-1 text-right font-medium">來回</th>
                      </tr>
                    </thead>
                    <tbody>
                      {row.cabins.map((cabin) => (
                        <tr key={cabin.label} className="border-t border-border/60">
                          <th scope="row" className="py-2 pr-2 text-left font-medium text-foreground">
                            {cabin.label}
                          </th>
                          <td className="py-2 text-right align-top tabular-nums">
                            <div className="font-semibold text-foreground">{cabin.oneWay.milesLabel}</div>
                            {cabin.oneWay.taxLabel && (
                              <div className="text-[11px] text-muted-foreground">{cabin.oneWay.taxLabel}</div>
                            )}
                          </td>
                          <td className="py-2 text-right align-top tabular-nums">
                            <div className="font-semibold text-foreground">{cabin.roundTrip.milesLabel}</div>
                            {cabin.roundTrip.taxLabel && (
                              <div className="text-[11px] text-muted-foreground">{cabin.roundTrip.taxLabel}</div>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {row.surchargeNote && (
                    <p className="mt-2 text-xs text-muted-foreground">{row.surchargeNote}</p>
                  )}

                  <div className="mt-3 flex items-end justify-between gap-3">
                    <div>
                      <div className="text-xs text-muted-foreground">現金來回</div>
                      <div
                        className={
                          row.cashPriceLabel === MISSING
                            ? 'text-lg font-bold text-muted-foreground'
                            : 'text-lg font-bold text-emerald-600'
                        }
                      >
                        {row.cashPriceLabel}
                      </div>
                      {row.cashDateLabel && (
                        <div className="text-xs text-muted-foreground">{row.cashDateLabel}</div>
                      )}
                    </div>
                    <p className="text-right text-sm text-foreground">{row.valueLabel}</p>
                  </div>

                  <div className="mt-3 flex flex-col gap-2 sm:flex-row">
                    <a
                      href={row.cathayUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex flex-1 items-center justify-center gap-1 rounded-md border border-border px-3 py-2 text-sm font-medium text-foreground hover:bg-muted transition-colors"
                    >
                      {CATHAY_LINK_LABEL}
                      <ExternalLink className="h-3.5 w-3.5" aria-hidden />
                      <span className="sr-only">（新分頁）</span>
                    </a>
                    <a
                      href={row.seatsUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex flex-1 items-center justify-center gap-1 rounded-md border border-border px-3 py-2 text-sm font-medium text-foreground hover:bg-muted transition-colors"
                    >
                      {SEATS_LINK_LABEL}
                      <ExternalLink className="h-3.5 w-3.5" aria-hidden />
                      <span className="sr-only">（新分頁）</span>
                    </a>
                  </div>
                </CardContent>
              </Card>
            </article>
          ))}
        </div>

        <p className="mt-6 text-xs leading-relaxed text-muted-foreground">{MILES_DISCLAIMER}</p>
      </div>
    </div>
  );
}
