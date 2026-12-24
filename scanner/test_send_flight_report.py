#!/usr/bin/env python3
"""
Tests for send_flight_report.py — focus on the phantom-repeat detection
that was added 2026-08-15 (Bug C).

Run from the repo root:
    python3 -m scanner.test_send_flight_report
or:
    cd scanner && python3 test_send_flight_report.py

What this covers:

  * is_phantom_repeat() — fingerprint matching with tolerance
  * filter_already_alerted() — combined 6h time-window + phantom check
  * migrate_legacy_cooldown() — backwards-compat for old plain-string entries
  * mark_alerted() — new stamped format + GC of expired entries

What this does NOT cover:

  * The Telegram send_telegram() function (needs live bot token)
  * The /api/deals fetch path (needs live Vercel)
  * The legacy plain-string cooldown shape (covered indirectly via
    migrate_legacy_cooldown)
"""
import sys
import os
import datetime as dt
import tempfile
import shutil
from pathlib import Path

# Make the parent (scanner/) importable when run from anywhere
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import send_flight_report as sfr


def _now_hk():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def _ago(hours):
    return (_now_hk() - dt.timedelta(hours=hours)).isoformat()


# ─── is_phantom_repeat ──────────────────────────────────────────────

def test_phantom_detects_matching_fingerprint():
    """Same (price, amount) within tolerance → phantom."""
    old_entry = {"ts": _ago(1), "price": 1278, "pct": -11.1, "amount": -160}
    new_drop = {"price": 1278, "drop_pct": -11.1, "drop_amount": -160}
    assert sfr.is_phantom_repeat(new_drop, old_entry) is True
    print("  ✓ test_phantom_detects_matching_fingerprint")


def test_phantom_allows_real_new_drop():
    """Different price → not a phantom."""
    old_entry = {"ts": _ago(1), "price": 1278, "pct": -11.1, "amount": -160}
    new_drop = {"price": 1100, "drop_pct": -21.0, "drop_amount": -338}
    assert sfr.is_phantom_repeat(new_drop, old_entry) is False
    print("  ✓ test_phantom_allows_real_new_drop")


def test_phantom_tolerates_exporter_rounding():
    """$1 HKD rounding on price + amount is tolerated."""
    old_entry = {"ts": _ago(1), "price": 1278, "pct": -11.1, "amount": -160}
    new_drop = {"price": 1279, "drop_pct": -10.95, "drop_amount": -159}
    assert sfr.is_phantom_repeat(new_drop, old_entry) is True
    print("  ✓ test_phantom_tolerates_exporter_rounding")


def test_phantom_legacy_entry_never_triggers():
    """Old plain-string cooldown entries (no fingerprint) can't trigger."""
    new_drop = {"price": 1278, "drop_pct": -11.1, "drop_amount": -160}
    assert sfr.is_phantom_repeat(new_drop, "2026-08-15T00:00:00+08:00") is False
    print("  ✓ test_phantom_legacy_entry_never_triggers")


def test_phantom_no_fingerprint_stored():
    """Migrated legacy (dict with price=None) doesn't trigger."""
    old_entry = {"ts": _ago(1), "price": None, "pct": None, "amount": None}
    new_drop = {"price": 1278, "drop_pct": -11.1, "drop_amount": -160}
    assert sfr.is_phantom_repeat(new_drop, old_entry) is False
    print("  ✓ test_phantom_no_fingerprint_stored")


# ─── filter_already_alerted ─────────────────────────────────────────

def test_filter_suppresses_within_6h():
    """Time-window dedup: same route alerted 2h ago is suppressed."""
    fresh = [{"price": 1100, "drop_pct": -21, "drop_amount": -338,
              "route_key": "HKG→台北 (TPE)"}]
    cooldown = {"HKG→台北 (TPE)": {"ts": _ago(2), "price": 2000, "pct": -50, "amount": -1000}}
    out = sfr.filter_already_alerted(fresh, cooldown)
    assert len(out) == 0, f"Expected suppress, got {len(out)}"
    print("  ✓ test_filter_suppresses_within_6h")


def test_filter_suppresses_phantom_after_6h():
    """Phantom: same price tuple 10h after alert is still suppressed."""
    fresh = [{"price": 1278, "drop_pct": -11.1, "drop_amount": -160,
              "route_key": "HKG→台北 (TPE)"}]
    cooldown = {"HKG→台北 (TPE)": {"ts": _ago(10), "price": 1278, "pct": -11.1, "amount": -160}}
    out = sfr.filter_already_alerted(fresh, cooldown)
    assert len(out) == 0, f"Expected phantom suppress, got {len(out)}"
    print("  ✓ test_filter_suppresses_phantom_after_6h")


def test_filter_allows_genuine_new_drop_after_6h():
    """Real new drop with different price passes after the dedup window.

    Hermes 2026-08-22 (CI alerter regression): COOLDOWN_DEDUP_WINDOW was
    widened 6h→24h on 2026-08-17 (Bug D), but this test's fixture still
    used _ago(10). At that age, the cooldown entry is still within the 24h
    window and gets suppressed — the test only passes when the fixture's
    "now" is more than 24h after the CI clock's "now" (intermittent fail).
    Use _ago(25) so the entry is reliably outside the window.
    """
    fresh = [{"price": 1100, "drop_pct": -21, "drop_amount": -338,
              "route_key": "HKG→台北 (TPE)"}]
    cooldown = {"HKG→台北 (TPE)": {"ts": _ago(25), "price": 1278, "pct": -11.1, "amount": -160}}
    out = sfr.filter_already_alerted(fresh, cooldown)
    assert len(out) == 1, f"Expected pass, got {len(out)}"
    assert out[0]["price"] == 1100
    print("  ✓ test_filter_allows_genuine_new_drop_after_6h")


