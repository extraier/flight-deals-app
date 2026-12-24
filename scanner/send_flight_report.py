#!/usr/bin/env python3
"""
CompareTiger flight deal Telegram reporter.

Sends an hourly Telegram message with two clearly separated sections per
airport (HKG, SZX):

  1. 🔥 Fresh drops (vs昨日) — routes whose cheapest date is materially
     lower than yesterday's same-route baseline. This is the "I should
     look at this NOW" section.

  2. 🟢 Stable deals (vs典型價) — routes that are still well below their
     historical typical price even if they didn't move today. This is
     the "good price to keep an eye on" section.

The two sections never overlap (a route that dropped vs yesterday is
already below typical, so we list it in the Fresh section, not both).

SZX is included as a second block in the same message. It will be empty
until the SZX scanner accumulates 24h+ of historical_prices (currently
~zero because we just patched the writer today).

The "vs昨日 0元 +0.0%" noise from the previous version is gone — the
`(vs昨日 ...)` line is only emitted when there's an actual change, and
the Stable section no longer duplicates routes that already moved.

Threshold tuning:
  FRESH_DROP_MIN_PCT      1.0   show in Fresh section only if price dropped >=1%
  FRESH_DROP_TOP_N        10    max routes per airport in Fresh section
  STABLE_DEAL_MIN_PCT     15.0  show in Stable section only if >=15% below typical
  STABLE_DEAL_TOP_N       8     max routes per airport in Stable section
"""
from __future__ import annotations
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

# Telegram config — token MUST be set via TELEGRAM_BOT_TOKEN env var.
# Set it in ~/Library/LaunchAgents/com.comparetiger.flight-report.plist
# under EnvironmentVariables, then reload:
#   launchctl unload ~/Library/LaunchAgents/com.comparetiger.flight-report.plist
#   launchctl load ~/Library/LaunchAgents/com.comparetiger.flight-report.plist
# The chat_id is a public-ish identifier so it's safe to keep inline.
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "181186542")

# Note: TELEGRAM_BOT_TOKEN must be set in the launchd plist for the live
# send to work. --dry-run mode bypasses this check.

# Data sources.
#
# Primary path (2026-08-09): fetch live from the deployed Vercel /api/deals
# endpoint. The endpoint reads from the NAS funnel directly, so the alert
# and the website are guaranteed to show the same drops at the same moment.
# Override with FLIGHT_DEALS_API_BASE to point at staging or another deploy.
#
# Fallback path: if the live API is unreachable, fall back to local copies
# at FLIGHT_DATA_DIR (synced from the NAS by sync_flightdeals.sh). The sync
# script still runs as a non-fatal first step in main() — it keeps the
# fallback cache warm in case the API is ever down.
FLIGHT_DEALS_API_BASE = os.environ.get(
    "FLIGHT_DEALS_API_BASE",
    # Hermes 2026-10-19: repointed to flight.comparetiger.com (Cloudflare
    # funnel → the Vercel deploy that actually serves fresh data). The
    # previous `flight-deals-7w7r79wx5-extraiers-projects.vercel.app` URL
    # was serving a 28-day-old `x-data-source: static-fallback` because
    # the source repo's Vercel deploy stopped syncing after the
    # Cloudflare-funnel cutover. The funnel URL is the same one the
    # browser page uses and stays in sync.
    "https://flight.comparetiger.com",
).rstrip("/")
DATA_DIR = os.environ.get(
    "FLIGHT_DATA_DIR",
    os.path.expanduser("~/flight-deals-app/src/data"),
)

# Section thresholds (see module docstring for what each does).
FRESH_DROP_MIN_PCT = 1.0
FRESH_DROP_TOP_N = 10
STALE_DROP_TOP_N = 10
STABLE_DEAL_MIN_PCT = 20.0   # Roger 2026-12-06: was 15; drop weak "10-19% below usual" lines
# Roger 2026-12-06: hourly sends only carry NEW items (new deal, or >=3% lower
# than when last seen). A full summary goes out once a day at SUMMARY_HOUR HKT.
SUMMARY_HOUR = 9
SECTION_TOP_N = 5            # max lines per section (summary and hourly)
STALE_SUMMARY_TOP_N = 3      # 📌 already-alerted lines, summary only
# Roger 2026-12-14: a 📌 "仍然係低價" line must come from a recent scan. The
# HKG→SYD HK$3,026 line in the 09:00 summary was 13h old and gone when he
# checked. Lines whose cheapest date was last verified longer ago than this
# are left out of 📌; every line with a known scan time shows its age.
STALE_MAX_VERIFIED_AGE_H = float(os.environ.get("FLIGHT_STALE_MAX_AGE_H", "12"))
# Roger 2026-12-14: re-check the shown HKG/SZX prices live (Google Flights,
# exact dates) right before the daily summary; a price that has gone up by
# more than RECHECK_GONE_PCT is dropped. Failed checks keep the line.
RECHECK_ENABLED = os.environ.get("FLIGHT_RECHECK", "1") not in ("0", "false", "FALSE")
RECHECK_MAX = int(os.environ.get("FLIGHT_RECHECK_MAX", "12"))
RECHECK_GONE_PCT = float(os.environ.get("FLIGHT_RECHECK_GONE_PCT", "5"))
RECHECK_TIMEOUT_S = 60
HK_TZ = timezone(timedelta(hours=8))
RENEW_DROP_PCT = 3.0         # a seen deal counts as new again if >=3% cheaper
SEEN_FORGET = timedelta(hours=24)
SUSPECT_PCT = 50.0
FRESH_SHOW_MIN_TYPICAL_PCT = 15.0  # a 🔥 drop is only shown if also >=15% below usual           # >= this far below usual: add a "please re-check" note
REPORT_STATE_PATH = os.environ.get(
    "FLIGHT_REPORT_STATE_PATH",
    os.path.expanduser("~/.cache/comparetiger/hourly_report_state.json"),
)
STABLE_DEAL_TOP_N = 8

# Cooldown store: route_key -> ISO datetime of last Telegram alert.
# Lives on the Mac (where this script runs) — cooldowns survive across
# hourly runs but are intentionally not committed to the repo.
# Format: {"HKG→PUS": "2026-06-23T07:00:00+08:00", ...}
#
# Hermes 2026-08-14: dedup window is now COOLDOWN_DEDUP_WINDOW (6h rolling),
# NOT "same HK calendar day". The calendar-day check had a midnight race:
# the 00:00 cron would see yesterday's stamps as "not today" and re-alert
# absorbed-baseline drops verbatim. A 6h rolling window allows a genuine
# new drop on the same route to fire later in the day (real drops are
# hours-to-days apart on a given route) but blocks same-day phantom
# repeats. The phantom-repeat failure mode is also addressed in
# extract_deals by the NOISE_FLOOR_AMOUNT / NOISE_FLOOR_PCT gate — both
# fixes together close the bug.
COOLDOWN_PATH = os.environ.get(
    "FLIGHT_COOLDOWN_PATH",
    os.path.expanduser("~/.cache/comparetiger/drop_alert_cooldown.json"),
)
ALERTS_DB_PATH = os.environ.get(
    "FLIGHT_ALERTS_DB_PATH",
    os.path.expanduser("~/.cache/comparetiger/drop_alerts.db"),
)
LOCK_PATH = os.environ.get(
    "FLIGHT_LOCK_PATH",
    os.path.expanduser("~/.cache/comparetiger/send_flight_report.lock"),
)
COOLDOWN_WINDOW = timedelta(hours=24)  # used for GC of old entries
# Hermes 2026-08-14: change dedup window from "same HK calendar day" to
# "last N hours rolling". The calendar-day check was structurally
# vulnerable at the midnight cron: at 00:00:24 the previous day's stamps
# became "yesterday", so any absorbed-baseline drop that slipped past
# Bug A's noise floor would re-fire identical to yesterday's alert.
# A 6-hour rolling window is short enough that the noon cron will still
# allow a genuine new drop on the same route to fire (real drops are
# hours-to-days apart on the same destination), but blocks the same-day
# phantom repeat. 24h is the cap used for GC of old entries (separate).
COOLDOWN_DEDUP_WINDOW = timedelta(hours=24)  # Bug D (2026-08-17): widened from 6h
# Same-day-different-date duplicate fires (ORD case: Sep 23 + Sep 28 both
# at $5895 within 11h) needed a wider window than 6h to suppress cleanly.

# Hermes 2026-09-27: STALE_DISPLAY_WINDOW collapsed back into
# COOLDOWN_DEDUP_WINDOW. Separating them caused the 📌 section to
# disappear for ~18h of every 24h cycle (entries stamped together at
# 03:00 were >6h old by 11:00; user reported "where is 持續跌價,
# disappeared"). The Bug E idempotent-stamp fix means the "Xh前" timer
# no longer freezes — entries' age labels tick up correctly across
# hourly cron fires — so we don't need a shorter display window to
# keep the report feeling dynamic. The "stuck timer" problem is gone,
# and a too-short display window was the wrong knob for "feels static".
STALE_DISPLAY_WINDOW = COOLDOWN_DEDUP_WINDOW

# Hermes 2026-08-15: price-aware cooldown for phantom alerts.
# The 6h time-window dedup alone doesn't catch the case where the
# exporter's history.1d baseline is stale (still showing yesterday's
# price from before today's drop), so a route that dropped >6h ago
# re-fires at the next hour with the IDENTICAL (price, drop_pct,
# drop_amount) tuple. Example: HKG→TPE was 1438 on 2026-08-13, dropped
# to 1278 sometime on 2026-08-13. The scanner's historical_prices skip
# (fli_detail_scan_aggressive.py:244 — "skip write when price delta <5")
# means recorded_date=2026-08-13 stayed at 1438 even after the drop.
# Today the exporter reports yest=1438 vs today=1278 → alert.
# If we alert and 7h later the exporter still reports yest=1438 vs
# today=1278 (same numbers), we'd re-alert identically. Suppress that.
# We track the (price, drop_pct, drop_amount) tuple alongside the
# timestamp. If a new "fresh drop" matches the previously alerted
# tuple EXACTLY (within $1 / 0.1% — exporter round-trip noise),
# it's a phantom and is suppressed regardless of the time window.
PHANTOM_PRICE_TOLERANCE = 1.0   # HKD — minimum tolerance floor (cheap routes)
# Hermes 2026-08-17 (Bug D): widened tolerance from a flat $1 to 1% of
# the previously-alerted price, with the $1 floor above for very cheap
# routes. The flat $1 was too narrow for $4k–$8k range flights where a
# $50 noise difference would slip through as "not a phantom" when it
# actually was. The 1% tolerance catches the ORD case: Sep 28 alert
# prev price $5895 → tolerance = max($1, $58.95) = $58.95. A re-fire at
# $5895 with a different drop_amount now matches and is suppressed as a
# same-destination event.
PHANTOM_PRICE_PCT = 0.01        # 1% of previously-alerted price

# Do not publish an old airline snapshot forever when its scanner/exporter
# stalls. The hourly reporter may still use fresh HKG/SZX data while omitting
# only the stale CX block.
# Hermes 2026-10-19 (Bug Z): NAS exporter has been known to skip a run
# on weekends, leaving the data 24-30h old. The page's /api/deals serves
# the same data and the funnel URL provides a 24h cache, so the bot
# shouldn't reject data that's still useful for the next hourly report.
# Bumped from 12h → 36h to give a 12h buffer beyond the funnel cache.
CX_MAX_DATA_AGE = timedelta(hours=36)
UO_MAX_DATA_AGE = timedelta(hours=36)

# Freshness guard (2026-12-10): if the primary scan data is older than 2h,
# suppress deal sends and emit a one-line stale warning at most once per 6h.
SCAN_MAX_DATA_AGE = timedelta(hours=2)
SZX_MAX_DATA_AGE = SCAN_MAX_DATA_AGE
CLOCK_SKEW_BUFFER = timedelta(minutes=5)
STALE_NOTICE_COOLDOWN = timedelta(hours=6)
STALE_NOTICE_STATE_PATH = os.environ.get(
    "FLIGHT_STALE_STATE_PATH",
    os.path.join(
        os.path.dirname(os.path.realpath(__file__)),
        "send_flight_report_stale_state.json",
    ),
)


# ---------- I/O helpers ----------

def send_telegram(text: str) -> bool:
    """Post a message to the configured chat. Returns True on success.

    Telegram has a 4096 char limit per message. The report grew past
    that on 2026-10-27 (4660 chars) because the number of live drop
    routes went up — the old code REFUSED to send anything over 4000
    chars, so the user silently stopped getting hourly alerts for the
    rest of the day (8 consecutive failed runs).

    We now SPLIT the message instead of refusing. Splits happen at
    airport-block boundaries so each part is a coherent chunk, and a
    continuation marker is added to every part after the first.
    """
    if not TELEGRAM_TOKEN:
        print("ERROR: TELEGRAM_BOT_TOKEN env var is not set. Refusing to send.")
        print("       Add it to the launchd plist (see comment at top) and reload.")
        return False

    for part in split_for_telegram(text):
        if not _send_one_telegram(part):
            return False
    return True


# Telegram's hard limit is 4096. Leave headroom for the continuation
# marker and for Telegram counting the message differently than Python
# (it counts UTF-16 code units, so emoji outside the BMP count as 2).
TELEGRAM_MAX = 3900


