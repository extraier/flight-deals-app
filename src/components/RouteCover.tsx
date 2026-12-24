import { Big_Shoulders } from 'next/font/google';
import {
  destinationLockup,
  ORIGIN_AIRPORTS,
  resolveDestinationColor,
  type OriginCode,
} from '@/lib/destinationStyle';
import './route-cover.css';

const tagDisplay = Big_Shoulders({
  subsets: ['latin'],
  weight: 'variable',
  axes: ['opsz'],
  display: 'swap',
  variable: '--font-tag-en',
  fallback: ['Arial Narrow', 'Impact', 'sans-serif'],
});

export function RouteCover({
  departure,
  destCode,
  dealName,
  country,
  price,
  nights,
}: {
  departure: OriginCode;
  destCode: string;
  dealName?: string | null;
  country?: string | null;
  price: number | null;
  nights: number;
}) {
  const origin = ORIGIN_AIRPORTS[departure];
  const place = destinationLockup(destCode, dealName);
  const color = resolveDestinationColor({ code: destCode, country });
  const cityEn = place.cityEn.toUpperCase();
  const size = cityEn.length >= 13 ? 'len-l' : cityEn.length >= 9 ? 'len-m' : '';
  const fare = price != null && price > 0
    ? `$${Math.round(price).toLocaleString('en-HK')}`
    : '—';

  return (
    <section
      className={`route-cover ${tagDisplay.variable}`}
      style={{ ['--dest-accent' as string]: color.accent, ['--dest-ink' as string]: color.ink }}
      aria-label={`${origin.zh}前往${place.cityZh}，${origin.airport}（${departure}）來回，${place.airportZh}（${place.code}），${nights}日行程`}
    >
      <div className="tag-plate">
        <div className="tag-stub">
          <span className="tag-stub-kicker">DEST</span>
          <span className="tag-stub-code">{place.code}</span>
          <span className="tag-stub-route">{departure} → {place.code}</span>
        </div>
        <div className="tag-perf" aria-hidden="true" />
        <div className="tag-body">
          <div className="tag-main">
            <p className="tag-meta">{origin.en} → {place.cityEn} · {nights} day return</p>
            <div className={`tag-city-en ${size}`}>{cityEn}</div>
            <div className="tag-city-zh">{place.cityZh}</div>
            <p className="tag-itinerary">
              {origin.airport}（{departure}）來回
              <span className="itin-break"> · </span>
              {place.airportZh}（{place.code}）· {nights}日行程
            </p>
          </div>
          <div className="tag-fare">
            <div className="amt">{fare}</div>
            <div className="unit">來回</div>
          </div>
        </div>
      </div>
    </section>
  );
}