def test_filter_passes_unseen_route():
    """First-time alert is never suppressed."""
    fresh = [{"price": 1500, "drop_pct": -5, "drop_amount": -80,
              "route_key": "HKG→新航線"}]
    cooldown = {}
    out = sfr.filter_already_alerted(fresh, cooldown)
    assert len(out) == 1
    print("  ✓ test_filter_passes_unseen_route")


def test_filter_mixed_phantom_and_real():
    """Two candidates: one phantom, one real. Only the real one passes.

    Hermes 2026-08-22 (CI alerter regression): NRT cooldown used
    _ago(20). After Bug D widened the dedup window 6h→24h, NRT (20h
    old) is still within the window and gets suppressed — only the
    phantom case survives, both entries get filtered. Move NRT to
    _ago(25) so it's reliably outside the 24h window.
    """
    fresh = [
        {"price": 1278, "drop_pct": -11.1, "drop_amount": -160,
         "route_key": "HKG→台北 (TPE)"},       # phantom (matches TPE entry)
        {"price": 1100, "drop_pct": -21, "drop_amount": -338,
         "route_key": "HKG→東京 (NRT)"},       # real new drop
    ]
    cooldown = {
        "HKG→台北 (TPE)": {"ts": _ago(8), "price": 1278, "pct": -11.1, "amount": -160},
        "HKG→東京 (NRT)": {"ts": _ago(25), "price": 1500, "pct": -3, "amount": -50},
    }
    out = sfr.filter_already_alerted(fresh, cooldown)
    assert len(out) == 1
    assert out[0]["route_key"] == "HKG→東京 (NRT)"
    print("  ✓ test_filter_mixed_phantom_and_real")


# ─── migrate_legacy_cooldown ─────────────────────────────────────────

def test_migrate_legacy_to_stamped():
    """Plain-string entries become dicts with None fingerprint."""
    cooldown = {
        "A→B": "2026-08-15T00:00:00+08:00",
        "C→D": {"ts": "2026-08-15T01:00:00+08:00", "price": 500, "pct": -10, "amount": -50},
    }
    tmpdir = tempfile.mkdtemp()
    orig_path = sfr.COOLDOWN_PATH
    sfr.COOLDOWN_PATH = os.path.join(tmpdir, "cooldown.json")
    try:
        out = sfr.migrate_legacy_cooldown(cooldown)
        assert isinstance(out["A→B"], dict)
        assert out["A→B"]["ts"] == "2026-08-15T00:00:00+08:00"
        assert out["A→B"]["price"] is None
        # Already-stamped entry is preserved unchanged
        assert out["C→D"] == cooldown["C→D"]
        # Idempotent: re-migrating produces same shape
        out2 = sfr.migrate_legacy_cooldown(out)
        assert out2 == out
    finally:
        sfr.COOLDOWN_PATH = orig_path
        shutil.rmtree(tmpdir)
    print("  ✓ test_migrate_legacy_to_stamped")


# ─── mark_alerted ────────────────────────────────────────────────────

def test_mark_alerted_with_payload_creates_dict():
    """When alert_payload is provided, stamped dict is stored."""
    cooldown = {}
    payload = {"HKG→台北 (TPE)": {"price": 1278, "drop_pct": -11.1, "drop_amount": -160}}
    out = sfr.mark_alerted(["HKG→台北 (TPE)"], cooldown, alert_payload=payload)
    assert isinstance(out["HKG→台北 (TPE)"], dict)
    assert out["HKG→台北 (TPE)"]["price"] == 1278
    assert out["HKG→台北 (TPE)"]["amount"] == -160
    print("  ✓ test_mark_alerted_with_payload_creates_dict")


def test_mark_alerted_legacy_fallback_when_no_payload():
    """When payload is empty, plain-string format is used."""
    cooldown = {}
    out = sfr.mark_alerted(["HKG→BKK"], cooldown)
    assert isinstance(out["HKG→BKK"], str), f"Expected string, got {type(out['HKG→BKK'])}"
    print("  ✓ test_mark_alerted_legacy_fallback_when_no_payload")


def test_mark_alerted_gc_removes_expired():
    """Entries older than COOLDOWN_WINDOW (24h) are GC'd."""
    cooldown = {
        "OLD": {"ts": _ago(30), "price": 1000, "pct": -5, "amount": -50},
        "NEW": {"ts": _ago(1), "price": 500, "pct": -10, "amount": -60},
    }
    out = sfr.mark_alerted([], cooldown)
    assert "OLD" not in out, f"OLD should be GC'd, keys={list(out.keys())}"
    assert "NEW" in out
    print("  ✓ test_mark_alerted_gc_removes_expired")


# ─── Round-trip: alert → cooldown → suppress ────────────────────────

def test_round_trip_phantom_suppression():
    """Full workflow: alert a drop, then verify a re-fire with the same
    numbers is suppressed even after the 6h time window."""
    # Simulate first alert: TPE drops 1438 → 1278
    initial_fresh = [{
        "price": 1278, "drop_pct": -11.1, "drop_amount": -160,
        "route_key": "HKG→台北 (TPE)",
    }]
    cooldown = {}
    payload = {d["route_key"]: {"price": d["price"], "drop_pct": d["drop_pct"],
                                 "drop_amount": d["drop_amount"]}
                for d in initial_fresh}
    cooldown = sfr.mark_alerted(
        [d["route_key"] for d in initial_fresh],
        cooldown,
        alert_payload=payload,
    )

    # Now 8 hours later, the same exporter cycle reproduces identical numbers
    rerun_fresh = [{
        "price": 1278, "drop_pct": -11.1, "drop_amount": -160,
        "route_key": "HKG→台北 (TPE)",
    }]
    # Manually age the cooldown entry by 8h
    cooldown["HKG→台北 (TPE)"]["ts"] = _ago(8)

    out = sfr.filter_already_alerted(rerun_fresh, cooldown)
    assert len(out) == 0, "Phantom re-fire should be suppressed after 6h"
    print("  ✓ test_round_trip_phantom_suppression")