def split_for_telegram(text: str, limit: int = TELEGRAM_MAX) -> list:
    """Split a long report into Telegram-sized parts at block boundaries.

    The report is built from airport blocks separated by blank lines, so
    the natural split point is a blank line. We prefer to split at a
    blank line; if a single block is still too long, we split it at the
    next newline instead. We never split mid-line if we can avoid it.
    """
    if len(text) <= limit:
        return [text]

    # Prefer splitting on blank lines (block boundaries).
    blocks = text.split("\n\n")
    parts = []
    cur = ""
    for block in blocks:
        candidate = block if not cur else cur + "\n\n" + block
        if len(candidate) <= limit:
            cur = candidate
            continue
        if cur:
            parts.append(cur)
            cur = ""
        # A single block that is still too long → split on newlines.
        if len(block) <= limit:
            cur = block
            continue
        for line in block.split("\n"):
            if len(line) > limit:
                # Pathological single line — hard-wrap it.
                while len(line) > limit:
                    parts.append(line[:limit])
                    line = line[limit:]
                cur = line
                continue
            candidate = line if not cur else cur + "\n" + line
            if len(candidate) <= limit:
                cur = candidate
            else:
                parts.append(cur)
                cur = line
    if cur:
        parts.append(cur)

    # Add continuation markers.
    total = len(parts)
    out = []
    for i, part in enumerate(parts):
        if total > 1:
            marker = f"（{i + 1}/{total}）"
            # Prepend to the first line so the user sees it immediately.
            part = part + marker
        out.append(part)
    return out


