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
    pass

prox = sorted(set(prox)); pk = [a for a, _ in prox]
def proxy(t):
    i = bisect.bisect_right(pk, t) - 1
    return prox[i][1] if i >= 0 else "?"
P = lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
ev = [(P(t), r, o, proxy(t)) for (t, r), o in sorted(att.items())]
print(f"== attempts parsed: {len(ev)} (each route = up to 2 Google requests)")
if ev:
    print("range:", ev[0][0], "->", ev[-1][0])
    import time
    print("container tz:", time.tzname, "now", datetime.now())
    W = range(2, 8)
    def rate(x):
        n = len(x); k = sum(1 for e in x if e[2] == "ok"); return f"{k}/{n}={100*k//n if n else 0}%"
    E = [e for e in ev if e[2] != "empty"]
    print("== per month: inside 02-08 | outside")
    for mth in sorted({e[0].strftime("%Y-%m") for e in E}):
        m = [e for e in E if e[0].strftime("%Y-%m") == mth]
        print(" ", mth, rate([e for e in m if e[0].hour in W]), "|", rate([e for e in m if e[0].hour not in W]))
    print("== per week since 2 Nov: inside | outside | per proxy inside")
    for wk in sorted({(e[0]-timedelta(days=e[0].weekday())).date() for e in E if e[0] >= datetime(2026,11,2)}):
        m = [e for e in E if (e[0]-timedelta(days=e[0].weekday())).date() == wk]; i = [e for e in m if e[0].hour in W]
        print(" ", wk, rate(i), "|", rate([e for e in m if e[0].hour not in W]), "|", {p: rate([e for e in i if e[3] == p]) for p in sorted({e[3] for e in i})})
    rec = [e for e in E if e[0] >= datetime(2026,11,6)]
    for name, sel in (("inside 02-08", lambda h: h in W), ("outside", lambda h: h not in W)):
        G = collections.defaultdict(list); H = collections.defaultdict(list); D = collections.defaultdict(list); B = collections.defaultdict(list)
        for p in {e[3] for e in rec}:
            s = [e for e in rec if e[3] == p]; T = [e[0] for e in s]
            for k in range(1, len(s)):
                if not sel(T[k].hour): continue
                gap = (T[k]-T[k-1]).total_seconds()/60
                G[next((n for lim, n in ((1,"a<1m"),(2,"b1-2m"),(3,"c2-3m"),(5,"d3-5m"),(10,"e5-10m"),(30,"f10-30m")) if gap < lim), "g>30m")].append(s[k])
                H[(k-bisect.bisect_left(T, T[k]-timedelta(hours=1)))//5*5].append(s[k])
                D[(k-bisect.bisect_left(T, T[k]-timedelta(hours=24)))//25*25].append(s[k])
                B["prev ok" if s[k-1][2] == "ok" else "prev throttled"].append(s[k])
        print("==", name, "since 6 Nov:", rate([e for e in rec if sel(e[0].hour)]))
        for lab, X in (("gap same IP", G), ("routes prev 1h same IP", H), ("routes prev 24h same IP", D), ("previous result", B)):
            print("  ", lab, {str(k): rate(v) for k, v in sorted(X.items())})
    print("== last 6 nights: first ok / last ok inside 00-10, ok count, distinct routes")
    for d in sorted({e[0].date() for e in rec})[-6:]:
        o = [e for e in rec if e[0].date() == d and e[2] == "ok" and e[0].hour < 10]
        if o: print(" ", d, o[0][0].time(), o[-1][0].time(), len(o), len({e[1] for e in o}))
    print("last ok overall:", max(e[0] for e in E if e[2] == "ok"))
print("STUDY2_DONE")