def test_round_trip_real_drop_after_phantom():
    """After a phantom has been suppressed, a real price event still fires.

    Hermes 2026-08-22 (CI alerter regression): cooldown used _ago(8).
    After Bug D widened the dedup window 6h→24h, an 8h-old cooldown
    still suppresses the route — the real drop never fires. Move to
    _ago(25) so the entry is reliably outside the 24h window.
    """
    cooldown = {
        "HKG→台北 (TPE)": {"ts": _ago(25), "price": 1278, "pct": -11.1, "amount": -160}
    }
    fresh = [{
        "price": 1050, "drop_pct": -25, "drop_amount": -388,
        "route_key": "HKG→台北 (TPE)",
    }]
    out = sfr.filter_already_alerted(fresh, cooldown)
    assert len(out) == 1, f"Real new drop must fire; got {len(out)}"
    assert out[0]["price"] == 1050
    print("  ✓ test_round_trip_real_drop_after_phantom")




def test_expired_cooldown_no_double_send_11_12():
    """Reproduce the 11:00 / 12:00 double-send bug.

    11:00 run: route has an expired (>24h) cooldown entry, so the alert fires
    and mark_alerted() must re-stamp it with now (and GC must not delete it).
    12:00 run (1h later): the exact same price must NOT resend.
    """
    route_key = "HKG→福岡"
    drop = {
        "route_key": route_key,
        "dest": "福岡",
        "code": "FUK",
        "dep": "1月5日",
        "price": 1623,
        "drop_pct": -20.2,
        "drop_amount": -410,
    }
    # 11:00: cooldown has an expired entry from 25h ago
    cooldown = {
        route_key: {"ts": _ago(25), "price": 1623, "pct": -20.2, "amount": -410}
    }

    # 11:00 run: expired entry is allowed to alert
    new_11, stale_11 = sfr.filter_with_stale_alerted([dict(drop)], cooldown)
    assert len(new_11) == 1, f"11:00 run should alert expired route, got {len(new_11)}"
    assert len(stale_11) == 0

    payload = {
        route_key: {
            "price": drop["price"],
            "drop_pct": drop["drop_pct"],
            "drop_amount": drop["drop_amount"],
            "dep": drop["dep"],
        }
    }
    cooldown = sfr.mark_alerted([route_key], cooldown, alert_payload=payload)

    # After 11:00 send, entry MUST still exist in cooldown and have a fresh timestamp
    assert route_key in cooldown, "mark_alerted GC deleted the just-alerted route!"
    stamped_dt = sfr._cooldown_alerted_at(cooldown[route_key])
    assert stamped_dt is not None
    age_sec = (_now_hk() - stamped_dt).total_seconds()
    assert age_sec < 60, f"Expected refreshed timestamp (<60s old), got {age_sec:.1f}s"

    # Simulate 1 hour passing (11:00 -> 12:00)
    cooldown[route_key]["ts"] = (stamped_dt - dt.timedelta(hours=1)).isoformat()

    # 12:00 run: same price MUST NOT resend
    new_12, stale_12 = sfr.filter_with_stale_alerted([dict(drop)], cooldown)
    assert len(new_12) == 0, f"12:00 run resent already-alerted route! new_12={new_12}"
    assert len(stale_12) == 1, f"12:00 run should classify route as stale, got {len(stale_12)}"
    out_12 = sfr.filter_already_alerted([dict(drop)], cooldown)
    assert len(out_12) == 0, f"12:00 filter_already_alerted resent route! out_12={out_12}"
    print("  ✓ test_expired_cooldown_no_double_send_11_12")




def test_mark_alerted_preserves_active_and_restamps_expired():
    """Active cooldown (<24h) keeps original ts; expired (>=24h) or corrupt ts is re-stamped."""
    active_ts = _ago(2)
    cooldown = {
        "HKG→ACTIVE": {"ts": active_ts, "price": 1000, "pct": -10, "amount": -100},
        "HKG→EXPIRED": {"ts": _ago(25), "price": 1500, "pct": -5, "amount": -80},
        "HKG→CORRUPT": {"ts": "not-a-timestamp", "price": 900, "pct": -8, "amount": -70},
        "HKG→UNALERTED_OLD": {"ts": _ago(30), "price": 2000, "pct": -5, "amount": -100},
    }
    payload = {
        "HKG→ACTIVE": {"price": 999, "drop_pct": -11, "drop_amount": -101, "dep": "1月1日"},
        "HKG→EXPIRED": {"price": 1450, "drop_pct": -8, "drop_amount": -120, "dep": "1月5日"},
        "HKG→CORRUPT": {"price": 880, "drop_pct": -9, "drop_amount": -80, "dep": "1月8日"},
    }
    out = sfr.mark_alerted(
        ["HKG→ACTIVE", "HKG→EXPIRED", "HKG→CORRUPT"], cooldown, alert_payload=payload
    )
    # Active entry preserved verbatim (Bug E idempotent timer)
    assert out["HKG→ACTIVE"]["ts"] == active_ts
    assert out["HKG→ACTIVE"]["price"] == 1000
    # Expired entry re-stamped with new price + dep
    assert "HKG→EXPIRED" in out
    assert out["HKG→EXPIRED"]["price"] == 1450
    assert out["HKG→EXPIRED"]["dep"] == "1月5日"
    assert (_now_hk() - sfr._cooldown_alerted_at(out["HKG→EXPIRED"])).total_seconds() < 60
    # Corrupt entry re-stamped and retained
    assert "HKG→CORRUPT" in out
    assert out["HKG→CORRUPT"]["price"] == 880
    # Unalerted old entry GC'd
    assert "HKG→UNALERTED_OLD" not in out
    print("  ✓ test_mark_alerted_preserves_active_and_restamps_expired")


