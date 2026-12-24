"""Shared throttle gate for the FLI scanners (Claude Code, 2026-12-15).

Why: proxy_rotator remembered throttled IPs for 90 min in .proxy_ip_bans.json,
but the queue orchestrator never read that file. After the rotator's 10-min
global pause it went straight back to scanning on an IP already known to be
throttled, and every request kept Google's throttle alive.

Rules:
  * Scanners must not scan while the ACTIVE proxy is inside its IP-ban cooldown.
  * When EVERY proxy is banned, the gate closes. After the cooldowns expire it
    stays closed until the rotator's probe gets real data (one scout, not the
    whole fleet). A failsafe opens it if no probe verdict arrives in time.
  * Cooldowns depend on the time of day (night update, 2026-12-15):
      night 01:30-08:30 HKT: 15m -> 20m -> 30m (log study: ~93% success then)
      other hours: 2h between tries, and never past the next 01:30
    Scanning is not blocked by the clock: a clean daytime probe opens the gate.
  * Each IP starts at most one route every IP_MIN_GAP_SECONDS (~15 routes/h).
  * Every scan/probe outcome is appended to .scan_outcomes.jsonl so success by
    hour can be compared between fli versions.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone

HKT = timezone(timedelta(hours=8))

GATE_FILES = ('/data/.scan_gate.json', '/install/.scan_gate.json')
IP_BANS_FILES = ('/data/.proxy_ip_bans.json', '/install/.proxy_ip_bans.json')
PROXIES = [p.strip() for p in os.environ.get('SCAN_GATE_PROXIES', 'nas,grandma').split(',') if p.strip()]

# Night window in minutes after midnight HKT.
NIGHT_START = int(os.environ.get('NIGHT_START_MIN', str(1 * 60 + 30)))
NIGHT_END = int(os.environ.get('NIGHT_END_MIN', str(8 * 60 + 30)))
# Cooldowns per consecutive strike on the same IP.
NIGHT_STEPS = [int(x) for x in os.environ.get('IP_BAN_NIGHT_STEPS', '900,1200,1800').split(',')]
DAY_COOLDOWN = int(os.environ.get('IP_BAN_DAY_COOLDOWN', str(2 * 3600)))
# Pacing: shortest time between two route starts on the same IP.
IP_MIN_GAP_SECONDS = int(os.environ.get('IP_MIN_GAP_SECONDS', '240'))
OUTCOMES_FILE = os.environ.get('SCAN_OUTCOMES_FILE', '/data/.scan_outcomes.jsonl')
# A strike older than this no longer counts toward escalation.
STRIKE_MEMORY_SECONDS = int(os.environ.get('IP_BAN_STRIKE_MEMORY_SECONDS', str(12 * 3600)))
# If the gate is still waiting for a probe this long after the bans expired,
# open it anyway so a dead rotator cannot stop scanning forever.
AWAIT_PROBE_FAILSAFE_SECONDS = int(os.environ.get('SCAN_GATE_FAILSAFE_SECONDS', str(15 * 60)))


def _now():
    return time.time()


def _iso(ts=None):
    return datetime.fromtimestamp(_now() if ts is None else ts, HKT).isoformat(timespec='seconds')


def _read_json(paths):
    best, best_at = {}, ''
    for p in paths:
        try:
            with open(p) as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        at = str(data.get('updated_at', '')) if 'updated_at' in data else max(
            [str(r.get('recorded_at', '')) for r in data.values() if isinstance(r, dict)] or [''])
        if not best or at > best_at:
            best, best_at = data, at
    return best


def _write_json(paths, data):
    ok = False
    for p in paths:
        try:
            tmp = p + '.tmp'
            with open(tmp, 'w') as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, p)
            ok = True
        except Exception:
            pass
    return ok


# ---------------------------------------------------------------- time of day
def is_night(ts=None):
    d = datetime.fromtimestamp(_now() if ts is None else ts, HKT)
    return NIGHT_START <= d.hour * 60 + d.minute < NIGHT_END


def next_night_start(ts=None):
    d = datetime.fromtimestamp(_now() if ts is None else ts, HKT)
    start = d.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=NIGHT_START)
    if start <= d:
        start += timedelta(days=1)
    return start.timestamp()


def cooldown_for(strikes, ts=None):
    ts = _now() if ts is None else ts
    if is_night(ts):
        return NIGHT_STEPS[min(strikes, len(NIGHT_STEPS)) - 1]
    return int(max(60, min(DAY_COOLDOWN, next_night_start(ts) - ts)))


def record_outcome(kind, ip, route, outcome, api='rpc-0.9.0'):
    """Append one scan/probe outcome. Best effort, never raises."""
    try:
        with open(OUTCOMES_FILE, 'a') as f:
            f.write(json.dumps({'t': _iso(), 'api': api, 'kind': kind, 'ip': ip,
                                'route': route, 'outcome': outcome}, ensure_ascii=False) + '\n')
    except Exception:
        pass


# ---------------------------------------------------------------- IP bans
def load_bans():
    return _read_json(IP_BANS_FILES)


def ban_active(ip, bans=None):
    bans = load_bans() if bans is None else bans
    rec = bans.get(ip) if isinstance(bans, dict) else None
    if not isinstance(rec, dict):
        return None
    try:
        if float(rec.get('until_epoch', 0)) > _now():
            return rec
    except (TypeError, ValueError):
        return None
    return None


def all_banned(bans=None):
    bans = load_bans() if bans is None else bans
    return bool(PROXIES) and all(ban_active(p, bans) is not None for p in PROXIES)


def earliest_ban_end(bans=None):
    bans = load_bans() if bans is None else bans
    ends = [float(bans[p]['until_epoch']) for p in PROXIES if ban_active(p, bans) is not None]
    return min(ends) if ends else None


def record_ban(ip, reason, log=None):
    """Record a throttle on `ip` with an escalating cooldown. Returns seconds."""
    if not ip:
        return 0
    bans = load_bans()
    prev = bans.get(ip) if isinstance(bans.get(ip), dict) else {}
    strikes = 1
    try:
        last = float(prev.get('last_strike_epoch') or prev.get('until_epoch') or 0)
        if prev and _now() - last < STRIKE_MEMORY_SECONDS:
            strikes = int(prev.get('strikes') or 1) + 1
    except (TypeError, ValueError):
        strikes = 1
    cd = cooldown_for(strikes)
    bans[ip] = {
        'until_epoch': _now() + cd,
        'recorded_at': _iso(),
        'last_strike_epoch': _now(),
        'strikes': strikes,
        'cooldown_seconds': cd,
        'reason': reason,
    }
    _write_json(IP_BANS_FILES, bans)
    if log:
        log(f'[scan_gate] {ip} throttled (strike {strikes}) -> cooldown {cd // 60}min ({reason})')
    if all_banned(bans):
        close_gate(f'all proxies throttled; last: {ip} strike {strikes}', earliest_ban_end(bans), log=log)
    return cd


def ip_status(ip, bans=None):
    """'ok' (may scan), 'cooling', or 'await_probe' (cooldown over, not probed yet)."""
    bans = load_bans() if bans is None else bans
    rec = bans.get(ip) if isinstance(bans, dict) else None
    if not isinstance(rec, dict):
        return 'ok'
    try:
        until = float(rec.get('until_epoch', 0))
    except (TypeError, ValueError):
        return 'ok'
    if _now() < until:
        return 'cooling'
    # No verdict in time (rotator dead?) -> let the scanner try.
    return 'await_probe' if _now() - until < AWAIT_PROBE_FAILSAFE_SECONDS else 'ok'


def ips_to_probe():
    """IPs whose cooldown is over but that still carry a ban record."""
    bans = load_bans()
    return [p for p in PROXIES if isinstance(bans.get(p), dict) and ban_active(p, bans) is None]


def pick_ip(last_start, rest_until):
    """Choose the IP for the next route: usable and least recently used.

    last_start / rest_until: {ip: epoch}. Returns (ip, wait_seconds); ip is
    None when no IP is usable, with the wait before looking again.
    """
    bans = load_bans()
    usable = [p for p in PROXIES if ip_status(p, bans) == 'ok']
    if not usable:
        return None, 60
    ready = {p: max(last_start.get(p, 0) + IP_MIN_GAP_SECONDS, rest_until.get(p, 0)) for p in usable}
    ip = min(usable, key=lambda p: (ready[p], last_start.get(p, 0)))
    return ip, max(0, int(ready[ip] - _now()) + (1 if ready[ip] > _now() else 0))


def clear_strikes(ip, log=None):
    bans = load_bans()
    if ip in bans:
        bans.pop(ip, None)
        _write_json(IP_BANS_FILES, bans)
        if log:
            log(f'[scan_gate] {ip} probe clean -> strikes cleared')


# ---------------------------------------------------------------- gate
def read_gate():
    return _read_json(GATE_FILES)


def close_gate(reason, until_epoch, log=None):
    g = {'state': 'closed', 'reason': reason, 'until_epoch': until_epoch or _now(),
         'until': _iso(until_epoch or _now()), 'closed_at': _iso(), 'updated_at': _iso()}
    _write_json(GATE_FILES, g)
    if log:
        log(f'[scan_gate] GATE CLOSED until {g["until"]} then wait for a clean probe ({reason})')


def open_gate(reason, log=None):
    g = read_gate()
    if g.get('state') == 'open':
        return
    _write_json(GATE_FILES, {'state': 'open', 'reason': reason, 'opened_at': _iso(), 'updated_at': _iso()})
    if log:
        log(f'[scan_gate] GATE OPEN ({reason})')


def scan_block(active_proxy=None):
    """Return (blocked, wait_seconds, why). Never raises."""
    try:
        bans = load_bans()
        g = read_gate()
        now = _now()
        if g.get('state') == 'closed':
            until = float(g.get('until_epoch') or 0)
            if now < until:
                return True, int(until - now) + 1, f'gate closed until {g.get("until")}: {g.get("reason")}'
            if now - until < AWAIT_PROBE_FAILSAFE_SECONDS:
                return True, 60, 'gate waiting for a clean rotator probe'
            open_gate('failsafe: no probe verdict within '
                      f'{AWAIT_PROBE_FAILSAFE_SECONDS // 60}min after cooldown')
        if active_proxy:
            rec = ban_active(active_proxy, bans)
            if rec is not None:
                wait = int(float(rec['until_epoch']) - now) + 1
                return True, min(wait, 300), f'active proxy {active_proxy} in throttle cooldown (strike {rec.get("strikes", 1)})'
        return False, 0, ''
    except Exception as e:  # fail open: a gate bug must not stop scanning forever
        return False, 0, f'gate error {e!r}'
