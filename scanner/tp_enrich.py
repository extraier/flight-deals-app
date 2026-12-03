#!/usr/bin/env python3
"""Fill missing per-date flight details from the Travelpayouts fares DB.

Why (2026-12-04): the Google detail scanners have been off since early
August, so every cheapestDates[] row in all_dates*.json has flight=None
and the site shows no airline / times / direct flag. The Travelpayouts
poller (/home/openclaw/travelpayouts/poll_fares.py, cron 06:00 + 18:00 HKT)
already stores airline, flight number, departure times and transfers for
~20k round-trip fares. This module attaches that data to dates that have
no Google detail, without touching the calendar price.

Safety rules, so a different itinerary is never shown as "the" flight:
  * same origin, same destination (airport or city code), same departure
    date AND same return date as the calendar row;
  * Travelpayouts price within MAX_PRICE_GAP of the calendar price;
  * fetched within MAX_AGE_DAYS;
  * rows that already have Google detail are left alone;
  * every attached block carries source='travelpayouts' plus its own
    price and fetched_at, so the UI can label it.

Read-only on the DB (mode=ro). Any error -> returns 0 and leaves the
export unchanged; the caller must never fail because of this module.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone

DEFAULT_DB = os.environ.get(
    'TP_FARES_DB', '/volume1/flight-scanner/travelpayouts/travelpayouts_fares.db')
MAX_PRICE_GAP = float(os.environ.get('TP_MAX_PRICE_GAP', '0.15'))
MAX_AGE_DAYS = int(os.environ.get('TP_MAX_AGE_DAYS', '7'))

# Travelpayouts often stores the metro code. Map scanner airport -> city.
AIRPORT_TO_CITY = {
    'NRT': 'TYO', 'HND': 'TYO', 'KIX': 'OSA', 'ITM': 'OSA',
    'ICN': 'SEL', 'GMP': 'SEL', 'TPE': 'TPE', 'TSA': 'TPE',
    'PVG': 'SHA', 'SHA': 'SHA', 'PEK': 'BJS', 'PKX': 'BJS',
    'CTS': 'SPK', 'NGO': 'NGO', 'BKK': 'BKK', 'DMK': 'BKK',
    'LHR': 'LON', 'LGW': 'LON', 'CDG': 'PAR', 'ORY': 'PAR',
    'JFK': 'NYC', 'EWR': 'NYC', 'ORD': 'CHI', 'FCO': 'ROM',
    'CGK': 'JKT', 'KUL': 'KUL', 'SIN': 'SIN', 'DXB': 'DXB',
    'YVR': 'YVR', 'SFO': 'SFO', 'LAX': 'LAX', 'SEA': 'SEA',
    'MEL': 'MEL', 'SYD': 'SYD', 'AKL': 'AKL', 'DPS': 'DPS',
}

# Column name candidates; the poller's schema is introspected at runtime.
_COLS = {
    'origin': ['origin'],
    'destination': ['destination'],
    'origin_airport': ['origin_airport'],
    'destination_airport': ['destination_airport'],
    'departure_at': ['departure_at'],
    'return_at': ['return_at'],
    'one_way': ['one_way'],
    'price': ['price', 'value'],
    'airline': ['airline'],
    'flight_number': ['flight_number', 'flight_no'],
    'transfers': ['transfers'],
    'return_transfers': ['return_transfers'],
    'fetched_at': ['fetched_at', 'updated_at'],
}
_REQUIRED = ('origin', 'destination', 'departure_at', 'return_at', 'price')


def _hhmm(iso: str | None) -> str:
    """'2027-01-09T16:50:00+08:00' -> '16:50' (local time as stored)."""
    if not iso or 'T' not in iso:
        return ''
    return iso.split('T', 1)[1][:5]


def _parse_utc(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _flight_no(airline: str, num) -> str:
    if num in (None, ''):
        return ''
    s = str(num)
    return s if s[:2].isalpha() and s[:2].upper() == (airline or '')[:2].upper() else f'{airline}{s}'


def _load(conn, origin: str, now: datetime):
    have = {r[1] for r in conn.execute('PRAGMA table_info(fares)')}
    col = {k: next((c for c in v if c in have), None) for k, v in _COLS.items()}
    if any(col[k] is None for k in _REQUIRED):
        return {}
    sel = [f'{col[k]} AS {k}' if col[k] else f'NULL AS {k}' for k in _COLS]
    where = [f"{col['origin']} = ?"]
    if col['one_way']:
        where.append(f"COALESCE({col['one_way']}, 0) = 0")
    sql = f"SELECT {', '.join(sel)} FROM fares WHERE {' AND '.join(where)}"
    cutoff = now - timedelta(days=MAX_AGE_DAYS)
    index: dict[tuple, list[dict]] = {}
    for row in conn.execute(sql, (origin,)):
        r = dict(zip(_COLS.keys(), row))
        fetched = _parse_utc(r['fetched_at'])
        if col['fetched_at'] and (fetched is None or fetched < cutoff):
            continue
        dep, ret = str(r['departure_at'])[:10], str(r['return_at'])[:10]
        for dest in {r['destination'], r['destination_airport']} - {None, ''}:
            index.setdefault((dest, dep, ret), []).append(r)
    return index


def _match(index, dest: str, dep: str, ret: str, price: float):
    city = AIRPORT_TO_CITY.get(dest, dest)
    cands = list(index.get((dest, dep, ret), []))
    if city != dest:
        cands += index.get((city, dep, ret), [])
    # Prefer an exact airport match over a city-code match.
    best = None
    for r in cands:
        try:
            p = float(r['price'])
        except (TypeError, ValueError):
            continue
        if price and abs(p - price) / price > MAX_PRICE_GAP:
            continue
        key = (r['destination_airport'] != dest, abs(p - price))
        if best is None or key < best[0]:
            best = (key, r, p)
    return best


def enrich(output: list, origin: str, db_path: str = DEFAULT_DB,
           now: datetime | None = None, log=print) -> int:
    """Mutate output[*].cheapestDates[*] in place. Returns rows enriched."""
    now = now or datetime.now(timezone.utc)
    try:
        conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True, timeout=5)
    except sqlite3.Error as e:
        log(f'[tp_enrich] skip: cannot open {db_path}: {e}')
        return 0
    try:
        index = _load(conn, origin, now)
        filled = 0
        for route in output:
            dest = (route.get('destination') or {}).get('code') or \
                str(route.get('route', '')).split('→')[-1]
            for cd in route.get('cheapestDates') or []:
                if cd.get('flight'):
                    continue
                try:
                    dep_d = datetime(cd['year'], cd['month'], cd['day'])
                    stay = int(cd.get('stay') or 0)
                except (KeyError, TypeError, ValueError):
                    continue
                if stay <= 0:
                    continue
                dep = dep_d.strftime('%Y-%m-%d')
                ret = (dep_d + timedelta(days=stay)).strftime('%Y-%m-%d')
                m = _match(index, dest, dep, ret, float(cd.get('price') or 0))
                if not m:
                    continue
                _, r, p = m
                airline = r['airline'] or ''
                out_tr = r['transfers']
                ret_tr = r['return_transfers']
                cd['flight'] = {
                    'airline': airline,
                    'flight_no': _flight_no(airline, r['flight_number']),
                    'dep_time': _hhmm(r['departure_at']),
                    'arr_time': '',
                    'return_airline': airline,
                    'return_flight': '',
                    'return_dep_time': _hhmm(r['return_at']),
                    'return_arr_time': '',
                    'ret_date': ret,
                    'stops': out_tr,
                    'return_stops': ret_tr,
                    'direct': out_tr == 0 and ret_tr in (0, None),
                    'source': 'travelpayouts',
                    'source_price': p,
                    'source_fetched_at': r['fetched_at'],
                }
                filled += 1
        log(f'[tp_enrich] {origin}: filled {filled} dates from Travelpayouts')
        return filled
    except sqlite3.Error as e:
        log(f'[tp_enrich] skip: {e}')
        return 0
    finally:
        conn.close()
