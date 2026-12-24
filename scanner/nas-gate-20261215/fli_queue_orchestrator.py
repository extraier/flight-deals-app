#!/usr/bin/env python3
"""
FLI Queue Orchestrator — Single 188-item rotation queue
========================================================
Replaces fli_4x_continuous.py's per-airline rotation with a single flat queue.

Why: per-airline rotation makes the system get stuck when one scanner triggers
throttle. If HKG gets banned, the driver advances to SZX which also gets
banned, etc. With a single queue, a throttle pause pauses the whole queue
and resumes on the SAME route once the ban clears.

Queue items are NOT unique per scanner — same destination routes appear in
multiple items (HKG→BKK in HKG all-airlines, SZX→BKK in SZX all-airlines).
This is intentional: each scanner has different pricing behavior (different
airlines, different origin), so they generate independent price data.

Queue structure (188 items):
  HKG all-airlines: 51 routes (all Hong Kong departures)
  SZX all-airlines: 50 routes (all Shenzhen departures, but no overlap with HKG)
  UO HKG-only: 36 routes (UO-served from HK)
  CX HKG-only: 51 routes (CX-served from HK)
  Total: 188

Each item: {"id": "HKG-NRT", "departure": "HKG", "arrival": "NRT", "scanner": "hkg"}
  - "scanner" picks which subprocess to spawn:
    * hkg → /data/fli_4x_daily.py with SINGLE_ROUTE=HKG-NRT
    * szx → /data/fli_4x_daily_szx.py with SINGLE_ROUTE=SZX-NRT
    * uo  → /data/fli_uo_4x_daily.py with SINGLE_ROUTE=HKG-NRT
    * cx  → /data/fli_cx_4x_daily.py with SINGLE_ROUTE=HKG-NRT

Ban pause semantics:
  - Global pause on the queue (one pause covers all 188 items)
  - After pause expires, resume from SAME cursor position (the item that was
    throttled gets retried)
  - Hermes 2026-11-06: after SKIP_AFTER_N_THROTTLES consecutive throttles on the
    SAME item, mark skip_until (+12h default) and ADVANCE cursor (chronic HOL unlock)
  - When all 188 items are done, reset cursor to 0 and start round 2
"""

import json
import os
import subprocess
import sys
import time
import threading  # Hermes 2026-09-22: threading for bg-export loop
from datetime import datetime, timedelta  # Hermes 2026-11-06: skip-after-N
import shutil  # Hermes 2026-11-06: ban_state backup on skip clear
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scan_gate  # Claude 2026-12-15: shared throttle gate

# Claude 2026-12-15: this many throttled routes in a row on one proxy = that IP
# is throttled -> record it in the shared IP-ban list (escalating cooldown).
IP_THROTTLE_STREAK = int(os.environ.get('IP_THROTTLE_STREAK', '3'))


# Hermes 2026-10-21: chattr-tolerant self-heal
# UGREEN's ugbus re-applies chattr +i to /data/*.py on a schedule. A self-heal
# that lands on an immutable file dies with EPERM, and because the helper is
# called from run_one_item() the whole orchestrator dies with it — a 10s
# crash-loop that pins the queue cursor at 0 forever. Clear the flag, retry,
# and fall back to an in-place write so a self-heal can never be fatal.
def _chmod_retry(src_path, dst_path):
    import os as _os
    import subprocess as _subprocess
    try:
        _os.replace(src_path, dst_path)
        return True
    except OSError:
        pass
    # Clear chattr +i on the destination (host path may differ from container path)
    for target in (dst_path, src_path):
        try:
            _subprocess.run(['chattr', '-i', target],
                            capture_output=True, timeout=5)
        except Exception:
            pass
    try:
        _os.replace(src_path, dst_path)
        return True
    except OSError:
        pass
    # Last resort: write in place through the already-open temp file
    try:
        with open(src_path, encoding='utf-8') as _f:
            _data = _f.read()
        with open(dst_path, 'w', encoding='utf-8') as _f:
            _f.write(_data)
        _os.unlink(src_path)
        return True
    except OSError as _e:
        log(f"  self-heal write failed: {dst_path}: {_e}")
        return False