def test_mark_alerted_gc_never_deletes_just_alerted():
    """GC must never delete an entry that was alerted in this run, even at window edge."""
    orig_window = sfr.COOLDOWN_WINDOW
    try:
        # Simulate COOLDOWN_WINDOW narrower than COOLDOWN_DEDUP_WINDOW: active entry
        # (2h old) skips re-stamp, yet GC must still never delete a route_key from this run.
        sfr.COOLDOWN_WINDOW = dt.timedelta(hours=1)
        cooldown = {
            "HKG→JUST_ALERTED": {"ts": _ago(2), "price": 1200, "pct": -10, "amount": -120},
            "HKG→OTHER_OLD": {"ts": _ago(2), "price": 1200, "pct": -10, "amount": -120},
        }
        out = sfr.mark_alerted(["HKG→JUST_ALERTED"], cooldown)
        assert "HKG→JUST_ALERTED" in out, "GC deleted a route alerted in this run!"
        assert "HKG→OTHER_OLD" not in out, "GC should still remove unalerted expired entries"
    finally:
        sfr.COOLDOWN_WINDOW = orig_window
    print("  ✓ test_mark_alerted_gc_never_deletes_just_alerted")


def test_route_date_price_dedup_survives_lost_cooldown_state():
    """Identical (route, date, price) is suppressed via SQL fallback even if cooldown JSON is lost."""
    import sqlite3
    tmpdir = tempfile.mkdtemp()
    db_path = os.path.join(tmpdir, "drop_alerts.db")
    try:
        conn = sqlite3.connect(db_path)
        conn.execute("""
            CREATE TABLE alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT UNIQUE NOT NULL,
                detected_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                airport TEXT NOT NULL,
                airline TEXT NOT NULL,
                dest_code TEXT NOT NULL,
                dest_name TEXT NOT NULL,
                region TEXT,
                price REAL NOT NULL,
                old_price REAL,
                drop_amount REAL,
                drop_pct REAL,
                dep_date TEXT,
                dep_date_label TEXT,
                first_seen_at TEXT,
                telegram_published_at TEXT,
                web_published_at TEXT
            )
        """)
        conn.execute(
            "INSERT INTO alerts (key, detected_at, expires_at, airport, airline, dest_code, "
            "dest_name, price, dep_date_label) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("20261210HKalertFUK", _ago(2), _ago(-22), "HKG", "", "FUK", "福岡", 1623.0, "1月5日"),
        )
        conn.execute(
            "INSERT INTO alerts (key, detected_at, expires_at, airport, airline, dest_code, "
            "dest_name, price, dep_date_label) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("20261209HKalertTPE", _ago(30), _ago(6), "HKG", "", "TPE", "台北", 1057.0, "1月5日"),
        )
        conn.commit()
        conn.close()

        fps = sfr.load_recent_sql_fingerprints(db_path=db_path)
        candidates = [
            # Exact match to 2h-old SQL alert -> must be suppressed despite empty cooldown {}
            {"route_key": "HKG→福岡", "dest": "福岡", "code": "FUK", "dep": "1月5日",
             "price": 1623, "drop_pct": -20.2, "drop_amount": -410},
            # Lower price on same route+date -> must pass
            {"route_key": "HKG→福岡", "dest": "福岡", "code": "FUK", "dep": "1月5日",
             "price": 1400, "drop_pct": -30.0, "drop_amount": -633},
            # Different date on same route+price -> must pass
            {"route_key": "HKG→福岡", "dest": "福岡", "code": "FUK", "dep": "2月1日",
             "price": 1623, "drop_pct": -20.2, "drop_amount": -410},
            # 30h-old expired SQL alert -> must pass
            {"route_key": "HKG→台北", "dest": "台北", "code": "TPE", "dep": "1月5日",
             "price": 1057, "drop_pct": -4.5, "drop_amount": -50},
        ]
        new_ws, _ = sfr.filter_with_stale_alerted(candidates, {}, recent_fingerprints=fps)
        assert len(new_ws) == 3, f"Expected 3 surviving deals, got {len(new_ws)}: {new_ws}"
        assert all(not (d["code"] == "FUK" and d["dep"] == "1月5日" and d["price"] == 1623) for d in new_ws)

        out_fa = sfr.filter_already_alerted(candidates, {}, recent_fingerprints=fps)
        assert len(out_fa) == 3, f"Expected 3 surviving deals in filter_already_alerted, got {len(out_fa)}"
    finally:
        shutil.rmtree(tmpdir)
    print("  ✓ test_route_date_price_dedup_survives_lost_cooldown_state")


def test_stale_notice_state_resets_on_recovery():
    """Clearing stale state when data recovers allows the next outage to alert promptly."""
    tmpdir = tempfile.mkdtemp()
    state_path = os.path.join(tmpdir, "stale_state.json")
    try:
        assert sfr._stale_notice_allowed(state_path=state_path) is True
        sfr._record_stale_notice_sent(generated="2026-12-10T01:00:00Z", state_path=state_path)
        assert sfr._stale_notice_allowed(state_path=state_path) is False
        sfr._clear_stale_notice_state(state_path=state_path)
        assert sfr._stale_notice_allowed(state_path=state_path) is True
        # Idempotent when file is already absent
        sfr._clear_stale_notice_state(state_path=state_path)
    finally:
        shutil.rmtree(tmpdir)
    print("  ✓ test_stale_notice_state_resets_on_recovery")


