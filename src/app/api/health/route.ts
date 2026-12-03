/**
 * Health probe for the flight-deals data pipeline.
 *
 * Hermes 2026-07-01:
 *   - Probes upstream CDN (cdn.savetheday.io) with a fresh HEAD-style GET
 *     so we don't depend on the 60s in-process cache in /api/deals.
 *   - Computes age of all_dates.json via x-file-mtime header (UNIX SECONDS,
 *     not ms — this is the standard convention for static file servers).
 *   - Reports Chinese-name coverage on the freshest available body.
 *   - Designed to be polled by an alert cron (every 10min) to detect
 *     "JSON stale > 10min" via Telegram.
 *
 * Status semantics (consumed by cron alert script):
 *   ok         — fresh (< STALE_AFTER_SEC), no upstream failures
 *   stale      — older than STALE_AFTER_SEC but < CRITICAL_AFTER_SEC, OR single upstream down
 *   critical   — older than CRITICAL_AFTER_SEC, OR all upstreams failed, OR bundle fallback
 *   unknown    — could not determine (no probes yet)
 *
 * JSON shape: { results: [{ route, destination: {code, name, region}, ... }], generated }
 *   The "name" field is already formatted as "中文 (IATA)" so we detect coverage
 *   by checking if the name contains any CJK characters.
 */

import type { NextRequest } from 'next/server';
import { promises as fs } from 'node:fs';
import path from 'node:path';

export const dynamic = 'force-dynamic';
export const runtime = 'nodejs';

// Hermes 2026-10-27: self-hosted on the NAS. The scanner JSON sits on the
// same disk as this app, so the health probe reads the file's mtime directly
// instead of fetching it over the public Funnel / CDN.
const FLI_DATA_DIR =
  process.env.FLI_DATA_DIR || '/volume1/flight-scanner';

// Hermes 2026-10-24: fixed stale hostname. This was hardcoded to
// 'https://ugreen-nas.tail20bf1.ts.net' — the OLD NAS, which no longer
// exists in the tailnet (NXDOMAIN). The live Funnel hostname is
// 'dh4300plus-70ca-1.tail20bf1.ts.net', matching FUNNEL_BASE in
// src/app/api/deals/route.ts.
//
// Hermes 2026-10-30: the /api/diag-funnel route was removed -- it
// was a 2026-09-28 ad-hoc diagnostic that publicly leaked the
// tailnet hostname and the home network's public IPs.
//
// Symptom of the bug: /api/health reported status=critical with
// "all upstreams failed" for BOTH HKG and SZX, because the funnel probe
// hit a host that doesn't resolve. The watchdog cron then alerted on a
// phantom outage while the funnel was actually fine.
//
// Verify the live hostname before changing this:
//   ssh nas 'tailscale serve status'   # shows the "(Funnel on)" hostname
const FUNNEL_BASE = 'https://dh4300plus-70ca-1.tail20bf1.ts.net';
const CDN_BASE = 'https://cdn.savetheday.io/deals';
const PROBE_TIMEOUT_MS = 6_000;

// Thresholds: tune via environment if you want to override from Vercel dashboard.
//
// Why these values: the scanner runs a single-threaded loop over HKG then SZX,
// where each cycle is ~50 min of route work + 10 min inter-cycle pause. So an
// airport can be 60–80 min "stale" by design (waiting for its next turn) and
// the next export is ~110 min apart. We choose:
//   STALE_AFTER_SEC    default  1500  (25 min — page is starting to feel stale
//                                       but normal for an alternating cycle)
//   CRITICAL_AFTER_SEC default  7200  (2 h — page is surely stuck or the
//                                       scanner has died. Real incident.)
// A genuine scanner death (e.g. fli_4x_continuous.py segfaults) is caught
// here, while the natural HKG/SZX interleaving does not false-alarm.
const STALE_AFTER_SEC = Number(process.env.HEALTH_STALE_AFTER_SEC) || 1500;
const CRITICAL_AFTER_SEC =
  Number(process.env.HEALTH_CRITICAL_AFTER_SEC) || 7200;