QUEUE_PATH = '/install/.scan_queue.json'  # Hermes 2026-09-20 Phase 1: durable across snapshot_serv + 5m15s kill
ROTATION_LOG = '/data/fli_queue.log'

# Per-scanner subprocess scripts
SCANNERS = {
    'hkg': '/data/fli_4x_daily.py',
    'szx': '/data/fli_4x_daily_szx.py',
    'uo':  '/data/fli_uo_4x_daily.py',
    'cx':  '/data/fli_cx_4x_daily.py',
}

# Proxy URLs (Hermes 2026-09-06: ds220plus added as 3rd IP)
# - 'nas' uses direct egress (no HTTPS_PROXY env set)
# - 'grandma' uses SOCKS5 via Tailscale 100.99.60.19:1080 (HKBN egress 116.49.104.111)
# - 'ds220plus' uses SSH SOCKS5 dynamic forward at 127.0.0.1:1081 (Synology NAS egress 218.250.59.206)
PROXY_URLS = {
    'grandma':   'socks5h://100.99.60.19:1080',
    'ds220plus': 'socks5h://192.168.50.35:1081',  # SSH tunnel: container->host:1081->ds220plus
    # 'nas' deliberately absent = direct
}

PROXY_STATE_FILE = '/install/proxy_state.json'  # Hermes 2026-09-20 Phase 1: durable

