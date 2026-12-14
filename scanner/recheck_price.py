#!/usr/bin/env python3
"""recheck_price.py — one live Google Flights round-trip price check.

Used by send_flight_report.py right before the 09:00 daily summary so a
calendar price that has already gone is not reported as "still cheap".

  python3 recheck_price.py HKG SYD 2027-02-23 2027-03-02
  -> prints one JSON line: {"ok": true, "price": 3026.0, "elapsed": 4.1}
     or {"ok": false, "reason": "..."}

Exit code is always 0 so the caller only has to parse stdout. A sub-2s
empty result is reported as reason "blocked" (captcha signature, same rule
as fli_detail_scan_aggressive.py) so the caller keeps the deal instead of
treating it as gone.
"""

import json
import sys
import time


def main() -> int:
    if len(sys.argv) != 5:
        print(json.dumps({"ok": False, "reason": "usage"}))
        return 0
    origin, dest, dep, ret = sys.argv[1:5]
    try:
        try:
            from fli.search._concurrency import configure_concurrency
            configure_concurrency(1)
        except Exception:
            pass
        from fli.core.parsers import resolve_enum
        from fli.models import Airport
        from fli.models.google_flights.base import FlightSegment, TripType
        from fli.models.google_flights.flights import FlightSearchFilters
        from fli.search import SearchFlights
    except Exception as e:  # fli not installed for this interpreter
        print(json.dumps({"ok": False, "reason": f"import: {type(e).__name__}"}))
        return 0
    t0 = time.monotonic()
    try:
        o, d = resolve_enum(Airport, origin), resolve_enum(Airport, dest)
        extra = {}
        try:  # cheapest first, so the check compares like with the calendar price
            from fli.models.google_flights.base import SortBy
            extra["sort_by"] = SortBy.CHEAPEST
        except Exception:
            pass
        filters = FlightSearchFilters(
            **extra,
            trip_type=TripType.ROUND_TRIP,
            passenger_info={"adults": 1},
            flight_segments=[
                FlightSegment(departure_airport=[[o, 0]], arrival_airport=[[d, 0]], travel_date=dep),
                FlightSegment(departure_airport=[[d, 0]], arrival_airport=[[o, 0]], travel_date=ret),
            ],
        )
        searcher = SearchFlights()
        try:
            results = searcher.search(filters, top_n=1, currency="HKD", country="HK", language="zh-TW")
        except TypeError:  # older fli without locale kwargs
            results = searcher.search(filters, top_n=1)
    except Exception as e:
        print(json.dumps({"ok": False, "reason": f"error: {type(e).__name__}"}))
        return 0
    elapsed = round(time.monotonic() - t0, 1)
    if not results:
        reason = "blocked" if elapsed < 2.0 else "no_flights"
        print(json.dumps({"ok": False, "reason": reason, "elapsed": elapsed}))
        return 0
    first = results[0]
    outbound = first[0] if isinstance(first, (tuple, list)) else first
    price = getattr(outbound, "price", None)
    currency = getattr(outbound, "currency", None)
    if currency and str(currency).upper() != "HKD":
        print(json.dumps({"ok": False, "reason": f"currency {currency}", "elapsed": elapsed}))
        return 0
    if not price:
        print(json.dumps({"ok": False, "reason": "no_price", "elapsed": elapsed}))
        return 0
    print(json.dumps({"ok": True, "price": float(price), "elapsed": elapsed}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
