#!/usr/bin/env python3
"""Daytime re-check of each route's cheapest date with fli 0.11.1 (Claude Code, 2026-12-15).

Loads ONE public Google Flights page per route and keeps only useful fields:
cheapest flight, cheapest non-stop, usual price range, 61-day price history and
cheaper nearby dates. Runs from its own folder with its own fli copy (PYTHONPATH),
so the scanner's fli 0.9.0 is untouched. TRIAL: writes only to its own files; it
does not touch the database or the site.

  page_check.py --limit 12 --gap 300 [--origin HKG,SZX]
"""
import argparse, json, os, random, sys, time
from datetime import datetime, timedelta, timezone

HKT = timezone(timedelta(hours=8))
DATA = os.environ.get('PAGE_CHECK_DATA', '/data')
OUT = os.path.join(DATA, '.page_details.jsonl')
OUTCOMES = os.path.join(DATA, '.scan_outcomes.jsonl')
LOCK = os.path.join(DATA, '.page_check.pid')
SOURCES = {'HKG': 'all_dates.json', 'SZX': 'all_dates_szx.json'}
MAX_FAILS = 2  # stop after this many refused pages in a row


def now():
    return datetime.now(HKT).isoformat(timespec='seconds')


def append(path, rec):
    with open(path, 'a') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def targets(origins):
    """Cheapest date of every route, least recently checked first."""
    seen = {}
    if os.path.exists(OUT):
        for line in open(OUT):
            try:
                r = json.loads(line); seen[r['route']] = r['checked_at']
            except (ValueError, KeyError):
                pass
    out = []
    for o in origins:
        d = json.load(open(os.path.join(DATA, SOURCES[o])))
        rows = d if isinstance(d, list) else d['results']
        for r in rows:
            c = (r.get('cheapestDates') or [None])[0]
            if not c or not c.get('stay'):
                continue
            dep = datetime(c['year'], c['month'], c['day'])
            if dep.date() <= datetime.now(HKT).date():
                continue
            out.append({'route': r['route'], 'dep': dep.strftime('%Y-%m-%d'),
                        'ret': (dep + timedelta(days=c['stay'])).strftime('%Y-%m-%d'),
                        'calendar_price': c['price'], 'calendar_seen_utc': c.get('last_verified')})
    random.shuffle(out)
    out.sort(key=lambda t: seen.get(t['route'], ''))
    return out


def flight(x):
    a, b = x.legs[0], x.legs[-1]
    return {'price': x.price, 'airline': x.primary_airline_name or a.airline.value,
            'codes': [l.airline.name.lstrip('_') + l.flight_number for l in x.legs],
            'dep': a.departure_datetime.isoformat(timespec='minutes'),
            'arr': b.arrival_datetime.isoformat(timespec='minutes'),
            'stops': x.stops, 'minutes': x.duration, 'aircraft': a.aircraft}


def num(v):
    return v[1] if isinstance(v, list) and len(v) > 1 else None


def other_airports(x):
    out = []
    if isinstance(x, list):
        if (len(x) > 2 and isinstance(x[0], str) and len(x[0]) == 3 and x[0].isupper()
                and isinstance(x[2], list) and x[2] and num(x[2][0])):
            return [{'airport': x[0], 'price': num(x[2][0])}]
        for y in x:
            out += other_airports(y)
    return out