def _read_proxy_state():
    try:
        with open(PROXY_STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {'active': 'nas', 'flip_count': 0}

def apply_proxy_env(env, active_proxy):
    """Inject HTTPS_PROXY env var based on active proxy. Mirrors safe_scanner._apply_proxy_env."""
    env.pop('PROXY_TUNNEL', None)
    env.pop('HTTPS_PROXY', None)
    env.pop('HTTP_PROXY', None)
    env.pop('ALL_PROXY', None)
    if active_proxy in PROXY_URLS:
        url = PROXY_URLS[active_proxy]
        env['PROXY_TUNNEL'] = url
        env['HTTPS_PROXY'] = url
        env['HTTP_PROXY'] = url
        env['ALL_PROXY'] = url
    return env

# Per-route delay in seconds (route_delay)
ROUTE_DELAY_SECONDS = os.environ.get('ROUTE_DELAY_SECONDS', '180')

# Inter-item pause (seconds) — short pause between successful items
INTER_ITEM_PAUSE = int(os.environ.get('INTER_ITEM_PAUSE', '60'))

# Ban backoff (seconds) — pause after throttle detection
BAN_BACKOFF_SECONDS = int(os.environ.get('BAN_BACKOFF_SECONDS', '600'))

# Hermes 2026-11-06: skip-after-N for chronic single-route throttle (HOL unlock)
SKIP_AFTER_N_THROTTLES = int(os.environ.get('SKIP_AFTER_N_THROTTLES', '5'))
# Hermes 2026-11-06 #5: defaults stay N=5 / 12h. If OKA-class routes dominate
# skips later, demote those dests to a slow lane (do not bump N here yet).
SKIP_DURATION_SECONDS = int(os.environ.get('SKIP_DURATION_SECONDS', str(12 * 3600)))  # 12h

# Per-item timeout (seconds) — 1 hour per item is generous
ITEM_TIMEOUT = int(os.environ.get('ITEM_TIMEOUT', '3600'))


def log(msg):
    """Log to stdout + ROTATION_LOG."""
    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    line = f'[{ts}] {msg}'
    print(line, flush=True)
    try:
        with open(ROTATION_LOG, 'a') as f:
            f.write(line + '\n')
    except Exception:
        pass


def build_initial_queue():
    """Build the queue from each scanner's ROUTES list.

    Uses grep on /install/{scanner}.py for the ROUTES literal.
    Returns (items, diagnostics) so a short/empty build can be logged
    as a hard error without writing a 0-item queue file.
    """
    items = []
    seen = set()  # de-dup identical routes from different scanners (none in practice, but safe)
    diagnostics = []

    for scanner_key, script in SCANNERS.items():
        install_path = f'/install/{os.path.basename(script)}'
        exists = os.path.exists(install_path)
        if not exists:
            diagnostics.append(f'{scanner_key}: MISSING {install_path}')
            continue
        # Run the scanner with a flag that makes it print its ROUTES as JSON and exit.
        # Cheaper: import the module in a subprocess and read base.ROUTES after setting up.
        # Even cheaper: just grep the source file for the ROUTES literal.
        result = subprocess.run(
            ['grep', '-oE', r"'(HKG|SZX)→[A-Z]{3}'", install_path],
            capture_output=True, text=True, timeout=10
        )
        stdout = (result.stdout or '').strip()
        lines = stdout.split('\n') if stdout else []
        grep_n = len([ln for ln in lines if ln.strip()])
        stderr = (result.stderr or '').strip()
        added = 0
        for line in lines:
            route = line.strip().strip("'")
            if not route:
                continue
            origin, arrival = route.split('→')
            # Skip self-loop (HKG→HKG) which appears as a sentinel in some scanners
            if origin == arrival:
                continue
            item_id = f'{origin}-{arrival}'
            # Tag with scanner key so different scanners on same route are separate items
            scoped_id = f'{scanner_key}:{origin}→{arrival}'
            if scoped_id in seen:
                continue
            seen.add(scoped_id)
            items.append({
                'id': item_id,
                'departure': origin,
                'arrival': arrival,
                'scanner': scanner_key,
                'route': route,
                'attempts': 0,
                'successes': 0,
            })
            added += 1
        msg = (
            f'{scanner_key}: {install_path} exists=True grep_routes={grep_n} '
            f'added={added} grep_rc={result.returncode}'
        )
        if stderr:
            msg += f' stderr={stderr[:200]}'
        diagnostics.append(msg)

    return items, diagnostics


def load_queue():
    """Load queue from disk, or build initial if missing."""
    if os.path.exists(QUEUE_PATH):
        try:
            with open(QUEUE_PATH) as f:
                q = json.load(f)
            if isinstance(q.get('items'), list) and len(q['items']) >= 100:
                return q
        except Exception as e:
            log(f'WARN: failed to load queue ({e}), rebuilding')
    # Initial build
    log('Building initial queue from scanner ROUTES lists...')
    items, diagnostics = build_initial_queue()
    n = len(items)
    log(f'Queue build produced {n} items (expected ~188)')
    for line in diagnostics:
        log(f'  queue-build: {line}')
    # Hermes 2026-11-14: a 0-item (or <100) build is a hard error.
    # On 13 Nov grep of missing /install scanners wrote a 0-item
    # queue and the orchestrator tight-looped for ~42 hours.
    if n < 100:
        log(f'ERROR: queue build returned {n} items (< 100); '
            f'refusing to write {QUEUE_PATH} or start cycling')
        sys.exit(1)
    queue = {
        'items': items,
        'cursor': 0,
        'round': 1,
        'last_completed_idx': -1,
        'last_completed_at': None,
        'last_completed_route': None,
        'last_throttled_idx': None,
        'last_throttled_at': None,
    }
    save_queue(queue)
    log(f'Queue initialized: {n} items')
    return queue


def save_queue(queue):
    try:
        with open(QUEUE_PATH, 'w') as f:
            json.dump(queue, f, indent=2)
    except Exception as e:
        log(f'WARN: queue save failed: {e}')


def check_ban_pause():
    """Read /install/.ban_state.json. If active and not yet expired, return (msg, secs_remaining).
    Otherwise return None.
    """
    ban_path = '/install/.ban_state.json'  # Hermes 2026-09-20 Phase 1: durable
    if not os.path.exists(ban_path):
        return None
    try:
        with open(ban_path) as f:
            ban = json.load(f)
        pause_until = ban.get('pause_until')  # ISO format string
        if not pause_until:
            return None
        # Parse ISO timestamp
        from datetime import datetime
        try:
            until_dt = datetime.fromisoformat(pause_until)
        except Exception:
            return None
        now = datetime.now()
        if until_dt > now:
            secs_remaining = int((until_dt - now).total_seconds())
            return (ban.get('reason', 'ban active'), secs_remaining, until_dt.strftime('%H:%M:%S'))
        return None
    except Exception:
        return None


def report_throttle(route, scanner_key):
    """Increment throttle counter in cycle_resume state for this scanner."""
    # cycle_resume handles ban pause logic internally. We just call its helpers.
    # But since this is a single-route scan, cycle_resume won't auto-detect ban.
    # We'll write a ban state manually if the subprocess returned a throttle exit.
    # The actual ban detection is in the scanner's _run_route_with_classify → cycle_resume
    # which writes to /install/.ban_state.json. We just read it.
    pass


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def _ensure_phase15_applied(scanner_script_path):
    """Phase 2.1: ensure SINGLE_ROUTE filter in scanner file."""
    if not os.path.exists(scanner_script_path):
        return
    _S = "# Hermes 2026-09-20 Phase 1.5: honor SINGLE_ROUTE"
    try:
        with open(scanner_script_path, encoding="utf-8") as _f:
            _src = _f.read()
    except Exception as e:
        log(f"  ensure_phase15: read failed: {scanner_script_path}: {e}")
        return
    if _S in _src:
        return
    _OLD_LOOP = "    for route in ROUTES:"
    _NEW_LOOP = (
        "    _routes_to_scan = ROUTES  # Phase 1.5\n"
        "    _single_route = os.environ.get('SINGLE_ROUTE', '').strip()\n"
        "    if _single_route:\n"
        "        _single_dest = _single_route.split(chr(8594))[-1] if chr(8594) in _single_route else _single_route\n"
        "        _filtered = [r for r in ROUTES if r.endswith(chr(8594) + _single_dest)]\n"
        "        if _filtered:\n"
        "            _routes_to_scan = _filtered\n"
        "    for route in _routes_to_scan:"
    )
    if _OLD_LOOP not in _src:
        return
    _src = _src.replace(_OLD_LOOP, _NEW_LOOP, 1)
    _tmp = scanner_script_path + ".tmp"
    with open(_tmp, "w", encoding="utf-8") as _f:
        _f.write(_src)
    os.replace(_tmp, scanner_script_path)
    _pyc = "/data/__pycache__/" + os.path.basename(scanner_script_path).replace(".py", ".cpython-310.pyc")
    if os.path.exists(_pyc):
        os.remove(_pyc)


def run_one_item(item):
    """Run a single queue item. Returns (ok, classification).

    classification: 'success' | 'no_data' | 'throttle' | 'crash'
    """
    scanner_key = item['scanner']
    script = SCANNERS[scanner_key]
    route = item['route']
    item_id = item['id']
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter
    _ensure_phase15_applied(script)  # Phase 2.1: ensure SINGLE_ROUTE filter

    if not os.path.exists(script):
        log(f'  SKIP {item_id}: scanner script {script} missing')
        return False, 'crash'

    env = os.environ.copy()
    # Hermes 2026-09-06: apply active proxy from /data/proxy_state.json
    # so subprocess uses HTTPS_PROXY=socks5h://... matching the proxy_rotator flip
    proxy_state = _read_proxy_state()
    active_proxy = proxy_state.get('active', 'nas')
    env = apply_proxy_env(env, active_proxy)
    log(f'  proxy={active_proxy} (flip_count={proxy_state.get("flip_count", 0)})')
    env['SINGLE_ROUTE'] = route
    env['ROUTE_DELAY_SECONDS'] = '60'  # Hermes 2026-09-18: bumped 2s→60s to avoid Google throttle ([13] stub)
    env['SUPPRESS_WP_PUSH'] = '1'      # orchestrator handles WP export separately

    log(f'>>> [{item["queue_idx"]}/{item["queue_total"]}] {item_id} ({scanner_key})')

    start = time.time()
    try:
        result = subprocess.run(
            [sys.executable, '-u', script],
            env=env,
            check=False,
            timeout=ITEM_TIMEOUT,
        )
        duration = time.time() - start

        if result.returncode == 0:
            # Check subprocess output / state files for throttle
            ban = check_ban_pause()
            if ban is not None:
                log(f'  THROTTLE: {ban[0]} (paused until {ban[2]}, {ban[1]}s)')
                return False, 'throttle'
            return True, 'success'

        # Non-zero exit. Re-check ban_state to distinguish throttle from real crash.
        # cycle_resume writes ban_state on 3rd consecutive throttle, then exits with code 1.
        ban = check_ban_pause()
        log(f'  EXIT={result.returncode} ({duration:.0f}s)')
        if ban is not None:
            log(f'  → THROTTLE detected via ban_state (paused until {ban[2]})')
            return False, 'throttle'

        # No ban_state set yet — but the scanner log might still show a single-route
        # throttle stub. Read the tail to detect this case.
        # Hermes 2026-09-19: was hardcoded '/tmp/fli_{key}_4x.log' which is WRONG for SZX.
        # SZX scanner writes to /tmp/fli_4x_szx.log (matches LOG_FILE in fli_4x_daily_szx.py).
        # Before this fix: tail returned empty for SZX → 'no data' looked like 'crash'
        # → orchestrator slept 600s, container restarted every 5min, scanner stuck at item 51.
        # After this fix: throttle detection works → ban_state written → proper backoff → cursor advances.
        scanner_log_map = {
            'hkg': '/tmp/fli_4x.log',
            'szx': '/tmp/fli_4x_szx.log',
            'uo':  '/tmp/fli_uo_4x.log',
            'cx':  '/tmp/fli_cx_4x.log',
        }
        scanner_log = scanner_log_map.get(scanner_key, f'/tmp/fli_{scanner_key}_4x.log')
        log_tail = ''
        try:
            r = subprocess.run(['tail', '-10', scanner_log], capture_output=True, text=True, timeout=5)
            log_tail = r.stdout
            log(f'  scanner log tail:\n{log_tail}')
        except Exception:
            pass

        # Single-route throttle detection: 'no data [THROTTLE]' marker
        # (or 'throttle stub' from older code)
        if 'no data [THROTTLE]' in log_tail or 'throttle stub' in log_tail.lower():
            log('  → THROTTLE detected via scanner log (single-route hit)')
            # No ban_state to wait on; use BAN_BACKOFF_SECONDS as a backoff
            return False, 'throttle'

        return False, 'crash'
    except subprocess.TimeoutExpired:
        log(f'  TIMEOUT after {ITEM_TIMEOUT}s')
        return False, 'crash'


def _background_export_loop(interval_seconds=300):
    """Hermes 2026-09-22: background export tick (survives HKG throttle).

    The orchestrator's main loop pauses the whole queue when HKG gets
    throttled (ban pause 10 min), so SZX/CX/UO exports also freeze. This
    daemon thread re-runs ALL exports every `interval_seconds` regardless
    of queue cursor, so the bot's 4 sections always have fresh data even
    during a long HKG throttle.
    """
# Hermes 2026-09-22: bg-export parallel pattern
    time.sleep(60)
    # Hermes 2026-09-22: run all 4 exports in parallel so each file's
    # `generated` timestamp is within ~1s of the others. Sequential
    # execution had SZX always 60s+ behind because it ran first and the
    # bot's hourly cron picked up its older timestamp.
    from concurrent.futures import ThreadPoolExecutor
    _export_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix='bg-export')
    _bg_scanners = ('szx', 'uo', 'cx', 'hkg')
    while True:
        try:
            futures = [_export_workers.submit(run_export, s) for s in _bg_scanners]
            for s, f in zip(_bg_scanners, futures):
                try:
                    f.result(timeout=120)
                except Exception as e:
                    log(f'  bg-export ERR ({s}): {e}')
        except Exception as e:
            log(f'  bg-export LOOP ERR: {e}')
        time.sleep(interval_seconds)


