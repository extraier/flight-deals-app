'use client';

import { useState, useMemo, useEffect } from 'react';
import Link from 'next/link';
import { ArrowLeft, Clock } from 'lucide-react';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import { fixCityName } from '@/lib/cityNames';

type Departure = 'HKG' | 'SZX';
type SortMode = 'discount' | 'recency';

// Hermes 2026-10-19: structured shape for SQL alerts (matches
// /api/alerts AlertEntry). Used for the hkgAlertsMap / szxAlertsMap
// types that previously defaulted to `any`. Lint errors on `any` were
// failing CI for the past 3 weeks.
interface SqlAlert {
  key: string;
  airport: string;
  airline: string;
  dest_code: string;
  dest_name: string;
  region: string | null;
  price: number;
  old_price: number | null;
  drop_amount: number | null;
  drop_pct: number | null;
  detected_at: string;
  expires_at?: string;
  comparison_source?: string;
}

// Hermes 2026-10-19: cooldown JSON shape from src/data/all_dates*.json
// (hkgJson.cooldown[key] = {ts, price, airline, ...}). The `amount` and
// `pct` fields are used by buildDropList when deriving a 持續跌價
// comparison (oldPrice = cd.price + amount, dropPct = pct).
interface CooldownEntry {
  ts: string;
  price?: number;
  airline?: string;
  dest_code?: string;
  dest_name?: string;
  fingerprint?: string;
  amount?: number;
  pct?: number;
}

interface Deal {
  route: string;
  destination: { name: string; code: string; region: string };
  price: number;
  currency?: string;           // optional: not always present in scanner JSON
  badge?: { carryOn?: boolean; cheapDays?: number };
  typicalPrice?: number;
  firstDetected?: string | null;  // ISO timestamp from scanner export
  // Hermes 2026-07-09: destination-level drop stamped by the scanner export
  // (export_all_dates_*.py). When present, the client uses these instead of
  // re-deriving from cheapestDates[0].history.1d (which is a single-date
  // comparison, not destination-level). Pre-2026-06-23 routes won't have
  // these fields, so buildDropList falls back to the old logic.
  dropAmount?: number;
  dropPct?: number;
  dropPrice?: number;
  // Hermes 2026-07-09: pending-scan stamp. When the calendar scanner sees a
  // price well below typical but the detail scanner hasn't yet confirmed the
  // drop (no history.1d baseline exists for the cheapest date), the export
  // sets pendingScans to the count of top-30 cheapest dates lacking detail
  // info. The deals page renders these in a separate "Pending" section with
  // a ⏳ badge so the user sees likely-drops sooner than waiting for the
  // detail scanner's confirmation cycle.
  pendingScans?: number;
  pendingFirstSeen?: string | null;
  // Hermes 2026-09-29: airline code (e.g. "UO", "CX") at destination level.
  // Used by buildDropList to match the cooldown key format "HKG→UO→CODE".
  airline?: string;
  cheapestDates: Array<{
    day: number; month: number; year: number;
    price: number; stay: number | null;
    history?: Record<string, { price: number; diff: number; pct: number }>;
    flight?: { airline?: string; flight_no?: string; dep_time?: string; stops?: number | null; return_stops?: number | null } | null;
  }>;
  totalDestinations?: number;
}


interface DropRow {
  route: string;
  destCode: string;
  destName: string;
  region: string;
  departure: Departure;
  oldPrice: number;        // yesterday's lowest (or typicalPrice fallback)
  newPrice: number;        // today's lowest
  dropAmount: number;      // oldPrice - newPrice (positive = drop)
  dropPct: number;         // round((oldPrice - newPrice) / oldPrice * 100)
  cheapestDate: { day: number; month: number; year: number; stay: number | null; airline?: string; dep_time?: string; stops?: number | null; return_stops?: number | null };
  typicalPrice?: number;
  discountVsTypical?: number; // pct off the typical price (informational)
  // Hermes 2026-09-29: timestamp sources so every card shows a "首次發現" label.
  // - firstDetected: stamped by the detail scanner when a drop is first seen
  // - pendingFirstSeen: stamped by the calendar scanner when a likely drop
  //   is first seen (no detail confirmation yet). Same field the old pending
  //   UI used. Falls back to this so typical-comparison rows also have a
  //   timestamp.
  firstDetected?: string | null;
  pendingFirstSeen?: string | null;
  // Hermes 2026-09-29: source of the oldPrice comparison.
  //   'yesterday' — oldPrice came from cheapestDates[].history.1d (real yesterday vs today)
  //   'typical'   — oldPrice is the destination's typicalPrice (no history baseline yet)
  //   'cooldown'  — oldPrice is derived from the last Telegram-alerted cooldown
  //                 fingerprint (持續跌價 view, see buildDropList cooldown override)
  // The UI uses this to label the $ diff correctly ("昨日" vs "比一般價" vs "持續跌價").
  comparisonSource: 'yesterday' | 'typical' | 'cooldown';
}

// Hermes 2026-09-29: PendingRow removed — see note above buildDropList.
// Drop rows now cover everything (export-stamped + history-computed +
// typical-comparison fallback), so a separate "pending" type is unneeded.

// Hermes 2026-06-23: buildDropList now consumes the destination-level
// dropAmount/dropPct/dropPrice stamped onto each route by the scanner
// export (export_all_dates_*.py). That fixes the "PUS 2-day stuck alert"
// bug: the old code compared cheapestDates[0] (single date) to its own
// history.1d (single date's yesterday) instead of destination-level.
//
// Logic: if the export provided destination-level drop data, use it and
// show the route. Otherwise fall back to the single-date comparison so
// the page still works on legacy data.
// Hermes 2026-06-25: also compute destination-level drops client-side
// when the export didn't stamp them. This brings the deals page in sync
// with send_flight_report.py — both now show the same routes that have
// a real yesterday-vs-today drop at the destination level, not just the
// ones the export script happened to flag.
function computeDestLevelDrop(d: Deal): {
  oldPrice: number; newPrice: number; dropAmount: number; dropPct: number;
  cd: Deal['cheapestDates'][number] | undefined;
} | null {
  const dates = d.cheapestDates || [];
  if (dates.length === 0) return null;
  // Hermes 2026-10-15: simplified to check the CHEAPEST date only. The
  // previous "top 5 cheapest + median" formula produced confusing results
  // — for YVR (HKG→YVR✈️ CX), the cheapest date 11/9 had h1d=7924 (no
  // drop) but a different date 11/4 in the top 5 had h1d=9814 (-19.3%
  // drop). The page picked up the 11/4 drop and labeled the card as
  // "昨日 -$1,890 -19.3%" while still displaying the cheapest date 11/9.
  // That mismatched the export (which stamps dropAmount=0 for YVR because
  // it only checks the cheapest date) and the Telegram bot (which trusts
  // the export, so YVR fell through to "低典型 22%"). The user said:
  // "I only need CX 持續跌價 (1 條 · 已 alert) to be on the deal alert."
  // This new behavior matches the export exactly: if the cheapest date
  // has a real yesterday drop, use it; otherwise return null and the
  // caller falls through to typical-comparison.
  const cd = dates[0];
  const h = cd.history as Record<string, { price?: number }> | undefined;
  const yestPrice = h?.['1d']?.price ?? 0;
  const todayPrice = cd.price;
  if (yestPrice <= 0 || todayPrice <= 0) return null;
  const pct = (todayPrice - yestPrice) / yestPrice * 100;
  if (pct >= 0) return null; // not a drop
  const dropAmount = yestPrice - todayPrice;
  if (dropAmount <= 0) return null;
  return {
    oldPrice: yestPrice,
    newPrice: todayPrice,
    dropAmount,
    dropPct: Math.round(pct * 10) / 10,
    cd,
  };
}