def test_run_lock_prevents_overlap():
    """Non-blocking flock prevents a second overlapping run and releases cleanly."""
    import fcntl
    tmpdir = tempfile.mkdtemp()
    lock_path = os.path.join(tmpdir, "report.lock")
    try:
        ok1, fh1 = sfr._acquire_run_lock(lock_path=lock_path)
        assert ok1 is True and fh1 is not None
        ok2, fh2 = sfr._acquire_run_lock(lock_path=lock_path)
        assert ok2 is False and fh2 is None
        fcntl.flock(fh1.fileno(), fcntl.LOCK_UN)
        fh1.close()
        ok3, fh3 = sfr._acquire_run_lock(lock_path=lock_path)
        assert ok3 is True and fh3 is not None
        fcntl.flock(fh3.fileno(), fcntl.LOCK_UN)
        fh3.close()
    finally:
        shutil.rmtree(tmpdir)
    print("  ✓ test_run_lock_prevents_overlap")



# ─── Helpers for A / B / C tests ─────────────────────────────────────

def _iso_offset(*, minutes: float = 0, hours: float = 0) -> str:
    ts = _now_hk() + dt.timedelta(hours=hours, minutes=minutes)
    return ts.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _make_route(code: str, name: str, price: float, typical: float,
                yest_price: float | None = None, month: int = 5, day: int = 10,
                airline: str = "CX") -> dict:
    cd = {
        "year": 2027,
        "month": month,
        "day": day,
        "stay": 5,
        "price": price,
        "flight": {"airline": airline, "stops": 0, "return_stops": 0, "direct": True},
        "history": {},
    }
    if yest_price is not None:
        cd["history"]["1d"] = {"price": yest_price}
    return {
        "route": code,
        "destination": {"code": code, "name": f"{name} ({code})"},
        "typicalPrice": typical,
        "cheapestDates": [cd],
    }


