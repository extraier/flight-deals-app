"""Proxy rotator daemon: flips /data/proxy_state.json between 'grandma' and 'nas' every N seconds.

Hermes 2026-09-03 v2: SCAN-AWARE rotation + PROBE-AWARE ban detection.

After each flip, runs a probe window to check if the new IP gets data from
Google. If ALL probe routes return no data, triggers a global ban pause
(shared across all scanners via cycle_resume.set_ban_pause).

Probe window: PROBE_ROUTES_COUNT routes × ~ROUTE_DELAY_SECONDS. Default = 3
routes × 60s = 180s probe. After probe completes, check probe_results.json.
If 0 data → ban pause for BAN_PAUSE_SECONDS.

State files:
  - /data/proxy_state.json   - current active IP, last flipped time, flip_count
  - /data/.probe_results.json - recent probe outcomes (data_count, no_data_count, started_at)
  - /data/.ban_state.json     - global ban pause (set by cycle_resume.set_ban_pause)

The probe uses a single Python invocation that re-uses the same searcher
infrastructure as the real scanners. We use the cheapest route (HKG→SIN or
HKG→BKK) since the goal is to verify IP health, not collect data.
"""

import argparse
import json
import os
import sys
import time
import subprocess as sp
from datetime import datetime, timezone, timedelta
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scan_gate  # Claude 2026-12-15: shared throttle gate

# Hermes 2026-09-03: Force HKT timezone
import os as _hkt_os
_hkt_os.environ.setdefault('TZ', 'Asia/Hong_Kong')
try:
    import time as _hkt_time
    _hkt_time.tzset()
except Exception:
    pass


STATE_FILE = '/data/proxy_state.json'
PROBE_RESULTS_FILE = '/data/.probe_results.json'
CYCLE_RESUME_FILE = '/data/cycle_resume.py'

GRANDMA_URL = 'socks5h://100.99.60.19:1080'
# Hermes 2026-09-06: ds220plus (Synology NAS, Tailscale 100.68.97.126, egress 218.250.59.206)
# Routed via SSH SOCKS5 dynamic forward set up by orchestrator (port 1081)
DS220PLUS_URL = 'socks5h://127.0.0.1:1081'
HKT = timezone(timedelta(hours=8))

# Patterns that indicate a scanner is mid-route. If ANY match, defer the flip.
SCANNER_IN_FLIGHT_PATTERNS = [
    'fli_4x_daily.py',
    'fli_4x_daily_szx.py',
    'fli_uo_4x_daily.py',
    'fli_cx_4x_daily.py',
    'airline_scanner_base',
]

# Probe settings
# Hermes 2026-09-03 v2: how many cheap routes to test after a flip
PROBE_ROUTES_COUNT = int(os.environ.get('PROBE_ROUTES_COUNT', '3'))
# Hermes 2026-11-05: module-level so _run_probe_body() can reach it.
PROBE_ROUTES = ['HKG→BKK', 'HKG→SIN', 'HKG→TPE']
# Each probe route takes ~PROBE_ROUTE_DELAY seconds
PROBE_ROUTE_DELAY = int(os.environ.get('PROBE_ROUTE_DELAY', '20'))
# Hermes 2026-11-06 #3: after an IP cooldown expires, wait before probing
# so we don't re-tax Google mid-scan and refresh 90-min bans.
PROBE_AFTER_COOLDOWN_DELAY_SECONDS = int(os.environ.get(
    'PROBE_AFTER_COOLDOWN_DELAY_SECONDS',
    str(max(60, PROBE_ROUTE_DELAY * PROBE_ROUTES_COUNT)),
))
# How many seconds the SCAN must wait for scanner route to finish before flipping
SCANNER_WAIT_MAX_SECONDS = 90

# Ban pause (mirror of cycle_resume.py)
BAN_PAUSE_SECONDS = int(os.environ.get('BAN_PAUSE_SECONDS', str(90 * 60)))


def log(msg):
    ts = datetime.now(HKT).strftime('%Y-%m-%d %H:%M:%S')
    print(f'[proxy_rotator {ts}] {msg}', flush=True)