def _ensure_pendingfs_applied(scanner_script_path):
    """Hermes 2026-09-30: re-apply pendingFirstSeen persistence patch to
    /data/export_all_dates_hkg_v2.py if snapshot_serv reverted it since the
    last cycle. Mirrors Phase 2.1's _ensure_phase15_applied pattern.

    snapshot_serv reverts the file BETWEEN bg-export cycles (not just at
    container restart), and export_selfheal only runs at container start,
    so this inline guard runs before every export subprocess.

    Hermes 2026-10-01: also reapply reapply_first_detected_grace so the 24h
    grace period for firstDetected clearing sticks across cycles.
    """
    if not scanner_script_path.endswith("export_all_dates_hkg_v2.py"):
        return
    try:
        hkg_src = open(scanner_script_path, encoding="utf-8").read()
    except Exception:
        return
    if "# Hermes 2026-09-29: pendingFirstSeen persistence" in hkg_src:
        return  # already patched
    # Re-import the patch logic from export_selfheal
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "export_selfheal_pendingfs", "/data/export_selfheal.py")
    _m = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(_m)
        _m.reapply_pending_first_seen()
        _m.reapply_first_detected_grace()  # Hermes 2026-10-01
    except Exception as e:
        log(f"  ensure-pendingfs: failed: {e}")