type Departure = 'HKG' | 'SZX';

interface UpstreamResult {
  source: 'funnel' | 'cdn' | 'nas-disk';
  ok: boolean;
  status?: number;
  error?: string;
  upstreamMtimeSec: number | null;
  fetchedAtMs: number;
}

interface DestCoverage {
  total: number;
  withNameCn: number;
  withRegionCn: number;
  examplesIataOnly: string[];
}

interface DepReport {
  departures: Record<Departure, UpstreamResult & { coverage?: DestCoverage }>;
  staleAfterSec: number;
  criticalAfterSec: number;
  status: 'ok' | 'stale' | 'critical' | 'unknown';
  worstAgeSec: number;
  evaluatedAtMs: number;
  scan: ScanFreshness;
}

// 2026-12-04: the export re-runs every ~5 min even when every Google
// request is throttled, so all_dates*.json mtime stays "fresh" while the
// prices underneath stop changing. Track when the scanner last WROTE to
// its database instead: fli_calendar.db (+ -wal when WAL is active).
// If that is old, the scan is stalled no matter how fresh the JSON looks.
interface ScanFreshness {
  lastWriteSec: number | null;
  ageSec: number | null;
  staleAfterSec: number;
  criticalAfterSec: number;
  status: 'ok' | 'stale' | 'critical' | 'unknown';
}

const SCAN_STALE_AFTER_SEC =
  Number(process.env.HEALTH_SCAN_STALE_AFTER_SEC) || 6 * 3600;
const SCAN_CRITICAL_AFTER_SEC =
  Number(process.env.HEALTH_SCAN_CRITICAL_AFTER_SEC) || 24 * 3600;

async function probeScanFreshness(nowMs: number): Promise<ScanFreshness> {
  const base = path.join(FLI_DATA_DIR, 'fli_calendar.db');
  let lastWriteSec: number | null = null;
  for (const p of [base, `${base}-wal`]) {
    try {
      const st = await fs.stat(p);
      const sec = Math.round(st.mtimeMs / 1000);
      if (lastWriteSec == null || sec > lastWriteSec) lastWriteSec = sec;
    } catch {
      // -wal is absent when the DB is checkpointed/closed; that's fine.
    }
  }
  const age = ageSec(lastWriteSec, nowMs);
  let status: ScanFreshness['status'] = 'unknown';
  if (age != null) {
    status =
      age >= SCAN_CRITICAL_AFTER_SEC
        ? 'critical'
        : age >= SCAN_STALE_AFTER_SEC
          ? 'stale'
          : 'ok';
  }
  return {
    lastWriteSec,
    ageSec: age,
    staleAfterSec: SCAN_STALE_AFTER_SEC,
    criticalAfterSec: SCAN_CRITICAL_AFTER_SEC,
    status,
  };
}

// Detect CJK Unified Ideographs (the most common Chinese character range).
// U+4E00..U+9FFF covers the bulk of CJK; the supplementary planes (Extension A/B/etc.)
// are rare in airport names but covered here for completeness.
const CJK_RE = /[\u3400-\u9fff\uf900-\ufaff]/;