def read_state():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
        # Hermes 2026-11-05: validate against PROXIES itself. The old
        # hardcoded whitelist ('grandma', 'nas') omitted 'ds220plus', so
        # read_state() REJECTED a valid persisted state and fell back to
        # {'active': 'grandma'} -- silently reverting the egress to the
        # already-banned IP on every rotator start.
        if state.get('active') in PROXIES:
            return state
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    return {'active': 'grandma', 'last_flipped': None, 'flip_count': 0}


# Hermes 2026-11-05: the ORCHESTRATOR reads /install/proxy_state.json
# (fli_queue_orchestrator.py: PROXY_STATE_FILE), while this rotator writes
# /data/proxy_state.json. Two different files -> the orchestrator read a
# snapshot frozen since 2026-09-20 and proxy rotation was a silent no-op.
# Publish to BOTH so the rotator's state actually reaches the scanner.
PROXY_STATE_MIRROR = '/install/proxy_state.json'


def _write_json_atomic(path, state):
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, path)


def write_state(state):
    _write_json_atomic(STATE_FILE, state)
    try:
        _write_json_atomic(PROXY_STATE_MIRROR, state)
    except Exception as e:
        print('proxy_rotator: mirror to %s failed: %s'
              % (PROXY_STATE_MIRROR, e), flush=True)


def read_probe_results():
    try:
        with open(PROBE_RESULTS_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def write_probe_results(data):
    tmp = PROBE_RESULTS_FILE + '.tmp'
    try:
        with open(tmp, 'w') as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, PROBE_RESULTS_FILE)
    except Exception as e:
        log(f'ERROR writing probe results: {e!r}')


def clear_probe_results():
    try:
        if os.path.exists(PROBE_RESULTS_FILE):
            os.remove(PROBE_RESULTS_FILE)
    except Exception:
        pass


def set_ban_pause(reason, data_count, no_data_count, pause_kind='shadow_ban', pause_duration_seconds=None):
    """Trigger global ban pause by writing .ban_state.json directly.
    Mirrors cycle_resume.set_ban_pause() so we don't import it.
    """
    now = datetime.now()
    effective_duration = pause_duration_seconds if pause_duration_seconds is not None else BAN_PAUSE_SECONDS
    pause_until = now + timedelta(seconds=effective_duration)  # Hermes 2026-09-04: was BAN_PAUSE_SECONDS only, ignored the parameter
    ban_data = {
        'detected_at': now.isoformat(timespec='seconds'),
        'pause_until': pause_until.isoformat(timespec='seconds'),
        'pause_duration_seconds': pause_duration_seconds if pause_duration_seconds is not None else BAN_PAUSE_SECONDS,
        'reason': reason,
        'paused_by': 'proxy_rotator',
        'pause_kind': pause_kind,
        'data_count': data_count,
        'no_data_count': no_data_count,
    }
    # Hermes 2026-11-05: publish to BOTH /data and /install so the scanner
    # (which reads /install via cycle_resume) and this rotator agree.
    _written = False
    _last_err = None
    for _dest in ('/install/.ban_state.json', '/data/.ban_state.json'):
        _tmp = _dest + '.tmp'
        try:
            with open(_tmp, 'w') as f:
                json.dump(ban_data, f, indent=2)
            os.replace(_tmp, _dest)
            _written = True
        except Exception as e:
            _last_err = e
    if _written:
        log(f'BAN PAUSE TRIGGERED by proxy_rotator: {reason}. '
            f'Pausing all scanners for {BAN_PAUSE_SECONDS/60:.0f}min until {ban_data["pause_until"]}')
        return ban_data
    log(f'ERROR writing ban_state.json: {_last_err!r}')
    return None


def is_ban_paused():
    """Check if ban pause is currently active. Returns dict or None."""
    # Hermes 2026-11-05: cycle_resume.py writes /install/.ban_state.json
    # (BAN_STATE_FILE, 2026-09-20 Phase 2) but this rotator read
    # /data/.ban_state.json -- two different files, so the rotator never saw
    # the scanner's ban pause and kept probing a banned IP. Read /install
    # first, fall back to /data.
    data = None
    for _p in ('/install/.ban_state.json', '/data/.ban_state.json'):
        try:
            with open(_p) as f:
                data = json.load(f)
            break
        except (FileNotFoundError, json.JSONDecodeError, ValueError):
            continue
    if data is not None:
        try:
            pause_until = datetime.fromisoformat(data.get('pause_until', ''))
            if datetime.now() < pause_until:
                return data
            # Expired - clean up both copies
            for _p in ('/install/.ban_state.json', '/data/.ban_state.json'):
                try:
                    os.remove(_p)
                except Exception:
                    pass
        except ValueError:
            pass
    return None


