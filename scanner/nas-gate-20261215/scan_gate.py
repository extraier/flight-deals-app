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
  * Repeated throttles on the same IP escalate the cooldown: 90m -> 3h -> 6h.
    A clean probe resets the strikes.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone

HKT = timezone(timedelta(hours=8))

GATE_FILES = ('/data/.scan_gate.json', '/install/.scan_gate.json')
IP_BANS_FILES = ('/data/.proxy_ip_bans.json', '/install/.proxy_ip_bans.json')
PROXIES = [p.strip() for p in os.environ.get('SCAN_GATE_PROXIES', 'nas,grandma').split(',') if p.strip()]

# Escalating cooldowns per consecutive strike on the same IP.
COOLDOWN_STEPS = [int(x) for x in os.environ.get(
    'IP_BAN_COOLDOWN_STEPS', str(90 * 60) + ',' + str(3 * 3600) + ',' + str(6 * 3600)).split(',')]
# A strike older than this no longer counts toward escalation.
STRIKE_MEMORY_SECONDS = int(os.environ.get('IP_BAN_STRIKE_MEMORY_SECONDS', str(12 * 3600)))
# If the gate is still waiting for a probe this long after the bans expired,
# open it anyway so a dead rotator cannot stop scanning forever.
AWAIT_PROBE_FAILSAFE_SECONDS = int(os.environ.get('SCAN_GATE_FAILSAFE_SECONDS', str(45 * 60)))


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
    cd = COOLDOWN_STEPS[min(strikes, len(COOLDOWN_STEPS)) - 1]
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