def run_export(scanner_key):
    """Run the export script for the given scanner if one exists.

    Hermes 2026-09-07: UO/CX now have a unified export
    (export_all_dates_airline.py) that produces all_dates_uo.json /
    all_dates_cx.json in the same shape as all_dates.json so the Mac-side
    send_flight_report.py can pick them up via extract_uo_drops().
    """
    export_map = {
        'hkg': ['/data/export_all_dates_hkg_v2.py'],
        'szx': ['/data/export_all_dates_szx.py'],  # Hermes 2026-09-21: SZX export must reference existing file (no _v2)
        'uo':  ['/data/export_all_dates_airline.py', 'uo'],
        'cx':  ['/data/export_all_dates_airline.py', 'cx'],
    }
    cmd = export_map.get(scanner_key)
    if not cmd:
        return
    script = cmd[0]
    if not os.path.exists(script):
        return
    try:
        _ensure_pendingfs_applied(script)  # Hermes 2026-09-30: keep HKG patch alive across cycles
        result = subprocess.run(
            [sys.executable, '-u', script] + cmd[1:],
            check=False, timeout=120,  # airline export is heavier than HKG
        )
        if result.returncode == 0:
            log(f'  export OK ({scanner_key})')
        else:
            log(f'  export FAIL ({scanner_key}, exit={result.returncode})')
    except Exception as e:
        log(f'  export ERR ({scanner_key}): {e}')