# Hermes 2026-09-06: 3-IP rotation (was 2). Round-robin through nas -> grandma -> ds220plus.
PROXIES = ['nas', 'grandma']  # ds220plus rested 2026-12-04 ban test
PROXY_URLS = {
    'nas': 'direct',         # no proxy (use direct egress IP)
    'grandma': GRANDMA_URL,
    'ds220plus': 'socks5h://192.168.50.35:1081',
}

def flip(state):
    current = state.get('active', 'nas')
    try:
        idx = PROXIES.index(current)
    except ValueError:
        idx = 0
    new_idx = (idx + 1) % len(PROXIES)
    new_active = PROXIES[new_idx]
    cooldown_seconds = int(os.environ.get('PROXY_COOLDOWN_SECONDS', '300'))
    cooldown_until = datetime.now(HKT).timestamp() + cooldown_seconds
    return {
        'active': new_active,
        'last_flipped': datetime.now(HKT).isoformat(),
        'flip_count': state.get('flip_count', 0) + 1,
        'cooldown_until': cooldown_until,
    }


def scanner_in_flight():
    """Return True if any of the SCANNER_IN_FLIGHT_PATTERNS is alive."""
    for pat in SCANNER_IN_FLIGHT_PATTERNS:
        try:
            r = sp.run(['pgrep', '-f', pat], capture_output=True, text=True, timeout=2)
            if r.stdout.strip():
                return True
        except Exception:
            try:
                r = sp.run(['ps', '-eo', 'cmd'], capture_output=True, text=True, timeout=2)
                if pat in r.stdout:
                    return True
            except Exception:
                pass
    return False


def _apply_probe_proxy(active_proxy):
    """Hermes 2026-11-05: point the probe at the proxy it is testing.

    The rotator flips `active` and then probes to decide whether that IP
    is throttled -- but the probe never set any proxy env var, so every
    probe went out via the container's DIRECT egress regardless of which
    proxy was selected. The verdict was therefore always about the NAS IP,
    which made rotation useless (a good rotated IP was condemned because
    the NAS IP was throttled).

    Returns the saved environment so the caller can restore it.
    """
    _saved = {k: os.environ.get(k) for k in
              ('HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY', 'PROXY_TUNNEL')}
    _url = PROXY_URLS.get(active_proxy, 'direct')
    for _k in _saved:
        os.environ.pop(_k, None)
    if _url and _url != 'direct':
        os.environ['HTTPS_PROXY'] = _url
        os.environ['HTTP_PROXY'] = _url
        os.environ['ALL_PROXY'] = _url
        os.environ['PROXY_TUNNEL'] = _url
        log(f'Probe egress: {active_proxy} -> {_url}')
    else:
        log(f'Probe egress: {active_proxy} -> direct')
    return _saved


def _restore_probe_proxy(saved):
    for _k, _v in (saved or {}).items():
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v


def run_probe():
    """Run a small probe to test if the new proxy gets data from Google.

    Uses the same fli.search.SearchDates infrastructure as the real scanners.
    Probes the cheapest HKG routes (BKK, SIN, TPE - short-haul).

    Writes results to PROBE_RESULTS_FILE with:
      {
        "started_at": ISO,
        "finished_at": ISO,
        "active_proxy": "nas" | "grandma",
        "data_count": N,
        "no_data_count": N,
        "routes_tested": ["HKG→BKK", ...]
      }
    """
    log(f'Starting {PROBE_ROUTES_COUNT}-route probe to verify new IP...')

    # Import inside the function to avoid loading the full fli stack on every flip
    sys.path.insert(0, '/install')
    sys.path.insert(0, '/data')

    try:
        from fli.search import SearchDates
    except Exception as e:
        log(f'ERROR: cannot import SearchDates: {e!r}')
        return None

    # Hermes 2026-11-05: apply the proxy BEFORE creating the searcher, so
    # curl_cffi picks it up. Without this the probe always used the direct
    # egress and could not tell the three IPs apart.
    _active = os.environ.get('PROBE_ACTIVE_PROXY', 'nas')
    _saved_proxy = _apply_probe_proxy(_active)
    try:
        # Build the searcher AFTER the proxy env is set so curl_cffi's
        # session picks up HTTPS_PROXY/ALL_PROXY.
        searcher = SearchDates()
        return _run_probe_body(searcher)
    finally:
        _restore_probe_proxy(_saved_proxy)