def _init_alerts_db(db_path: str) -> None:
    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            detected_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            airport TEXT NOT NULL,
            airline TEXT NOT NULL,
            dest_code TEXT NOT NULL,
            dest_name TEXT NOT NULL,
            region TEXT,
            price REAL NOT NULL,
            old_price REAL,
            drop_amount REAL,
            drop_pct REAL,
            dep_date TEXT,
            dep_date_label TEXT,
            first_seen_at TEXT,
            telegram_published_at TEXT,
            web_published_at TEXT
        )
    """)
    conn.commit()
    conn.close()


# ─── Item A: load_with_fallback freshness & clock-skew ───────────────

def test_load_with_fallback_api_newer_than_stale_local_no_stale_notice():
    """A: API newer than a stale (>2h) local file is chosen, and no stale notice fires."""
    import json
    tmpdir = tempfile.mkdtemp()
    local_path = os.path.join(tmpdir, "all_dates.json")
    try:
        stale_local = {
            "generated": _iso_offset(hours=-3),
            "results": [_make_route("NRT", "東京成田", 1800, 2600, yest_price=2100)],
        }
        with open(local_path, "w", encoding="utf-8") as fh:
            json.dump(stale_local, fh)

        fresh_api = {
            "generated": _iso_offset(minutes=-10),
            "results": [_make_route("NRT", "東京成田", 1700, 2600, yest_price=2100)],
        }
        api_called = []

        def fake_fetch():
            api_called.append(True)
            return fresh_api

        chosen = sfr.load_with_fallback(fake_fetch, local_path)
        assert api_called == [True], "Stale local (>2h) must trigger live API fetch"
        assert chosen == fresh_api, "Newer API data must win over stale local file"
        assert sfr._stale_scan_notice(chosen) is None, "Fresh API data must not trigger stale notice"
    finally:
        shutil.rmtree(tmpdir)
    print("  ✓ test_load_with_fallback_api_newer_than_stale_local_no_stale_notice")


def test_load_with_fallback_trusts_fresh_local_and_clock_skew():
    """A: Local <=2h (or up to 5m future clock skew) is trusted without calling API."""
    import json
    tmpdir = tempfile.mkdtemp()
    local_path = os.path.join(tmpdir, "all_dates.json")
    try:
        for offset_kwargs in ({"minutes": -45}, {"minutes": 3}):
            local_doc = {
                "generated": _iso_offset(**offset_kwargs),
                "results": [_make_route("KIX", "大阪關西", 1500, 2400, yest_price=1800)],
            }
            with open(local_path, "w", encoding="utf-8") as fh:
                json.dump(local_doc, fh)

            api_called = []
            chosen = sfr.load_with_fallback(lambda: (api_called.append(True), None)[1], local_path)
            assert not api_called, f"Fresh local ({offset_kwargs}) should not call API"
            assert chosen == local_doc
            assert sfr._stale_scan_notice(chosen) is None
    finally:
        shutil.rmtree(tmpdir)
    print("  ✓ test_load_with_fallback_trusts_fresh_local_and_clock_skew")


def test_load_with_fallback_both_stale_picks_newer_and_triggers_stale_notice():
    """A: When BOTH local and API are stale (>2h) or API fails, pick newer and emit stale notice."""
    import json
    tmpdir = tempfile.mkdtemp()
    local_path = os.path.join(tmpdir, "all_dates.json")
    try:
        # Local 3h old, API 5h old -> local is newer, still stale -> stale notice
        local_3h = {
            "generated": _iso_offset(hours=-3),
            "results": [_make_route("TPE", "台北", 1000, 1600, yest_price=1200)],
        }
        api_5h = {
            "generated": _iso_offset(hours=-5),
            "results": [_make_route("TPE", "台北", 1050, 1600, yest_price=1200)],
        }
        with open(local_path, "w", encoding="utf-8") as fh:
            json.dump(local_3h, fh)

        chosen = sfr.load_with_fallback(lambda: api_5h, local_path)
        assert chosen == local_3h, "Newer stale local (3h) should beat older stale API (5h)"
        assert sfr._stale_scan_notice(chosen) is not None, "Both stale must emit stale notice"

        # Local 5h old, API 3h old -> API is newer, still stale -> stale notice
        with open(local_path, "w", encoding="utf-8") as fh:
            json.dump(api_5h, fh)
        chosen2 = sfr.load_with_fallback(lambda: local_3h, local_path)
        assert chosen2 == local_3h, "Newer stale API (3h) should beat older stale local (5h)"
        assert sfr._stale_scan_notice(chosen2) is not None

        # Local 3h old, API unavailable (None) -> local returned, stale notice emitted
        with open(local_path, "w", encoding="utf-8") as fh:
            json.dump(local_3h, fh)
        chosen3 = sfr.load_with_fallback(lambda: None, local_path)
        assert chosen3 == local_3h
        assert sfr._stale_scan_notice(chosen3) is not None
    finally:
        shutil.rmtree(tmpdir)
    print("  ✓ test_load_with_fallback_both_stale_picks_newer_and_triggers_stale_notice")


# ─── Item B: SZX freshness, None handling, stale notice before empty-HKG ─

def test_szx_stale_drops_szx_block_hkg_sends_normally():
    """B: Stale SZX (>2h) with fresh HKG omits SZX block while HKG still sends normally."""
    hkg = {
        "generated": _iso_offset(minutes=-15),
        "results": [_make_route("FUK", "福岡", 1500, 2400, yest_price=1800)],
    }
    szx = {
        "generated": _iso_offset(hours=-3),
        "results": [_make_route("BKK", "曼谷", 1100, 1900, yest_price=1400)],
    }
    assert sfr._stale_scan_notice(hkg, szx) is None, "Fresh HKG + stale SZX must not emit global stale notice"

    state_sum = {}
    msg_sum, rendered_sum = sfr.build_message(hkg, szx, cooldown={}, mode="summary", state=state_sum)
    assert "香港出發" in msg_sum and "福岡" in msg_sum, "HKG block must send normally"
    assert "深圳出發" not in msg_sum and "曼谷" not in msg_sum, "Stale SZX block must be omitted"
    assert len(rendered_sum["hkg_fresh"]) == 1
    assert rendered_sum["szx_fresh"] == [] and rendered_sum["szx_stable"] == []

    state_delta = {}
    msg_delta, rendered_delta = sfr.build_message(hkg, szx, cooldown={}, mode="delta", state=state_delta)
    assert "香港出發" in msg_delta and "福岡" in msg_delta
    assert "深圳出發" not in msg_delta and "曼谷" not in msg_delta
    assert rendered_delta["szx_fresh"] == [] and rendered_delta["szx_stable"] == []
    print("  ✓ test_szx_stale_drops_szx_block_hkg_sends_normally")


def test_szx_none_does_not_emit_empty_szx_block():
    """B: When szx_data is None, no empty SZX block is emitted."""
    hkg = {
        "generated": _iso_offset(minutes=-10),
        "results": [_make_route("OKA", "沖繩", 1200, 2000, yest_price=1500)],
    }
    msg, rendered = sfr.build_message(hkg, None, cooldown={}, mode="summary", state={})
    assert "香港出發" in msg and "沖繩" in msg
    assert "深圳出發" not in msg, "szx_data=None must not emit an empty SZX block"
    assert rendered["szx_fresh"] == [] and rendered["szx_stable"] == []
    print("  ✓ test_szx_none_does_not_emit_empty_szx_block")


def test_missing_or_corrupt_hkg_runs_stale_notice_before_empty_return():
    """B: Missing/corrupt all_dates.json still produces the stale notice even if SZX is fresh."""
    fresh_szx = {
        "generated": _iso_offset(minutes=-10),
        "results": [_make_route("BKK", "曼谷", 1100, 1900, yest_price=1400)],
    }
    notice_none = sfr._stale_scan_notice(None, fresh_szx)
    assert notice_none is not None and "未知 HKT" in notice_none

    notice_empty = sfr._stale_scan_notice({"generated": _iso_offset(minutes=-5), "results": []}, fresh_szx)
    assert notice_empty is not None

    # End-to-end check on _main_body(): missing/corrupt all_dates.json + API unavailable
    # must hit the stale notice branch (recording stale state) instead of early-returning.
    tmpdir = tempfile.mkdtemp()
    stale_state_path = os.path.join(tmpdir, "stale_state.json")
    orig_data_dir = sfr.DATA_DIR
    orig_stale_path = sfr.STALE_NOTICE_STATE_PATH
    orig_fetch = sfr.fetch_json_url
    orig_argv = list(sys.argv)
    orig_sync_env = os.environ.get("SYNC_FLIGHTDEALS_SH")
    orig_dry_env = os.environ.get("FLIGHT_DRY_RUN")
    try:
        # Write corrupt all_dates.json and fresh all_dates_szx.json
        with open(os.path.join(tmpdir, "all_dates.json"), "w", encoding="utf-8") as fh:
            fh.write("{corrupt json")
        import json
        with open(os.path.join(tmpdir, "all_dates_szx.json"), "w", encoding="utf-8") as fh:
            json.dump(fresh_szx, fh)

        sfr.DATA_DIR = tmpdir
        sfr.STALE_NOTICE_STATE_PATH = stale_state_path
        sfr.fetch_json_url = lambda url, timeout=15.0: None
        os.environ["SYNC_FLIGHTDEALS_SH"] = "/dev/null"
        os.environ["FLIGHT_DRY_RUN"] = "1"
        sys.argv = ["send_flight_report.py", "--dry-run"]

        rc = sfr._main_body()
        assert rc == 0
        assert os.path.exists(stale_state_path), (
            "Corrupt all_dates.json must trigger stale notice BEFORE empty-HKG early return"
        )
    finally:
        sfr.DATA_DIR = orig_data_dir
        sfr.STALE_NOTICE_STATE_PATH = orig_stale_path
        sfr.fetch_json_url = orig_fetch
        sys.argv = orig_argv
        if orig_sync_env is None:
            os.environ.pop("SYNC_FLIGHTDEALS_SH", None)
        else:
            os.environ["SYNC_FLIGHTDEALS_SH"] = orig_sync_env
        if orig_dry_env is None:
            os.environ.pop("FLIGHT_DRY_RUN", None)
        else:
            os.environ["FLIGHT_DRY_RUN"] = orig_dry_env
        shutil.rmtree(tmpdir)
    print("  ✓ test_missing_or_corrupt_hkg_runs_stale_notice_before_empty_return")


# ─── Item C: Only rendered deals marked / stamped / written to SQL ───

def test_sixth_ranked_deal_not_marked_and_alerted_when_entering_top5():
    """C: Deal ranked 6th (and deals cut by _worth()) are not marked/stamped/SQL-written,
    and the 6th-ranked deal IS alerted later when it enters the top 5."""
    import sqlite3
    tmpdir = tempfile.mkdtemp()
    cooldown_path = os.path.join(tmpdir, "cooldown.json")
    db_path = os.path.join(tmpdir, "drop_alerts.db")
    _init_alerts_db(db_path)

    orig_cd_path = sfr.COOLDOWN_PATH
    orig_db_path = sfr.ALERTS_DB_PATH
    try:
        sfr.COOLDOWN_PATH = cooldown_path
        sfr.ALERTS_DB_PATH = db_path

        # 6 fresh drops passing _worth() (typical_savings >= 25%), ranked by drop_pct:
        #   #1 NRT (-40%), #2 KIX (-35%), #3 FUK (-30%), #4 OKA (-25%), #5 CTS (-20%), #6 NGO (-15%)
        # Plus 1 fresh drop cut by _worth() (typical_savings = 10% < 15%):
        #   SIN (-50% vs yest, but price=1800 vs typical=2000 -> only 10% below typical)
        # Plus 6 stable-only deals (no yest baseline), ranked by typical_savings:
        #   #1 BKK (40%), #2 TPE (36%), #3 ICN (32%), #4 PUS (28%), #5 MNL (24%), #6 SGN (21%)
        routes = [
            _make_route("SIN", "新加坡", 1800, 2000, yest_price=3600),  # cut by _worth()
            _make_route("NRT", "東京成田", 1500, 2500, yest_price=2500),  # #1 (-40%)
            _make_route("KIX", "大阪關西", 1625, 2500, yest_price=2500),  # #2 (-35%)
            _make_route("FUK", "福岡", 1750, 2500, yest_price=2500),      # #3 (-30%)
            _make_route("OKA", "沖繩", 1875, 2500, yest_price=2500),      # #4 (-25%)
            _make_route("CTS", "札幌", 2000, 2800, yest_price=2500),      # #5 (-20%)
            _make_route("NGO", "名古屋", 2125, 2900, yest_price=2500),    # #6 (-15%) -> cut by SECTION_TOP_N
            # 6 stable deals (no 1d baseline)
            _make_route("BKK", "曼谷", 1200, 2000),  # #1 (40%)
            _make_route("TPE", "台北", 1280, 2000),  # #2 (36%)
            _make_route("ICN", "首爾", 1360, 2000),  # #3 (32%)
            _make_route("PUS", "釜山", 1440, 2000),  # #4 (28%)
            _make_route("MNL", "馬尼拉", 1520, 2000), # #5 (24%)
            _make_route("SGN", "胡志明市", 1580, 2000), # #6 (21%) -> cut by SECTION_TOP_N
        ]
        hkg = {"generated": _iso_offset(minutes=-10), "results": routes}

        cooldown = {}
        state = {}

        # Run 1 (summary): only top 5 fresh (NRT..CTS) and top 5 stable (BKK..MNL) rendered
        msg1, rendered1 = sfr.build_message(hkg, None, cooldown=cooldown, mode="summary", state=state)
        cooldown, sql_n1 = sfr.record_rendered_alerts(rendered1, cooldown, export_json=False)

        fresh_codes_1 = [d["code"] for d in rendered1["hkg_fresh"]]
        stable_codes_1 = [d["code"] for d in rendered1["hkg_stable"]]
        assert fresh_codes_1 == ["NRT", "KIX", "FUK", "OKA", "CTS"], f"Unexpected top-5 fresh: {fresh_codes_1}"
        assert stable_codes_1 == ["BKK", "TPE", "ICN", "PUS", "MNL"], f"Unexpected top-5 stable: {stable_codes_1}"

        # Message assertions
        assert "名古屋" not in msg1, "6th fresh deal (NGO) must not be in msg1"
        assert "新加坡" not in msg1, "_worth()-cut deal (SIN) must not be in msg1"
        assert "胡志明市" not in msg1, "6th stable deal (SGN) must not be in msg1"

        # state['seen'] assertions
        seen_keys_1 = set(state.get("seen", {}).keys())
        assert "HKG→名古屋 (NGO)" not in seen_keys_1, "6th fresh deal must NOT be marked in state['seen']"
        assert "HKG→新加坡 (SIN)" not in seen_keys_1, "_worth()-cut deal must NOT be marked in state['seen']"
        assert "HKG→胡志明市 (SGN)" not in seen_keys_1, "6th stable deal must NOT be marked in state['seen']"
        assert "HKG→東京成田 (NRT)" in seen_keys_1 and "HKG→曼谷 (BKK)" in seen_keys_1

        # Cooldown assertions
        assert "HKG→名古屋 (NGO)" not in cooldown, "6th fresh deal must NOT be stamped in cooldown"
        assert "HKG→新加坡 (SIN)" not in cooldown, "_worth()-cut deal must NOT be stamped in cooldown"
        assert len(cooldown) == 5, f"Expected 5 cooldown entries, got {len(cooldown)}: {list(cooldown)}"

        # SQL assertions
        assert sql_n1 == 5, f"Expected 5 SQL alerts written, got {sql_n1}"
        conn = sqlite3.connect(db_path)
        sql_codes_1 = {r[0] for r in conn.execute("SELECT dest_code FROM alerts").fetchall()}
        conn.close()
        assert sql_codes_1 == {"NRT", "KIX", "FUK", "OKA", "CTS"}, f"Unexpected SQL codes: {sql_codes_1}"

        # Run 2 (delta): top 5 fresh are in cooldown and top 5 stable are in seen ->
        # NGO (formerly #6 fresh) and SGN (formerly #6 stable) now enter the top 5 and MUST alert!
        fps = sfr.load_recent_sql_fingerprints(db_path=db_path)
        msg2, rendered2 = sfr.build_message(
            hkg, None, cooldown=cooldown, mode="delta", state=state, recent_fingerprints=fps
        )
        cooldown, sql_n2 = sfr.record_rendered_alerts(rendered2, cooldown, export_json=False)

        assert [d["code"] for d in rendered2["hkg_fresh"]] == ["NGO"], (
            f"6th fresh deal (NGO) should now be alerted: {rendered2['hkg_fresh']}"
        )
        assert [d["code"] for d in rendered2["hkg_stable"]] == ["SGN"], (
            f"6th stable deal (SGN) should now be alerted: {rendered2['hkg_stable']}"
        )
        assert "名古屋" in msg2 and "胡志明市" in msg2
        assert "東京成田" not in msg2 and "新加坡" not in msg2

        # After Run 2, NGO and SGN ARE marked/alerted; SIN is still excluded everywhere
        assert "HKG→名古屋 (NGO)" in state["seen"]
        assert "HKG→胡志明市 (SGN)" in state["seen"]
        assert "HKG→名古屋 (NGO)" in cooldown
        assert "HKG→新加坡 (SIN)" not in state["seen"]
        assert "HKG→新加坡 (SIN)" not in cooldown
        assert sql_n2 == 1
        conn = sqlite3.connect(db_path)
        sql_codes_2 = {r[0] for r in conn.execute("SELECT dest_code FROM alerts").fetchall()}
        conn.close()
        assert sql_codes_2 == {"NRT", "KIX", "FUK", "OKA", "CTS", "NGO"}
    finally:
        sfr.COOLDOWN_PATH = orig_cd_path
        sfr.ALERTS_DB_PATH = orig_db_path
        shutil.rmtree(tmpdir)
    print("  ✓ test_sixth_ranked_deal_not_marked_and_alerted_when_entering_top5")

# ─── Runner ──────────────────────────────────────────────────────────

def main():
    tests = [
        # Phantom detection
        test_phantom_detects_matching_fingerprint,
        test_phantom_allows_real_new_drop,
        test_phantom_tolerates_exporter_rounding,
        test_phantom_legacy_entry_never_triggers,
        test_phantom_no_fingerprint_stored,
        # Filtering
        test_filter_suppresses_within_6h,
        test_filter_suppresses_phantom_after_6h,
        test_filter_allows_genuine_new_drop_after_6h,
        test_filter_passes_unseen_route,
        test_filter_mixed_phantom_and_real,
        # Migration
        test_migrate_legacy_to_stamped,
        # mark_alerted
        test_mark_alerted_with_payload_creates_dict,
        test_mark_alerted_legacy_fallback_when_no_payload,
        test_mark_alerted_gc_removes_expired,
        # End-to-end
        test_round_trip_phantom_suppression,
        test_round_trip_real_drop_after_phantom,
        test_expired_cooldown_no_double_send_11_12,
        test_mark_alerted_preserves_active_and_restamps_expired,
        test_mark_alerted_gc_never_deletes_just_alerted,
        test_route_date_price_dedup_survives_lost_cooldown_state,
        test_stale_notice_state_resets_on_recovery,
        test_run_lock_prevents_overlap,
        # Item A: load_with_fallback freshness & clock-skew
        test_load_with_fallback_api_newer_than_stale_local_no_stale_notice,
        test_load_with_fallback_trusts_fresh_local_and_clock_skew,
        test_load_with_fallback_both_stale_picks_newer_and_triggers_stale_notice,
        # Item B: SZX freshness, None handling, stale notice order
        test_szx_stale_drops_szx_block_hkg_sends_normally,
        test_szx_none_does_not_emit_empty_szx_block,
        test_missing_or_corrupt_hkg_runs_stale_notice_before_empty_return,
        # Item C: Only rendered deals marked / stamped / SQL-written
        test_sixth_ranked_deal_not_marked_and_alerted_when_entering_top5,
    ]
    print(f"Running {len(tests)} tests...")
    failures = []
    for t in tests:
        try:
            t()
        except AssertionError as e:
            failures.append((t.__name__, str(e)))
            print(f"  ✗ {t.__name__}: {e}")
        except Exception as e:
            failures.append((t.__name__, f"{type(e).__name__}: {e}"))
            print(f"  ✗ {t.__name__}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"❌ {len(failures)} of {len(tests)} tests FAILED")
        return 1
    print(f"✅ All {len(tests)} tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