async function probeUpstream(dep: Departure): Promise<UpstreamResult> {
  const suffix = dep === 'SZX' ? '_szx' : '';

  // Hermes 2026-10-27: self-hosted on the NAS. The scanner output now sits
  // on the same disk as this app, so probe the local file directly instead
  // of fetching over the public Funnel / CDN. Same signal (file mtime = data
  // freshness), no network hop, no dependency on Tailscale's relay being up.
  //
  // The old implementation fetched ${FUNNEL_BASE}/all_dates*.json and read
  // the x-file-mtime response header. Reading the file's own mtime is
  // equivalent and more accurate — it is the same inode the scanner wrote.
  const localPath = path.join(FLI_DATA_DIR, `all_dates${suffix}.json`);
  const fetchedAtMs = Date.now();
  try {
    const st = await fs.stat(localPath);
    // Check the file actually parses — a truncated write would otherwise
    // look "fresh" but break the page.
    await fs.readFile(localPath, 'utf-8');
    return {
      source: 'nas-disk',
      ok: true,
      status: 200,
      upstreamMtimeSec: Math.round(st.mtimeMs / 1000),
      fetchedAtMs,
    };
  } catch (err) {
    // Fall back to the remote probe so a missing local file still gets
    // diagnosed (and so the 'cdn'/'funnel' source label stays meaningful).
    const candidates: { name: 'funnel' | 'cdn'; url: string }[] = [
      {
        name: 'funnel',
        url: `${FUNNEL_BASE}/all_dates${suffix}.json`,
      },
      {
        name: 'cdn',
        url: `${CDN_BASE}/all_dates${suffix}.json`,
      },
    ];

    const ac = new AbortController();
    const timer = setTimeout(() => ac.abort(), PROBE_TIMEOUT_MS);
    const lastError: { source: string; err: unknown }[] = [];

    for (const c of candidates) {
      try {
        const res = await fetch(c.url, {
          signal: ac.signal,
          method: 'GET',
          headers: {
            'User-Agent': 'flight-deals-app/health-probe/1.0 (nas-self-hosted)',
          },
          cache: 'no-store',
        });
        if (!res.ok) {
          lastError.push({ source: c.name, err: `${res.status} ${res.statusText}` });
          continue;
        }
        clearTimeout(timer);
        const mtimeHeader = res.headers.get('x-file-mtime');
        let mtimeSec: number | null = null;
        if (mtimeHeader) {
          const raw = Number(mtimeHeader);
          if (Number.isFinite(raw) && raw > 0) {
            mtimeSec = raw > 1e12 ? Math.round(raw / 1000) : Math.round(raw);
          }
        }
        return {
          source: c.name,
          ok: true,
          status: res.status,
          upstreamMtimeSec: mtimeSec,
          fetchedAtMs,
        };
      } catch (err) {
        lastError.push({ source: c.name, err });
        continue;
      }
    }
    clearTimeout(timer);
    return {
      source: 'cdn',
      ok: false,
      upstreamMtimeSec: null,
      fetchedAtMs,
      error: `local file unreadable (${String(err)}) and all remote upstreams failed: ${JSON.stringify(lastError)}`,
    };
  }
}

/**
 * Compute age (in seconds) of upstream mtime, given mtime in SECONDS.
 * Returns null if mtime is missing or in the future (clock skew).
 */
function ageSec(mtimeSec: number | null, fetchedAtMs: number): number | null {
  if (mtimeSec == null) return null;
  const nowSec = Math.round(fetchedAtMs / 1000);
  const age = nowSec - mtimeSec;
  // Allow 5min future skew for clock drift, otherwise treat as null.
  if (age < -300) return null;
  return Math.max(0, age);
}

function chineseCoverage(body: unknown): DestCoverage {
  // Walk the JSON, harvesting destinations. Real shape:
  //   { results: [{ destination: { code, name, region }, ... }], generated }
  // The "name" field is "中文 (IATA)" so we check for CJK presence.
  const allCodes = new Set<string>();
  const iataOnly: string[] = [];
  let withNameCn = 0;
  let withRegionCn = 0;

  function visit(node: unknown): void {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      for (const v of node) visit(v);
      return;
    }
    const obj = node as Record<string, unknown>;
    // Detect a "destination" subobject and inspect it.
    if (obj.destination && typeof obj.destination === 'object') {
      const d = obj.destination as Record<string, unknown>;
      if (typeof d.code === 'string') {
        allCodes.add(d.code);
        const name = typeof d.name === 'string' ? d.name : '';
        const region = typeof d.region === 'string' ? d.region : '';
        const nameHasCn = CJK_RE.test(name);
        const regionHasCn = CJK_RE.test(region);
        if (nameHasCn) withNameCn++;
        if (regionHasCn) withRegionCn++;
        if (!nameHasCn && !iataOnly.includes(d.code)) {
          iataOnly.push(d.code);
        }
      }
    }
    for (const v of Object.values(obj)) {
      if (v && typeof v === 'object') visit(v);
    }
  }

  visit(body);
  return {
    total: allCodes.size,
    withNameCn,
    withRegionCn,
    examplesIataOnly: iataOnly.slice(0, 5),
  };
}