def _run_probe_body(searcher):
    data_count = 0
    no_data_count = 0
    routes_tested = []
    _classifications = {}  # Hermes 2026-09-03: throttle-aware probe

    started_at = datetime.now()

    for route in PROBE_ROUTES[:PROBE_ROUTES_COUNT]:
        origin, dest = route.split('→')
        routes_tested.append(route)
        try:
            # Use the same scan_route signature as the real scanners
            from datetime import datetime as _dt, timedelta as _td
            dep = _dt.now().strftime('%Y-%m-%d')
            ret = (_dt.now() + _td(days=14)).strftime('%Y-%m-%d')

            # Minimal filters - just try to get any data
            from fli.models.google_flights.dates import DateSearchFilters
            from fli.models.google_flights.base import FlightSegment, TripType, PassengerInfo
            from fli.core.parsers import resolve_enum
            from fli.models import Airport

            orig_apt = resolve_enum(Airport, origin)
            dest_apt = resolve_enum(Airport, dest)
            from datetime import timedelta as _td2
            travel_date = (_dt.now() + _td2(days=14)).strftime('%Y-%m-%d')
            return_date = (_dt.now() + _td2(days=21)).strftime('%Y-%m-%d')
            filters = DateSearchFilters(
                trip_type=TripType.ROUND_TRIP,
                passenger_info=PassengerInfo(adults=1),
                flight_segments=[
                    FlightSegment(
                        departure_airport=[[orig_apt, 0]],
                        arrival_airport=[[dest_apt, 0]],
                        travel_date=travel_date,
                    ),
                    FlightSegment(
                        departure_airport=[[dest_apt, 0]],
                        arrival_airport=[[orig_apt, 0]],
                        travel_date=return_date,
                    ),
                ],
                from_date=travel_date,
                to_date=(_dt.now() + _td2(days=60)).strftime('%Y-%m-%d'),
                duration=7,
            )
            try:
                from throttle_classify import traced_search_call, classify_search_response as _csr
                def _do():
                    return searcher.search(filters, currency='HKD', country='HK')
                result, _elapsed, _body = traced_search_call(_do)
                _classification = _csr(result, _elapsed, _body)
            except TypeError:
                from throttle_classify import traced_search_call, classify_search_response as _csr
                def _do():
                    return searcher.search(filters)
                result, _elapsed, _body = traced_search_call(_do)
                _classification = _csr(result, _elapsed, _body)
            except Exception as _te:
                # throttle_classify import error - fall back to direct call
                try:
                    result = searcher.search(filters, currency='HKD', country='HK')
                except TypeError:
                    result = searcher.search(filters)
                _elapsed = -1.0
                _body = None
                _classification = "unknown"
            has_data = bool(result and (
                (isinstance(result, list) and len(result) > 0) or
                (hasattr(result, 'flights') and len(result.flights) > 0)
            ))
            if has_data:
                data_count += 1
                if isinstance(result, list):
                    _n = len(result)
                else:
                    _n = len(result.flights)
                log(f'  probe {route}: data ({_n} entries)' + (f' [classify={_classification}]' if _classification != 'clean' else ''))
            else:
                no_data_count += 1
                _classifications[route] = _classification
                log(f'  probe {route}: no data [classify={_classification}]')
        except Exception as e:
            no_data_count += 1
            log(f'  probe {route}: ERROR ({type(e).__name__}: {e!r})')

        if route != routes_tested[-1]:
            time.sleep(PROBE_ROUTE_DELAY)

    finished_at = datetime.now()
    state = read_state()
    result_data = {
        'started_at': started_at.isoformat(timespec='seconds'),
        'finished_at': finished_at.isoformat(timespec='seconds'),
        'active_proxy': state['active'],
        'data_count': data_count,
        'no_data_count': no_data_count,
        'routes_tested': routes_tested,
        'classifications': _classifications,  # Hermes 2026-09-03 v4: throttle-aware
    }
    write_probe_results(result_data)
    log(f'Probe complete: data={data_count}/{len(routes_tested)}, no_data={no_data_count}')

    return result_data


