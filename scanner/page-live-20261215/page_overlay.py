"""Apply page-check results (fli 0.11.1) to an export, just before it is written.

Called by the HKG, SZX, UO and CX exporters. The calendar scanner (fli 0.9.0)
finds cheap dates; page_check.py loads the public Google Flights page for the
cheapest date of each route and logs what it saw. Here that evidence is applied:

  * a checked price replaces the calendar price, with the real flight attached
  * SZX only: a date for which Google has no Shenzhen flight is removed (the
    calendar answered some of those with Guangzhou fares). After a rejection the
    route shows nothing cheaper than its cheapest confirmed date, and is hidden
    while it has no confirmed date
  * UO/CX: only a flight operated end to end under that airline's code counts. A
    higher page price replaces the calendar price; a lower one does not, because
    the return leg may be another airline
Fail-safe: exporters wrap the call; any error leaves the export as it was.
"""
import copy, json, os
from datetime import datetime, timedelta, timezone

DATA = os.environ.get('PAGE_CHECK_DATA', '/data')
DETAILS = os.path.join(DATA, '.page_details.jsonl')
PRICE_HOURS = 36    # a checked price is used this long
REJECT_HOURS = 240  # "no flight from this airport" / "has flights" is trusted this long (one pass takes a week)
FLIGHT_HOURS = 168  # flight details stay attached this long while the price matches
UTC = timezone.utc


def _ts(s):
    dt = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)  # naive = SQLite UTC


def load_details(now=None):
    """Latest record per (route, dep, ret) that is still young enough to matter."""
    now = now or datetime.now(UTC)
    out = {}
    try:
        with open(DETAILS) as f:
            for line in f:
                try:
                    r = json.loads(line)
                    if now - _ts(r['checked_at']) <= timedelta(hours=max(FLIGHT_HOURS, REJECT_HOURS)):
                        out[(r['route'], r['dep'], r['ret'])] = r
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    return out


def key_of(route, cd):
    dep = datetime(cd['year'], cd['month'], cd['day'])
    stay = int(cd.get('stay') or 0)
    if stay <= 0:
        return None
    return route, dep.strftime('%Y-%m-%d'), (dep + timedelta(days=stay)).strftime('%Y-%m-%d')


def site_flight(x, ret):
    """Flight block in the shape the site and the Telegram report already read."""
    return {'airline': x['codes'][0][:2], 'flight_no': ' + '.join(x['codes']),
            'dep_time': x['dep'][11:16], 'arr_time': x['arr'][11:16],
            'return_airline': '', 'return_flight': '', 'return_dep_time': '', 'return_arr_time': '',
            'ret_date': ret, 'stops': x['stops'],
            # The page lists outbound flights only: -1 = return not known, so nothing says 直航.
            'return_stops': -1, 'direct': False, 'source': 'google'}


def _set_price(cd, price):
    cd['calendar_price'] = cd['price']
    cd['price'] = int(price) if float(price).is_integer() else price
    for h in (cd.get('history') or {}).values():
        old = h.get('price') if isinstance(h, dict) else None
        if old and 'diff' in h:
            h['diff'] = cd['price'] - old
            h['pct'] = round((cd['price'] - old) / old * 100, 1)


def _restamp(row, low_before):
    """Top-level price and drop fields, same rule as the exporters (same date, real 1d)."""
    top = row['cheapestDates'][0]
    row['price'] = low = top['price']
    if low == low_before:
        return
    h = (top.get('history') or {}).get('1d') or {}
    old = None if h.get('fallback') else h.get('price')
    pct = (low - old) / old * 100 if old else 0
    if pct <= -1.0:
        row['dropAmount'], row['dropPct'], row['dropPrice'] = int(low - old), round(pct, 1), int(low)
    else:
        row['dropAmount'], row['dropPct'], row['dropPrice'] = 0, 0, 0
        row['firstDetected'] = None


def enrich(rows, source, log=print, now=None):
    """Update `rows` in place. source: HKG, SZX, UO or CX."""
    now = now or datetime.now(UTC)
    det = load_details(now)
    airline = source if source in ('UO', 'CX') else None
    n = {'confirmed': 0, 'repriced': 0, 'removed': 0, 'hidden': 0}
    keep, targets = [], []
    for row in copy.deepcopy(rows):  # an error half way must not leave mixed rows
        dates = row.get('cheapestDates') or []
        if not dates:
            keep.append(row)
            continue
        route, low_before, rejected, out, proven = row['route'], row.get('price'), False, [], set()
        for cd in dates:
            k = key_of(route, cd)
            rec = det.get(k) if k else None
            if rec is None:
                out.append(cd)
                continue
            age = now - _ts(rec['checked_at'])
            if rec.get('flights') == 0:
                if source == 'SZX' and age <= timedelta(hours=REJECT_HOURS):
                    rejected = True
                    n['removed'] += 1
                else:
                    out.append(cd)
                continue
            x = (rec.get('by_airline') or {}).get(airline) if airline else rec.get('cheapest')
            out.append(cd)
            if not x or not x.get('price'):
                continue
            proven.add(id(cd))  # Google sells this date from this airport, even once the price is old
            newer_calendar = bool(cd.get('last_verified')) and _ts(cd['last_verified']) > _ts(rec['checked_at'])
            if age <= timedelta(hours=PRICE_HOURS) and not newer_calendar:
                if x['price'] > cd['price'] or (x['price'] < cd['price'] and not airline):
                    _set_price(cd, x['price'])
                    n['repriced'] += 1
                cd['confirmed'] = True
                cd['last_verified'] = _ts(rec['checked_at']).astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S')
                cd['flight'] = site_flight(x, k[2])
                n['confirmed'] += 1
            elif x['price'] == cd['price'] and age <= timedelta(hours=FLIGHT_HOURS):
                cd['flight'] = site_flight(x, k[2])
        out.sort(key=lambda c: c['price'])
        targets.append({'route': route, 'drop': bool(row.get('dropAmount')),
                        'dates': [{'key': key_of(route, c), 'price': c.get('calendar_price', c['price']),
                                   'confirmed': bool(c.get('confirmed'))} for c in out[:6]]})
        if rejected:
            good = [c['price'] for c in out if id(c) in proven]
            out = [c for c in out if id(c) in proven or c['price'] >= min(good)] if good else []
        if not out:
            n['hidden'] += 1
            continue
        row['cheapestDates'] = out
        _restamp(row, low_before)
        keep.append(row)
    keep.sort(key=lambda r: r.get('price') or 0)
    for r in keep:
        r['totalDestinations'] = len(keep)
    rows[:] = keep
    path = os.path.join(DATA, f'.page_targets_{source}.json')
    with open(f'{path}.{os.getpid()}.tmp', 'w') as f:
        json.dump(targets, f, ensure_ascii=False)
    os.replace(f'{path}.{os.getpid()}.tmp', path)
    log(f'[page_overlay] {source}: {n}')
    return n
