#!/usr/bin/env python3
"""All-day page check of each route's cheapest date with fli 0.11.1 (Claude Code, 2026-12-15).

Loads ONE public Google Flights page per check and logs the useful fields to
/data/.page_details.jsonl; page_overlay.py applies them to the HKG, SZX, UO and CX
exports. Runs from its own folder with its own fli copy (PYTHONPATH), so the
scanner's fli 0.9.0 is untouched. Started by fli_queue_orchestrator.py.

Pace: one page every ~30 min, paused 01:30-08:30 HKT while the calendar scan uses
the same IP. Two refused pages in a row -> rest 1h; each further refusal -> 2h, then
4h. The pace is read from the outcome log, so a restart does not cut a rest short.
Order (Roger, 16 Dec): each UO then CX route once a week on its own cheapest date, because their
calendar prices are the oldest; then routes with a price drop (daily); then the rest of SZX, HKG.
"""
import argparse, fcntl, json, os, random, sys, time
from datetime import datetime, timedelta, timezone

HKT = timezone(timedelta(hours=8))
DATA = os.environ.get('PAGE_CHECK_DATA', '/data')
OUT = os.path.join(DATA, '.page_details.jsonl')
OUTCOMES = os.path.join(DATA, '.scan_outcomes.jsonl')
LOCK = os.path.join(DATA, '.page_check.lock')
SOURCES = ('UO', 'CX', 'SZX', 'HKG')
OWN_PASS = ('UO', 'CX')   # a check made for another source does not count as theirs
RESTS = (3600, 7200, 14400)
DAY_HOURS = 20       # at most one page per route within this time
PASS_HOURS = 168     # routes without a drop: same date at most once in this time


def now():
    return datetime.now(HKT).isoformat(timespec='seconds')


def append(path, rec):
    with open(path, 'a') as f:
        f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def tail(path, size=400000):
    """Parsed records from the end of a JSON-lines file."""
    out = []
    try:
        with open(path, 'rb') as f:
            f.seek(max(0, os.path.getsize(path) - size))
            lines = f.read().decode('utf-8', 'ignore').splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def recent():
    """Age in hours of the last check per (route, dep, ret) and per route, and checks per route this week."""
    dates, routes, count = {}, {}, {}
    for r in tail(OUT, 4000000):
        try:
            age = (datetime.now(HKT) - datetime.fromisoformat(r['checked_at'])).total_seconds() / 3600
            k = (r['route'], r['dep'], r['ret'])
        except (ValueError, KeyError, TypeError):
            continue
        if age < PASS_HOURS:
            dates[k] = routes[k[0]] = age
            for c in (k[0], (r.get('source'), k[0])):
                count[c] = count.get(c, 0) + 1
    return dates, routes, count


def next_target(skip=()):
    """The most useful date to check now, or None. One page serves HKG, UO and CX."""
    dates, routes, count = recent()
    best = None
    for rank, src in enumerate(SOURCES):
        try:
            rows = json.load(open(os.path.join(DATA, f'.page_targets_{src}.json')))
        except (OSError, ValueError):
            continue
        for r in rows:
            d = next((d for d in r['dates'] if d['key'] and d['key'][1] > datetime.now(HKT).strftime('%Y-%m-%d')), None)
            if d is None or tuple(d['key']) in skip or routes.get(r['route'], 999) < DAY_HOURS:
                continue
            if not r['drop'] and tuple(d['key']) in dates:
                continue
            done = count.get((src, r['route']) if src in OWN_PASS else r['route'], 0)
            score = (src not in OWN_PASS or done > 0, not r['drop'], done, rank, random.random())
            if best is None or score < best[0]:
                best = (score, {'route': r['route'], 'dep': d['key'][1], 'ret': d['key'][2],
                                'calendar_price': d['price'], 'source': src})
    return best and best[1]