# Hermes 2026-11-05: per-IP ban memory.
#
# The probe now tests the IP it actually flipped to (see _apply_probe_proxy).
# That makes the rotator's verdict accurate -- but it also means the rotator
# was re-probing already-banned IPs every 5 minutes, and every probe against
# a banned IP EXTENDS its ban clock. With all three fleet IPs throttled that
# is a permanent quota burn that prevents recovery.
#
# This file remembers which IPs are known-throttled and until when, so the
# rotator can stay quiet and let the cooldowns actually expire.
IP_BANS_FILE = '/install/.proxy_ip_bans.json'
# Hermes 2026-11-05: /install is the host's tmpfs -> wiped on a NAS reboot.
# Mirror the ban memory to /data (persistent /volume1) and read whichever
# copy is freshest, so a reboot does not make the rotator re-probe IPs it
# already knows are banned.
IP_BANS_FILE_PERSIST = '/data/.proxy_ip_bans.json'

# How long an IP stays "known throttled" without being re-probed.
# Chosen to outlast a typical Google throttle window so the rotator stops
# burning quota on an IP that has not had time to recover.
IP_BAN_COOLDOWN_SECONDS = int(os.environ.get('IP_BAN_COOLDOWN_SECONDS', str(90 * 60)))

# When every IP is known-throttled, wait this long before testing again.
ALL_IPS_BANNED_REST_SECONDS = int(os.environ.get('ALL_IPS_BANNED_REST_SECONDS', str(30 * 60)))


def _load_ip_bans():
    best = {}
    best_at = ''
    for _p in (IP_BANS_FILE_PERSIST, IP_BANS_FILE):
        try:
            with open(_p) as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        # pick the copy whose newest record is the most recent
        _at = ''
        for _rec in data.values():
            if isinstance(_rec, dict):
                _at = max(_at, str(_rec.get('recorded_at', '')))
        if not best or _at > best_at:
            best, best_at = data, _at
    return best


def _save_ip_bans(data):
    ok = False
    for _p in (IP_BANS_FILE, IP_BANS_FILE_PERSIST):
        try:
            tmp = _p + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, _p)
            ok = True
        except Exception as e:
            log(f'ERROR writing {_p}: {e!r}')
    return ok


def _ip_ban_active(ip, bans=None):
    """Return the ban record for `ip` if its cooldown has not expired."""
    bans = _load_ip_bans() if bans is None else bans
    rec = bans.get(ip)
    if not rec:
        return None
    try:
        until = float(rec.get('until_epoch', 0))
    except (TypeError, ValueError):
        return None
    if until > time.time():
        return rec
    return None


def all_ips_banned(bans=None):
    """True when EVERY known proxy is inside its ban cooldown."""
    bans = _load_ip_bans() if bans is None else bans
    if not bans:
        return False
    for p in PROXIES:
        if _ip_ban_active(p, bans) is None:
            return False
    return True


def record_ip_ban(ip, reason, cooldown_seconds=None):
    """Remember that `ip` returned throttle stubs, and for how long."""
    if not ip:
        return
    # Claude 2026-12-15: escalating cooldown (90m -> 3h -> 6h) and close the
    # shared scan gate when every proxy is throttled. Scanners read the gate.
    try:
        scan_gate.record_ban(ip, reason, log=log)
        return
    except Exception as e:
        log(f'scan_gate.record_ban failed ({e!r}); falling back to fixed cooldown')
    cd = int(cooldown_seconds or IP_BAN_COOLDOWN_SECONDS)
    bans = _load_ip_bans()
    bans[ip] = {
        'until_epoch': time.time() + cd,
        'recorded_at': datetime.now(HKT).isoformat(),
        'reason': reason,
    }
    _save_ip_bans(bans)
    log(f'Remembered {ip} as throttled for {cd/60:.0f}min ({reason})')


