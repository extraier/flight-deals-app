"""READ-ONLY: age of SZX calendar prices. docker exec -i fli-scheduler python3 - < szx_age.py"""
import sqlite3
c = sqlite3.connect('file:/data/fli_calendar.db?mode=ro', uri=True, timeout=30)
q = lambda s, *a: c.execute(s, a).fetchall()
print('now utc', q("select datetime('now')"))
for r, d in (('PUS','2027-06-14'),('SFO','2027-06-17'),('SGN','2027-07-09'),('KHH','2027-07-08'),('JFK','2027-07-01'),('DEL','2027-06-15'),('TPE','2027-06-14')):
    print(r, d, q("select ret_date,price,scan_time from flight_dates where route=? and dep_date=? order by price limit 3", 'SZX→'+r, d))
    print('   route: dates, min/max scan_time, max dep', q("select count(*),min(scan_time),max(scan_time),max(dep_date) from flight_dates where route=? and dep_date>=date('now')", 'SZX→'+r))
    print('   cheapest seen in last 3 days', q("select dep_date,ret_date,price,scan_time from flight_dates where route=? and dep_date>date('now') and scan_time>=datetime('now','-3 days') order by price limit 2", 'SZX→'+r))
for o in ('SZX','HKG'):
    print(o, 'rows by scan age (days)', q("select min(cast(julianday('now')-julianday(scan_time) as int),30) a,count(*),min(dep_date),max(dep_date) from flight_dates where route like ? and dep_date>=date('now') group by a order by a", o+'→%'))