function buildDropList(
  deals: Deal[],
  departure: Departure,
  cooldown?: Record<string, { amount: number | null; pct: number | null; price: number | null; ts: string | null }>,
  // Hermes 2026-10-28: the SQL alerts map (destCode -> alert). The SZX
  // /api/deals response carries no cooldown sidecar (the API only
  // attaches it for HKG), so SZX rows had nothing to match and the
  // strict `comparisonSource === 'cooldown'` filter removed them all
  // -> "今日無劈價" while Telegram listed 9 SZX drops. The SQL alerts
  // are the authoritative record of the bot's last alert per route.
  alerts?: Map<string, SqlAlert>,
): DropRow[] {
  const rows: DropRow[] = []
  for (const d of deals) {
    // Prefer destination-level drop stamped by the export.
    const expDropAmount = d.dropAmount;
    const expDropPct = d.dropPct;
    const expDropPrice = d.dropPrice;
    // Note: export uses signed-negative convention (dropAmount = -X means
    // a drop of X). Some older/legacy files use positive dropAmount. We
    // accept either as long as the sign tells us it's a real drop.
    const hasExportDrop = typeof expDropAmount === 'number'
      && typeof expDropPct === 'number'
      && expDropPrice != null
      && (
        (expDropAmount > 0 && expDropPct < 0)   // positive dropAmount + negative pct (legacy)
        || (expDropAmount < 0 && expDropPct < 0) // signed-negative (current convention)
      );

    let oldPrice = 0;
    let newPrice = 0;
    let dropAmount = 0;
    let dropPct = 0;
    let cd: Deal['cheapestDates'][number] | undefined;
    let computedFallback = false;
    // Hermes 2026-09-29: 持續跌價 source — when current data has no drop but
    // the Telegram cooldown shows a recent alert, mirror the last alert's
    // data on the card so the web and Telegram views agree. The cooldown
    // key for HKG is "HKG→CODE" (or with airline: "HKG→UO→CODE",
    // "UO:HKG→CODE"). ts within the last 24h keeps stale entries from
    // surfacing indefinitely. comparisonSource: 'cooldown' is the marker
    // the render code uses to pick the "持續跌價" badge.
    let cooldownSource: { amount: number; pct: number; price: number | null; ts: string } | null = null;
    // Hermes 2026-10-18: always check the cooldown for a recent alert,
    // not only when the export has no drop. The cooldown is the
    // authoritative record of the bot's last alert (price/drop at
    // detection time). The export's `dropAmount` is the destination-
    // level aggregation, which can be a tiny non-zero (e.g. -3 HKD,
    // -0.1%) for a route the bot alerted on 16h ago at -574 HKD
    // -10.8%. The previous gate `(!hasExportDrop || expDropAmount === 0)`
    // caused routes like HKG→DEL to skip the cooldown lookup and
    // get stamped with `comparisonSource: 'yesterday'`, which the
    // strict page filter (line 910) then dropped — even though
    // Telegram's CX 持續跌價 has DEL.
    if (cooldown) {
      const code = d.destination?.code || '';
      const airline = (d.airline || '').replace(/^_/, '').toUpperCase();
      const bareName = d.destination?.name || '';
      // Hermes 2026-10-19: TG-vs-page drift fix (user: "ensure HKG 🔥
      // 今日劈價 match with what I receive in telegram"). Previously
      // the candidate list was iterated in order and the first match
      // won. That meant the per-airline key (e.g. HKG→UO→MNL, stamped
      // by the UO 22:00 scanner run) would mask the base key
      // (HKG→MNL, stamped by the most recent 19:00 HKT run). Result:
      // the page showed yesterday's -17.6% on MNL while Telegram
      // showed today's -22.9% on MNL.
      //
      // Fix: collect ALL candidates that match within 24h, then pick
      // the most recent one (largest ts). That way the page mirrors
      // the bot's most-recent alert, which is what Telegram shows.
      // The per-airline keys are still iterated in the same
      // specificity order, but the comparator now considers ts, not
      // iteration order.
      // Hermes 2026-10-28: the candidate list was hardcoded to HKG, so
      // SZX never matched its own cooldown keys. Build it for the
      // departure actually being rendered.
      const dep = departure === 'SZX' ? 'SZX' : 'HKG';
      const candidates = [
        airline ? `${dep}→${airline}→${bareName}` : null,
        `${dep}→${bareName}`,
        airline ? `${airline}:${dep}→${bareName}` : null,
        airline ? `${airline}:${dep}→${bareName} (${code})` : null,
        `${dep}→${code}`,
        // The SQL alerts are keyed by IATA code, and the SZX exporter
        // writes a BARE Chinese name (no " (IATA)" suffix), so also try
        // the name with the code appended.
        `${dep}→${bareName} (${code})`,
      ].filter((k): k is string => !!k);
      // Hermes 2026-10-19: FCO/cooldown-only fix. If the deal has no
      // airline stamped (hkgBase rows), the airline-specific candidates
      // are filtered out — leaving only the base `HKG→bareName` and
      // `HKG→code` keys. For routes like FCO where the bot's most
      // recent alert is keyed by `HKG→羅馬 (FCO)` (i.e. the base
      // shape), this is enough. But if a per-airline stamp also
      // exists (e.g. `HKG→UO→FCO`), it should still be considered —
      // not the other way around. This branch is the same iteration
      // we already had; the change is below where we pick the winner.
      let bestCd: { amount: number; pct: number; price: number | null; ts: string; tsMs: number } | null = null;
      for (const key of candidates) {
        const c = cooldown[key];
        if (c && c.ts) {
          const ageMs = Date.now() - new Date(c.ts).getTime();
          if (ageMs >= 0 && ageMs <= 24 * 60 * 60 * 1000) {
            const tsMs = new Date(c.ts).getTime();
            if (!bestCd || tsMs > bestCd.tsMs) {
              bestCd = {
                amount: typeof c.amount === 'number' ? c.amount : 0,
                pct: typeof c.pct === 'number' ? c.pct : 0,
                price: c.price,
                ts: c.ts,
                tsMs,
              };
            }
          }
        }
      }
      if (bestCd) {
        cooldownSource = {
          amount: bestCd.amount,
          pct: bestCd.pct,
          price: bestCd.price,
          ts: bestCd.ts,
        };
      }
    }

    // Hermes 2026-10-28: fall back to the SQL alert for this route.
    // The legacy cooldown map is HKG-only (the API attaches the
    // sidecar for HKG only), so SZX rows had no cooldownSource and were
    // stamped 'yesterday' -- then dropped by the page's strict
    // `comparisonSource === 'cooldown'` filter. The SQL alert carries
    // the bot's actual alert fingerprint, so use it directly.
    const routeCode = d.destination?.code || '';
    if (!cooldownSource && alerts && routeCode) {
      const alert = alerts.get(routeCode);
      if (alert) {
        const amt = typeof alert.drop_amount === 'number' ? -Math.abs(alert.drop_amount) : null;
        const pct = typeof alert.drop_pct === 'number' ? -Math.abs(alert.drop_pct) : null;
        const ts = alert.detected_at || null;
        // Only treat it as a live cooldown entry if it is recent
        // (24h TTL, matching the API's own GC).
        if (amt && pct && amt !== 0 && pct !== 0 && alert.price && ts) {
          const ageMs = Date.now() - new Date(ts).getTime();
          if (ageMs >= 0 && ageMs <= 24 * 60 * 60 * 1000) {
            cooldownSource = { amount: amt, pct, price: alert.price, ts };
          }
        }
      }
    }

    if (cooldownSource
        && typeof cooldownSource.amount === 'number' && cooldownSource.amount !== 0
        && typeof cooldownSource.pct === 'number' && cooldownSource.pct !== 0
        && cooldownSource.price) {
      // Hermes 2026-10-18: prefer cooldown fingerprint over export
      // drop. The cooldown's stamped price/drop is the authoritative
      // record of the bot's last alert (could be a specific dep date
      // with a real -X% drop that the destination-level export
      // aggregation has absorbed to a tiny residual). Without this,
      // a route like HKG→DEL gets stamped as 昨日 -$3 -0.1% (the
      // export's residual) instead of 持續跌價 -$574 -10.8% (the
      // bot's actual alert) — the page then drops it from the
      // strict cooldown-only filter, even though Telegram's CX
      // 持續跌價 has DEL.
      const absAmt = Math.abs(cooldownSource.amount);
      const absPct = Math.abs(Math.round(cooldownSource.pct * 10) / 10);
      cd = pickDisplayDate(d.cheapestDates, cooldownSource.price) ?? d.cheapestDates?.[0];
      newPrice = cooldownSource.price;
      oldPrice = newPrice + absAmt;
      dropAmount = absAmt;
      dropPct = absPct;
      computedFallback = true;
    } else if (hasExportDrop) {
      // Destination-level: today's lowest = expDropPrice, yesterday's
      // lowest = expDropPrice - expDropAmount (where dropAmount is
      // negative-signed, so oldPrice = expDropPrice + |expDropAmount|).
      cd = pickDisplayDate(d.cheapestDates, expDropPrice!);
      // Normalize to positive dropAmount = old - new.
      dropAmount = Math.abs(expDropAmount);
      oldPrice = expDropPrice! + dropAmount;
      newPrice = expDropPrice!;
      dropPct = Math.round((dropAmount / oldPrice) * 100);
    } else {
      // No stamped drop — compute it client-side from cheapestDates.
      // Same algorithm as send_flight_report.py so the deals page and
      // the Telegram alert show the same routes.
      const computed = computeDestLevelDrop(d);
      if (computed) {
        cd = pickDisplayDate(d.cheapestDates, computed.newPrice) ?? computed.cd;
        oldPrice = computed.oldPrice;
        newPrice = computed.newPrice;
        dropAmount = computed.dropAmount;
        dropPct = computed.dropPct;
        computedFallback = true;
      } else if (cooldownSource) {
        // Hermes 2026-10-15: cooldown-only entry. The deal has no real
        // yesterday drop (export dropAmount=0, computed drop returns
        // null because the cheapest date's h1d equals its price), but
        // the Telegram bot has alerted on this route within the last
        // 24h. The previous behavior was to skip the row entirely
        // (continue), which meant the page missed the bot's 持續跌價
        // entries. With the new strict page filter
        // (`comparisonSource === 'cooldown'`) the bot-aligned view
        // would show zero CX cards for routes like HKG→名古屋 (NGO)
        // — which has dropAmount=0 in the cxDrops but is in the
        // cooldown map because the bot's 11:00 HKT run fired on a
        // -410 drop on its 1/6/2027 date. The fix: synthesize a row
        // from the cooldown's stamped fingerprint, falling back to
        // the typicalPrice delta if the stamp is missing. Comparison
        // source is 'cooldown' so the strict filter keeps it and
        // anything else (typical / yesterday) stays out.
        const cs = cooldownSource;
        if (typeof cs.amount === 'number' && typeof cs.pct === 'number'
            && cs.amount !== 0 && cs.pct !== 0 && cs.price) {
          // Use stamped fingerprint. The cooldown's price is what the
          // bot alerted on (could be a specific dep date). Show that
          // price on the card, label it 持續跌價, and let the user see
          // what the bot saw — even if the global destination price
          // has moved since. The Telegram message and the page should
          // agree on what was alerted.
          const absAmt = Math.abs(cs.amount);
          const absPct = Math.abs(Math.round(cs.pct * 10) / 10);
          cd = pickDisplayDate(d.cheapestDates, cs.price) ?? d.cheapestDates?.[0];
          newPrice = cs.price;
          oldPrice = newPrice + absAmt;
          dropAmount = absAmt;
          dropPct = absPct;
          computedFallback = true;
        } else {
          // Fall back to typicalPrice delta
          const typical = d.typicalPrice || 0;
          const np = d.price || 0;
          if (typical > 0 && np > 0 && typical > np) {
            cd = pickDisplayDate(d.cheapestDates, np) ?? d.cheapestDates?.[0];
            newPrice = np;
            oldPrice = typical;
            dropAmount = typical - np;
            dropPct = Math.round((dropAmount / typical) * 1000) / 10;
            computedFallback = true;
          } else {
            continue;
          }
        }
      } else {
        continue;
      }
    }
    if (!cd) continue;
    // Drop below 1% is noise — same threshold as send_flight_report.py.
    // Hermes 2026-08-20: use Math.abs() because the fallback path returns
    // dropPct as signed-negative (e.g. -48.4 for a 48.4% drop), while the
    // export-stamped path normalizes to positive. Without abs(), the
    // fallback path always passes the < 1 check and gets skipped → drops
    // that the export missed (e.g. SZX→CMB) silently disappear from the page.
    if (Math.abs(dropPct) < 1) continue;

    const f = cd.flight || undefined;
    const typical = d.typicalPrice || undefined;
    const discountVsTypical = typical && typical > 0
      ? Math.round(((typical - newPrice) / typical) * 100)
      : undefined;
    rows.push({
      route: d.route,
      destCode: d.destination.code,
      destName: d.destination.name,
      region: d.destination.region,
      departure,
      oldPrice, newPrice, dropAmount, dropPct,
      cheapestDate: {
        day: cd.day, month: cd.month, year: cd.year,
        stay: cd.stay ?? null,
        airline: f?.airline, dep_time: f?.dep_time,
        stops: f?.stops, return_stops: f?.return_stops,
      },
      typicalPrice: typical,
      discountVsTypical,
      firstDetected: d.firstDetected ?? null,
      pendingFirstSeen: d.pendingFirstSeen ?? null,
      // Hermes 2026-09-29: both export-stamped and computed-from-history paths
      // produce a "real yesterday vs today" comparison, so they share the same
      // source label. The 'typical' fallback is added below.
      // Hermes 2026-10-15: cooldown-synthesized rows (no real drop but a
      // recent bot alert) are tagged 'cooldown' up-front so the strict
      // page filter keeps them and the override at the bottom of this
      // function is a no-op for them.
      comparisonSource: cooldownSource ? 'cooldown' : 'yesterday',
      _computedFallback: computedFallback,
    } as DropRow & { _computedFallback?: boolean });
  }

  // Hermes 2026-09-29: after collecting "real" drops (export-stamped +
  // history.1d-computable), backfill routes whose price is well below
  // typical but lack any history.1d baseline. Without this, 20-30 % of
  // routes would vanish once the pending section is removed (detail
  // scanner is gone, so pendingScans no longer transitions to confirmed).
  // We compare against typicalPrice and label the row accordingly so the
  // UI can show "比一般價平" instead of "昨日".
  const seenRoutes = new Set(rows.map((r) => r.route));
  for (const d of deals) {
    if (seenRoutes.has(d.route)) continue;
    const typical = d.typicalPrice || 0;
    const newPrice = d.price;
    if (typical <= 0 || newPrice <= 0) continue;
    const discountVsTypical = Math.round(((typical - newPrice) / typical) * 100);
    // Same threshold as the old PENDING_MIN_DISCOUNT_PCT (15 %). Below
    // this, the route isn't meaningfully cheap and shouldn't clutter the
    // list. Cheap-day routes with history will already have been caught
    // by the real-drop branch above.
    if (discountVsTypical < 15) continue;
    const dates = (d.cheapestDates || []).slice().sort((a, b) => (a.price || 99999) - (b.price || 99999));
    const cd = dates[0];
    if (!cd) continue;
    const f = cd.flight || undefined;
    const dropAmount = typical - newPrice;
    const dropPct = discountVsTypical;
    rows.push({
      route: d.route,
      destCode: d.destination.code,
      destName: d.destination.name,
      region: d.destination.region,
      departure,
      oldPrice: typical,
      newPrice,
      dropAmount,
      dropPct,
      cheapestDate: {
        day: cd.day, month: cd.month, year: cd.year,
        stay: cd.stay ?? null,
        airline: f?.airline, dep_time: f?.dep_time,
        stops: f?.stops, return_stops: f?.return_stops,
      },
      typicalPrice: typical,
      discountVsTypical,
      firstDetected: d.firstDetected ?? null,
      pendingFirstSeen: d.pendingFirstSeen ?? null,
      comparisonSource: 'typical',
      _computedFallback: true,
    } as DropRow & { _computedFallback?: boolean });
  }

  // Hermes 2026-09-29: 持續跌價 overrides — if a route has a recent
  // cooldown entry showing a real vs-yesterday drop, override
  // whatever source we picked (yesterday / typical) so the card shows
  // the same numbers the Telegram 持續跌價 section surfaces. Without
  // this, routes whose baseline has rebased to today's price would
  // drop to comparisonSource: 'typical' and show 比一般價 instead of
  // the alert the user just saw on Telegram.
  if (cooldown) {
    // Hermes 2026-09-29: build a name-based index once (rather than per-row
    // candidate generation) so we can match routes that don't carry an
    // airline field. The deal records export `cheapestDate.airline` as
    // undefined for many routes (e.g. HIJ has no flight metadata at all),
    // so the bot's "HKG→UO→廣島 (HIJ)" key can never be reconstructed from
    // the row alone — the lookup has to be fuzzy on destName.
    const cdByName = new Map<string, { entry: { amount: number | null; pct: number | null; price: number | null; ts: string | null }; ageMs: number; tsMs: number }>();
    const nowMs = Date.now();
    // Hermes 2026-09-29 (later): the previous 24h gate filtered out cooldown
    // entries before they could even seed cdByName, which meant routes whose
    // Telegram alert was older than 24h fell through to firstDetected (null)
    // → pendingFirstSeen (re-stamped by every calendar scanner run as "now")
    // and rendered as "首次發現: 2分鐘前". For PEK alerted 27h ago that's
    // nonsense — the bot alerted almost a day ago, not 2 minutes ago.
    //
    // Fix: index ALL cooldown entries (up to 14d) so we can use cd.ts for
    // the 首次發現 label regardless of age. The dropAmount override below
    // keeps the stricter 24h gate because a stale baseline produces wrong
    // numbers — but the timestamp itself doesn't go stale.
    const CD_INDEX_MAX_AGE_MS = 14 * 24 * 60 * 60 * 1000;
    for (const [key, c] of Object.entries(cooldown)) {
      if (!c?.ts) continue;
      const ageMs = nowMs - new Date(c.ts).getTime();
      if (ageMs < 0 || ageMs > CD_INDEX_MAX_AGE_MS) continue;
      // Extract the destination name from the key. Bot keys look like:
      //   "HKG→UO→廣島 (HIJ)"     → "廣島 (HIJ)"
      //   "UO:HKG→廣島 (HIJ)"     → "廣島 (HIJ)"
      //   "HKG→廣島 (HIJ)"        → "廣島 (HIJ)"
      //   "HKG→HIJ"               → no parens, skip
      // Hermes 2026-09-29: the previous regex `/(?:^|→|:HKG→)([^→]+?)\s*\(.../`
      // failed to match `HKG→UO→廣島 (HIJ)` because [^→]+? can't span →, so
      // it tried to capture from position 0 (HKG) and then the rest failed.
      // Use a "find the last name+(CODE) at end of string" pattern instead:
      //   - `([^→\s]+(?:\s[^→\s]+)*)` captures non-→ tokens joined by spaces
      //     (works for "廣島" or "約翰內斯堡" — single or multi-word)
      //   - followed by optional space and `(CODE)` at end of string
      // Code-only keys like `HKG→HIJ` (no parens) correctly fail to match.
      const m = key.match(/([^→\s]+(?:\s[^→\s]+)*)\s*\(([A-Z]{3})\)\s*$/);
      if (!m) continue;
      const destName = `${m[1]} (${m[2]})`;
      // Hermes 2026-10-19: TG-vs-page drift fix (user: "ensure HKG 🔥
      // 今日劈價 match with what I receive in telegram"). Previously
      // this used "First match wins" (line 519 below) — but the
      // iteration order of `Object.entries(cooldown)` depends on JSON
      // object key order. The bot writes both the per-airline stamp
      // (e.g. `HKG→UO→馬尼拉 (MNL)`, stamped by the 22:00 UO scan)
      // and the base stamp (e.g. `HKG→馬尼拉 (MNL)`, stamped by the
      // 19:00 HKT scan) to the same JSON. The per-airline one usually
      // comes first because the UO scanner wrote it later but with
      // a different prefix — and `Object.entries` preserves insertion
      // order, so the older (per-airline) entry wins the "first match
      // wins" race. Result: the page's `cdByName` ends up with the
      // stale -170 from yesterday, not the fresh -200 from today.
      //
      // Fix: keep the most recent (max tsMs) entry per destName.
      // Iteration order no longer matters; freshness wins. This
      // matches the fix in buildDropList's per-deal candidate loop
      // (line ~236).
      const tsMs = new Date(c.ts).getTime();
      const prev = cdByName.get(destName);
      if (!prev || tsMs > prev.tsMs) {
        cdByName.set(destName, { entry: c, ageMs, tsMs });
      }
    }
    // Hermes 2026-09-29 (later): two-pass override.
    // Pass 1: stamp firstDetected from cooldown for ALL entries ≤14d.
    //   This fixes the "首次發現: 2分鐘前" bug for routes Telegram alerted
    //   >24h ago. The comparisonSource stays at whatever it was (yesterday
    //   / typical) because the actual drop numbers might be stale.
    // Pass 2: dropAmount / dropPct / oldPrice / comparisonSource override
    //   ONLY for entries ≤24h, where the baseline is fresh enough to trust.
    for (const row of rows) {
      const match = cdByName.get(row.destName);
      if (!match) continue;
      // Pass 1: always apply cd.ts as the 首次發現 timestamp when the
      // row has no other firstDetected. This guarantees the timestamp
      // matches Telegram's alert time, not the latest calendar scan.
      if (!row.firstDetected && match.entry.ts) {
        row.firstDetected = match.entry.ts;
      }
      // Pass 2: full drop override only when the cooldown is fresh enough.
      if (match.ageMs > 24 * 60 * 60 * 1000) continue;

      // Hermes 2026-09-29: cooldown entries may have null amount/pct/price
      // when the alert fired but the fingerprint wasn't captured (some
      // bot paths stamp ts-only). In that case, fall back to deriving the
      // drop from the route's typicalPrice vs current newPrice, which gives
      // us a real "持續跌價" display even without the historical fingerprint.
      // This matches what the Telegram section would compute today if it
      // re-ran against current prices — the "持續跌價" label still applies
      // because the user just got pinged about this route within the
      // COOLDOWN window.
      let absAmount: number;
      let absPct: number;
      const cdEntry = match.entry;
      if (typeof cdEntry.amount === 'number' && typeof cdEntry.pct === 'number'
          && cdEntry.amount !== 0 && cdEntry.pct !== 0) {
        absAmount = Math.abs(cdEntry.amount);
        absPct = Math.abs(Math.round(cdEntry.pct * 10) / 10);
      } else {
        // Fallback: derive from typicalPrice vs newPrice.
        const typical = row.typicalPrice || 0;
        if (typical > 0 && row.newPrice > 0 && typical > row.newPrice) {
          absAmount = typical - row.newPrice;
          absPct = Math.round((absAmount / typical) * 1000) / 10;
        } else {
          continue;  // No drop data available anywhere — leave row alone.
        }
      }
      // Override: use last-alerted dropAmount / dropPct / firstDetected.
      // We DON'T touch newPrice (current scanner price) so the price
      // shown stays accurate; we DO set oldPrice to newPrice + absAmount
      // so the strikethrough "yesterday" price renders correctly.
      row.dropAmount = absAmount;
      row.dropPct = absPct;
      row.oldPrice = row.newPrice + absAmount;
      // Note: row.firstDetected already set above (Pass 1) — only set
      // comparisonSource to 'cooldown' here, since the badge label only
      // makes sense when the drop override also fired.
      row.comparisonSource = 'cooldown';
      (row as DropRow & { _cooldownOverride?: boolean })._cooldownOverride = true;
    }
  }

  return rows;
}