def evaluate_probe_and_pause(probe_data):
    """If probe returned all no-data on the just-flipped IP, trigger ban pause."""
    if not probe_data:
        return False
    total = probe_data.get('data_count', 0) + probe_data.get('no_data_count', 0)
    if total == 0:
        return False
    data_count = probe_data.get('data_count', 0)
    if data_count == 0:
        # Hermes 2026-09-03 v4: pause_kind comes from probe classifications.
        # If all no-data routes were 95-byte [13] throttle stubs, set a 10-min
        # backoff (pause_kind='throttle_backoff') instead of the 90-min
        # shadow-ban pause.
        classifications = probe_data.get('classifications', {}) or {}
        routes_tested = probe_data.get('routes_tested', [])
        no_data_classifications = [
            classifications.get(r) for r in routes_tested
            if classifications.get(r) and classifications.get(r) != 'clean'
        ]
        all_throttle = bool(no_data_classifications) and all(
            c == 'throttle' for c in no_data_classifications
        )
        if all_throttle:
            reason = (
                f'after flip to {probe_data.get("active_proxy", "?")}: '
                f'{len(no_data_classifications)}/{total} probe routes returned '
                f'throttle stubs (95-byte [13]) - 10min backoff'
            )
            # Hermes 2026-11-05: remember this IP so the rotator does not
            # re-probe it (each probe extends the ban clock).
            record_ip_ban(probe_data.get('active_proxy'), reason)
            ban_state = set_ban_pause(
                reason=reason,
                data_count=data_count,
                no_data_count=probe_data.get('no_data_count', 0),
                pause_kind='throttle_backoff',
                pause_duration_seconds=600,
            )
            return ban_state is not None
        reason = f'after flip to {probe_data.get("active_proxy", "?")}: {probe_data.get("no_data_count", 0)}/{total} probe routes returned no data'
        ban_state = set_ban_pause(
            reason=reason,
            data_count=data_count,
            no_data_count=probe_data.get('no_data_count', 0),
            pause_kind='shadow_ban',
        )
        return ban_state is not None
    # Claude 2026-12-15: probe got real data -> this IP is clean again.
    try:
        _ip = probe_data.get('active_proxy')
        scan_gate.clear_strikes(_ip, log=log)
        scan_gate.open_gate(f'clean probe on {_ip} ({data_count}/{total} routes with data)', log=log)
    except Exception as e:
        log(f'scan_gate open failed: {e!r}')
    return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--interval', type=int, default=900,
                        help='Seconds between proxy flips (default 300 = 5 min)')
    parser.add_argument('--once', action='store_true',
                        help='Run a single flip + probe cycle then exit')
    parser.add_argument('--no-probe', action='store_true',
                        help='Skip the probe after flipping')
    args = parser.parse_args()

    state = read_state()
    log(f'Started. Current active={state["active"]}, flip_count={state["flip_count"]}, '
        f'interval={args.interval}s, SCAN-AWARE + PROBE-AWARE ban detection')

    while True:
        try:
            time.sleep(args.interval)

            # Hermes 2026-11-06: when ALL three egress IPs are in per-IP cooldown,
            # do not flip at all — rest until the earliest until_epoch so ban
            # clocks can expire (probes already skipped while cooled).
            _bans_all = _load_ip_bans()
            if all_ips_banned(_bans_all):
                try:
                    _earliest = min(
                        float(_bans_all[p]['until_epoch'])
                        for p in PROXIES
                        if p in _bans_all and _ip_ban_active(p, _bans_all) is not None
                    )
                except ValueError:
                    _earliest = time.time() + 60
                _until_str = datetime.fromtimestamp(_earliest, HKT).strftime('%H:%M:%S')
                _wait = max(0.0, _earliest - time.time())
                log(
                    f'All proxies in IP ban cooldown — resting (no flip, no probe) '
                    f'until {_until_str} ({_wait:.0f}s remaining)'
                )
                while time.time() < _earliest:
                    time.sleep(min(60.0, max(0.5, _earliest - time.time())))
                continue

            # Hermes 2026-09-03: skip flip if we're currently in a ban pause.
            # Hermes 2026-11-05: only skip for a pause WE set (paused_by=
            # 'proxy_rotator'). After the ban-state path unification this
            # check also sees the SCANNER's pause -- and that was a deadlock:
            # the scanner pauses because the current egress IP is throttled,
            # so refusing to rotate left it stuck on the banned IP forever.
            # A scanner pause means ROTATE AWAY; our own probe pause means
            # wait out the cooldown.
            _ban = is_ban_paused()
            if _ban is not None and _ban.get('paused_by') == 'proxy_rotator':
                log(f'Skipping flip: own probe ban pause active')
                continue
            if _ban is not None:
                log(f'Flipping despite scanner ban pause '
                    f'(paused_by={_ban.get("paused_by")}) — rotating away '
                    f'from the throttled egress')

            # Defer flip until no scanner route is in flight
            waited = 0
            while scanner_in_flight() and waited < SCANNER_WAIT_MAX_SECONDS:
                if waited == 0:
                    log(f'Deferring flip: scanner route in flight. Polling 2s...')
                time.sleep(2)
                waited += 2
            if waited >= SCANNER_WAIT_MAX_SECONDS:
                log(f'Waited {waited}s for safe-to-flip, gave up. Flipping anyway (may kill route).')

            # Flip
            state = read_state()
            new_state = flip(state)
            write_state(new_state)
            cd = new_state.get('cooldown_until')
            cd_str = ''
            if cd:
                cd_dt = datetime.fromtimestamp(cd, HKT).strftime('%H:%M:%S')
                cd_str = f', cooldown_until={cd_dt}'
            log(f'FLIPPED: {state["active"]} -> {new_state["active"]} '
                f'(flip_count={new_state["flip_count"]}{cd_str})')

            # Clear stale scanner_disabled flag
            disabled_flag = '/data/scanner_disabled.flag'
            try:
                if os.path.exists(disabled_flag):
                    os.remove(disabled_flag)
                    log(f'Cleared {disabled_flag} (safe_scanner can wake)')
            except Exception as e:
                log(f'ERROR clearing {disabled_flag}: {e!r}')

            # Hermes 2026-09-03 v2: Probe the new IP to detect shadow-ban
            if not args.no_probe:
                # Hermes 2026-11-05: do not re-probe an IP we already know
                # is throttled -- every probe against a banned IP extends
                # its ban clock and yields no new information.
                _bans = _load_ip_bans()
                _target = new_state['active']
                if _ip_ban_active(_target, _bans) is not None:
                    log(f'Skipping probe of {_target}: already known throttled '
                        f'(cooldown until {datetime.fromtimestamp(_bans[_target]["until_epoch"], HKT).strftime("%H:%M:%S")}) '
                        f'- probing again would extend the ban clock')
                elif all_ips_banned(_bans):
                    log('All known proxies are throttled - resting without '
                        'probing so the ban clocks can expire')
                else:
                    # Hermes 2026-11-06 #3: rest first, probe later.
                    # Delay one full route-probe window (or until scanner idle)
                    # so a cooldown-expiry probe doesn't re-tax Google mid-scan.
                    _delay = PROBE_AFTER_COOLDOWN_DELAY_SECONDS
                    _waited = 0
                    if scanner_in_flight():
                        log(f'Delaying probe of {_target}: scanner in flight; '
                            f'waiting up to {_delay}s for idle/quiet')
                        while scanner_in_flight() and _waited < _delay:
                            time.sleep(min(5, _delay - _waited))
                            _waited += 5
                    if _waited < _delay:
                        _remain = _delay - _waited
                        log(f'Delaying probe of {_target} by {_remain}s '
                            f'(PROBE_AFTER_COOLDOWN_DELAY_SECONDS={_delay})')
                        time.sleep(_remain)
                    else:
                        log(f'Probe delay of {_target} exhausted wait '
                            f'({_waited}s); probing now')
                    # Tell the probe WHICH proxy to test.
                    os.environ['PROBE_ACTIVE_PROXY'] = _target
                    log(f'Probing {_target} after rest delay')
                    probe_data = run_probe()
                    if probe_data:
                        evaluate_probe_and_pause(probe_data)
                    else:
                        log('Probe failed; not evaluating ban pause')

            if args.once:
                log('--once mode: exiting after one flip+probe cycle')
                sys.exit(0)

        except KeyboardInterrupt:
            log('Shutting down (SIGINT)')
            sys.exit(0)
        except Exception as e:
            log(f'ERROR during flip: {e!r}; will retry next interval')


if __name__ == '__main__':
    main()

# === HERMES_V4_PROXY_THROTTLE_INTEGRATION ===
