#!/usr/bin/env python3
"""Tests for the 2026-12-14 summary freshness changes in send_flight_report.py:
price-age labels, the 12h limit on 📌 lines, and the live re-check (Rechecker).

    cd scanner && python3 test_recheck_and_age.py
"""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import send_flight_report as sfr  # noqa: E402

HK = dt.timezone(dt.timedelta(hours=8))


def _now():
    return dt.datetime.now(HK)


def _route(code, name, price, typical, yest=None, verified_h=None, day=10):
    cd = {"year": 2027, "month": 2, "day": day, "stay": 7, "price": price,
          "flight": None, "history": {}}
    if yest is not None:
        cd["history"]["1d"] = {"price": yest}
    if verified_h is not None:
        cd["last_verified"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=verified_h)).strftime("%Y-%m-%d %H:%M:%S")  # SQLite UTC
    return {"route": code, "destination": {"code": code, "name": f"{name} ({code})"},
            "typicalPrice": typical, "cheapestDates": [cd]}


def _hkg(*routes):
    return {"generated": (_now() - dt.timedelta(minutes=10)).isoformat(), "results": list(routes)}


def test_age_label_and_dates():
    fresh, stable = sfr.extract_deals(_hkg(_route("SYD", "悉尼", 3026, 6044, verified_h=13)),
                                      departure="HKG", fresh_min_pct=1, stable_min_pct=15)
    d = stable[0]
    assert d["dep_iso"] == "2027-02-10" and d["ret_iso"] == "2027-02-17"
    assert "13小時前查價" in sfr._price_line(d), sfr._price_line(d)
    d["rechecked"] = True
    assert "啱啱再查過" in sfr._price_line(d)


def test_no_label_without_last_verified():
    _, stable = sfr.extract_deals(_hkg(_route("SYD", "悉尼", 3026, 6044)),
                                  departure="HKG", fresh_min_pct=1, stable_min_pct=15)
    assert "查價" not in sfr._price_line(stable[0])


def test_fresh_enough_drops_old_pinned_lines():
    old = {"dest": "悉尼", "verified_at": _now() - dt.timedelta(hours=13)}
    new = {"dest": "墨爾本", "verified_at": _now() - dt.timedelta(hours=2)}
    unknown = {"dest": "馬尼拉"}
    kept = sfr._fresh_enough([old, new, unknown])
    assert [d["dest"] for d in kept] == ["墨爾本", "馬尼拉"]


def test_rechecker_gone_ok_and_failure():
    calls = []

    def runner(o, d, dep, ret):
        calls.append(d)
        return {"SYD": {"ok": True, "price": 3600.0},      # +19% -> gone
                "MEL": {"ok": True, "price": 3500.0},      # cheaper -> kept, updated
                "MNL": {"ok": False, "reason": "no_flights"}}[d]

    r = sfr.Rechecker(runner=runner, budget=10)
    base = {"dep_iso": "2027-02-23", "ret_iso": "2027-03-02", "typical": 6000}
    syd = {**base, "code": "SYD", "price": 3026}
    mel = {**base, "code": "MEL", "price": 3691, "drop_amount": -451, "drop_pct": -10.9}
    mnl = {**base, "code": "MNL", "price": 974}
    assert r.check(syd, "HKG") is False
    assert r.check(mel, "HKG") is True and mel["price"] == 3500 and mel["rechecked"]
    assert mel["drop_amount"] == 3500 - (3691 + 451)
    assert r.check(mnl, "HKG") is True and "rechecked" not in mnl
    assert calls == ["SYD", "MEL", "MNL"]


def test_rechecker_price_up_but_no_longer_below_yesterday():
    r = sfr.Rechecker(runner=lambda *a: {"ok": True, "price": 1040.0}, budget=5)
    d = {"code": "MNL", "dep_iso": "2027-01-28", "ret_iso": "2027-02-04", "price": 1000,
         "drop_amount": -20, "drop_pct": -2.0, "typical": 1372}
    assert r.check(d, "HKG") is True   # +4% is under the 5% "gone" limit
    assert d["drop_amount"] == 0 and d["price"] == 1040


def test_rechecker_ignores_implausibly_low_price():
    r = sfr.Rechecker(runner=lambda *a: {"ok": True, "price": 136.0}, budget=5)
    d = {"code": "PVG", "dep_iso": "2027-03-04", "ret_iso": "2027-03-11", "price": 1057, "typical": 2282}
    assert r.check(d, "HKG") is True and d["price"] == 1057 and "rechecked" not in d


def test_rechecker_stops_when_fli_missing():
    n = []

    def runner(*a):
        n.append(1)
        return {"ok": False, "reason": "import: ModuleNotFoundError"}

    r = sfr.Rechecker(runner=runner, budget=10)
    for code in ("AAA", "BBB", "CCC"):
        assert r.check({"code": code, "dep_iso": "2027-01-01", "ret_iso": "2027-01-08", "price": 1}, "HKG")
    assert len(n) == 1 and r.disabled_reason.startswith("import")


def test_summary_drops_gone_price_and_backfills():
    routes = [_route(c, n, p, 6000, verified_h=3, day=10 + i)
              for i, (c, n, p) in enumerate([("SYD", "悉尼", 3000), ("MEL", "墨爾本", 3100),
                                             ("AKL", "奧克蘭", 3200), ("PER", "珀斯", 3300),
                                             ("BNE", "布里斯本", 3400), ("ADL", "阿德萊德", 3500)])]
    r = sfr.Rechecker(runner=lambda o, d, dep, ret: {"ok": True, "price": 9999.0} if d == "SYD"
                      else {"ok": True, "price": 3150.0 if d == "MEL" else None} if d == "MEL"
                      else {"ok": False, "reason": "no_flights"}, budget=20)
    msg, rendered = sfr.build_message(_hkg(*routes), None, cooldown={}, mode="summary",
                                      state={}, rechecker=r)
    assert "悉尼" not in msg, "gone price must not be sent"
    assert "阿德萊德" in msg, "6th route must backfill the dropped one"
    assert "啱啱再查過" in msg and "3小時前查價" in msg
    assert len(rendered["hkg_stable"]) == 5


def test_summary_without_rechecker_unchanged():
    msg, rendered = sfr.build_message(_hkg(_route("SYD", "悉尼", 3026, 6044)), None,
                                      cooldown={}, mode="summary", state={})
    assert "悉尼" in msg and len(rendered["hkg_stable"]) == 1


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    bad = 0
    for t in tests:
        try:
            t()
            print("  ✓", t.__name__)
        except Exception as e:  # noqa: BLE001
            bad += 1
            print("  ✗", t.__name__, type(e).__name__, e)
    print("FAILED" if bad else f"✅ All {len(tests)} tests passed")
    sys.exit(1 if bad else 0)
