"""8 slow page loads with the latest fli: does it work in the daytime, and do prices match the night scan?"""
import time, importlib.metadata as md
from datetime import datetime, timedelta
from fli.search import SearchDates
from fli.models import Airport
from fli.models.google_flights.dates import DateSearchFilters
from fli.models.google_flights.base import FlightSegment, TripType, PassengerInfo
CASES = [('MNL', '2027-01-12', 974), ('TPE', '2027-01-05', 1057), ('PVG', '2027-03-04', 1058), ('ICN', '2027-03-04', 1497), ('PEK', '2027-01-17', 1627), ('SIN', '2027-02-15', 2091), ('SYD', '2027-02-23', 3845), ('MEL', '2027-03-02', 4012)]
print("flights", md.version("flights"), datetime.now())
import fli.search.client as sc
n = [0, 0]; og = sc.Client.get
def g(self, url, **k):
    r = og(self, url, **k); n[0] += 1; n[1] += len(r.content); return r
sc.Client.get = g
bad = 0
for code, dep, old in CASES:
    ret = (datetime.strptime(dep, "%Y-%m-%d") + timedelta(days=7)).strftime("%Y-%m-%d")
    a, b = Airport["HKG"], Airport[code]; t = time.time(); p0 = n[0]
    try:
        r = SearchDates().search(DateSearchFilters(trip_type=TripType.ROUND_TRIP, passenger_info=PassengerInfo(),
            flight_segments=[FlightSegment(departure_airport=[[a, 0]], arrival_airport=[[b, 0]], travel_date=dep),
                             FlightSegment(departure_airport=[[b, 0]], arrival_airport=[[a, 0]], travel_date=ret)],
            from_date=dep, to_date=dep, duration=7), currency="HKD", country="HK", language="zh-TW")
        res = f"{r[0].price} {r[0].currency}" if r else "empty"
    except Exception as e:
        res = f"{type(e).__name__}: {str(e)[:140]}"
    bad = 0 if res[0].isdigit() else bad + 1
    print(code, dep, "night scan:", old, "| new fli:", res, f"| {time.time()-t:.1f}s pages={n[0]-p0}", flush=True)
    if bad >= 2: print("stopping after 2 failures"); break
    time.sleep(25)
print("total pages", n[0], "MB decoded", round(n[1]/1e6, 1)); print("TEST_DONE")