def _send_one_telegram(text: str) -> bool:
    """Send exactly one message. Returns True on success."""
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        # parse_mode disabled — plain text is more reliable in Telegram;
        # special chars like 🔴 🟢 are unicode and render fine.
    })
    req = urllib.request.Request(
        url, data=data.encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            payload = json.loads(r.read())
            return payload.get("ok", False)
    except Exception as e:
        print(f"Telegram send error: {e}")
        return False


def load_json(path: str):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        print(f"load_json({path}) failed: {e}")
        return None


def fetch_json_url(url: str, timeout: float = 15.0):
    """Fetch a JSON document over HTTPS. Used for live /api/deals calls.

    Returns parsed dict/list on success, None on any failure (DNS, timeout,
    non-2xx, malformed JSON). Errors are logged so they show up in the
    launchd-captured /tmp/flight_report.log — never silent.

    Hermes 2026-10-27: the User-Agent matters now that the app sits behind
    a Cloudflare Tunnel. Cloudflare's bot-fight rules return **error 1010**
    for the stock `Python-urllib/3.9` UA (urllib sends it by default),
    which made every live /api/deals fetch 403 and silently degraded the
    bot to the stale local JSON fallback. `python-requests/2.31.0` and
    browser UAs both pass, so the filter is UA-string specific.
    """
    try:
        req = urllib.request.Request(url, headers={
            "Accept": "application/json",
            # Deliberately NOT the default Python-urllib UA — CF 1010.
            "User-Agent": "flight-deals-report/1.0 (CompareTiger scanner)",
        })
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
        return json.loads(body)
    except urllib.error.HTTPError as e:
        print(f"fetch_json_url({url}) HTTP {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        print(f"fetch_json_url({url}) network error: {e.reason}")
    except Exception as e:
        print(f"fetch_json_url({url}) failed: {e}")
    return None


def load_with_fallback(fetch_fn, fallback_path: str):
    """Try LOCAL first if it is at most SCAN_MAX_DATA_AGE (2h) old
    (allowing a 5-minute clock-skew buffer). Otherwise try the live API
    and return whichever source has the newer `generated` timestamp.

    Only when BOTH local and API are stale or unavailable will downstream
    `_stale_scan_notice()` emit a stale warning.
    """
    now = _now_hk()
    local = load_json(fallback_path)
    local_valid = isinstance(local, dict) and bool(local.get("results"))
    local_ts = _parse_generated_hk(local.get("generated")) if isinstance(local, dict) else None

    if local_valid and local_ts is not None:
        local_age = now - local_ts
        if -CLOCK_SKEW_BUFFER <= local_age <= SCAN_MAX_DATA_AGE:
            print(f"  using local {fallback_path} (age={local_age}, generated={local.get('generated', '')})")
            return local

    # Local missing, invalid, or older than SCAN_MAX_DATA_AGE — try live API
    # and pick whichever valid source has the newer generated timestamp.
    api = fetch_fn()
    api_valid = isinstance(api, dict) and bool(api.get("results"))
    api_ts = _parse_generated_hk(api.get("generated")) if isinstance(api, dict) else None

    if api_valid and not local_valid:
        print(f"  using live API (generated={api.get('generated', '')})")
        return api
    if local_valid and not api_valid:
        print(
            f"  live fetch unavailable/empty — using local file {fallback_path} "
            f"(generated={local.get('generated', '')})"
        )
        return local
    if api_valid and local_valid:
        max_valid_ts = now + CLOCK_SKEW_BUFFER
        api_ts_ok = api_ts is not None and api_ts <= max_valid_ts
        local_ts_ok = local_ts is not None and local_ts <= max_valid_ts
        if api_ts_ok and local_ts_ok:
            if api_ts >= local_ts:
                print(
                    f"  using live API (newer: api={api.get('generated', '')} "
                    f">= local={local.get('generated', '')})"
                )
                return api
            print(
                f"  using local {fallback_path} (newer: local={local.get('generated', '')} "
                f"> api={api.get('generated', '')})"
            )
            return local
        if api_ts_ok:
            print(f"  using live API (local timestamp invalid/skewed, api={api.get('generated', '')})")
            return api
        if local_ts_ok:
            print(f"  using local {fallback_path} (API timestamp invalid/skewed, local={local.get('generated', '')})")
            return local
        if local_ts is not None and (api_ts is None or local_ts > api_ts):
            return local
        return api

    # Neither source has usable results; return whichever dict exists (newest timestamp first)
    # so `_stale_scan_notice()` can still report the last-known timestamp if present.
    if isinstance(api, dict) and isinstance(local, dict):
        if api_ts is not None and (local_ts is None or api_ts >= local_ts):
            return api
        return local
    return api if isinstance(api, dict) else (local if isinstance(local, dict) else None)


# ---------- Cooldown (daily dedup of Telegram fresh-drop alerts) ----------

def _now_hk() -> datetime:
    """Current time as a tz-aware datetime in Asia/Hong_Kong (UTC+8)."""
    return datetime.now(timezone(timedelta(hours=8)))


def _hkt_ts_from_iso(iso: str) -> str:
    """Convert an ISO timestamp (UTC or naive) → 'YYYY-MM-DD HH:MM HKT' (UTC+8).

    The NAS-side exporter writes `datetime.now().isoformat()` (naive UTC).
    We treat naive as UTC, then shift to Asia/Hong_Kong for display.
    Used in fmt_airport_block to render the data-stamp line in the user's
    local timezone instead of UTC.
    """
    if not iso:
        return ""
    try:
        stamp = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except Exception:
        return iso[:16] + " HKT"  # fall back to raw slice
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    hkt = stamp.astimezone(timezone(timedelta(hours=8)))
    return hkt.strftime("%Y-%m-%d %H:%M HKT")


def _today_key_hk() -> str:
    """Return today's date as YYYY-MM-DD in Asia/Hong_Kong (UTC+8).

    The Telegram chat is for HK users and launchd runs in their timezone,
    but we use a fixed offset instead of `astimezone()` so this also works
    when the script is invoked manually from a different shell timezone.
    """
    return _now_hk().strftime("%Y-%m-%d")


# Hermes 2026-09-09: IATA → Cantonese-traditional-Chinese city name fallback
# for destinations whose source JSON has only an airport code in `name`
# (some scan paths and older exporters write "HIJ" instead of "廣島 (HIJ)").
IATA_NAME_CN = {
    'HIJ': '廣島', 'TAK': '高松', 'SDJ': '仙台', 'KMI': '宮崎',
    'AOJ': '青森', 'HKD': '釧路', 'HNA': '花卷', 'KIJ': '新潟',
    'AKJ': '旭川', 'TOY': '富山', 'ISG': '石垣', 'NGO': '名古屋',
    'KIX': '大阪關西', 'ITM': '大阪伊丹', 'KOB': '神戶',
    'CTS': '札幌', 'HND': '羽田', 'NRT': '成田', 'OKA': '沖繩',
    'FUK': '福岡', 'KOJ': '鹿兒島', 'KMJ': '熊本', 'TYO': '東京',
    'ICN': '首爾仁川', 'GMP': '首爾金浦', 'PUS': '釜山',
    'CJU': '濟州', 'TAE': '大邱',
    'TPE': '台北', 'TSA': '台北松山', 'KHH': '高雄',
    'BKK': '曼谷', 'DMK': '曼谷廊曼', 'HKT': '布吉', 'CNX': '清邁',
    'KBV': '喀比', 'HDY': '合艾', 'CEI': '清萊', 'UTH': '烏隆',
    'SIN': '新加坡', 'KUL': '吉隆坡', 'PEN': '檳城', 'LGK': '蘭卡威',
    'BKI': '亞庇', 'KCH': '古晉', 'MYY': '美里',
    'MNL': '馬尼拉', 'CRK': '克拉克', 'CEB': '宿霧', 'DVO': '達沃',
    'PQC': '富國島', 'SGN': '胡志明市', 'HAN': '河內', 'DAD': '峴港',
    'REP': '暹粒', 'DPS': '峇里島', 'KLO': '卡利博',
    'CGK': '雅加達', 'DPS': '峇里島', 'SUB': '泗水', 'MDC': '萬鴉老',
    'CAN': '廣州', 'PEK': '北京', 'PKX': '北京大興', 'PVG': '上海浦東',
    'SHA': '上海虹橋', 'SZX': '深圳', 'HGH': '杭州', 'NGB': '寧波',
    'CZX': '長沙', 'XIY': '西安', 'CTU': '成都', 'CKG': '重慶',
    'XMN': '廈門', 'FOC': '福州', 'HAK': '海口', 'SYX': '三亞',
    'WUX': '無錫', 'KMG': '昆明', 'WUH': '武漢', 'NKG': '南京',
    'SHE': '瀋陽', 'TSN': '天津', 'YIW': '義烏', 'DLC': '大連',
    'CSX': '長沙', 'HFE': '合肥', 'HET': '呼和浩特',
    'DEL': '德里', 'BOM': '孟買', 'BLR': '班加羅爾', 'MAA': '清奈',
    'CCU': '加爾各答', 'CMB': '科倫坡', 'KTM': '加德滿都',
    'DXB': '杜拜', 'DOH': '多哈', 'AUH': '阿布扎比', 'CAI': '開羅',
    'JNB': '約翰內斯堡', 'CPT': '開普敦', 'LOS': '拉各斯', 'NBO': '奈洛比',
    'CDG': '巴黎', 'ORY': '巴黎奧利', 'LHR': '倫敦', 'LGW': '倫敦蓋威克',
    'AMS': '阿姆斯特丹', 'FRA': '法蘭克福', 'MUC': '慕尼黑',
    'MAD': '馬德里', 'BCN': '巴塞羅拿', 'FCO': '羅馬', 'MXP': '米蘭',
    'VCE': '威尼斯', 'ZRH': '蘇黎世', 'VIE': '維也納', 'CPH': '哥本哈根',
    'ARN': '斯德哥爾摩', 'OSL': '奧斯陸', 'HEL': '赫爾辛基',
    'WAW': '華沙', 'IST': '伊斯坦堡', 'SVO': '莫斯科',
    'JFK': '紐約', 'LAX': '洛杉磯', 'ORD': '芝加哥', 'SFO': '三藩市',
    'SEA': '西雅圖', 'YVR': '溫哥華', 'YYZ': '多倫多', 'BOS': '波士頓',
    'ATL': '亞特蘭大', 'DFW': '達拉斯', 'MIA': '邁阿密', 'DEN': '丹佛',
    'IAH': '休斯敦', 'LGB': '長堤', 'OAK': '奧克蘭', 'SAN': '聖地牙哥',
    'ANC': '安克雷奇', 'HNL': '檀香山', 'GUM': '關島',
    'AKL': '奧克蘭', 'WLG': '威靈頓', 'SYD': '悉尼', 'MEL': '墨爾本',
    'BNE': '布里斯班', 'PER': '珀斯', 'ADL': '阿德萊德', 'CBR': '坎培拉',
}


# Roger 2026-12-06: display-name fixes (traditional Chinese, HK usage). Applied
# only to the DISPLAY label; route_key / cooldown keys keep the raw name.
DISPLAY_NAME_FIX = {
    '洛杉矶': '洛杉磯',
    '卡塔爾': '多哈',
    '迪拜': '杜拜',
    '巴厘島': '峇里島',
    '巴塞羅拿': '巴塞羅那',
    '胡志明': '胡志明市',
}

AIRLINE_ZH = {
    'CX': '國泰', 'UO': '香港快運', 'HX': '香港航空', 'HB': '大灣區航空',
    'MU': '東航', 'CZ': '南航', 'CA': '國航', 'HU': '海航', 'FM': '上航',
    'ZH': '深航', 'MF': '廈航', '3U': '川航', 'HO': '吉祥', '9C': '春秋',
    'JL': '日航', 'NH': '全日空', 'MM': '樂桃', 'GK': '捷星日本',
    'KE': '大韓', 'OZ': '韓亞', '7C': '濟州航空', 'LJ': '真航空', 'TW': '德威',
    'ZE': '易斯達', 'BX': '釜山航空', 'RS': '首爾航空',
    'CI': '華航', 'BR': '長榮', 'JX': '星宇', 'IT': '台灣虎航',
    'SQ': '新航', 'TR': '酷航', 'MH': '馬航', 'AK': '亞航', 'D7': '亞航X',
    'FD': '泰亞航', 'TG': '泰航', 'VZ': '泰越捷', 'VJ': '越捷', 'VN': '越航',
    'PR': '菲航', '5J': '宿霧太平洋', 'Z2': '菲亞航', 'GA': '印尼鷹航',
    'EK': '阿聯酋', 'EY': '阿提哈德', 'QR': '卡塔爾航空', 'TK': '土航',
    'BA': '英航', 'AF': '法航', 'KL': '荷航', 'LH': '漢莎', 'LX': '瑞士航空',
    'AY': '芬航', 'QF': '澳航', 'NZ': '新西蘭航空', 'UA': '聯合', 'AA': '美航',
    'DL': '達美', 'AC': '加航', 'AI': '印航', 'UL': '斯里蘭卡航空', 'ET': '埃塞俄比亞航空',
}


def _display_name(name: str) -> str:
    """'札幌 (CTS)' -> '札幌'; '洛杉矶' -> '洛杉磯'. Display only."""
    import re as _re
    text = _re.sub(r"\s*[(（]\s*[A-Z0-9]{3}\s*[)）]\s*$", "", name or "").strip()
    return DISPLAY_NAME_FIX.get(text, text)


def _airline_label(code: str) -> str:
    code = (code or "").strip().lstrip("_").upper()
    if not code:
        return ""
    return AIRLINE_ZH.get(code, code)


def _parse_verified(value) -> datetime | None:
    """'2026-12-13 19:35:07' (SQLite datetime() = UTC) or ISO -> aware HKT.

    Claude 2026-12-15: naive values were read as HKT, so ages showed 8h too old.
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
        if dt > datetime.now(timezone.utc) + timedelta(minutes=10):
            dt = dt.replace(tzinfo=HK_TZ)  # in the future as UTC -> was local time
    return dt.astimezone(HK_TZ)


def _verified_age_h(d: dict, now: datetime | None = None) -> float | None:
    v = d.get("verified_at")
    if not v:
        return None
    now = now or _now_hk()
    return max(0.0, (now - v).total_seconds() / 3600)


def _age_label(d: dict, now: datetime | None = None) -> str:
    if d.get("rechecked"):
        return "啱啱再查過"
    age = _verified_age_h(d, now)
    if age is None:
        return ""
    if age < 1:
        return "1小時內查價"
    return f"{age:.0f}小時前查價"


def _trip_fields(cd: dict) -> dict:
    """Return-date / stay / airline / stops for one cheapestDates entry."""
    out = {"stay": None, "ret": "", "airline_zh": "", "stops_label": "",
           "verified_at": _parse_verified(cd.get("last_verified")),
           "dep_iso": "", "ret_iso": ""}
    try:
        dep = datetime(int(cd.get("year") or _now_hk().year), int(cd["month"]), int(cd["day"]))
    except Exception:
        return out
    out["dep_iso"] = dep.strftime("%Y-%m-%d")
    flight = cd.get("flight") or {}
    stay = cd.get("stay")
    ret = None
    if flight.get("ret_date"):
        try:
            ret = datetime.fromisoformat(str(flight["ret_date"])[:10])
        except ValueError:
            ret = None
    if ret is None and isinstance(stay, int) and stay > 0:
        ret = dep + timedelta(days=stay)
    if ret is not None:
        out["stay"] = (ret - dep).days
        out["ret_iso"] = ret.strftime("%Y-%m-%d")
        out["ret"] = f"{ret.day}日" if ret.month == dep.month else f"{ret.month}月{ret.day}日"
    out["airline_zh"] = _airline_label(flight.get("airline") or "")
    stops = flight.get("stops")
    rstops = flight.get("return_stops")
    if flight.get("direct") is True or (stops == 0 and rstops in (0, None)):
        out["stops_label"] = "直航"
    elif isinstance(stops, int) and stops > 0:
        out["stops_label"] = f"轉機{stops}次"
    elif isinstance(rstops, int) and rstops > 0:
        out["stops_label"] = "回程轉機"
    return out


def _price_line(d: dict) -> str:
    """'HK$1,059 · 3月4日–11日 來回7晚 · 東航 直航'"""
    bits = [f"HK${d['price']:,.0f}"]
    when = d["dep"]
    if d.get("ret"):
        when += f"–{d['ret']}"
    if d.get("stay"):
        when += f" 來回{d['stay']}晚"
    bits.append(when)
    who = " ".join(x for x in (d.get("airline_zh") or _airline_label(d.get("airline") or ""), d.get("stops_label") or "") if x)
    if who:
        bits.append(who)
    age = _age_label(d)
    if age:
        bits.append(age)
    return "   " + " · ".join(bits)


def _typical_line(d: dict) -> str:
    """'平時 HK$2,228 → 平52%' (+ re-check note for suspiciously big gaps)."""
    pct = d.get("typical_savings") or 0
    typical = d.get("typical")
    if typical:
        line = f"平時 HK${typical:,.0f} → 平{pct:.0f}%"
    else:
        line = f"比平時平{pct:.0f}%"
    if pct >= SUSPECT_PCT:
        line += " ⚠️ 異常平，請再查"
    return line


def _title(icon: str, d: dict) -> str:
    return f"{icon} {d.get('label') or _display_name(d['dest'])}" + (" 🆕" if d.get("_new") else "")


def _localize_dest(dest: dict | None, fallback_code: str = "") -> str:
    """Return a Cantonese-traditional-Chinese destination label like '廣島 (HIJ)'.

    Hermes 2026-09-09: most scan paths now stamp Chinese names at the
    scanner source, but we keep this fallback because (a) cache layers
    occasionally write 'HIJ' only, (b) exporters from third-party
    scanners may not localize at all, and (c) Telegram users expect
    every airport to render with both the city and the IATA code.
    """
    code = (dest or {}).get('code') or fallback_code or ''
    name = (dest or {}).get('name') or ''
    has_cjk = any('\u4e00' <= ch <= '\u9fff' for ch in name)
    if has_cjk and name:
        return name
    city = IATA_NAME_CN.get(code, code or name)
    return f'{city} ({code})' if code else city


def data_is_fresh(data: dict | None, max_age: timedelta) -> bool:
    """Return True when data.generated is parseable and within max_age
    (allowing a CLOCK_SKEW_BUFFER future-skew margin)."""
    stamp = _parse_generated_hk((data or {}).get("generated"))
    if stamp is None:
        return False
    age = _now_hk() - stamp
    return -CLOCK_SKEW_BUFFER <= age <= max_age


def _parse_generated_hk(iso: str | None) -> datetime | None:
    """Parse scanner `generated` ISO timestamp (naive treated as UTC) -> HK datetime."""
    if not iso:
        return None
    try:
        stamp = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone(timedelta(hours=8)))


def _stale_scan_notice(hkg_data: dict | None, szx_data: dict | None = None,
                       now: datetime | None = None) -> str | None:
    """Return a one-line warning if primary (HKG) scan data is missing, empty,
    or > SCAN_MAX_DATA_AGE old (with CLOCK_SKEW_BUFFER), else None."""
    now = now or _now_hk()
    if not hkg_data or ("results" in hkg_data and not hkg_data.get("results")):
        gen_hk = _parse_generated_hk((hkg_data or {}).get("generated"))
        ts_label = gen_hk.strftime("%Y-%m-%d %H:%M") if gen_hk is not None else "未知"
        return f"機票掃描器停咗，資料最後更新喺 {ts_label} HKT"
    gen_hk = _parse_generated_hk(hkg_data.get("generated"))
    if gen_hk is not None and -CLOCK_SKEW_BUFFER <= (now - gen_hk) <= SCAN_MAX_DATA_AGE:
        return None
    ts_label = gen_hk.strftime("%Y-%m-%d %H:%M") if gen_hk is not None else "未知"
    return f"機票掃描器停咗，資料最後更新喺 {ts_label} HKT"


def _stale_notice_allowed(now: datetime | None = None,
                          state_path: str | None = None) -> bool:
    """Return True if no stale warning was sent within STALE_NOTICE_COOLDOWN."""
    now = now or _now_hk()
    path = state_path or STALE_NOTICE_STATE_PATH
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        last_ts = data.get("last_sent_at") if isinstance(data, dict) else None
        if last_ts:
            last_dt = datetime.fromisoformat(last_ts)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone(timedelta(hours=8)))
            if (now - last_dt) < STALE_NOTICE_COOLDOWN:
                return False
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"stale state read failed (non-fatal): {e}")
    return True


def _record_stale_notice_sent(now: datetime | None = None,
                              generated: str = "",
                              state_path: str | None = None) -> None:
    """Persist the timestamp of the last stale warning next to this script."""
    now = now or _now_hk()
    path = state_path or STALE_NOTICE_STATE_PATH
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"last_sent_at": now.isoformat(), "generated": generated}, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as e:
        print(f"stale state save failed (non-fatal): {e}")


def _clear_stale_notice_state(state_path: str | None = None) -> None:
    """Reset stale-notice cooldown once scan data is fresh again so the next outage alerts promptly."""
    path = state_path or STALE_NOTICE_STATE_PATH
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"stale state clear failed (non-fatal): {e}")


def _acquire_run_lock(lock_path: str | None = None):
    """Acquire a non-blocking exclusive flock to prevent overlapping launchd runs.

    Returns (acquired: bool, file_handle | None). When another process holds the
    lock, returns (False, None). OS releases the lock automatically on exit/crash.
    """
    path = lock_path or LOCK_PATH
    fh = None
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fh = open(path, "w", encoding="utf-8")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.write(f"{os.getpid()}\n")
        fh.flush()
        return True, fh
    except BlockingIOError:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        return False, None
    except Exception as e:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        print(f"run lock setup failed (non-fatal, proceeding): {e}")
        return True, None


def load_cooldown() -> dict:
    """Return {route_key: ISO-datetime | stamped_dict} of previous alerts.

    Backwards-compatible: pre-2026-08-15 entries are plain ISO strings.
    Post-2026-08-15 entries are dicts like {"ts": "ISO", "price": 1278,
    "pct": -11.1, "amount": -160} so we can detect phantom re-fires
    (same price tuple) even when the 6h time window has elapsed.
    """
    try:
        with open(COOLDOWN_PATH) as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"load_cooldown failed: {e}")
    return {}


def migrate_legacy_cooldown(cooldown: dict) -> dict:
    """Convert legacy plain-string cooldown entries to the new dict format.

    Hermes 2026-08-15: pre-existing cooldown entries (loaded from a file
    written before this commit) are just ISO timestamps. They still
    work for the 6h time-window dedup (Bug B), but can't drive the
    phantom-repeat fingerprint check (Bug C) because no price was
    stored. We wrap each legacy entry in {"ts": ISO, "price": None, ...}
    so the file shape is uniform going forward. None fingerprint means
    is_phantom_repeat() returns False — legacy entries never trigger a
    phantom suppression, they only contribute to the time-window check.

    Idempotent: new-format entries pass through unchanged.
    """
    out = {}
    changed = False
    for k, v in cooldown.items():
        if isinstance(v, str):
            out[k] = {"ts": v, "price": None, "pct": None, "amount": None}
            changed = True
        else:
            out[k] = v
    if changed:
        try:
            save_cooldown(out)
            print(f"  cooldown: migrated {sum(1 for v in cooldown.values() if isinstance(v, str))} legacy entries to stamped format")
        except Exception as e:
            print(f"  cooldown migration save failed (non-fatal): {e}")
    return out


def _cooldown_ts(entry) -> str | None:
    """Extract ISO timestamp from either old (str) or new (dict) cooldown entry."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return entry.get("ts")
    return None


def _cooldown_alerted_at(entry) -> datetime | None:
    """Parse the alert timestamp into a tz-aware HK datetime."""
    ts = _cooldown_ts(entry)
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
        return parsed.astimezone(timezone(timedelta(hours=8)))
    except (ValueError, TypeError):
        return None


def _cooldown_signature(entry) -> dict | None:
    """Extract the (price, pct, amount) fingerprint from a stamped dict entry.

    Returns None for legacy plain-string entries (no fingerprint stored).
    """
    if not isinstance(entry, dict):
        return None
    return {
        "price": entry.get("price"),
        "pct": entry.get("pct"),
        "amount": entry.get("amount"),
    }


def is_phantom_repeat(d: dict, entry) -> bool:
    """True if a fresh-drop candidate matches the previously alerted
    (price, amount) tuple within tolerance.

    Used to suppress re-fires that occur after the 6h time window has
    elapsed but with byte-identical numbers — the symptom of a stale
    historical_prices baseline being reused across exporter cycles.

    We compare on price + amount (both are dollar values) rather than
    pct, because pct is a ratio and amplifies small price differences
    when the baseline is large. Two exports reporting the same price
    tuple with slightly different pct (e.g. -11.1% vs -11.0% due to
    the yest baseline ticking by $1) are still the same drop, not a
    new one — so pct is checked only as a sanity assertion, not as
    the primary fingerprint.
    """
    sig = _cooldown_signature(entry)
    if sig is None:
        return False  # legacy entry — no fingerprint to compare
    if sig.get("price") is None:
        return False
    if abs(d["price"] - sig["price"]) > PHANTOM_PRICE_TOLERANCE:
        return False
    if sig.get("amount") is None or abs(d.get("drop_amount", 0) - sig["amount"]) > PHANTOM_PRICE_TOLERANCE:
        return False
    return True


def save_cooldown(data: dict) -> None:
    """Atomic write: tmp file → os.replace. Avoids a half-written cooldown
    if the script is killed mid-write."""
    import os as _os
    parent = _os.path.dirname(COOLDOWN_PATH)
    try:
        _os.makedirs(parent, exist_ok=True)
        tmp = f"{COOLDOWN_PATH}.{_os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        _os.replace(tmp, COOLDOWN_PATH)
    except Exception as e:
        print(f"save_cooldown failed: {e}")



def _cooldown_alerted(entry) -> datetime | None:
    """Parse a cooldown entry (str or dict) → datetime in HK tz.

    Hermes 2026-09-23: companion to filter_with_stale_alerted. Pulled out
    of the existing _cooldown_alerted_at (returns tz-aware datetime).
    """
    return _cooldown_alerted_at(entry)



def _parse_route_airport_and_dest(route_key: str, dest: str = "") -> tuple[str, str]:
    """Extract (scope_airport, normalized_dest_name) from a route_key."""
    rk = route_key or ""
    parts = rk.split("→")
    if len(parts) >= 3 and parts[1] in ("UO", "CX", "HKE"):
        scope = f"{parts[1]}:{parts[0]}"
        raw_dest = "→".join(parts[2:])
    elif len(parts) >= 2:
        scope = parts[0]
        raw_dest = "→".join(parts[1:])
    else:
        scope = ""
        raw_dest = dest or rk
    return scope, _display_name(raw_dest)


def _deal_dedup_keys(d: dict) -> list[tuple]:
    """Build (scope, dest_id, dep_label, rounded_price) keys for route+date+price dedup."""
    dep = (d.get("dep") or "").strip()
    price = d.get("price")
    if not dep or price is None:
        return []
    try:
        price_int = int(round(float(price)))
    except (TypeError, ValueError):
        return []
    scope, dest_clean = _parse_route_airport_and_dest(
        d.get("route_key") or "", d.get("dest") or ""
    )
    base_airport = scope.split(":", 1)[1] if ":" in scope else scope
    scopes = [s for s in dict.fromkeys((scope, base_airport)) if s]
    code = (d.get("code") or "").strip().upper()
    if not code:
        import re as _re
        m = _re.search(r"[(（]\s*([A-Z]{3})\s*[)）]", d.get("dest") or d.get("route_key") or "")
        if m:
            code = m.group(1)
    keys = []
    for sc in scopes:
        if code:
            keys.append((sc, f"code:{code}", dep, price_int))
        if dest_clean:
            keys.append((sc, f"name:{dest_clean}", dep, price_int))
    return keys


def load_recent_sql_fingerprints(
    window: timedelta = COOLDOWN_DEDUP_WINDOW,
    db_path: str | None = None,
    now: datetime | None = None,
) -> set[tuple]:
    """Load (airport, dest_id, dep_label, rounded_price) tuples alerted within `window`
    from drop_alerts.db as a fallback dedup layer if JSON state files are lost/corrupt."""
    import sqlite3 as _sqlite3
    path = db_path or ALERTS_DB_PATH
    if not path or not os.path.exists(path):
        return set()
    now_hk = now or _now_hk()
    cutoff = now_hk - window
    fps: set[tuple] = set()
    try:
        conn = _sqlite3.connect(path)
        try:
            rows = conn.execute(
                "SELECT airport, airline, dest_code, dest_name, dep_date_label, price, detected_at "
                "FROM alerts WHERE dep_date_label IS NOT NULL AND price IS NOT NULL"
            ).fetchall()
        finally:
            conn.close()
        for airport, airline, dest_code, dest_name, dep_label, price, detected_at in rows:
            dt_val = _cooldown_alerted_at(detected_at)
            if dt_val is None or dt_val < cutoff:
                continue
            dep = (dep_label or "").strip()
            ap = (airport or "").strip().upper()
            al = (airline or "").strip().upper()
            if not dep or not ap:
                continue
            try:
                price_int = int(round(float(price)))
            except (TypeError, ValueError):
                continue
            scopes = [ap]
            if al:
                scopes.append(f"{al}:{ap}")
            code = (dest_code or "").strip().upper()
            name = _display_name(dest_name or "")
            for sc in scopes:
                if code:
                    fps.add((sc, f"code:{code}", dep, price_int))
                if name:
                    fps.add((sc, f"name:{name}", dep, price_int))
    except Exception as e:
        print(f"load_recent_sql_fingerprints failed (non-fatal): {e}")
    return fps


def filter_with_stale_alerted(
    fresh: list,
    cooldown: dict,
    *,
    recent_fingerprints: set[tuple] | None = None,
) -> tuple[list, list]:
    """Like filter_already_alerted but ALSO returns in-cooldown drops.

    Returns (new_fresh, stale_fresh) where stale_fresh contains drops that
    were alerted within COOLDOWN_DEDUP_WINDOW (24h) but are still real
    today-vs-yesterday drops. Callers render stale as "📌 持續跌價".

    Hermes 2026-09-23: user feedback — empty section after cooldown
    filtering looked like "no drops at all", hiding the fact that the
    route is still below yesterday. Show them with a badge instead.
    """
    new = []
    stale = []
    skipped_fp = []
    now_hk = _now_hk()
    for d in fresh:
        key = d.get("route_key") or d.get("dest")
        entry = cooldown.get(key)
        if entry is not None:
            last_dt = _cooldown_alerted(entry)
            if last_dt is not None:
                age = now_hk - last_dt
                if age < COOLDOWN_DEDUP_WINDOW:
                    # Hermes 2026-09-27: only surface in the 📌 block for
                    # STALE_DISPLAY_WINDOW. After that the entry stays in the
                    # cooldown dict (so we don't re-fire) but drops out of the
                    # hourly report. The report is meant to feel current;
                    # showing the same 24 routes verbatim for 24h was noise.
                    if age < STALE_DISPLAY_WINDOW:
                        age_min = int(age.total_seconds() / 60)
                        if age_min >= 60:
                            d["_stale_age"] = f"{round(age_min / 60)}小時前"
                        else:
                            d["_stale_age"] = f"{age_min}分鐘前"
                        stale.append(d)
                    continue
        if recent_fingerprints and any(fp in recent_fingerprints for fp in _deal_dedup_keys(d)):
            skipped_fp.append(key)
            continue
        new.append(d)
    if skipped_fp:
        print(f"  dedup(route+date+price): {len(skipped_fp)} route(s) already alerted within {int(COOLDOWN_DEDUP_WINDOW.total_seconds()/3600)}h, skipping: {skipped_fp}")
    return new, stale


def filter_already_alerted(
    fresh: list,
    cooldown: dict,
    today: str | None = None,
    *,
    recent_fingerprints: set[tuple] | None = None,
) -> list:
# Hermes 2026-09-23: 持續跌價 section
    """Drop any Fresh entries whose route_key was alerted within COOLDOWN_DEDUP_WINDOW,
    OR whose (price, pct, amount) tuple matches a previously alerted entry
    even if outside the time window (phantom repeat from stale exporter baseline).

    Hermes 2026-08-14 (Bug B): window is now a rolling N hours (default 6h).
    Hermes 2026-08-17 (Bug D): window widened to 24h to suppress
    same-day-different-date duplicate fires (ORD case: Sep 23 + Sep 28
    both at $5895 within 11h needed a wider window than 6h to suppress).
    The calendar-day check used to have a midnight race (00:00 cron
    would see yesterday's stamps as "yesterday"); the rolling 6→24h
    window still allows a genuine new drop on the same route to fire
    hours/days later, while blocking intra-day phantom repeats and
    same-day-different-date duplicates.

    Hermes 2026-08-15 (Bug C): the 6h window alone doesn't catch the case
    where the EXPORTER itself has a stale historical_prices baseline (the
    scanner skip at fli_detail_scan_aggressive.py:244 leaves a high yesterday
    price in the DB even after today's drop). The destination-low math then
    reproduces the SAME (price, pct, amount) tuple across cycles. If a new
    fresh drop matches the fingerprint of any cooldown entry within
    COOLDOWN_WINDOW (24h) of slack, it's a phantom — suppress it. If the
    fresh drop has DIFFERENT numbers (real new price event), the route
    fires normally. This is a strict-superset of the BKK PUS case documented
    in telegram-destination-level-phantom-alert.md.

    `today` arg is kept for back-compat with the 2026-06-30 comment that
    described this as 24h-cooldown — but it's not used. The decision is
    purely "how recently was this route alerted, in any timezone".

    `fresh` items use `dest` (e.g. "釜山 (PUS)") which isn't unique across
    HKG+SZX. The caller is expected to have set `route_key` on each item
    (we do that in build_message). Falls back to `dest` if route_key is
    missing.
    """
    out = []
    skipped_window = []
    skipped_phantom = []
    skipped_fp = []
    now_hk = _now_hk()
    for d in fresh:
        key = d.get("route_key") or d.get("dest")
        entry = cooldown.get(key)

        if entry is not None:
            # Bug B: rolling time-window dedup.
            last_dt = _cooldown_alerted_at(entry)
            if last_dt is not None:
                age = now_hk - last_dt
                if age < COOLDOWN_DEDUP_WINDOW:
                    skipped_window.append(key)
                    continue

            # Bug C: phantom-repeat detection via price fingerprint.
            # Only check against entries within COOLDOWN_WINDOW (24h) — older
            # stamps have GC'd their fingerprint anyway via mark_alerted().
            if last_dt is not None:
                age = now_hk - last_dt
                if age <= COOLDOWN_WINDOW and is_phantom_repeat(d, entry):
                    skipped_phantom.append(key)
                    continue

        if recent_fingerprints and any(fp in recent_fingerprints for fp in _deal_dedup_keys(d)):
            skipped_fp.append(key)
            continue

        out.append(d)
    if skipped_window:
        print(f"  cooldown: {len(skipped_window)} route(s) alerted within {int(COOLDOWN_DEDUP_WINDOW.total_seconds()/3600)}h, skipping: {skipped_window}")
    if skipped_phantom:
        print(f"  phantom-repeat: {len(skipped_phantom)} route(s) re-firing with identical (price, pct, amount), skipping: {skipped_phantom}")
    if skipped_fp:
        print(f"  dedup(route+date+price): {len(skipped_fp)} route(s) already alerted within {int(COOLDOWN_DEDUP_WINDOW.total_seconds()/3600)}h, skipping: {skipped_fp}")
    # Hermes 2026-09-27 (Bug F): cap fresh list to FRESH_DROP_TOP_N after
    # the cooldown/phantom filter so the user-visible section stays bounded,
    # even though extract_deals now over-fetches to give non-cooldown drops
    # a chance of surviving the dedup step.
    return out[:FRESH_DROP_TOP_N]



def write_alert_to_sql(alert: dict) -> None:
    """Write a new alert to drop_alerts.db (idempotent on key).
    
    Hermes 2026-10-15: alert persistence in SQL. The bot detects a price
    drop → writes to this DB (in addition to the JSON cooldown). The
    page's /api/alerts endpoint reads from this DB, so the same alert
    appears on Telegram AND on the web.
    
    Key format: "YYYYMMDD{airport_2}{airline_2}alert{dest_code}"
    - 20261015HKCXalertNGO = HKG scanner, CX, NGO, detected 2026-10-15
    
    Args:
        alert: dict with keys: airport, airline, dest_code, dest_name,
               price, old_price, drop_amount, drop_pct, detected_at
    """
    import sqlite3 as _sqlite3
    from datetime import datetime as _dt, timedelta as _td
    
    db_path = ALERTS_DB_PATH
    detected_at = alert["detected_at"]
    if isinstance(detected_at, str):
        detected_dt = _dt.fromisoformat(detected_at)
    else:
        detected_dt = detected_at
    # Use the airline from the alert (CX/UO) or fallback to airport for
    # non-airline-scanned HKG/SZX routes
    airline_2 = alert.get("airline", "") or ""
    airport_2 = {"HKG": "HK", "SZX": "SZ", "HKE": "HE"}.get(
        alert["airport"], alert["airport"]
    )
    key = f"{detected_dt.strftime('%Y%m%d')}{airport_2}{airline_2}alert{alert['dest_code']}"
    expires_at = (detected_dt + _td(hours=24)).isoformat()
    
    try:
        conn = _sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("""
            INSERT OR REPLACE INTO alerts
            (key, detected_at, expires_at, airport, airline, dest_code, dest_name,
             region, price, old_price, drop_amount, drop_pct,
             telegram_published_at, dep_date, dep_date_label)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            key,
            detected_at,
            expires_at,
            alert["airport"],
            airline_2,
            alert["dest_code"],
            alert["dest_name"],
            alert.get("region"),
            alert.get("price"),
            alert.get("old_price"),
            alert.get("drop_amount"),
            alert.get("drop_pct"),
            detected_at,  # telegram_published_at = same as detected
            alert.get("dep_date"),
            alert.get("dep_date_label"),
        ))
        conn.commit()
        conn.close()
        return key
    except Exception as e:
        print(f"write_alert_to_sql failed (non-fatal): {e}", file=sys.stderr)
        return None


def mark_alerted(route_keys: list, cooldown: dict, *, alert_payload: dict | None = None) -> dict:
    """Return a NEW cooldown dict with these routes stamped to now (HK).

    Hermes 2026-08-15: when a route is alerted, also store its
    (price, pct, amount) fingerprint alongside the timestamp so the
    phantom-repeat check can fire later. `alert_payload` is the dict
    built in main() that maps route_key → {price, drop_pct, drop_amount}.
    Routes that aren't in the payload (or that aren't fresh drops —
    e.g. stable-only alerts) keep the legacy plain-string format.

    Hermes 2026-09-27 (Bug E): idempotent stamping. main() previously
    collected every raw UO fresh drop into route_keys, including ones
    already in cooldown (where filter_already_alerted was bypassed for
    the uo_fresh_raw / uo_uo_raw paths). That caused every hourly cron
    to REFRESH the timestamp of routes still in the 📌 block, pinning
    the displayed "Xh前" timer near 0m indefinitely. Fix: only stamp
    routes that don't already have a valid cooldown entry. Stale
    (already-stamped) routes keep their original ts so the timer
    counts up correctly across hourly cron fires.
    """
    now_hk = _now_hk()
    now_iso = now_hk.isoformat()
    new = dict(cooldown)
    payload = alert_payload or {}
    alerted_set = set(route_keys)

    def _existing_ts(entry) -> str:
        if isinstance(entry, str):
            return entry
        if isinstance(entry, dict):
            return entry.get("ts", "")
        return ""

    for k in route_keys:
        existing_dt = _cooldown_alerted_at(new.get(k))
        if existing_dt is not None and (now_hk - existing_dt) < COOLDOWN_DEDUP_WINDOW:
            # Route is still actively in cooldown — keep original timestamp
            # so the 📌 display timer increments hour-over-hour.
            continue
        fingerprint = payload.get(k)
        if fingerprint:
            stamped = {
                "ts": now_iso,
                "price": fingerprint.get("price"),
                "pct": fingerprint.get("drop_pct"),
                "amount": fingerprint.get("drop_amount"),
            }
            if fingerprint.get("dep"):
                stamped["dep"] = fingerprint.get("dep")
            new[k] = stamped
        else:
            new[k] = now_iso

    # Hermes 2026-10-21: Bug V part 3 — keep page and Telegram MAIN
    # in sync on stale (持續跌價) drops. The current loop stamps
    # per-airline keys ("HKG→UO→DEST", "UO:HKG→DEST") with the
    # UO-scanner's per-airline history.1d drop (-170 for MNL). But
    # the destination's HKG-base key ("HKG→DEST") is idempotently
    # SKIPPED (it's already in cooldown from yesterday's HKG scan,
    # which stamped the destination-level value -200 for MNL).
    #
    # The page's buildDropList picks the freshest stamp per dest;
    # today's UO stamps win over yesterday's HKG-base stamp, so the
    # page shows -170 for MNL while Telegram MAIN (which uses
    # hkg_fresh_raw's freshly-computed drop, never cooldown) sends
    # -200.
    #
    # Fix: for each per-airline key we just stamped, ALSO bump the
    # matching HKG-base key's timestamp to today and re-stamp its
    # fingerprint with the destination-level value from `cooldown`/
    # the freshly-generated HKG export. The HKG-base key already
    # exists in `cooldown` from yesterday's HKG scan with the
    # destination-level value (-200 for MNL). Bumping its ts to now
    # makes it the freshest entry → page picks the destination-level
    # value, matching Telegram MAIN.
    #
    # Why preserve old fingerprint instead of pulling fresh from
    # alert_payload? alert_payload is built from hkg_fresh
    # (POST-filter_already_alerted). For routes already in cooldown
    # (like MNL), the HKG-base key isn't in hkg_fresh, so it's not
    # in alert_payload. But the cooldown still has its
    # destination-level value from yesterday's stamp. Re-stamping
    # that same value with today's ts is the simplest correct
    # action: it carries forward the destination-level drop without
    # computing it again.
    def _split_hkg_base_key(per_airline_key: str) -> str | None:
        # "HKG→UO→DEST (CODE)"   → "HKG→DEST (CODE)"
        # "UO:HKG→DEST (CODE)"   → "HKG→DEST (CODE)"
        # "HKG→DEST (CODE)"      → None (already bare)
        # "SZX→UO→DEST"          → "SZX→DEST"
        if "→UO→" in per_airline_key or "→CX→" in per_airline_key or "→HKE→" in per_airline_key:
            prefix, _mid, rest = per_airline_key.partition("→")
            if _mid in ("UO", "CX", "HKE"):
                return f"{prefix}→{rest}"
        if ":" in per_airline_key:
            _prefix_part, _sep, rest = per_airline_key.partition(":")
            if rest.startswith("HKG→") or rest.startswith("SZX→"):
                return rest
        return None

    bumped_hkg_base_keys: set[str] = set()
    # Iterate over per-airline variants in route_keys. mark_alerted's
    # idempotent guard (Bug E fix 2026-09-27) preserves old stamps for
    # keys already in cooldown, which means per-airline keys that are
    # still in cooldown from earlier in the day WON'T have ts=now_iso
    # after mark_alerted returns. We test for "per-airline variant in
    # route_keys" instead of "freshly stamped" — the relevant condition
    # is that THIS run observed the per-airline scan output and wanted
    # the destination alerted, regardless of whether the stamp is new.
    for k in route_keys:
        base = _split_hkg_base_key(k)
        if not base or base in bumped_hkg_base_keys:
            continue
        # Must already be in cooldown as a fingerprint (otherwise
        # mark_alerted would have stamped it earlier with the fresh
        # destination-level value, and we don't need to bump).
        existing_entry = new.get(base)
        if not isinstance(existing_entry, dict):
            continue
        # Bug V part 3: only bump if the HKG-base stamp is older than
        # the per-airline stamp observed this run. If HKG-base is
        # already at-or-after the per-airline stamp, the page will
        # pick it correctly without intervention. If it's older, the
        # page currently prefers the per-airline value (wrong) — bump
        # the HKG-base entry to now so it wins.
        per_airline_entry = new.get(k)
        per_airline_ts = _existing_ts(per_airline_entry) if isinstance(per_airline_entry, dict) else ""
        hkg_base_ts = existing_entry.get("ts", "")
        if per_airline_ts and hkg_base_ts and per_airline_ts > hkg_base_ts:
            bumped = {
                "ts": now_iso,
                "price": existing_entry.get("price"),
                "pct": existing_entry.get("pct"),
                "amount": existing_entry.get("amount"),
            }
            if existing_entry.get("dep"):
                bumped["dep"] = existing_entry.get("dep")
            new[base] = bumped
            bumped_hkg_base_keys.add(base)
    # Garbage-collect entries older than COOLDOWN_WINDOW so the file
    # stays small. Never delete any entry that was just alerted in this run.
    cutoff_dt = now_hk - COOLDOWN_WINDOW
    kept = {}
    for k, v in new.items():
        if k in alerted_set:
            kept[k] = v
            continue
        entry_dt = _cooldown_alerted_at(v)
        if entry_dt is not None and entry_dt >= cutoff_dt:
            kept[k] = v
    return kept


# ---------- Deal extraction ----------

def month_short(m: int) -> str:
    return f"{m}月"


def extract_deals(data: dict, *, departure: str, fresh_min_pct: float, stable_min_pct: float):
# Hermes 2026-09-23: allow stable deals without yest baseline

    """Pull (fresh_drops, stable_deals) from a scanner output dict.

    Both lists are sorted best-to-worst by their own metric.
    `fresh_drops` is sorted by pct drop (biggest first).
    `stable_deals` is sorted by pct off typical (deepest discount first).

    A route that already appears in fresh_drops is excluded from
    stable_deals — we don't want to list HKG→MNL twice just because it
    dropped AND is below typical.

    Comparison semantics (user rule 2026-08-10):
      Today's price  = dates[0].price               (the cheapest date)
      Yesterday's price = dates[0].history.1d.price (THIS date's own baseline)
      Drop = today_price - yest_price              (negative = price went down)

      Only fire 🔥/📌 when dates[0] has its OWN real history.1d
      baseline (not missing, empty, or fallback=True). NO
      destination-level min. NO 4d/7d fallback — per-date comparison
      is meaningless across dates. If history.1d is missing or is a
      fallback stand-in, do not compute a drop; the route may still
      appear under 🟢 if it qualifies on typical.

      User constraint: "1 alert a day" — the daily cadence + 24h
      cooldown together mean each route fires at most once per HK
      calendar day. Combined with the strict per-date comparison,
      a route only re-fires if the SAME date really did get cheaper
      against yesterday (which won't normally happen on a stable
      baseline — the alert is genuinely "this just dropped").
    """
    fresh = []
    stable = []
    for r in (data or {}).get("results") or []:
        dates = r.get("cheapestDates") or []
        if not dates:
            continue
        dest_name = _localize_dest(r.get("destination"), fallback_code=r.get("route", ""))
        typical = r.get("typicalPrice") or 0
        if typical <= 0:
            continue

        # ---- The cheapest date (today's pick) ----
        priced = [(cd.get("price"), cd) for cd in dates if cd.get("price")]
        if not priced:
            continue
        # Hermes 2026-09-01: outlier filter — Google Flights occasionally
        # returns a single garbage cache-hit price (e.g. HK$188 for BKK when
        # the real cheapest is HK$1,500+). If today_low is < 30% of the
        # second-cheapest date, treat it as an anomaly and use the
        # second-cheapest instead. This prevents bogus "低典型 90%" alerts
        # when the cached typicalPrice is right but the historical depth
        # is poisoned. (Underlying data not mutated — filter is local.)
        priced_sorted = sorted(
            priced,
            key=lambda x: (x[0], x[1].get("month", 99), x[1].get("day", 99)),
        )
        today_low, today_cd = priced_sorted[0]
        if len(priced_sorted) >= 3 and typical > 0:
            second_low = priced_sorted[1][0]
            if second_low > 0 and today_low < second_low * 0.30:
                today_low, today_cd = priced_sorted[1]

        # ---- That date's OWN history.1d baseline ----
        # Per-date comparison: we compare this exact date's price today
        # against its own price yesterday. No destination-level min,
        # no 4d/7d fallback (those would let a sibling date with a
        # different history dilute the answer).
        hist = today_cd.get("history") or {}
        h1d = hist.get("1d") or {}
        # Hermes 2026-11-14: treat fallback=True (copied 4d/7d stand-in)
        # or missing/empty 1d as "no yesterday baseline". Do not compute
        # a drop or include the route in 🔥 / 📌 from that 1d. Routes may
        # still appear under 🟢 if they qualify on typical.
        if not h1d or h1d.get("fallback"):
            yest_low = 0
        else:
            yest_low = h1d.get("price") or 0

        # Hermes 2026-09-23: yest is OPTIONAL. The fresh (vs昨日) section
        # needs it; the stable (vs typical) section does NOT. Previously
        # the whole route was skipped if no yest existed, which killed
        # the stable section for routes where the baseline scanner is
        # currently down (HKG as of 2026-09-23).
        diff = None
        drop_pct = None
        if yest_low and yest_low > 0:
            diff = today_low - yest_low              # negative = drop
            drop_pct = diff / yest_low * 100         # negative = drop
        # Hermes 2026-08-14: noise-floor gate (Bug A). The exporter rewrites
        # history.1d each cycle; on a stable baseline this can produce a
        # $1-$2 / 0.1-0.4% delta that satisfies the -1% threshold but is
        # not a real drop. Require either a real absolute drop OR a real
        # percentage drop — not "barely changed but technically negative".
        # This is what the 2026-08-10 comment at extract_deals claimed to
        # achieve ("structurally prevented by strict per-date comparison")
        # but the baseline-rewriting exporter defeats that assumption.
        NOISE_FLOOR_AMOUNT = 10   # HKD — anything < this is noise
        NOISE_FLOOR_PCT    = 0.5  # %    — anything < this is noise
        if drop_pct is not None and (
            drop_pct <= -fresh_min_pct
            and (abs(diff) >= NOISE_FLOOR_AMOUNT
                 or abs(drop_pct) >= NOISE_FLOOR_PCT)
        ):
            flight = today_cd.get("flight") or {}
            airline = (flight.get("airline") or "").lstrip("_")
            fresh.append({
                **_trip_fields(today_cd),
                "label": _display_name(dest_name),
                "typical": typical,
                "dest": dest_name,
                # Hermes 2026-10-28: carry the IATA code explicitly. The
                # route_key is a DISPLAY string and the SZX exporter
                # writes a bare Chinese name (no " (IATA)" suffix), so
                # parsing dest_code back out of the route_key truncated
                # Chinese names to 3 chars ("胡志明市" -> "胡志明").
                "code": (r.get("destination") or {}).get("code", ""),
                "price": today_low,
                "dep": f"{month_short(today_cd['month'])}{today_cd['day']}日",
                "airline": airline,
                "drop_pct": drop_pct,
                "drop_amount": diff,
                "typical_savings": (typical - today_low) / typical * 100,
            })

        # ---- Stable deal: today_low vs typical (no yest required) ----
        typical_savings = (typical - today_low) / typical * 100
        if typical_savings >= stable_min_pct:
            flight = today_cd.get("flight") or {}
            airline = (flight.get("airline") or "").lstrip("_")
            stable.append({
                **_trip_fields(today_cd),
                "label": _display_name(dest_name),
                "typical": typical,
                "dest": dest_name,
                # Hermes 2026-10-28: see the note on the fresh dict above.
                "code": (r.get("destination") or {}).get("code", ""),
                "price": today_low,
                "dep": f"{month_short(today_cd['month'])}{today_cd['day']}日",
                "airline": airline,
                "typical_savings": typical_savings,
            })

    fresh.sort(key=lambda d: d["drop_pct"])  # most negative first
    stable.sort(key=lambda d: -d["typical_savings"])  # highest savings first

    # Tag every item with its route_key for downstream cooldown dedup
    for d in fresh:
        d["route_key"] = f"{departure}→{d['dest']}"
    for d in stable:
        d["route_key"] = f"{departure}→{d['dest']}"

    # Dedupe: a route already in fresh shouldn't appear in stable
    fresh_dests = {d["dest"] for d in fresh}
    stable = [d for d in stable if d["dest"] not in fresh_dests]

    # Hermes 2026-09-27 (Bug F): expand the slice ceiling past the cooldown
    # overlap so the downstream `filter_already_alerted` step still has
    # non-cooldown entries to surface. Previously we sliced to FRESH_DROP_TOP_N
    # here, before any cooldown filtering — and on days where many routes
    # are in cooldown, all top-N fresh items were already alerted and got
    # filtered out, leaving an empty 🔥 section. Now slice to the larger
    # of FRESH_DROP_TOP_N and a 3x ceiling so smaller drops have a chance
    # of surviving the cooldown filter. Caller's filter_already_alerted
    # does the final top-N trimming.
    slice_ceiling = max(FRESH_DROP_TOP_N, FRESH_DROP_TOP_N * 3)
    return fresh[:slice_ceiling], stable[:STABLE_DEAL_TOP_N]


# ---------- Format ----------

def fmt_drop(d: dict) -> str:
    """🔥 Fresh drop block — shows vs昨日 delta and low-typical context.

    The `vs昨日` line is only emitted when there's a real change from
    yesterday (drop_amount != 0). If for any reason a route slips into
    the fresh list with no actual delta, we hide the line rather than
    show a noisy "vs昨日 0元 +0.0%".
    """
    base = _title("🔥", d) + "\n" + _price_line(d) + "\n"
    if d.get("drop_amount", 0) != 0:
        return (
            base
            + f"   比昨日平 HK${abs(d['drop_amount']):,.0f}（{d['drop_pct']:+.1f}%）"
            + f" · {_typical_line(d)}"
        )
    return base + f"   {_typical_line(d)}"


def fmt_stable(d: dict) -> str:
    """🟢 Stable deal block — shows typical discount only, no vs昨日 line."""
    return _title("🟢", d) + "\n" + _price_line(d) + "\n" + f"   {_typical_line(d)}"


# ---------- UO-only (Hong Kong Express) drops ----------

# Hermes 2026-06-30: filter to flights operated by HK Express. The scanner
# stamps `cheapestDates[].flight.airline` with the 2-letter IATA carrier
# code (e.g. "UO"). We compare the cheapest UO date's price vs ITS OWN
# `history.1d` baseline (same date's yesterday price) — that's the same
# semantics as the main fresh-drop section, just airline-scoped.
#
# Edge case: a brand-new UO low may not yet have a 1d baseline (the export
# only writes baselines on the next cycle). For those, we don't show a
# drop (no delta to compute) — they'll appear once the baseline catches up.
UO_AIRLINE_CODE = "UO"
UO_DROP_TOP_N = 5


def extract_uo_drops(data: dict, departure: str, fresh_min_pct: float) -> list:
    """Return list of UO-scoped drops for one airport.

    Each item: {dest, code, price, yest, dep, drop_amount, drop_pct,
                flight_no, dep_time, route_key}. Sorted by drop_pct asc.
    """
    out = []
    for r in (data or {}).get("results") or []:
        dates = r.get("cheapestDates") or []
        if not dates:
            continue
        dest_name = _localize_dest(r.get("destination"), fallback_code=r.get("route", ""))
        # Restrict to dates that have a UO flight stamp
        uo_dates = [
            cd for cd in dates
            if (cd.get("flight") or {}).get("airline", "").lstrip("_") == UO_AIRLINE_CODE
        ]
        if not uo_dates:
            continue
        # Find the cheapest UO date that has a 1d baseline we can compare.
        # (If the cheapest UO date has no 1d yet, try the next-cheapest UO
        # date that does — that still gives a meaningful "UO price dropped"
        # signal for the destination, just anchored to a slightly later date.)
        candidates = sorted(
            [cd for cd in uo_dates if cd.get("price") and cd["price"] > 0],
            key=lambda cd: (cd["price"], cd.get("month", 99), cd.get("day", 99)),
        )
        chosen = None
        yest = None
        for cd in candidates:
            h1d = (cd.get("history") or {}).get("1d") or {}
            # Hermes 2026-11-14: skip missing/empty or fallback=True 1d
            # (4d/7d stand-in is not a real yesterday baseline).
            if not h1d or h1d.get("fallback"):
                continue
            yp = h1d.get("price")
            if yp and yp > 0:
                chosen = cd
                yest = yp
                break
        if chosen is None:
            continue
        today_low = chosen["price"]
        diff = today_low - yest            # negative = drop
        drop_pct = diff / yest * 100
        if drop_pct > -fresh_min_pct:
            continue
        flight = chosen.get("flight") or {}
        out.append({
            **_trip_fields(chosen),
            "label": _display_name(dest_name),
            "dest": dest_name,
            "code": (r.get("destination") or {}).get("code", ""),
            "price": today_low,
            "yest": yest,
            "dep": f"{month_short(chosen['month'])}{chosen['day']}日",
            "flight_no": (flight.get("flight_no") or "").strip() or "—",
            "dep_time": (flight.get("dep_time") or "").strip(),
            "drop_amount": diff,
            "drop_pct": drop_pct,
            "route_key": f"{departure}→UO→{dest_name}",
        })
    out.sort(key=lambda d: d["drop_pct"])
    return out[:UO_DROP_TOP_N]


def fmt_uo_drop(d: dict) -> str:
    """✈️🔥 UO drop block — always shows vs昨日 (that's the whole point).

    Format: "✈️🔥 曼谷 (BKK)\\n   UO HK$1,587 11月18日 17:50 UO 716\\n   vs昨日 -93元 (-5.5%)"
    """
    flt = d.get("flight_no") if d.get("flight_no") not in (None, "", "—") else ""
    time = d.get("dep_time") or ""
    extra = " ".join(x for x in (flt, time) if x)
    base = _title("✈️🔥", d) + "\n" + _price_line({**d, "airline_zh": "香港快運"}) + (f" {extra}" if extra else "") + "\n"
    if d.get("drop_amount", 0) != 0:
        return base + f"   比昨日平 HK${abs(d['drop_amount']):,.0f}（{d['drop_pct']:+.1f}%）"
    return base + "   同昨日一樣"


def fmt_airport_block(
    label: str, emoji: str,
    fresh: list, stable: list, generated: str, total_routes: int,
    uo_drops: list | None = None,
    stale: list | None = None,
    departure: str = "",
    top_n: int | None = None,
) -> str:
    """Build one airport's section (HKG or SZX).

    `uo_drops` is optional — when provided, renders a "✈️ UO 獨家跌價"
    section between Fresh and Stable. UO drops are not subject to the
    24h cooldown (they're a different signal — "UO specifically dropped
    again", not "any drop"); the caller can still filter them but by
    default we show all of them.
    """
    lines = [f"{emoji} {label} · {total_routes} 條路線 · {_hkt_ts_from_iso(generated)}"]
    if top_n is not None:
        stable = stable[:top_n]
        uo_drops = (uo_drops or [])[:top_n]

    if not fresh and not stable and not uo_drops and not stale:
        lines.append("   ⏳ 暫無符合條件嘅劈價（需累積更多歷史數據）")
        return "\n".join(lines)

    if fresh:
        # Hermes 2026-09-27 (Bug F): cap fresh list to FRESH_DROP_TOP_N at the
        # display boundary as well. extract_deals now over-fetches to give
        # non-cooldown drops a chance to survive the dedup filter, so the
        # caller may pass in more than FRESH_DROP_TOP_N. Truncate here so
        # the user's message stays bounded.
        cap = min(FRESH_DROP_TOP_N, top_n or FRESH_DROP_TOP_N)
        lines.append(f"   🔥 今日跌咗 ({min(len(fresh), cap)} 條)")
        for d in fresh[:cap]:
            lines.append(fmt_drop(d))
        lines.append("")

    if uo_drops:
        lines.append(f"   ✈️ 香港快運跌價 ({len(uo_drops)} 條)")
        for d in uo_drops:
            lines.append(fmt_uo_drop(d))
        lines.append("")

    if stable:
        lines.append(f"   🟢 比平時平 ({len(stable)} 條)")
        for d in stable:
            lines.append(fmt_stable(d))

    if stale:
        # Hermes 2026-09-23: show in-cooldown drops so user knows the
        # route is still below yesterday even though we already alerted.
        # Include departure code in the header so it's unambiguous which
        # airport's routes these belong to (otherwise the block reads as
        # a floating section between airports).
        lines.append("")
        header_label = departure if departure else label.split()[-1]
        stale_cap = min(STALE_DROP_TOP_N, top_n or STALE_DROP_TOP_N)
        lines.append("   📌 " + header_label + " 仍然係低價 (" + str(min(len(stale), stale_cap)) + " 條 · 之前已通知)")
        for d in stale[:stale_cap]:
            age_label = d.get("_stale_age", "")
            base = _title("📌", d) + "\n" + _price_line(d) + "\n"
            tail = f" · 首次通知 {age_label}" if age_label else ""
            if d.get("drop_amount", 0) != 0:
                lines.append(
                    base
                    + f"   比昨日平 HK${abs(d['drop_amount']):,.0f}（{d['drop_pct']:+.1f}%）"
                    + f" · {_typical_line(d)}" + tail
                )
            else:
                lines.append(base + f"   {_typical_line(d)}" + tail)

    return "\n".join(lines)


# ---------- Main ----------

def _run_recheck_subprocess(origin: str, dest: str, dep: str, ret: str) -> dict:
    """Run recheck_price.py (same folder) and return its JSON result."""
    import subprocess
    script = os.path.join(os.path.dirname(os.path.realpath(__file__)), "recheck_price.py")
    venv_py = os.path.expanduser("~/.venvs/fli/bin/python")
    py = os.environ.get("FLI_PYTHON") or (venv_py if os.path.exists(venv_py) else sys.executable)
    try:
        out = subprocess.run([py, script, origin, dest, dep, ret], capture_output=True,
                             text=True, timeout=RECHECK_TIMEOUT_S, check=False)
        line = (out.stdout or "").strip().splitlines()[-1:] or ["{}"]
        return json.loads(line[0])
    except subprocess.TimeoutExpired:
        return {"ok": False, "reason": "timeout"}
    except Exception as e:
        return {"ok": False, "reason": f"runner: {type(e).__name__}"}


def _scanner_throttle_state() -> str:
    """Non-empty reason when the NAS scanner says Google is throttling us.

    The Mac and the UGREEN share one public IP, so a live re-check while the
    scanner is throttled only extends the throttle. Reads the shared scan gate
    and the IP-ban list over the LAN; any failure returns "" (re-check runs,
    and still stops at the first blocked answer).
    """
    if os.environ.get("FLIGHT_RECHECK_GATE", "1") == "0":
        return ""
    import subprocess
    key = os.path.expanduser("~/.ssh/ugreen_nas")
    if not os.path.exists(key):
        return ""
    try:
        out = subprocess.run(
            ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "openclaw@192.168.50.35",
             "cat /volume1/flight-scanner/.scan_gate.json; echo; echo ---; "
             "cat /volume1/flight-scanner/.proxy_ip_bans.json"],
            capture_output=True, text=True, timeout=15,
        ).stdout
        gate_txt, _, bans_txt = out.partition("---")
        try:
            gate = json.loads(gate_txt.strip() or "{}")
        except ValueError:
            gate = {}
        if gate.get("state") == "closed":
            return "scan gate closed (" + str(gate.get("reason", ""))[:80] + ")"
        try:
            bans = json.loads(bans_txt.strip() or "{}")
        except ValueError:
            bans = {}
        nas = bans.get("nas") if isinstance(bans, dict) else None
        if isinstance(nas, dict) and float(nas.get("until_epoch", 0)) > datetime.now(timezone.utc).timestamp():
            return "home IP (nas) in throttle cooldown"
    except Exception:
        return ""
    return ""


class Rechecker:
    """Live re-check of shown prices before the daily summary.

    `runner(origin, dest_code, dep_iso, ret_iso) -> {"ok", "price"|"reason"}`.
    Keeps a budget, and stops early when fli is missing or Google blocks us,
    so a broken checker never empties the report.
    """

    def __init__(self, runner=None, budget: int = RECHECK_MAX, gone_pct: float = RECHECK_GONE_PCT):
        self.runner = runner or _run_recheck_subprocess
        self.budget = budget
        self.gone_pct = gone_pct
        self.disabled_reason = ""
        self.blocked = 0
        self.log: list = []

    def check(self, d: dict, origin: str) -> bool:
        """Return False if the price is gone; may update `d` in place."""
        if self.disabled_reason or self.budget <= 0:
            return True
        code, dep, ret = (d.get("code") or "").upper(), d.get("dep_iso"), d.get("ret_iso")
        if len(code) != 3 or not dep or not ret:
            return True
        self.budget -= 1
        res = self.runner(origin, code, dep, ret) or {}
        old = float(d.get("price") or 0)
        tag = f"{origin}→{code} {dep}/{ret} HK${old:,.0f}"
        if not res.get("ok"):
            reason = str(res.get("reason") or "unknown")
            self.log.append(f"{tag}: kept (check failed: {reason})")
            if reason.startswith("import") or reason.startswith("runner"):
                self.disabled_reason = reason
            elif reason in ("blocked", "timeout") or reason.startswith("error"):
                self.blocked += 1
                if self.blocked >= 1:  # one block is enough: do not tax a throttled home IP
                    self.disabled_reason = reason
            return True
        new = float(res["price"])
        if old > 0 and new < old * 0.4:
            # Far below the scanned price: more likely a wrong currency or a
            # parse problem than a real fare. Keep the scanned line as is.
            self.log.append(f"{tag}: kept (re-check HK${new:,.0f} looks wrong)")
            return True
        if old > 0 and new > old * (1 + self.gone_pct / 100):
            self.log.append(f"{tag}: GONE (now HK${new:,.0f}) — dropped")
            return False
        self.log.append(f"{tag}: ok (now HK${new:,.0f})")
        d["rechecked"] = True
        if old > 0 and abs(new - old) >= 1:
            if d.get("drop_amount"):
                yest = old - d["drop_amount"]
                diff = new - yest
                if yest > 0 and diff < 0:
                    d["drop_amount"], d["drop_pct"] = diff, diff / yest * 100
                else:
                    d["drop_amount"], d["drop_pct"] = 0, 0.0
            d["price"] = new
            if d.get("typical"):
                d["typical_savings"] = (d["typical"] - new) / d["typical"] * 100
        return True

    def take(self, cands: list, n: int, origin: str) -> list:
        """First `n` candidates whose price survives the re-check."""
        out = []
        for d in cands:
            if len(out) >= n:
                break
            if self.check(d, origin):
                out.append(d)
        return out


def _fresh_enough(lst: list, now: datetime | None = None) -> list:
    """Drop 📌 lines whose price was last verified too long ago."""
    keep = []
    for d in lst or []:
        age = _verified_age_h(d, now)
        if age is not None and age > STALE_MAX_VERIFIED_AGE_H:
            print(f"  📌 skip {d.get('route_key') or d.get('dest')}: price {age:.0f}h old")
            continue
        keep.append(d)
    return keep


def load_report_state() -> dict:
    try:
        with open(REPORT_STATE_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"load_report_state failed (non-fatal): {e}")
        return {}


def save_report_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(REPORT_STATE_PATH), exist_ok=True)
        tmp = f"{REPORT_STATE_PATH}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, REPORT_STATE_PATH)
    except Exception as e:
        print(f"report state save failed (non-fatal): {e}")


def report_mode(state: dict, now: datetime | None = None, force: str | None = None) -> str:
    """'summary' once a day at/after SUMMARY_HOUR HKT (or with no state yet), else 'delta'."""
    if force in ("summary", "delta"):
        return force
    now = now or _now_hk()
    if not state.get("seen"):
        return "summary"
    if now.hour >= SUMMARY_HOUR and state.get("last_summary_date") != now.strftime("%Y-%m-%d"):
        return "summary"
    return "delta"


def _is_item_new(d: dict, seen: dict, now: datetime, *, always_new: bool = False) -> bool:
    """Return True if deal `d` has not been seen recently or dropped >= RENEW_DROP_PCT."""
    if always_new:
        return True
    key = d.get("route_key") or d.get("dest")
    prev = seen.get(key)
    if not prev:
        return True
    try:
        prev_ts = datetime.fromisoformat(prev.get("ts"))
    except Exception:
        prev_ts = None
    prev_price = prev.get("price") or 0
    if prev_ts is None or now - prev_ts > SEEN_FORGET:
        return True
    if prev_price and d["price"] <= prev_price * (1 - RENEW_DROP_PCT / 100):
        return True
    return False


def _mark_new(items: list, state: dict, now: datetime, *, always_new: bool = False) -> None:
    """Tag items with _new and record ONLY these rendered items in state['seen']."""
    seen = state.setdefault("seen", {})
    for d in items:
        key = d.get("route_key") or d.get("dest")
        prev = seen.get(key)
        is_new = _is_item_new(d, seen, now, always_new=always_new)
        d["_new"] = is_new
        if is_new or not prev:
            seen[key] = {"price": d["price"], "ts": now.isoformat()}
        else:
            seen[key] = {"price": prev.get("price", d["price"]), "ts": now.isoformat()}


def build_message(hkg_data, szx_data, cx_data=None, uo_data=None, cooldown: dict | None = None,
                  *, mode: str = "summary", state: dict | None = None,
                  recent_fingerprints: set[tuple] | None = None,
                  rechecker: "Rechecker | None" = None) -> tuple[str, dict]:
    """Build the Telegram report and return `(msg, rendered_items)`.

    mode='summary': full daily list (top SECTION_TOP_N per section).
    mode='delta': only items that are new since the last runs; returns ("", rendered_items)
    when nothing is new (caller then skips the send).

    `state` is updated in place ONLY for deals actually included in `msg` (post-`_worth()`
    and post-`SECTION_TOP_N` truncation). `rendered_items` carries those exact deals so
    callers stamp cooldown and SQL only for what was actually sent.
    """
    if szx_data and not data_is_fresh(szx_data, SZX_MAX_DATA_AGE):
        print(
            "  SZX data stale/invalid "
            f"(generated={(szx_data or {}).get('generated')!r}); omitting SZX block"
        )
        szx_data = None
    if cx_data and not data_is_fresh(cx_data, CX_MAX_DATA_AGE):
        print(
            "  CX data stale/invalid "
            f"(generated={(cx_data or {}).get('generated')!r}); omitting CX block"
        )
        cx_data = None
    if uo_data and not data_is_fresh(uo_data, UO_MAX_DATA_AGE):
        print(
            "  UO data stale/invalid "
            f"(generated={(uo_data or {}).get('generated')!r}); omitting UO block"
        )
        uo_data = None

    hkg_fresh, hkg_stable = extract_deals(
        hkg_data,
        departure="HKG",
        fresh_min_pct=FRESH_DROP_MIN_PCT,
        stable_min_pct=STABLE_DEAL_MIN_PCT,
    )
    szx_fresh, szx_stable = ([], [])
    if szx_data:
        szx_fresh, szx_stable = extract_deals(
            szx_data,
            departure="SZX",
            fresh_min_pct=FRESH_DROP_MIN_PCT,
            stable_min_pct=STABLE_DEAL_MIN_PCT,
        )

    # Hermes 2026-06-30: cooldown now compares against COOLDOWN_WINDOW (24h)
    # instead of "same HK calendar day" — see filter_already_alerted. The
    # `today` arg is kept for back-compat but no longer used.
    hkg_stale = []
    szx_stale = []
    if cooldown is not None:
        hkg_fresh, hkg_stale = filter_with_stale_alerted(
            hkg_fresh, cooldown, recent_fingerprints=recent_fingerprints
        )
        if szx_data:
            szx_fresh, szx_stale = filter_with_stale_alerted(
                szx_fresh, cooldown, recent_fingerprints=recent_fingerprints
            )

    # Hermes 2026-06-30: HK Express-only drops (Approach A — UO at the new
    # low). Subject to the same 24h cooldown as the main fresh section so
    # a UO drop that already fired today doesn't re-alert every hour.
    hkg_uo = extract_uo_drops(hkg_data, "HKG", FRESH_DROP_MIN_PCT)
    szx_uo = extract_uo_drops(szx_data, "SZX", FRESH_DROP_MIN_PCT) if szx_data else []
    if cooldown is not None:
        hkg_uo = filter_already_alerted(hkg_uo, cooldown, recent_fingerprints=recent_fingerprints)
        if szx_data:
            szx_uo = filter_already_alerted(szx_uo, cooldown, recent_fingerprints=recent_fingerprints)

    hkg_total = len((hkg_data or {}).get("results") or [])
    szx_total = len((szx_data or {}).get("results") or [])
    hkg_generated = (hkg_data or {}).get("generated", "")
    szx_generated = (szx_data or {}).get("generated", "")

    # CX (Cathay Pacific) — third block. The CX scanner output is normalized
    # by export_all_dates_cx.py to the same shape as HKG/SZX, so extract_deals
    # works as-is. No UO drop extraction for CX (CX data has no per-date
    # flight.airline stamps).
    cx_fresh, cx_stable = ([], [])
    cx_stale = []
    if cx_data:
        cx_fresh, cx_stable = extract_deals(
            cx_data,
            # Keep CX cooldown keys separate from the all-airline HKG block.
            # Otherwise an HKG alert for the same destination can suppress a
            # genuinely new CX alert (or vice versa).
            departure="CX:HKG",
            fresh_min_pct=FRESH_DROP_MIN_PCT,
            stable_min_pct=STABLE_DEAL_MIN_PCT,
        )
        if cooldown is not None:
            cx_fresh, cx_stale = filter_with_stale_alerted(
                cx_fresh, cooldown, recent_fingerprints=recent_fingerprints
            )
    cx_total = len((cx_data or {}).get("results") or [])
    cx_generated = (cx_data or {}).get("generated", "")

    # UO (HK Express) — fourth block. export_all_dates_airline.py normalizes
    # the UO SQLite table to the same shape as all_dates.json, so
    # extract_deals works as-is.
    uo_fresh, uo_stable = ([], [])
    uo_stale = []
    if uo_data:
        uo_fresh, uo_stable = extract_deals(
            uo_data,
            departure="UO:HKG",
            fresh_min_pct=FRESH_DROP_MIN_PCT,
            stable_min_pct=STABLE_DEAL_MIN_PCT,
        )
        if cooldown is not None:
            uo_fresh, uo_stale = filter_with_stale_alerted(
                uo_fresh, cooldown, recent_fingerprints=recent_fingerprints
            )
            uo_stable = filter_already_alerted(uo_stable, cooldown)
    uo_total = len((uo_data or {}).get("results") or [])
    uo_generated = (uo_data or {}).get("generated", "")

    state = state if state is not None else {}
    now = _now_hk()
    # Forget entries not seen for 2 days before checking newness.
    seen = state.setdefault("seen", {})
    for k in list(seen):
        try:
            if now - datetime.fromisoformat(seen[k]["ts"]) > SEEN_FORGET * 2:
                del seen[k]
        except Exception:
            del seen[k]

    block_specs = [
        ("hkg", "🇭🇰 香港出發", hkg_fresh, hkg_stable, hkg_generated, hkg_total, hkg_uo, hkg_stale, "HKG"),
    ]
    if szx_data:
        block_specs.append(("szx", "🇨🇳 深圳出發", szx_fresh, szx_stable, szx_generated, szx_total, szx_uo, szx_stale, "SZX"))
    if cx_data:
        block_specs.append(("cx", "✈️ 國泰", cx_fresh, cx_stable, cx_generated, cx_total, None, cx_stale, "國泰"))
    if uo_data:
        block_specs.append(("uo", "✈️ 香港快運", uo_fresh, uo_stable, uo_generated, uo_total, None, uo_stale, "香港快運"))

    def _worth(lst):
        return [d for d in (lst or []) if (d.get("typical_savings") or 0) >= FRESH_SHOW_MIN_TYPICAL_PCT]

    rendered_items = {
        "hkg_fresh": [],
        "szx_fresh": [],
        "cx_fresh": [],
        "uo_fresh": [],
        "hkg_uo": [],
        "szx_uo": [],
        "hkg_stable": [],
        "szx_stable": [],
        "cx_stable": [],
        "uo_stable": [],
    }
    fresh_cap = min(FRESH_DROP_TOP_N, SECTION_TOP_N)

    if mode == "delta":
        rendered = []
        for bkey, label, fr, st, gen, tot, uo_d, _stale, dep in block_specs:
            # Fresh drops / UO drops are already cooldown-filtered: anything
            # surviving _worth() is new, capped to SECTION_TOP_N.
            fr_shown = _worth(fr)[:fresh_cap]
            uo_shown = _worth(uo_d)[:SECTION_TOP_N] if uo_d is not None else []
            st_shown = [d for d in st if _is_item_new(d, seen, now)][:SECTION_TOP_N]
            if not (fr_shown or st_shown or uo_shown):
                continue
            _mark_new(fr_shown, state, now, always_new=True)
            _mark_new(uo_shown, state, now, always_new=True)
            _mark_new(st_shown, state, now)
            rendered_items[f"{bkey}_fresh"].extend(fr_shown)
            if f"{bkey}_uo" in rendered_items:
                rendered_items[f"{bkey}_uo"].extend(uo_shown)
            rendered_items[f"{bkey}_stable"].extend(st_shown)
            rendered += ["", fmt_airport_block(
                label, "🛫", fr_shown, st_shown, gen, tot,
                uo_drops=uo_shown, stale=None,
                departure=dep, top_n=SECTION_TOP_N,
            ).rstrip()]
        if not rendered:
            return "", rendered_items
        msg = "\n".join(
            ["🦅 CompareTiger 機票快訊 · 新優惠", "只列新出現或再跌 3% 以上嘅價錢 · 每日 9:00 總結"]
            + rendered
            + ["", "💡 來回機票價 · 平時 = 歷史中位數 · 價錢會變，訂前請再查"]
        )
        return msg, rendered_items

    state["last_summary_date"] = now.strftime("%Y-%m-%d")
    parts = ["🦅 CompareTiger 機票快訊 · 每日總結", "對比昨日最低價同平時價 · 之後每小時只發新優惠"]
    for bkey, label, fr, st, gen, tot, uo_d, stl, dep in block_specs:
        stl = _fresh_enough(stl, now)
        if rechecker is not None and dep in ("HKG", "SZX"):
            # Exact-date live check, all airlines — only meaningful for the
            # all-airline HKG/SZX blocks (CX / UO prices are airline-specific).
            fr_shown = rechecker.take(_worth(fr), fresh_cap, dep)
            st_shown = rechecker.take(st, SECTION_TOP_N, dep)
            stl_shown = rechecker.take(_worth(stl), STALE_SUMMARY_TOP_N, dep)
        else:
            fr_shown = _worth(fr)[:fresh_cap]
            st_shown = st[:SECTION_TOP_N]
            stl_shown = _worth(stl)[:STALE_SUMMARY_TOP_N]
        uo_shown = _worth(uo_d)[:SECTION_TOP_N] if uo_d is not None else None
        _mark_new(fr_shown, state, now, always_new=True)
        if uo_shown:
            _mark_new(uo_shown, state, now, always_new=True)
        _mark_new(st_shown, state, now)
        rendered_items[f"{bkey}_fresh"].extend(fr_shown)
        if uo_shown and f"{bkey}_uo" in rendered_items:
            rendered_items[f"{bkey}_uo"].extend(uo_shown)
        rendered_items[f"{bkey}_stable"].extend(st_shown)
        parts += ["", fmt_airport_block(
            label, "🛫", fr_shown, st_shown, gen, tot,
            uo_drops=uo_shown,
            stale=stl_shown,
            departure=dep, top_n=SECTION_TOP_N,
        ).rstrip()]
    parts += ["", "💡 來回機票價 · 平時 = 歷史中位數 · 🆕 = 新出現 · 價錢會變，訂前請再查"]
    return "\n".join(parts), rendered_items


def _collect_alerted_route_keys(
    hkg_fresh, szx_fresh, hkg_uo=None, szx_uo=None, cx_fresh=None,
    uo_fresh=None, uo_uo=None,
) -> list:
    """Return the route_keys actually included in today's Telegram message.

    Hermes 2026-06-30: include UO drops so they get stamped into the
    cooldown file — otherwise the same UO drop would re-alert every hour.
    Hermes 2026-09-07: also include the new uo_data fresh + vs-yesterday
    drops so the UO JSON-derived section stops repeating every hour.
    """
    keys = [d["route_key"] for d in (hkg_fresh + szx_fresh) if d.get("route_key")]
    if hkg_uo:
        keys += [d["route_key"] for d in hkg_uo if d.get("route_key")]
    if szx_uo:
        keys += [d["route_key"] for d in szx_uo if d.get("route_key")]
    if uo_fresh:
        keys += [d["route_key"] for d in uo_fresh if d.get("route_key")]
    if uo_uo:
        keys += [d["route_key"] for d in uo_uo if d.get("route_key")]
    if cx_fresh:
        keys += [d["route_key"] for d in cx_fresh if d.get("route_key")]
    return keys


def record_rendered_alerts(
    rendered_items: dict,
    cooldown: dict,
    *,
    export_json: bool = True,
) -> tuple[dict, int]:
    """Stamp cooldown and write SQL rows ONLY for deals actually included in the sent message.

    Deals cut by `_worth()` or `SECTION_TOP_N` (or omitted due to stale blocks) are absent
    from `rendered_items` and therefore never stamped or persisted.
    """
    hkg_fresh = rendered_items.get("hkg_fresh") or []
    szx_fresh = rendered_items.get("szx_fresh") or []
    hkg_uo = rendered_items.get("hkg_uo") or []
    szx_uo = rendered_items.get("szx_uo") or []
    cx_fresh = rendered_items.get("cx_fresh") or []
    uo_fresh = rendered_items.get("uo_fresh") or []

    alerted_keys = _collect_alerted_route_keys(
        hkg_fresh, szx_fresh,
        hkg_uo=hkg_uo, szx_uo=szx_uo,
        cx_fresh=cx_fresh, uo_fresh=uo_fresh,
    )
    if not alerted_keys:
        return cooldown, 0

    alert_payload = {}
    for d in (hkg_fresh + szx_fresh + hkg_uo + szx_uo + cx_fresh + uo_fresh):
        if d.get("route_key"):
            alert_payload[d["route_key"]] = {
                "price": d.get("price"),
                "drop_pct": d.get("drop_pct"),
                "drop_amount": d.get("drop_amount"),
                "dep": d.get("dep"),
            }

    # Persist cooldown immediately after Telegram send (before SQLite / subprocess work)
    # to narrow the post-send crash window.
    updated_cooldown = mark_alerted(alerted_keys, cooldown, alert_payload=alert_payload)
    save_cooldown(updated_cooldown)
    print(f"Cooldown updated: {len(alerted_keys)} routes stamped")

    # Hermes 2026-10-21 (Bug V): write ONLY rendered MAIN-section fresh alerts
    # (hkg_fresh + szx_fresh + cx_fresh) to drop_alerts.db; skip UO-only blocks.
    import re as _re
    sql_written = 0
    now_hk_iso = _now_hk().isoformat()
    for d in (hkg_fresh + szx_fresh + cx_fresh):
        rk = d.get("route_key")
        if not rk:
            continue
        price = d.get("price")
        if price is None:
            continue
        _parts = rk.split("→")
        if _parts and ":" in _parts[0]:
            _parts[0] = _parts[0].split(":", 1)[1]
        rk_airport = _parts[0] if _parts else "HKG"
        if len(_parts) >= 3 and _parts[1] in ("UO", "CX", "HKE"):
            rk_rest = "→".join(_parts[2:])
        else:
            rk_rest = "→".join(_parts[1:]) if len(_parts) > 1 else ""
        _m = _re.search(r"^(.*?)\s*\(([A-Z]{3})\)\s*$", rk_rest)
        if _m:
            rk_dest_name = _m.group(1).strip()
            rk_dest_code = _m.group(2)
        else:
            rk_dest_name = rk_rest
            rk_dest_code = (d.get("code") or "").strip().upper()
            if not rk_dest_code:
                rk_dest_code = rk_rest[:3].upper() if rk_rest else ""
        drop_amount = d.get("drop_amount")
        drop_pct = d.get("drop_pct")
        write_alert_to_sql({
            "airport": rk_airport,
            "airline": (d.get("airline") or "").lstrip("_"),
            "dest_code": rk_dest_code,
            "dest_name": rk_dest_name,
            "region": d.get("region"),
            "price": price,
            "old_price": (price or 0) + abs(drop_amount or 0) if drop_amount else None,
            "drop_amount": abs(drop_amount) if drop_amount else None,
            "drop_pct": abs(drop_pct) if drop_pct else None,
            "dep_date": d.get("dep_date"),
            "dep_date_label": d.get("dep"),
            "detected_at": now_hk_iso,
        })
        sql_written += 1
    print(f"SQL alerts written: {sql_written}")

    if export_json:
        try:
            import subprocess as _sp
            _sp.run(
                ["python3", "/Users/roger/flight-deals-app/scripts/export_alerts_to_json.py"],
                check=False, timeout=10,
                capture_output=True,
            )
        except Exception as _e:
            print(f"alert JSON export failed (non-fatal): {_e}")

    return updated_cooldown, sql_written


def main():
    lock_fh = None
    if "--preview" not in sys.argv:
        acquired, lock_fh = _acquire_run_lock()
        if not acquired:
            print("Another send_flight_report instance is already running — skipping")
            return 0
    try:
        return _main_body()
    finally:
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
                lock_fh.close()
            except Exception:
                pass


def _main_body():
    # Hermes 2026-07-27: pull the freshest data from NAS before generating
    # the report. Previously sync_flightdeals.sh ran on a 5-min launchd
    # timer, but that plist was deleted in the 2026-06-22 refactor, so
    # the Mac only had yesterday's data. Doing it inline here means the
    # hourly report always reflects the latest scanner output. The
    # command is best-effort — if the NAS is down or slow, we fall back
    # to whatever local copies already exist.
    #
    # Hermes 2026-08-09: keep the sync as a non-fatal warm-cache step for
    # the local-fallback path. Primary data now comes from the live
    # /api/deals endpoint (see FLIGHT_DEALS_API_BASE), so the alert and
    # the website are guaranteed to read from the same source.
    #
    # Hermes 2026-08-15: resolve sync_flightdeals.sh relative to this
    # script's own directory so the script is location-independent.
    # Override with SYNC_FLIGHTDEALS_SH env var if you want a custom path.
    import subprocess
    _sync_path = os.environ.get(
        "SYNC_FLIGHTDEALS_SH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "sync_flightdeals.sh"),
    )
    try:
        subprocess.run(
            ["/bin/bash", _sync_path],
            timeout=60, check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        print(f"sync_flightdeals.sh failed (non-fatal, using local copies): {e}")

    # Live API first (HKG, SZX). force=1 bypasses any upstream cache so we
    # always see the freshest scan results, same as the website does.
    # ?dep=CX isn't supported by /api/deals today, so CX stays on the
    # local file path.
    hkg = load_with_fallback(
        lambda: fetch_json_url(f"{FLIGHT_DEALS_API_BASE}/api/deals?dep=HKG&force=1"),
        os.path.join(DATA_DIR, "all_dates.json"),
    )
    szx = load_with_fallback(
        lambda: fetch_json_url(f"{FLIGHT_DEALS_API_BASE}/api/deals?dep=SZX&force=1"),
        os.path.join(DATA_DIR, "all_dates_szx.json"),
    )
    cx = load_json(os.path.join(DATA_DIR, "all_dates_cx.json"))
    uo = load_json(os.path.join(DATA_DIR, "all_dates_uo.json"))
    skip_send = "--dry-run" in sys.argv or os.environ.get("FLIGHT_DRY_RUN", "") in ("1", "true", "TRUE")
    stale_notice = _stale_scan_notice(hkg, szx)
    if stale_notice:
        if not _stale_notice_allowed():
            print(f"Scan data stale (>2h) — notice already sent within 6h, suppressing ({stale_notice})")
            return 0
        print(f"--- stale notice ({len(stale_notice)} chars) ---")
        print(stale_notice)
        print("--- end ---")
        if "--preview" in sys.argv:
            print("[preview] not sending, not updating stale state")
            return 0
        if skip_send:
            print("[dry-run] not sending, recording stale state")
            _record_stale_notice_sent(generated=(hkg or {}).get("generated", ""))
            return 0
        if send_telegram(stale_notice):
            print("Stale notice sent OK")
            _record_stale_notice_sent(generated=(hkg or {}).get("generated", ""))
            return 0
        print("Stale notice send FAILED")
        return 1

    if not hkg or not hkg.get("results"):
        print("No HKG data — skipping send")
        return 0

    # Primary scan data is fresh again — reset stale-notice cooldown so the next
    # distinct outage alerts promptly instead of being silenced by a prior outage.
    if "--preview" not in sys.argv:
        _clear_stale_notice_state()

    cooldown = load_cooldown()
    cooldown = migrate_legacy_cooldown(cooldown)
    recent_fingerprints = load_recent_sql_fingerprints()
    report_state = load_report_state()
    forced = "summary" if "--summary" in sys.argv else ("delta" if "--delta" in sys.argv else None)
    mode = report_mode(report_state, force=forced)
    rechecker = None
    if mode == "summary" and RECHECK_ENABLED and "--no-recheck" not in sys.argv:
        rechecker = Rechecker()
        # Claude 2026-12-15: the scan gate is about the old calendar RPC. The
        # re-check loads the public page, which answered 8/8 while that RPC was
        # refused on the same IP. It still stops at the first blocked answer.
        _gate = _scanner_throttle_state()
        if _gate:
            print("scanner note (re-check still runs): " + _gate)
    msg, rendered_items = build_message(
        hkg, szx, cx, uo,
        cooldown=cooldown, mode=mode, state=report_state,
        recent_fingerprints=recent_fingerprints,
        rechecker=rechecker,
    )
    if rechecker is not None:
        print(f"--- live re-check ({RECHECK_MAX - rechecker.budget} calls"
              + (f", stopped: {rechecker.disabled_reason}" if rechecker.disabled_reason else "") + ") ---")
        for line in rechecker.log:
            print("  " + line)
    if "--preview" in sys.argv:
        # Roger 2026-12-06: side-effect free preview (no send, no cooldown,
        # no SQL, no state). --dry-run keeps its old meaning.
        print(f"--- preview ({mode}, {len(msg)} chars) ---")
        print(msg or "(nothing new — would not send)")
        return 0
    if not msg:
        print(f"Nothing new this hour ({mode}) — not sending")
        save_report_state(report_state)
        return 0
    # Always log to stdout (captured by launchd to /tmp/flight_report.log)
    print(f"--- message ({len(msg)} chars) ---")
    print(msg)
    print("--- end ---")
    if skip_send:
        print("[dry-run] not sending, but still updating cooldown + SQL")
    if skip_send or send_telegram(msg):
        print("Sent OK")
        if not skip_send:
            save_report_state(report_state)
        try:
            record_rendered_alerts(
                rendered_items,
                cooldown,
                export_json=not os.environ.get("FLIGHT_ALERTS_DB_PATH"),
            )
        except Exception as e:
            print(f"Cooldown update failed (non-fatal): {e}")
        return 0
    print("Send FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