def pace(gap):
    """(earliest time for the next page, refusals in a row), from the outcome log."""
    last, fails = 0, 0
    for r in tail(OUTCOMES):
        if r.get('kind') != 'page':
            continue
        last = datetime.fromisoformat(r['t']).timestamp()
        fails = 0 if r.get('outcome') in ('ok', 'no_price') else fails + 1
    if fails >= 2:
        return last + RESTS[min(fails - 2, len(RESTS) - 1)], fails
    return last + gap * random.uniform(0.8, 1.3), fails


def night():
    t = datetime.now(HKT)
    return 90 <= t.hour * 60 + t.minute < 510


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
    if any(x.price and str(x.currency or 'HKD').upper() != 'HKD' for x in rows):
        raise ValueError('page is not in HKD')
    priced = sorted((x for x in rows if x.price), key=lambda x: (x.price, x.stops, x.duration))
    direct = [x for x in priced if x.stops == 0]
    rec = {'flights': len(rows), 'no_price': sorted({x.primary_airline_name or '?' for x in rows if not x.price}),
           'cheapest': flight(priced[0]) if priced else None,
           'cheapest_direct': flight(direct[0]) if direct else None,
           'by_airline': {}}
    for code in ('UO', 'CX'):
        own = [x for x in priced if all(l.airline.name.lstrip('_') == code for l in x.legs)]
        if own:
            rec['by_airline'][code] = flight(own[0])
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
    ap.add_argument('--gap', type=int, default=1800)
    ap.add_argument('--limit', type=int, default=0, help='stop after this many pages (0 = run all day)')
    a = ap.parse_args()
    lock = open(LOCK, 'w')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print('already running'); return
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
    pages = 0
    skip = {}
    while not a.limit or pages < a.limit:
        until, fails = pace(a.gap)
        if until > time.time():
            print(now(), 'next page at', datetime.fromtimestamp(until, HKT).strftime('%H:%M'), f'({fails} refusals in a row)', flush=True)
            time.sleep(until - time.time())
        if night():
            time.sleep(300); continue
        skip = {k: t for k, t in skip.items() if time.time() - t < 7200}
        t = next_target(skip)
        if t is None:
            time.sleep(300); continue
        pages += 1
        rec, why = None, None
        try:  # one request, no retries: a refusal must not be hammered
            o, d = (resolve_enum(Airport, c) for c in t['route'].split('→'))
            f = DateSearchFilters(trip_type=TripType.ROUND_TRIP, passenger_info=PassengerInfo(), flight_segments=[
                FlightSegment(departure_airport=[[o, 0]], arrival_airport=[[d, 0]], travel_date=t['dep']),
                FlightSegment(departure_airport=[[d, 0]], arrival_airport=[[o, 0]], travel_date=t['ret'])],
                from_date=t['dep'], to_date=t['dep'],
                duration=(datetime.fromisoformat(t['ret']) - datetime.fromisoformat(t['dep'])).days)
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
        outcome = ('net_error' if 'Connection' in why or 'Timeout' in why else 'throttle') if rec is None else 'ok' if rec['cheapest'] else 'no_price'
        append(OUTCOMES, {'t': now(), 'api': f'page-{ver}', 'kind': 'page', 'ip': 'nas', 'route': t['route'], 'outcome': outcome})
        if rec is None:
            skip[(t['route'], t['dep'], t['ret'])] = time.time()
            print(now(), t['route'], 'FAILED', why, flush=True)
            continue
        append(OUT, {**t, 'checked_at': now(), **rec})
        c, dr = rec['cheapest'], rec['cheapest_direct']
        print(now(), t['source'], t['route'], t['dep'], t['ret'], 'calendar', t['calendar_price'], '-> page', c and (c['price'], c['airline'], c['codes'], c['dep'][11:], c['stops']),
              '| direct', dr and (dr['price'], dr['airline'], dr['dep'][11:]), '| usual', rec.get('usual_low'), rec.get('usual_high'),
              '| hist', len(rec.get('history', [])), '| nearby', rec['nearby'][:1], '| other airports', rec['other_airports'], flush=True)
    print('PAGE_CHECK_DONE', flush=True)


if __name__ == '__main__':
    main()
