#!/usr/bin/env python3
"""READ-ONLY throttle study. Runs inside fli-scheduler: docker exec -i fli-scheduler python3 - < study.py
No network calls, no writes. Prints library facts and per-IP success statistics from existing logs."""
import bisect, collections, glob, gzip, os, re, sqlite3, statistics as st
from datetime import datetime, timedelta

print("== library")
try:
    import importlib.metadata as md, fli
    print("flights version:", md.version("flights"))
    root = os.path.dirname(fli.__file__)
    for f in ("search/dates.py", "search/flights.py", "search/client.py", "search/_tfs.py"):
        p = os.path.join(root, f)
        s = open(p).read() if os.path.exists(p) else ""
        print(f"  {f}: exists={bool(s)} GetCalendarGraph={'GetCalendarGraph' in s} .post={'.post(' in s} tfs={'tfs' in s} bgr={'batchexecute-bgr' in s}")
except Exception as e:
    print("  library check failed:", repr(e))

TS = re.compile(r"\[(20\d\d-\d\d-\d\d \d\d:\d\d:\d\d)\]\s?(.*)")
def lines(p):
    op = gzip.open if p.endswith(".gz") else open
    try:
        with op(p, "rt", errors="replace") as f:
            for l in f:
                m = TS.search(l)
                if m:
                    yield m.group(1), m.group(2)
    except Exception as e:
        print("  skip", p, repr(e))

files = sorted(set(glob.glob("/tmp/*.log") + glob.glob("/data/fli_*.log")
    + ["/data/scheduler_supervisor.log", "/data/fli_queue.log"]
    + glob.glob("/data/log-archive/*.gz")))
att, prox = {}, []
for p in files:
    cur = None; n0 = len(att)
    for t, m in lines(p):
        x = re.search(r"proxy=(\w+) \(flip_count", m)
        if x:
            prox.append((t, x.group(1)))
        x = re.match(r"\s*Scanning (\S+?)\.\.\.", m)
        if x:
            cur = (t, x.group(1)); continue
        if cur:
            o = None
            if re.search(r"\d+ dates, \d+ new", m): o = "ok"
            elif "no data [THROTTLE]" in m: o = "throttle"
            elif re.match(r"\s*no data", m): o = "empty"
            if o:
                att[cur] = o; cur = None
    print(f"  {p}: +{len(att)-n0} attempts")

prox = sorted(set(prox)); pk = [a for a, _ in prox]
def proxy(t):
    i = bisect.bisect_right(pk, t) - 1
    return prox[i][1] if i >= 0 else "?"
P = lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
ev = [(P(t), r, o, proxy(t)) for (t, r), o in sorted(att.items())]
print(f"== attempts parsed: {len(ev)} (each route = up to 2 Google requests)")
if ev:
    print("range:", ev[0][0], "->", ev[-1][0])
    print("== per day: attempts ok throttle empty | ok per proxy")
    days = collections.OrderedDict()
    for t, r, o, p in ev:
        d = days.setdefault(t.date(), [collections.Counter(), collections.Counter()])
        d[0][o] += 1
        d[1][p + ":" + o] += 1
    for d, (c, pc) in list(days.items())[-45:]:
        print(f"{d} {sum(c.values()):4d} {c['ok']:4d} {c['throttle']:4d} {c['empty']:4d} | " + " ".join(f"{k}={v}" for k, v in sorted(pc.items()) if k.endswith(("ok", "throttle"))))
    cut = ev[-1][0] - timedelta(days=45)
    rec = [e for e in ev if e[0] >= cut]
    print("== by hour of day (last 45d): hour ok/total")
    h = collections.defaultdict(collections.Counter)
    for t, r, o, p in rec: h[t.hour][o] += 1
    print(" ".join(f"{k:02d}:{v['ok']}/{sum(v.values())}" for k, v in sorted(h.items())))
    for px in sorted({e[3] for e in rec}):
        s = [e for e in rec if e[3] == px and e[2] != "empty"]
        if len(s) < 5: continue
        runs, i = [], 0
        while i < len(s):
            j = i
            while j + 1 < len(s) and s[j+1][2] == s[i][2]: j += 1
            runs.append((s[i][2], s[i][0], s[j][0], j - i + 1)); i = j + 1
        good = [r for r in runs if r[0] == "ok"]; bad = [r for r in runs if r[0] == "throttle"]
        ok = sum(1 for e in s if e[2] == "ok")
        print(f"== proxy {px}: ok {ok}/{len(s)}")
        if good:
            L = sorted(r[3] for r in good); D = [(r[2]-r[1]).total_seconds()/60 for r in good]
            print(f"  good runs={len(L)} routes/run median={st.median(L)} max={L[-1]} minutes median={st.median(D):.0f} max={max(D):.0f}")
            print("  last good runs (start, minutes, routes):", [(str(r[1])[5:16], round((r[2]-r[1]).total_seconds()/60), r[3]) for r in good if r[3] >= 3][-15:])
        if bad:
            D = sorted((r[2]-r[1]).total_seconds()/3600 for r in bad if r[3] >= 3)
            if D: print(f"  blocked runs(>=3)={len(D)} hours median={st.median(D):.1f} max={D[-1]:.1f}")
        # success by gap since the previous attempt, and by load in the previous 1h / 24h on this proxy
        T = [e[0] for e in s]; g = collections.defaultdict(lambda: [0, 0]); l1 = collections.defaultdict(lambda: [0, 0]); l24 = collections.defaultdict(lambda: [0, 0])
        for k in range(1, len(s)):
            good1 = s[k][2] == "ok"; gap = (T[k]-T[k-1]).total_seconds()/60
            b = next((n for lim, n in ((1,"<1m"),(2,"1-2m"),(3,"2-3m"),(5,"3-5m"),(10,"5-10m"),(30,"10-30m"),(120,"30m-2h")) if gap < lim), ">2h")
            g[b][0] += good1; g[b][1] += 1
            n1 = k - bisect.bisect_left(T, T[k]-timedelta(hours=1)); n24 = k - bisect.bisect_left(T, T[k]-timedelta(hours=24))
            l1[n1//5*5][0] += good1; l1[n1//5*5][1] += 1
            l24[n24//25*25][0] += good1; l24[n24//25*25][1] += 1
        print("  ok/total by gap:", {k: f"{a}/{b}" for k, (a, b) in g.items()})
        print("  ok/total by routes in prev 1h:", {f"{k}+": f"{a}/{b}" for k, (a, b) in sorted(l1.items())})
        print("  ok/total by routes in prev 24h:", {f"{k}+": f"{a}/{b}" for k, (a, b) in sorted(l24.items())})

print("== DB: routes with saved prices per hour, last 7 days (UTC scan_time, latest write per date only)")
try:
    c = sqlite3.connect("file:/data/fli_calendar.db?mode=ro", uri=True, timeout=20)
    for row in c.execute("select substr(scan_time,1,13), count(distinct route), count(*) from flight_dates where scan_time >= datetime('now','-7 days') group by 1 order by 1"):
        print(" ", *row)
except Exception as e:
    print("  db failed:", repr(e))
print("STUDY_DONE")