def extract(p, parse):
    rows = []
    for i in (2, 3):
        block = p[i] if len(p) > i and isinstance(p[i], list) and p[i] else None
        for row in (block[0] if block and isinstance(block[0], list) else []):
            try:
                rows.append(parse(row))
            except Exception:
                continue
    rows = [x for x in rows if x.legs]
    priced = sorted((x for x in rows if x.price), key=lambda x: (x.price, x.stops, x.duration))
    direct = [x for x in priced if x.stops == 0]
    rec = {'flights': len(rows), 'no_price': sorted({x.primary_airline_name or '?' for x in rows if not x.price}),
           'cheapest': flight(priced[0]) if priced else None,
           'cheapest_direct': flight(direct[0]) if direct else None}
    ins = p[5] if len(p) > 5 and isinstance(p[5], list) else None
    if ins:
        rec['usual_low'], rec['usual_high'] = (num(ins[4]), num(ins[5])) if len(ins) > 5 else (None, None)
        try:
            rec['history'] = [[datetime.fromtimestamp(t / 1000, HKT).strftime('%Y-%m-%d'), v] for t, v in ins[10][0]]
        except (IndexError, TypeError, ValueError):
            rec['history'] = []
    near = []
    try:
        for n in p[6][0]:
            near.append({'dep': n[0], 'ret': n[1], 'price': n[2][0][1]})
    except (IndexError, TypeError):
        pass
    rec['nearby'] = near
    # When Google has no result for the airport it offers other airports instead.
    rec['other_airports'] = other_airports(p[6]) if len(p) > 6 else []
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=12)
    ap.add_argument('--gap', type=int, default=300)
    ap.add_argument('--origin', default='HKG,SZX')
    ap.add_argument('--routes', default='', help='only these, e.g. SZX-PUS,SZX-DEL')
    a = ap.parse_args()
    try:
        pid = int(open(LOCK).read()); os.kill(pid, 0); print('already running', pid); return
    except (OSError, ValueError):
        pass
    open(LOCK, 'w').write(str(os.getpid()))
    import importlib.metadata as md
    import fli.search._tfs as tfs
    from fli.core.parsers import resolve_enum
    from fli.models import Airport
    from fli.models.google_flights.base import FlightSegment, PassengerInfo, TripType
    from fli.models.google_flights.dates import DateSearchFilters
    from fli.search._decoders import parse_flight_row
    from fli.search.client import get_client
    ver = md.version('flights')
    if not hasattr(tfs, 'fetch_payload'):
        sys.exit(f'wrong fli version {ver}')
    print(now(), 'fli', ver, flush=True)
    client = get_client()
    fails = 0
    todo = targets([o for o in a.origin.split(',') if o in SOURCES])
    if a.routes:
        want = [r.replace('-', '→') for r in a.routes.split(',')]
        todo = [t for t in todo if t['route'] in want]
    for n, t in enumerate(todo[:a.limit]):
        if n:
            time.sleep(a.gap * random.uniform(0.8, 1.3))
        o, d = (resolve_enum(Airport, c) for c in t['route'].split('→'))
        f = DateSearchFilters(trip_type=TripType.ROUND_TRIP, passenger_info=PassengerInfo(), flight_segments=[
            FlightSegment(departure_airport=[[o, 0]], arrival_airport=[[d, 0]], travel_date=t['dep']),
            FlightSegment(departure_airport=[[d, 0]], arrival_airport=[[o, 0]], travel_date=t['ret'])],
            from_date=t['dep'], to_date=t['dep'],
            duration=(datetime.fromisoformat(t['ret']) - datetime.fromisoformat(t['dep'])).days)
        rec, why = None, None
        try:  # one request, no retries: a refusal must not be hammered
            r = client.get(tfs.page_url(tfs.build_tfs(f, travel_dates=[t['dep'], t['ret']]), 'HKD', 'zh-TW', 'HK'),
                           impersonate='chrome', allow_redirects=True)
            r.raise_for_status()
            p = tfs.extract_payload(r.text)
            if p is None:
                why = tfs._blocked_page_reason(r) or 'no payload'
            else:
                rec = extract(p, parse_flight_row)
        except Exception as e:
            why = f'{type(e).__name__}: {str(e)[:120]}'
        outcome = 'throttle' if rec is None else 'ok' if rec['cheapest'] else 'no_price'
        append(OUTCOMES, {'t': now(), 'api': f'page-{ver}', 'kind': 'page', 'ip': 'nas', 'route': t['route'], 'outcome': outcome})
        if rec is None:
            fails += 1
            print(now(), t['route'], 'FAILED', why, flush=True)
            if fails >= MAX_FAILS:
                print('stopping: refused twice in a row', flush=True); break
            continue
        fails = 0
        append(OUT, {**t, 'checked_at': now(), **rec})
        c, dr = rec['cheapest'], rec['cheapest_direct']
        print(now(), t['route'], t['dep'], 'calendar', t['calendar_price'], '-> page', c and (c['price'], c['airline'], c['codes'], c['dep'][11:], c['stops']),
              '| direct', dr and (dr['price'], dr['airline'], dr['dep'][11:]), '| usual', rec.get('usual_low'), rec.get('usual_high'),
              '| hist', len(rec.get('history', [])), '| nearby', rec['nearby'][:1], '| other airports', rec['other_airports'], flush=True)
    os.remove(LOCK)
    print('PAGE_CHECK_DONE', flush=True)


if __name__ == '__main__':
    main()