// Hermes 2026-09-29: PendingRow + buildPendingList removed.
// The detail scanner no longer runs, so "pendingScans > 0" never transitions
// to confirmed — every route with a calendar-only drop would stay forever
// under ⏳ 掃描中. buildDropList now backfills those routes directly with
// comparisonSource: 'typical' so they appear in the main list with the
// correct "比一般價" label.

// Hermes 2026-06-23: pick the cheapest date that has flight info and
// matches (or is closest to) the displayed dropPrice. Without this, the
// card would show a flightless date for routes where the min-price date
// has no flight details, even when another date with the same price
// (or within a few HKD) has airline info.
function pickDisplayDate(
  dates: Deal['cheapestDates'],
  dropPrice: number,
): Deal['cheapestDates'][number] | undefined {
  if (!dates || dates.length === 0) return undefined;
  // Prefer a date whose price == dropPrice AND has flight info.
  for (const cd of dates) {
    if (cd.price === dropPrice && cd.flight) return cd;
  }
  // Otherwise prefer a date with flight info, nearest to dropPrice.
  const withFlight = dates.filter(cd => cd.flight);
  if (withFlight.length > 0) {
    return withFlight.reduce((best, cur) =>
      Math.abs(cur.price - dropPrice) < Math.abs(best.price - dropPrice) ? cur : best
    );
  }
  // Last resort: first date.
  return dates[0];
}