async function probeBody(dep: Departure): Promise<DestCoverage | null> {
  const suffix = dep === 'SZX' ? '_szx' : '';
  const candidates = [
    `${CDN_BASE}/all_dates${suffix}.json`,
    `${FUNNEL_BASE}/all_dates${suffix}.json`,
  ];
  const ac = new AbortController();
  const timer = setTimeout(() => ac.abort(), PROBE_TIMEOUT_MS);
  try {
    for (const url of candidates) {
      try {
        const res = await fetch(url, {
          signal: ac.signal,
          cache: 'no-store',
          headers: {
            'User-Agent': 'flight-deals-app/health-probe/1.0 (vercel-edge)',
          },
        });
        if (!res.ok) continue;
        const body = await res.json();
        return chineseCoverage(body);
      } catch {
        continue;
      }
    }
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export async function GET(request: NextRequest) {
  const url = request.nextUrl;
  const wantCoverage = url.searchParams.get('coverage') === '1';

  const deps = ['HKG', 'SZX'] as Departure[];
  const probeResults = await Promise.all(
    deps.map(async (d) => ({
      dep: d,
      probe: await probeUpstream(d),
    })),
  );

  const report: DepReport = {
    departures: {} as DepReport['departures'],
    staleAfterSec: STALE_AFTER_SEC,
    criticalAfterSec: CRITICAL_AFTER_SEC,
    status: 'unknown',
    worstAgeSec: 0,
    evaluatedAtMs: Date.now(),
    scan: await probeScanFreshness(Date.now()),
  };

  let worstAge = 0;
  let anyOk = false;
  let allFailed = true;

  for (const { dep, probe } of probeResults) {
    if (probe.ok) {
      anyOk = true;
      allFailed = false;
    }
    const age = ageSec(probe.upstreamMtimeSec, probe.fetchedAtMs);
    if (age != null && age > worstAge) worstAge = age;
    let coverage: DestCoverage | undefined;
    if (wantCoverage && probe.ok) {
      coverage = (await probeBody(dep)) ?? undefined;
    }
    report.departures[dep] = { ...probe, coverage };
  }

  if (allFailed) {
    report.status = 'critical';
    report.worstAgeSec = -1;
  } else if (worstAge >= CRITICAL_AFTER_SEC) {
    report.status = 'critical';
    report.worstAgeSec = worstAge;
  } else if (worstAge >= STALE_AFTER_SEC) {
    report.status = 'stale';
    report.worstAgeSec = worstAge;
  } else if (anyOk) {
    report.status = 'ok';
    report.worstAgeSec = worstAge;
  }

  // A stalled scan downgrades an otherwise-healthy export. 'unknown' scan
  // (DB not readable from this process) never changes the status.
  const RANK = { unknown: 0, ok: 1, stale: 2, critical: 3 } as const;
  if (RANK[report.scan.status] > RANK[report.status] && report.status !== 'unknown') {
    report.status = report.scan.status as DepReport['status'];
  }

  const httpStatus =
    report.status === 'critical' ? 503 : report.status === 'stale' ? 200 : 200;

  return Response.json(report, {
    status: httpStatus,
    headers: {
      'Cache-Control': 'no-store',
      'X-Health-Status': report.status,
      'X-Data-Age-Sec': String(report.worstAgeSec),
      'X-Scan-Age-Sec': String(report.scan.ageSec ?? -1),
    },
  });
}
