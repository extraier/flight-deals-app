'use client';

import { useState } from 'react';
import Link from 'next/link';
import { RouteCover } from '@/components/RouteCover';
import { PriceCalendar } from '@/components/PriceCalendar';
import { cheapestCell, type PriceCalendar as PriceCalendarData } from '@/lib/priceCalendar';
import { bareCityName, type OriginCode } from '@/lib/destinationStyle';

export function RouteStage({
  departure,
  destCode,
  dealName,
  country,
  fallbackPrice,
  nights,
  calendar,
  milesTeaser = null,
}: {
  departure: OriginCode;
  destCode: string;
  dealName?: string | null;
  country?: string | null;
  fallbackPrice: number | null;
  nights: number;
  calendar: PriceCalendarData | null;
  milesTeaser?: { href: string; text: string } | null;
}) {
  const [selectedDate, setSelectedDate] = useState<string | null>(() =>
    calendar ? cheapestCell(calendar)?.date ?? null : null,
  );
  const selected = calendar ? calendar.months
    .flatMap((month) => month.weeks.flat())
    .find((cell) => cell.date === selectedDate && cell.price != null) : null;
  const fare = selected?.price ?? fallbackPrice;

  return (
    <>
      <RouteCover
        departure={departure}
        destCode={destCode}
        dealName={dealName}
        country={country}
        price={fare}
        nights={calendar ? calendar.stayNights : nights}
      />
      {milesTeaser && (
        <p className="mb-4">
          <Link
            href={milesTeaser.href}
            className="text-sm font-medium text-sky-700 hover:text-sky-500 dark:text-sky-300"
          >
            {milesTeaser.text}
          </Link>
        </p>
      )}
      {departure === 'SZX' && (
        <p className="mb-4 rounded-xl border border-dashed border-border bg-card px-4 py-3 text-sm text-muted-foreground">
          深圳出發的日期未夠密，暫不顯示價格日曆。
        </p>
      )}
      {departure === 'HKG' && !calendar && (
        <p className="mb-4 rounded-xl border border-dashed border-border bg-card px-4 py-3 text-sm text-muted-foreground">
          完整 7 日來回日曆需要日期庫（fli_calendar.db 或 hkg_stay7_calendar.json）。未接到全日資料，所以不顯示稀疏日曆。
        </p>
      )}
      {calendar && (
        <PriceCalendar
          data={calendar}
          title={bareCityName(dealName || calendar.name)}
          selectedDate={selectedDate}
          onSelect={(cell) => setSelectedDate(cell.date)}
        />
      )}
    </>
  );
}