// Format an ISO timestamp into a friendly "N hours ago" / "Jun 23 09:14" label.
// Returns null if the input is null/invalid so the UI can render a placeholder.
function formatAlertTime(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  if (isNaN(t)) return null;
  const now = Date.now();
  const diffSec = Math.round((now - t) / 1000);
  if (diffSec < 0) {
    // Future timestamp (clock skew or just imported) → show absolute
    return new Date(t).toLocaleString('zh-HK', {
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
  }
  if (diffSec < 60) return `${diffSec} 秒前`;
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分鐘前`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小時前`;
  if (diffSec < 86400 * 7) return `${Math.floor(diffSec / 86400)} 日前`;
  // Older than a week → show absolute date
  return new Date(t).toLocaleString('zh-HK', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
}

function heat(pct: number): { emoji: string; label: string; cls: string } {
  if (pct >= 20) return { emoji: '🔥🔥🔥', label: '勁劈', cls: 'bg-red-500/15 text-red-600 dark:text-red-400 border-red-500/40' };
  if (pct >= 10) return { emoji: '🔥🔥',   label: '大劈', cls: 'bg-orange-500/15 text-orange-600 dark:text-orange-400 border-orange-500/40' };
  return                  { emoji: '🔥',     label: '劈價', cls: 'bg-amber-500/15 text-amber-700 dark:text-amber-400 border-amber-500/40' };
}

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

// Hermes 2026-07-01: airline name map for the multi-airline filter chips.
// Display full Chinese name when known; otherwise just show the IATA code.
const AIRLINE_NAMES: Record<string, string> = {
  'UO': '香港快運',
  'CX': '國泰',
  'KA': '國泰港龍',
  'HK': '港航',
  'HKE': '港航',
  'BX': '釜山航空',
  'KE': '大韓',
  'OZ': '韓亞',
  'NH': '全日空',
  'JL': '日航',
  'MM': '樂桃',
  'TR': '酷航',
  'AK': '亞航',
  'D7': 'AirAsia X',
  'VJ': '越捷',
  'AI': '印度航空',
  'SL': '獅航',
  'PR': '菲律賓航空',
  '5J': 'Cebu Pacific',
  'TG': '泰航',
  'UA': '聯合航空',
  'AC': '加拿大航空',
  'AA': '美國航空',
  'DL': '達美',
  'BR': '長榮',
  'CI': '中華',
  'EK': '阿聯酋',
  'EY': '阿提哈德',
  'QR': '卡塔爾',
  'TK': '土耳其航空',
  'BA': '英航',
  'AF': '法航',
  'KL': '荷航',
  'LH': '漢莎',
  'LX': '瑞航',
  'QF': '澳航',
  'BI': '汶萊皇家',
  'GK': '日航春秋',
  'SC': '山東航空',
  'HU': '海航',
  'CZ': '南航',
  'MU': '東航',
  'CA': '國航',
  'FM': '上航',
  'AY': '芬航',
  'KQ': '肯亞航空',
  'SK': '北歐航空',
};

// 2026-12-04: 直航 / 轉機 tag. Shown only when the stop count is known
// (Travelpayouts fill-in or a detail scan); unknown dates show nothing.
function stopsLabel(stops?: number | null, returnStops?: number | null): string | null {
  if (typeof stops !== 'number') return null;
  if (stops === 0) {
    if (returnStops == null || returnStops === 0) return '直航';
    return `去程直航・回程轉機${returnStops}次`;
  }
  return `轉機${stops}次`;
}

function airlineLabel(code: string): string {
  const name = AIRLINE_NAMES[code];
  return name ? `${name} (${code})` : code;
}

export default function DealsPage() {
  const [departure, setDeparture] = useState<Departure>('HKG');
  const [sortMode, setSortMode] = useState<SortMode>('discount');
  // Hermes 2026-07-01: multi-airline filter. null = show all airlines.
  // When set to an IATA code (e.g. 'UO', 'CX'), only routes whose displayed
  // cheapest date is operated by that airline are shown. Replaces the
  // previous boolean uoOnly toggle with a chip row so the user can pick
  // any airline that currently has drops.
  const [airlineFilter, setAirlineFilter] = useState<string | null>(null);
  // Hermes: live data — fetch from /api/deals which proxies the NAS funnel
  // (60s in-memory cache). Avoids the Vercel static-prerender problem where
  // the bundled src/data/all_dates*.json can be hours stale.
  const [hkgDeals, setHkgDeals] = useState<Deal[]>([]);
  const [szxDeals, setSzxDeals] = useState<Deal[]>([]);
  // Hermes 2026-09-29: cooldown map from /api/deals — keyed by route_key
  // variants (HKG→CODE, HKG→UO→CODE, UO:HKG→CODE). Used to surface
  // 持續跌價 (持續跌價 = "still falling") entries where the current scanner
  // baseline has caught up but the last alert (≤24h old) showed a real drop.
  // Without this, the deals page would only show routes whose baseline
  // hasn't rebased yet — a strict subset of what the Telegram 持續跌價
  // section surfaces, so the two views disagree.
  const [hkgCooldown, setHkgCooldown] = useState<Record<string, { amount: number | null; pct: number | null; price: number | null; ts: string | null }>>({});
  const [szxCooldown, setSzxCooldown] = useState<Record<string, { amount: number | null; pct: number | null; price: number | null; ts: string | null }>>({});
  // Hermes 2026-10-15: SQL-based alerts (key "YYYYMMDD{airport}{airline}alert{dest}"),
  // fetched from /api/alerts. Used to filter the page by the SCANNER that
  // alerted (CX/UO/HKG), not the cheapest flight's airline. Without this,
  // the page's CX tab shows 6 cards (KUL/MNL/NGO/PEN/HAN/LAX — all have a
  // CX flight option) when the bot's CX 持續跌價 only has 1 (NGO). The fix
  // is to filter by the alert's `airline` field, which is the actual scanner
  // source.
  const [hkgAlerts, setHkgAlerts] = useState<Map<string, SqlAlert>>(new Map());
  const [szxAlerts, setSzxAlerts] = useState<Map<string, SqlAlert>>(new Map());
  const [hkgGenerated, setHkgGenerated] = useState<string>('');
  const [szxGenerated, setSzxGenerated] = useState<string>('');
  const [loading, setLoading] = useState(true);
  const [fetchError, setFetchError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setFetchError(null);
      try {
        // F-07 fix: no force=1 — the server-side 20s in-memory cache matches
        // the poll interval, so users always see fresh data without a bypass.

        const [hkgRes, szxRes, hkgAlertsRes, szxAlertsRes] = await Promise.all([
          fetch('/api/deals?dep=HKG', { cache: 'no-store' }),
          fetch('/api/deals?dep=SZX', { cache: 'no-store' }),
          fetch('/api/alerts?airport=HKG', { cache: 'no-store' }),
          fetch('/api/alerts?airport=SZX', { cache: 'no-store' }),
          
        ]);
        if (!hkgRes.ok) throw new Error(`HKG fetch ${hkgRes.status}`);
        if (!szxRes.ok) throw new Error(`SZX fetch ${szxRes.status}`);
        const [hkgJson, szxJson, hkgAlertsJson, szxAlertsJson] = await Promise.all([
          hkgRes.json(), szxRes.json(), hkgAlertsRes.json(), szxAlertsRes.json(),
          
        ]);
        if (cancelled) return;
        // Build alerts maps: destCode -> alert. The page filter uses this
        // to show only routes that the SELECTED SCANNER alerted on.
        // Hermes 2026-10-18: SQL alerts may have multiple entries per
        // dest_code (one for the HKG aggregate scanner with airline='',
        // and one each for the UO/CX scanners with airline='UO'/'CX').
        // The iteration order of the SQL response determines which one
        // wins the .set() override. Without ranking, the HKG aggregate
        // (airline='') may win over the per-scanner entry (airline='UO')
        // if it comes later in the array, masking the per-scanner
        // alert from the airline filter. Rank by specificity
        // (per-scanner > aggregate) so the per-scanner entry always
        // wins.
        const hkgAlertsMap = new Map<string, SqlAlert>();
        const sqlRank = (a: { airline: string; dest_code: string }): number => {
          if (a.airline === 'CX' || a.airline === 'UO') return 2;
          return 1; // HKG aggregate (airline='')
        };
        // Hermes 2026-10-18: rank SQL alerts so per-scanner entries
        // (airline='CX'/'UO') win over HKG aggregate entries
        // (airline=''). Otherwise the HKG aggregate may override the
        // per-scanner entry via the simple .set() override, masking
        // the airline from the page filter.
        const hkgAlertsRanked = new Map<string, { alert: SqlAlert; rank: number }>();
        for (const a of (hkgAlertsJson.alerts || [])) {
          const rank = sqlRank(a);
          const prev = hkgAlertsRanked.get(a.dest_code);
          if (!prev || rank > prev.rank) {
            hkgAlertsRanked.set(a.dest_code, { alert: a, rank });
          }
        }
        for (const { alert } of hkgAlertsRanked.values()) {
          hkgAlertsMap.set(alert.dest_code, alert);
        }
        // Hermes 2026-10-18: backfill from cooldown key prefix.
        // Key shapes: "HKG→DEST" (HKG aggregate, airline=''),
        // "UO:HKG→DEST" or "HKG→UO→DEST" (UO scanner, airline='UO'),
        // "CX:HKG→DEST" or "HKG→CX→DEST" (CX scanner, airline='CX').
        // Hermes 2026-10-18: prefer the MOST SPECIFIC match (per-scanner
        // keys) over the bare "HKG→DEST" key. Otherwise iteration order
        // in the cooldown JSON can pick the bare key first, which has
        // airline='', and the destination's UO/CX alert is masked.
        // Concretely: HKG→東京 (NRT) appears in the cooldown alongside
        // UO:HKG→東京 (NRT); the bare key's airline='' would map NRT
        // to "no airline" and exclude it from any airline filter.
        // Resolution: rank by specificity (per-scanner > aggregate)
        // and pick the highest-ranked key per dest_code.
        const cdKeys = Object.keys(hkgJson.cooldown || {});
        const cdRank = (k: string): number => {
          // Per-scanner keys rank higher
          if (k.startsWith('CX:') || k.startsWith('UO:')) return 2;
          const parts = k.split('→');
          if (parts.length >= 3 && (parts[1] === 'CX' || parts[1] === 'UO')) return 2;
          return 1; // bare HKG→DEST
        };
        const cdCandidates = new Map<string, { k: string; cd: CooldownEntry; rank: number; airline: string }>();
        for (const k of cdKeys) {
          const cd = (hkgJson.cooldown || {})[k];
          if (!cd || !cd.ts) continue;
          const m = k.match(/\(([A-Z]{3})\)\s*$/);
          if (!m) continue;
          const destCode = m[1];
          // Parse airline for this key
          let keyAirline = '';
          if (k.startsWith('CX:')) keyAirline = 'CX';
          else if (k.startsWith('UO:')) keyAirline = 'UO';
          if (!keyAirline) {
            const parts = k.split('→');
            if (parts.length >= 3 && (parts[1] === 'CX' || parts[1] === 'UO')) keyAirline = parts[1];
          }
          const rank = cdRank(k);
          const prev = cdCandidates.get(destCode);
          if (!prev || rank > prev.rank) {
            cdCandidates.set(destCode, { k, cd, rank, airline: keyAirline });
          }
        }
        for (const [destCode, { k, cd, airline: candidateAirline }] of cdCandidates) {
          // Hermes 2026-10-18: use the airline that was already computed
          // in the first loop's `cdRank` pass (it's the winner's airline).
          // The previous code re-parsed the key here, which produced
          // empty strings for routes whose cdCandidates key was the
          // infix form (e.g. "HKG→UO→克拉克 (CRK)"). The re-parse logic
          // was identical, but for some reason the result differed —
          // possibly due to a stale closure or a different code path
          // being taken in the bundle. Using the already-computed value
          // sidesteps the issue entirely.
          const airline = candidateAirline;
          if (hkgAlertsMap.has(destCode)) continue;
          hkgAlertsMap.set(destCode, {
            key: k,
            airport: 'HKG',
            dest_code: destCode,
            dest_name: k.replace(/^[A-Z]+:|→[A-Z]+→/g, '').replace(/\s*\([A-Z]{3}\)\s*$/, ''),
            region: null,
            airline,
            price: cd.price ?? 0,
            old_price: null,
            drop_amount: cd.amount ?? null,
            drop_pct: cd.pct ?? null,
            detected_at: cd.ts,
          });
        }
        const szxAlertsMap = new Map<string, SqlAlert>();
        const szxAlertsRanked = new Map<string, { alert: SqlAlert; rank: number }>();
        for (const a of (szxAlertsJson.alerts || [])) {
          const rank = sqlRank(a);
          const prev = szxAlertsRanked.get(a.dest_code);
          if (!prev || rank > prev.rank) {
            szxAlertsRanked.set(a.dest_code, { alert: a, rank });
          }
        }
        for (const { alert } of szxAlertsRanked.values()) {
          szxAlertsMap.set(alert.dest_code, alert);
        }
        for (const k of Object.keys(szxJson.cooldown || {})) {
          const cd = (szxJson.cooldown || {})[k];
          if (!cd || !cd.ts) continue;
          const m = k.match(/\(([A-Z]{3})\)\s*$/);
          if (!m) continue;
          const destCode = m[1];
          let airline = '';
          if (k.startsWith('CX:')) airline = 'CX';
          else if (k.startsWith('UO:')) airline = 'UO';
          if (!airline) {
            const parts = k.split('→');
            if (parts.length >= 3 && parts[1] === 'CX') airline = 'CX';
            else if (parts.length >= 3 && parts[1] === 'UO') airline = 'UO';
          }
          if (szxAlertsMap.has(destCode)) continue;
          szxAlertsMap.set(destCode, {
            key: k,
            airport: 'SZX',
            dest_code: destCode,
            dest_name: k.replace(/^[A-Z]+:|→[A-Z]+→/g, '').replace(/\s*\([A-Z]{3}\)\s*$/, ''),
            region: null,
            airline,
            price: cd.price ?? 0,
            old_price: null,
            drop_amount: cd.amount ?? null,
            drop_pct: cd.pct ?? null,
            detected_at: cd.ts,
          });
        }
        // Hermes 2026-10-14: merge UO + CX drops into hkgDeals so they participate
        // in buildDropList (cooldown override, typical fallback, drop detection)
        // and surface in the airline-filter dropdown. The API already stamps
        // `airline: 'UO' | 'CX'` on each record and preserves the full Deal
        // shape (destination with region, cheapestDates[], etc.). SZX has no
        // airline-specific exports, so we don't merge for SZX.
        const hkgBase = (hkgJson.results || []) as Deal[];
        const uoDrops = ((hkgJson.uoDrops || []) as Deal[]);
        const cxDrops = ((hkgJson.cxDrops || []) as Deal[]);
        // Don't dedupe — if HKG→SYX appears in both the HKG export and the UO
        // export, both rows are kept. The airline filter lets the user pick
        // UO-only, CX-only, or "all". Same destination can show as two cards
        // (e.g. one with airline=CX cheaper, one with airline=UO cheaper) which
        // matches the bot's behavior.
        const // Hermes 2026-10-15: dedupe hkgBase + uoDrops + cxDrops by destination code.
// The same destination can appear in all three lists (e.g. HKG→NGO appears
// in hkgBase, uoDrops, and cxDrops), producing 3 identical cards. The
// cooldown's airline is the authoritative one (it's the airline the bot
// actually alerted on). If none of the candidate deals has a matching
// airline, prefer cxDrops > uoDrops > hkgBase (CX is the dominant scanner).
hkgMerged = (() => {
  // Cooldown's per-destination airline map (derived from the bot's most
  // recent alert for that dest). Hermes 2026-10-18: rank by specificity
  // (per-scanner > aggregate) and keep the highest-ranked entry per
  // dest_code. Otherwise iteration order can pick the bare HKG→DEST
  // key first (airline=''), and the destination's per-scanner alert
  // gets masked.
  const cdAirlineByDest: Record<string, string> = {};
  const cdRankByDest: Record<string, number> = {};
  const cdKeys2 = Object.keys(hkgJson.cooldown || {});
  const cdRank2 = (k: string): number => {
    if (k.startsWith('CX:') || k.startsWith('UO:')) return 2;
    const parts = k.split('→');
    if (parts.length >= 3 && (parts[1] === 'CX' || parts[1] === 'UO')) return 2;
    return 1;
  };
  for (const k of cdKeys2) {
    // Cooldown key shapes: "HKG→UO→CODE", "HKG→CODE", "UO:HKG→CODE",
    // "CX:HKG→CODE". Pull the dest code and the airline.
    let airline = '';
    let bare = k;
    if (k.includes(':')) {
      const [pfx, rest] = k.split(':', 2);
      if (pfx === 'UO' || pfx === 'CX' || pfx === 'HKE') airline = pfx;
      bare = rest;
    }
    const parts = bare.split('→');
    if (parts.length >= 3 && (parts[1] === 'UO' || parts[1] === 'CX' || parts[1] === 'HKE')) {
      airline = parts[1];
    }
    const last = parts[parts.length - 1];
    const m = last.match(/\(([A-Z]{3})\)/);
    if (m) {
      const dest = m[1];
      const rank = cdRank2(k);
      const prevRank = cdRankByDest[dest] ?? 0;
      if (rank > prevRank) {
        cdAirlineByDest[dest] = airline;
        cdRankByDest[dest] = rank;
      }
    }
  }
  // Hermes 2026-10-21: Bug FCO-merge. The previous loop replaced a real
  // hkgBase row with an empty cxDrops stub just because tier(3) > tier(1),
  // even when the cxDrops row had price=0 and cheapestDates=[] (no real
  // data to display). Symptom: FCO has a real -$212/-5.5% in hkgBase but
  // the page ignored it because tier-3 cxDrops FCO has "price 0". Result
  // the row never made it into buildDropList → never rendered. Same trap
  // for any other route where cxDrops has a sentinel row.
  //
  // Guard: only count a row's tier (cxDrops > uoDrops > hkgBase) when it
  // has real data. Empty stubs keep tier 0 and never replace anyone.
  const hasRealData = (d: { price?: number; cheapestDates?: Deal["cheapestDates"] }): boolean => {
    const p = d.price;
    const cd = d.cheapestDates;
    return (typeof p === "number" && p > 0)
      && Array.isArray(cd) && cd.length > 0;
  };
  const tier = (d: { airline?: string; price?: number; cheapestDates?: Deal["cheapestDates"] }): number => {
    if (!hasRealData(d)) return 0; // tier 0 = stub, never wins
    const a = (d.airline || '').toUpperCase();
    if (a === 'CX') return 3;
    if (a === 'UO') return 2;
    return 1;
  };
  const destBest = new Map<string, typeof hkgBase[number]>();
  const all = [...hkgBase, ...uoDrops, ...cxDrops];
  for (const d of all) {
    const code = d.destination?.code;
    if (!code) continue;
    const prev = destBest.get(code);
    if (!prev) { destBest.set(code, d); continue; }
    const codeMatchCd = cdAirlineByDest[code];
    const prevMatch = codeMatchCd && (prev.airline || '').toUpperCase() === codeMatchCd;
    const curMatch  = codeMatchCd && (d.airline     || '').toUpperCase() === codeMatchCd;
    if (curMatch && !prevMatch && hasRealData(d)) { destBest.set(code, d); continue; }
    if (curMatch === prevMatch && hasRealData(d) && tier(d) > tier(prev)) destBest.set(code, d);
  }
  return Array.from(destBest.values());
})();
        setHkgDeals(hkgMerged);
        setSzxDeals((szxJson.results || []) as Deal[]);
        setHkgCooldown(hkgJson.cooldown || {});
        setSzxCooldown(szxJson.cooldown || {});
        setHkgGenerated(hkgJson.generated || '');
        setSzxGenerated(szxJson.generated || '');
        setHkgAlerts(hkgAlertsMap);
        setSzxAlerts(szxAlertsMap);
      } catch (e) {
        if (!cancelled) setFetchError(e instanceof Error ? e.message : String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    load();
    // Hermes 2026-07-09: dropped 90s → 20s so drops appear on the page within
    // ~30 s of the export cycle (was 5+ min). The /api/deals cache layer
    // already short-circuits redundant upstream fetches, so 20 s is cheap.
    //
    // Hermes 2026-10-23: poll only while the tab is actually visible.
    //
    // A hidden tab polling every 20s is pure waste — the user cannot see the
    // result. Each poll fires 4 API calls; with the /api/alerts + /api/gflights
    // routes now CDN-cacheable most of those are edge hits, but the FIRST
    // poll after every 60s edge-cache expiry still costs a Lambda invocation.
    // Background tabs were the single biggest avoidable source of invocations
    // against the 1,000,000/month Hobby allowance.
    //
    // Visible-tab behaviour is unchanged: still a fresh fetch every 20s.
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
  }, []);

  // Process both files once. Pass cooldown map so routes whose current
  // baseline caught up (dropAmount=0) but that have a recent alert can still
  // show the last-alerted drop data — matching the Telegram 📌 持續跌價 view.
  const hkgRows = useMemo(
    () => buildDropList(hkgDeals, 'HKG', hkgCooldown, hkgAlerts),
    [hkgDeals, hkgCooldown, hkgAlerts],
  );
  const szxRows = useMemo(
    () => buildDropList(szxDeals, 'SZX', szxCooldown, szxAlerts),
    [szxDeals, szxCooldown, szxAlerts],
  );

  const rows = departure === 'HKG' ? hkgRows : szxRows;
  const currentGenerated = departure === 'HKG' ? hkgGenerated : szxGenerated;

  const szxEmpty = szxRows.length === 0;

  // Compute the set of airlines that currently have at least one drop,
  // ordered by frequency (most-frequent first). Used to render the
  // multi-airline chip row.
  const airlineOptions = useMemo(() => {
    const counts = new Map<string, number>();
    for (const r of rows) {
      const code = (r.cheapestDate.airline || '').replace(/^_/, '').toUpperCase();
      if (!code || code === 'UNKNOWN') continue;
      counts.set(code, (counts.get(code) || 0) + 1);
    }
    return [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }, [rows]);

  const renderedRows = useMemo(() => {
    let copy = [...rows];
    // Hermes 2026-10-15: per-scanner airline filter. The legacy filter
    // (cheapestDate.airline === filter) was the wrong axis — it conflated
    // "this route has a CX flight option" with "this route was alerted by
    // the CX scanner". With the new SQL alerts (key
    // "YYYYMMDD{airport}{airline}alert{dest}", e.g. "20261015HKCXalertNGO"),
    // Hermes 2026-10-18: airline filter checks the alerts map (built
    // from SQL + cooldown backfill, see data-load useEffect). This
    // matches the bot's per-airport block exactly: the CX tab shows
    // only routes whose alert's `airline === 'CX'` (i.e. the CX
    // scanner specifically detected them), not every row that
    // happens to have a CX cheapest flight option. Backfilled from
    // the cooldown's per-scanner keys (CX:HKG→CODE, UO:HKG→CODE),
    // so the filter keeps working even when the SQL alerts table
    // is empty (Bug T).
    const activeAlerts = departure === 'HKG' ? hkgAlerts : szxAlerts;
    if (airlineFilter) {
      copy = copy.filter((r) => {
        const alert = activeAlerts.get(r.destCode);
        return alert && alert.airline === airlineFilter;
      });
    }
    // Hermes 2026-10-15: page only shows 持續跌價 entries (cooldown-marked),
    // matching the Telegram bot's 持續跌價 section exactly.
    copy = copy.filter((r) => r.comparisonSource === 'cooldown');
    if (sortMode === 'recency') {
      // Hermes 2026-09-29: include pendingFirstSeen in recency sort so the
      // "newest first" list still orders correctly now that most routes use
      // pendingFirstSeen instead of firstDetected.
      // Hermes 2026-10-15: third-tier fallback to currentGenerated. CX/UO
      // export rows never set firstDetected or pendingFirstSeen, so without
      // this they all sat at -Infinity and floated to the bottom even when
      // their fallback "更新時間" was 5 seconds old. Using the same fallback
      // chain as the display label keeps the sort and the visible label in
      // sync.
      copy.sort((a, b) => {
        const ta = (a.firstDetected ?? a.pendingFirstSeen ?? currentGenerated)
          ? Date.parse((a.firstDetected ?? a.pendingFirstSeen ?? currentGenerated) as string)
          : -Infinity;
        const tb = (b.firstDetected ?? b.pendingFirstSeen ?? currentGenerated)
          ? Date.parse((b.firstDetected ?? b.pendingFirstSeen ?? currentGenerated) as string)
          : -Infinity;
        return tb - ta;
      });
    } else {
      copy.sort((a, b) => b.dropPct - a.dropPct);
    }
    return copy;
  }, [rows, sortMode, airlineFilter, currentGenerated, departure, hkgAlerts, szxAlerts]);

  // Stats
  const stats = useMemo(() => {
    if (renderedRows.length === 0) return null;
    const totalSaved = renderedRows.reduce((s, r) => s + r.dropAmount, 0);
    const biggest = renderedRows[0];
    const avg = renderedRows.reduce((s, r) => s + r.dropPct, 0) / renderedRows.length;
    return { totalSaved, biggest, avg: Math.round(avg) };
  }, [renderedRows]);

  return (
    <div className="min-h-screen bg-background py-8">
      <div className="mx-auto max-w-5xl px-4">
        {/* Back button */}
        <div className="mb-3">
          <Link
            href="/"
            className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground transition-colors"
          >
            <ArrowLeft className="h-4 w-4" />
            返回主頁
          </Link>
        </div>

        {/* Header */}
        <div className="mb-4 text-center">
          <h1 className="text-3xl font-bold tracking-tight text-foreground">🔥 今日劈價</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            對比昨日最低價 · 顯示實際跌價嘅航線 · 按跌幅 % 排序
          </p>
          {currentGenerated && (
            <p className="mt-1 text-xs text-muted-foreground/80 inline-flex items-center gap-1">
              <Clock className="h-3 w-3" />
              最後更新：{formatAlertTime(currentGenerated) || currentGenerated.slice(0, 16).replace('T', ' ')}
            </p>
          )}
        </div>

        {/* Departure + sort tabs */}
        <div className="mb-6 flex flex-col sm:flex-row items-center justify-center gap-3">
          <div className="inline-flex rounded-lg border border-border bg-card p-1 gap-1">
            {(['HKG', 'SZX'] as Departure[]).map((d) => (
              <button
                key={d}
                onClick={() => setDeparture(d)}
                className={`px-4 py-2 rounded-md text-sm font-medium transition-all ${
                  departure === d
                    ? 'bg-primary text-primary-foreground shadow-sm'
                    : 'text-muted-foreground hover:text-foreground hover:bg-muted'
                }`}
              >
                {d === 'HKG' ? '🛫 香港 HKG' : '🛫 深圳 SZX'}
              </button>
            ))}
          </div>
          {/* Sort toggle — only meaningful when there are rows */}
          {renderedRows.length > 0 && (
            <div className="inline-flex rounded-lg border border-border bg-card p-1 gap-1">
              <button
                onClick={() => setSortMode('discount')}
                className={`px-3 py-2 rounded-md text-xs font-medium transition-all ${
                  sortMode === 'discount'
                    ? 'bg-primary text-primary-foreground shadow-sm'
                    : 'text-muted-foreground hover:text-foreground hover:bg-muted'
                }`}
                title="按跌幅百分比由大到小"
              >
                🔥 最大跌幅
              </button>
              <button
                onClick={() => setSortMode('recency')}
                className={`px-3 py-2 rounded-md text-xs font-medium transition-all ${
                  sortMode === 'recency'
                    ? 'bg-primary text-primary-foreground shadow-sm'
                    : 'text-muted-foreground hover:text-foreground hover:bg-muted'
                }`}
                title="按首次發現時間由新到舊"
              >
                🕒 最新
              </button>
            </div>
          )}
          {/* Hermes 2026-10-18: airline filter as a dropdown.
              Hermes 2026-10-18 revert: user preferred the previous
              dropdown. Chip pills looked like nav buttons. Restoring
              the <select>. Also: always render the dropdown when
              airlineOptions is non-empty (drop the renderedRows guard),
              so the user can always switch back to 全部 even if the
              current filter is empty. */}
          {airlineOptions.length > 0 && (
            <div className="flex items-center gap-2">
              <label
                htmlFor="airline-filter-deals"
                className="text-sm text-muted-foreground shrink-0"
              >
                ✈️ 航空公司:
              </label>
              <select
                id="airline-filter-deals"
                value={airlineFilter ?? '__all__'}
                onChange={(e) =>
                  setAirlineFilter(
                    e.target.value === '__all__' ? null : e.target.value,
                  )
                }
                className="h-9 rounded-md border border-input bg-background px-3 text-sm shadow-sm focus:outline-none focus:ring-2 focus:ring-sky-500/40 max-w-xs"
              >
                <option value="__all__">全部</option>
                {airlineOptions.map(([code]) => (
                  <option key={code} value={code}>
                    {/* Hermes 2026-10-19: user wants Chinese only — no English
                        code, no count. The IATA code stays as the option's
                        value so the filter logic still works. Counts were
                        the per-airline *drop* count (UO=20), which
                        confused the user because the filtered page only
                        shows UO持續跌價=7. Removing for clarity. */}
                    {AIRLINE_NAMES[code] || code}
                  </option>
                ))}
              </select>
            </div>
          )}
        </div>

        {/* Empty state for SZX */}
        {departure === 'SZX' && szxEmpty ? (
          <Card className="border-dashed">
            <CardContent className="py-16 text-center">
              <div className="text-4xl mb-3">{loading ? '⏳' : '⏳'}</div>
              <p className="text-lg font-medium text-foreground">
                {fetchError ? '無法載入劈價數據' : loading ? '載入中…' : 'SZX 劈價數據準備中'}
              </p>
              <p className="text-sm text-muted-foreground mt-2">
                {fetchError
                  ? `錯誤：${fetchError}`
                  : loading
                    ? '從 NAS 取得最新價格中…'
                    : 'SZX 數據累積中，下一次更新後即可顯示劈價列表。'}
                {!loading && !fetchError && <><br />預計 1-2 日內可見數據。</>}
              </p>
              <div className="mt-4 text-xs text-muted-foreground">
                💡 HKG 已有 {hkgRows.length} 個劈價航線
              </div>
            </CardContent>
          </Card>
        ) : renderedRows.length === 0 ? (
          <Card className="border-dashed">
            <CardContent className="py-16 text-center">
              <div className="text-4xl mb-3">{loading ? '⏳' : fetchError ? '⚠️' : '📈'}</div>
              <p className="text-lg font-medium text-foreground">
                {fetchError ? '無法載入劈價數據' : loading ? '載入中…' : '今日無劈價'}
              </p>
              <p className="text-sm text-muted-foreground mt-2">
                {fetchError
                  ? `錯誤：${fetchError}`
                  : loading
                    ? '從 NAS 取得最新價格中…'
                    : airlineFilter
                      ? `已篩選 ${airlineLabel(airlineFilter)} (${airlineFilter}) · 喺上面 dropdown 揀「全部」返去。`
                      : '所有航線價格都比昨日高或持平，無可顯示嘅劈價。'}
              </p>
            </CardContent>
          </Card>
        ) : (
          <>
            {/* Stats summary */}
            {stats && (
              <div className="mb-5 grid grid-cols-3 gap-3 sm:gap-4">
                <div className="rounded-lg border border-border bg-card p-3 text-center">
                  <div className="text-2xl font-bold text-emerald-600">{renderedRows.length}</div>
                  <div className="text-xs text-muted-foreground">劈價航線</div>
                </div>
                <div className="rounded-lg border border-border bg-card p-3 text-center">
                  <div className="text-2xl font-bold text-emerald-600">${stats.totalSaved.toLocaleString()}</div>
                  <div className="text-xs text-muted-foreground">總共慳到</div>
                </div>
                <div className="rounded-lg border border-border bg-card p-3 text-center">
                  <div className="text-2xl font-bold text-orange-500">-{stats.avg}%</div>
                  <div className="text-xs text-muted-foreground">平均跌幅</div>
                </div>
              </div>
            )}

            {/* Hermes 2026-09-29: pending section removed. The detail scanner no
                longer runs, so "⏳ 掃描中" never transitions to confirmed.
                buildDropList backfills typical-comparison rows directly so all
                deals appear in the unified list below. */}

            {/* Drop list */}
            <div className="space-y-3">
              {renderedRows.map((r, idx) => {
                const h = heat(r.dropPct);
                const dateLabel = `${r.cheapestDate.year}年${r.cheapestDate.month}月${r.cheapestDate.day}日`;
                // Hermes 2026-09-29: prefer detail-scanner firstDetected,
                // fall back to calendar-scanner pendingFirstSeen so every
                // card shows a consistent "首次發現" timestamp.
                // Hermes 2026-10-15: third-tier fallback to the response's
                // `generated` timestamp. CX/UO export rows never set
                // firstDetected or pendingFirstSeen (the airline exporter
                // only knows price+date, not first-seen), so without this
                // every CX/UO card showed "首次發現：等待首次掃描" even though
                // the data is fresh. Using the export's generated time gives
                // an honest "updated 2 minutes ago" label instead of an
                // alarming "waiting" placeholder.
                const detectedAt = r.firstDetected
                  ?? r.pendingFirstSeen
                  ?? (currentGenerated || null);
                const alertLabel = formatAlertTime(detectedAt);
                const isFallback = !r.firstDetected && !r.pendingFirstSeen;
                return (
                  <Link
                    key={`${r.departure}-${r.route}-${idx}`}
                    href={`/route/${r.destCode}?dep=${r.departure}`}
                    className="block group"
                  >
                    <Card className="transition-all hover:border-orange-500/50 hover:shadow-lg hover:shadow-orange-500/10">
                      <CardContent className="p-4">
                        <div className="flex items-start gap-4">
                          {/* Heat icon */}
                          <div className="shrink-0 text-2xl select-none pt-1" aria-label={h.label}>
                            {h.emoji}
                          </div>

                          {/* Main info */}
                          <div className="flex-1 min-w-0">
                            <div className="flex items-start justify-between gap-2 flex-wrap">
                              <div className="min-w-0">
                                <div className="flex items-center gap-2 flex-wrap">
                                  <span className="text-lg font-bold text-foreground">{fixCityName(r.destName)}</span>
                                  <Badge variant="outline" className={`text-xs ${regionColors[r.region] || regionColors['其他']}`}>
                                    {r.region}
                                  </Badge>
                                </div>
                                <div className="text-xs text-muted-foreground mt-1">
                                  <span className="mr-2">{r.route}</span>
                                  {r.cheapestDate.airline && (
                                    <span className="mr-2">✈️ {String(r.cheapestDate.airline).replace(/^_/, '')}</span>
                                  )}
                                  {r.cheapestDate.dep_time && (
                                    <span className="mr-2">🕒 {r.cheapestDate.dep_time}</span>
                                  )}
                                  {stopsLabel(r.cheapestDate.stops, r.cheapestDate.return_stops) && (
                                    <span className="mr-2">{stopsLabel(r.cheapestDate.stops, r.cheapestDate.return_stops)}</span>
                                  )}
                                  {r.cheapestDate.stay && (
                                    <span>📅 {r.cheapestDate.stay} 日</span>
                                  )}
                                </div>
                                <div className="text-xs text-muted-foreground mt-0.5">
                                  最平出發：{dateLabel}
                                </div>
                              </div>

                              {/* Price comparison */}
                              <div className="text-right shrink-0">
                                <div className="flex items-baseline gap-2 justify-end">
                                  <span className="text-xs text-muted-foreground line-through">
                                    ${r.oldPrice.toLocaleString()}
                                  </span>
                                  <span className="text-xs text-muted-foreground">→</span>
                                  <span className="text-2xl font-bold text-emerald-600">
                                    ${r.newPrice.toLocaleString()}
                                  </span>
                                </div>
                                {/* Hermes 2026-09-29: prominent $ drop with source label.
                                    'yesterday' → "昨日" (real Y/D movement from history.1d)
                                    'typical'   → "比一般價" (destination typicalPrice baseline)
                                    'cooldown'  → "持續跌價" (last Telegram-alerted fingerprint,
                                                   matches the 📌 持續跌價 section on Telegram) */}
                                <div className="mt-1 flex items-center justify-end gap-1.5">
                                  <Badge className={`text-xs font-bold ${h.cls}`}>
                                    {r.comparisonSource === 'yesterday' ? '昨日'
                                      : r.comparisonSource === 'cooldown' ? '持續跌價'
                                      : '比一般價'}
                                    {' '}-${r.dropAmount.toLocaleString()}
                                    <span className="opacity-80"> · -{r.dropPct}%</span>
                                  </Badge>
                                </div>
                                {r.comparisonSource === 'yesterday' && r.discountVsTypical !== undefined && r.discountVsTypical > 0 && (
                                  <div className="text-[10px] text-muted-foreground mt-1">
                                    比一般價平 {r.discountVsTypical}%
                                  </div>
                                )}
                              </div>
                            </div>
                            {/* Hermes 2026-09-29: always render the alert-time row.
                                Previously the whole row was hidden when firstDetected
                                was null, leaving some cards without a timestamp.
                                Now we always show "首次發現：" + a fallback label so
                                every card looks consistent. */}
                            <div className="mt-2 pt-2 border-t border-border/50 flex items-center gap-1 text-[11px] text-muted-foreground">
                              <Clock className="h-3 w-3" />
                              {detectedAt ? (
                                <>
                                  首次發現：{alertLabel}
                                  <span className="text-muted-foreground/60 ml-1">
                                    ({new Date(detectedAt).toLocaleString('zh-HK', {
                                      month: 'numeric', day: 'numeric',
                                      hour: '2-digit', minute: '2-digit',
                                    })})
                                  </span>
                                </>
                              ) : (
                                <span className="text-muted-foreground/60">
                                  首次發現：等待首次掃描
                                </span>
                              )}
                            </div>
                          </div>
                        </div>
                      </CardContent>
                    </Card>
                  </Link>
                );
              })}
            </div>

            {/* Footer note */}
            <p className="mt-6 text-center text-xs text-muted-foreground">
              * 「昨日」標記係由系統記錄嘅歷史價格直接比較 · 「比一般價」係同目的地典型價比較 · 頁面每 20 秒自動刷新
            </p>
          </>
        )}
      </div>
    </div>
  );
}
