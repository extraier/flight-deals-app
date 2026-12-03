"""Tests for tp_enrich. Run: python3 -m pytest scanner/test_tp_enrich.py"""
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
import tp_enrich  # noqa: E402

NOW = datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc)


def _db(rows):
    fd, path = tempfile.mkstemp(suffix='.db')
    os.close(fd)
    c = sqlite3.connect(path)
    c.execute('''CREATE TABLE fares (origin TEXT, destination TEXT,
        origin_airport TEXT, destination_airport TEXT, departure_at TEXT,
        return_at TEXT, one_way INT, price REAL, airline TEXT,
        flight_number TEXT, transfers INT, return_transfers INT,
        fetched_at TEXT)''')
    c.executemany('INSERT INTO fares VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)
    c.commit()
    c.close()
    return path


def _row(dest='TYO', dest_ap='NRT', dep='2027-01-09T16:50:00+08:00',
         ret='2027-01-16T18:30:00+09:00', price=1000, airline='UO',
         fn='848', tr=0, rtr=0, fetched='2026-12-02T10:00:00Z', one_way=0):
    return ('HKG', dest, 'HKG', dest_ap, dep, ret, one_way, price, airline,
            fn, tr, rtr, fetched)


def _out(code='NRT', price=1000, flight=None, stay=7):
    return [{'route': f'HKG→{code}', 'destination': {'code': code},
             'cheapestDates': [{'day': 9, 'month': 1, 'year': 2027,
                                'price': price, 'stay': stay,
                                'flight': flight}]}]


def _run(rows, out):
    n = tp_enrich.enrich(out, 'HKG', _db(rows), now=NOW, log=lambda *_: None)
    return n, out[0]['cheapestDates'][0]['flight']


def test_fills_matching_row():
    n, f = _run([_row()], _out())
    assert n == 1
    assert f['airline'] == 'UO' and f['flight_no'] == 'UO848'
    assert f['dep_time'] == '16:50' and f['return_dep_time'] == '18:30'
    assert f['direct'] is True and f['source'] == 'travelpayouts'


def test_city_code_match_when_airport_missing():
    n, f = _run([_row(dest_ap=None)], _out('NRT'))
    assert n == 1 and f['airline'] == 'UO'


def test_rejects_price_gap():
    n, f = _run([_row(price=1300)], _out(price=1000))
    assert n == 0 and f is None


def test_rejects_wrong_return_date():
    n, _ = _run([_row(ret='2027-01-14T18:30:00+09:00')], _out())
    assert n == 0


def test_rejects_stale_fetch():
    n, _ = _run([_row(fetched='2026-11-20T00:00:00Z')], _out())
    assert n == 0


def test_rejects_one_way():
    n, _ = _run([_row(one_way=1)], _out())
    assert n == 0


def test_keeps_existing_google_detail():
    google = {'airline': 'CX', 'flight_no': 'CX500'}
    n, f = _run([_row()], _out(flight=google))
    assert n == 0 and f is google


def test_prefers_exact_airport_and_closest_price():
    rows = [_row(dest_ap='HND', airline='NH', price=1000),
            _row(dest_ap='NRT', airline='UO', price=1050)]
    _, f = _run(rows, _out('NRT', price=1000))
    assert f['airline'] == 'UO'


def test_connecting_flight_not_direct():
    _, f = _run([_row(tr=1)], _out())
    assert f['direct'] is False and f['stops'] == 1


def test_missing_db_is_noop():
    out = _out()
    n = tp_enrich.enrich(out, 'HKG', '/nonexistent/x.db', now=NOW,
                         log=lambda *_: None)
    assert n == 0 and out[0]['cheapestDates'][0]['flight'] is None
