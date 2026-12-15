"""Fake-clock 24h run of the real orchestrator main loop + rotator loop (no network)."""
import os, sys, json, random, tempfile, collections, time as T, types
os.environ['TZ']='Asia/Hong_Kong'; T.tzset()
W=tempfile.mkdtemp(); os.environ['SCAN_OUTCOMES_FILE']=W+'/out.jsonl'
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scan_gate as g
g.GATE_FILES=(W+'/gate.json',); g.IP_BANS_FILES=(W+'/bans.json',)
import datetime as D
clock=[D.datetime(2026,12,15,17,0,tzinfo=g.HKT).timestamp()]; t0=clock[0]
g._now=lambda: clock[0]
import proxy_rotator as r, fli_queue_orchestrator as o
random.seed(int(sys.argv[1]) if len(sys.argv)>1 else 1)
class Stop(BaseException): pass
def p_ok(): return .93 if g.is_night() else float(os.environ.get('DAY_OK','.08'))
probes=[]; nextprobe=[clock[0]+300]
def rot_tick():
    for ip in g.ips_to_probe():
        probes.append((clock[0],ip)); good=random.random()<p_ok()
        if good: r.evaluate_probe_and_pause({'active_proxy':ip,'data_count':1,'no_data_count':0,'routes_tested':['x']})
        else: r.record_ip_ban(ip,'probe')
def adv(s):
    end=clock[0]+max(s,0)
    while nextprobe[0]<=end:
        clock[0]=nextprobe[0]; rot_tick(); nextprobe[0]+=300
    clock[0]=end
    if clock[0]-t0>24*3600: raise Stop
ft=types.SimpleNamespace(**{k:getattr(T,k) for k in dir(T) if not k.startswith('__')}); ft.sleep=adv; ft.time=lambda: clock[0]
o.time=ft; r.log=lambda m:None
logs=[]; o.log=lambda m: logs.append(m)
Q={'cursor':0,'round':1,'items':[{'id':f'i{i}','route':'HKG→AAA','scanner':'hkg'} for i in range(188)]}
o.load_queue=lambda: Q; o.save_queue=lambda q: None; o.run_export=lambda s: None; o.check_ban_pause=lambda: None
o.threading=types.SimpleNamespace(Thread=lambda **k: types.SimpleNamespace(start=lambda: None))
runs=[]
def fake(item):
    assert g.ip_status(item['_ip'])=='ok'; ok=random.random()<p_ok(); runs.append((clock[0],item['_ip'],ok,item['id'])); adv(random.uniform(40,110)); return (ok,'success' if ok else 'throttle')
o.run_one_item=fake
g.record_ban('nas','seed'); g.record_ban('grandma','seed')
try: o.main()
except Stop: pass
by=collections.defaultdict(lambda:[0,0])
for t,ip,ok,i in runs:
    k=(D.datetime.fromtimestamp(t,g.HKT).strftime('%H'),ip); by[k][0]+=1; by[k][1]+=ok
for k in sorted(by): print(k,by[k])
night=[x for x in runs if g.is_night(x[0])]
print('night routes ok',sum(x[2] for x in night),'distinct',len({x[3] for x in night if x[2]}),'of',len(night),'| day tries',len(runs)-len(night),'| probes',len(probes))
last={}; gap=1e9
for t,ip,*_ in runs:
    if ip in last: gap=min(gap,t-last[ip])
    last[ip]=t
print('min gap per IP s',round(gap)); assert gap>=g.IP_MIN_GAP_SECONDS-1
# ban before the window may not reach into it
for hh,mm in ((23,50),(0,40),(1,29)):
    ts=D.datetime(2026,12,16,hh,mm,tzinfo=g.HKT).timestamp(); e=ts+g.cooldown_for(3,ts)
    print(hh,mm,'->',D.datetime.fromtimestamp(e,g.HKT).strftime('%d %H:%M'))
# log classification
p=W+'/l.log'
for txt,exp in (('[x]   no data [THROTTLE] - c','throttle'),('[x]   122 dates, 4 new','success'),('[x]   no data [legit_empty]','empty'),('[x]   no data','empty'),('[x] FLI SCAN STARTING',None)):
    open(p,'w').write('[x]   5 dates, 5 new\n'+txt+'\n'); assert o._outcome_from_log(p,len('[x]   5 dates, 5 new\n'))==exp,(txt,exp)
print('ALL OK')