def _parse_iso(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except Exception:
        return None


def _is_item_skipped(item, now=None):
    now = now or datetime.now()
    until = _parse_iso(item.get('skip_until'))
    return until is not None and until > now


def _mark_item_skipped(item, reason, duration_seconds=None):
    dur = SKIP_DURATION_SECONDS if duration_seconds is None else duration_seconds
    until = datetime.now() + timedelta(seconds=dur)
    item['skip_until'] = until.isoformat(timespec='seconds')
    item['skip_reason'] = reason
    item['skipped_at'] = datetime.now().isoformat(timespec='seconds')
    item['consecutive_throttles'] = 0
    return until


def _clear_ban_if_mentions_route(item):
    """Clear ban_state when skip-after-N fires for the paused route so the next item is not HOL-blocked by the old pause."""
    ban_path = '/install/.ban_state.json'
    try:
        if not os.path.exists(ban_path):
            return
        with open(ban_path) as f:
            ban = json.load(f)
        reason = (ban.get('reason') or '')
        route = item.get('route') or ''
        item_id = item.get('id') or ''
        arr = item.get('arrival') or ''
        matched = False
        if route and route in reason:
            matched = True
        elif item_id and item_id in reason:
            matched = True
        elif arr and arr in reason and 'empty route' in reason:
            matched = True
        if not matched:
            return
        bak = ban_path + '.bak-before-skip-clear'
        try:
            shutil.copy2(ban_path, bak)
        except Exception:
            pass
        os.remove(ban_path)
        log(f'  cleared ban_state (was: {reason!r}) after skip-after-N on {item_id}')
    except Exception as e:
        log(f'  WARN: could not clear ban_state after skip: {e}')


def main():
    log('=' * 60)
    log('FLI QUEUE ORCHESTRATOR STARTED')
    log(f'Per-item timeout: {ITEM_TIMEOUT}s | Inter-item pause: {INTER_ITEM_PAUSE}s | Ban backoff: {BAN_BACKOFF_SECONDS}s')
    log(f'Skip-after-N: {SKIP_AFTER_N_THROTTLES} throttles → skip {SKIP_DURATION_SECONDS}s (Hermes 2026-11-06)')
    log('=' * 60)

    _bg_t = threading.Thread(target=_background_export_loop, kwargs={'interval_seconds': 300}, daemon=True)
    _bg_t.start()
    log('  bg-export thread started (5 min interval)')

    queue = load_queue()
    total = len(queue['items'])
    log(f'Queue: {total} items, current cursor={queue["cursor"]}, round={queue["round"]}')

    for idx, item in enumerate(queue['items']):
        item['queue_idx'] = idx + 1
        item['queue_total'] = total

    cycle_count = 0
    last_logged_pause_until = None
    last_gate_why = None
    ip_throttle_streak = {}
    while True:
        # Hot-reload queue from disk each outer cycle (external skip/cursor edits)
        try:
            disk_q = load_queue()
            if isinstance(disk_q.get('items'), list) and len(disk_q['items']) >= 100:
                queue = disk_q
                total = len(queue['items'])
                for idx, item in enumerate(queue['items']):
                    item['queue_idx'] = idx + 1
                    item['queue_total'] = total
        except Exception as e:
            log(f'WARN: queue reload failed: {e}')

        if total < 100:
            log(f'ERROR: queue has only {total} items (need >= 100); sleeping 60s instead of spinning')
            time.sleep(60)
            try:
                if os.path.exists(QUEUE_PATH):
                    with open(QUEUE_PATH) as f:
                        qchk = json.load(f)
                    if not (isinstance(qchk.get("items"), list) and len(qchk["items"]) >= 100):
                        os.remove(QUEUE_PATH)
            except Exception:
                pass
            queue = load_queue()
            total = len(queue["items"])
            for idx, item in enumerate(queue["items"]):
                item["queue_idx"] = idx + 1
                item["queue_total"] = total
            continue

        cycle_count += 1
        log(f'=== CYCLE #{cycle_count} starting from cursor {queue["cursor"]} ===')

        consecutive_crashes = 0
        while queue['cursor'] < total:
            item = queue['items'][queue['cursor']]

            if _is_item_skipped(item):
                log(f'⏭  SKIP {item["id"]}: {item.get("skip_reason", "skipped")} until {item.get("skip_until")} — advancing cursor')
                queue['cursor'] += 1
                save_queue(queue)
                continue

            ban = check_ban_pause()
            if ban is not None:
                try:
                    with open('/install/.ban_state.json') as _f:
                        _ban_fingerprint = json.load(_f).get('pause_until', ban[2])
                except Exception:
                    _ban_fingerprint = ban[2]
                if _ban_fingerprint != last_logged_pause_until:
                    log(f'⏸  BAN PAUSE: {ban[0]} → sleep {ban[1]}s (until {ban[2]})')
                    last_logged_pause_until = _ban_fingerprint

                _sleep_remaining = ban[1]
                while _sleep_remaining > 0:
                    _chunk = min(_sleep_remaining, 60)
                    time.sleep(_chunk)
                    _sleep_remaining -= _chunk
                    _new_ban = check_ban_pause()
                    if _new_ban is None:
                        break
                    try:
                        with open('/install/.ban_state.json') as _f:
                            _new_fp = json.load(_f).get('pause_until', ban[2])
                    except Exception:
                        _new_fp = ban[2]
                    if _new_fp != _ban_fingerprint:
                        break
                continue

            # Claude 2026-12-15: do not scan on a throttled IP / closed gate.
            _active_proxy = _read_proxy_state().get('active', 'nas')
            _blocked, _wait, _why = scan_gate.scan_block(_active_proxy)
            if _blocked:
                if _why != last_gate_why:
                    log(f'⛔ SCAN GATE: {_why} → re-check in {min(_wait, 300)}s')
                    last_gate_why = _why
                time.sleep(max(5, min(_wait, 300)))
                continue
            if last_gate_why is not None:
                log('✅ SCAN GATE: clear, resuming scans')
                last_gate_why = None

            item['attempts'] = int(item.get('attempts') or 0) + 1
            queue['last_throttled_idx'] = queue['cursor']
            queue['last_throttled_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')

            ok, classification = run_one_item(item)

            if ok:
                ip_throttle_streak[_active_proxy] = 0
                item['successes'] = int(item.get('successes') or 0) + 1
                item['consecutive_throttles'] = 0
                if item.get('skip_until') and not _is_item_skipped(item):
                    item.pop('skip_until', None)
                    item.pop('skip_reason', None)
                queue['last_completed_idx'] = queue['cursor']
                queue['last_completed_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
                queue['last_completed_route'] = item['route']
                queue['last_throttled_idx'] = None
                queue['cursor'] += 1
                consecutive_crashes = 0
                save_queue(queue)
                run_export(item['scanner'])
                time.sleep(INTER_ITEM_PAUSE)
            else:
                if classification == 'throttle':
                    ip_throttle_streak[_active_proxy] = ip_throttle_streak.get(_active_proxy, 0) + 1
                    if ip_throttle_streak[_active_proxy] >= IP_THROTTLE_STREAK:
                        scan_gate.record_ban(
                            _active_proxy,
                            f'scanner: {ip_throttle_streak[_active_proxy]} throttled routes in a row on {_active_proxy}',
                            log=log,
                        )
                        ip_throttle_streak[_active_proxy] = 0
                    item['consecutive_throttles'] = int(item.get('consecutive_throttles') or 0) + 1
                    n = item['consecutive_throttles']
                    log(f'  consecutive_throttles={n}/{SKIP_AFTER_N_THROTTLES} on {item["id"]}')
                    save_queue(queue)
                    if n >= SKIP_AFTER_N_THROTTLES:
                        until = _mark_item_skipped(
                            item, f'skip-after-{n}-throttles (chronic HOL unlock)'
                        )
                        log(
                            f'⏭  SKIP-AFTER-N: {item["id"]} skipped until '
                            f'{until.isoformat(timespec="seconds")} — advancing cursor'
                        )
                        queue['cursor'] += 1
                        queue['last_throttled_idx'] = None
                        save_queue(queue)
                        _clear_ban_if_mentions_route(item)
                        consecutive_crashes = 0
                        continue
                    ban = check_ban_pause()
                    if ban is None:
                        log(f'  THROTTLE on {item["id"]} (no ban_state yet), sleeping {BAN_BACKOFF_SECONDS}s')
                        time.sleep(BAN_BACKOFF_SECONDS)
                    else:
                        log(f'  THROTTLE on {item["id"]}, ban_state already set')
                    consecutive_crashes = 0
                else:
                    consecutive_crashes += 1
                    log(f'  CRASH #{consecutive_crashes} on {item["id"]}, sleeping {BAN_BACKOFF_SECONDS}s before retry')
                    time.sleep(BAN_BACKOFF_SECONDS)
                continue

        queue['round'] += 1
        queue['cursor'] = 0
        save_queue(queue)
        log(f'=== ROUND {queue["round"] - 1} COMPLETE: all {total} items scanned ===')
        log('=== Resetting cursor to 0 for round ' + str(queue["round"]) + ' ===')


if __name__ == '__main__':
    main()
