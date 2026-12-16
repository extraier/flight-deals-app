import json, os, sys, tempfile, copy
from datetime import datetime, timedelta, timezone
W=tempfile.mkdtemp(); os.environ['PAGE_CHECK_DATA']=W
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import page_overlay as po, page_check as pc
U=timezone.utc; now=datetime.now(U); iso=lambda h:(now-timedelta(hours=h)).isoformat(timespec='seconds')
D=(datetime.now()+timedelta(days=40)); dd=lambda n:(D+timedelta(days=n))
def cd(n,price,stay=7,**k): x=dd(n); return dict(day=x.day,month=x.month,year=x.year,price=price,stay=stay,history={'1d':{'price':price+100,'diff':-100,'pct':-5.0,'fallback':False}},flight=None,**k)
def fl(price,codes=('SC1',),stops=0): return dict(price=price,airline='x',codes=list(codes),dep='2027-01-17T17:25',arr='2027-01-18T09:40',stops=stops,minutes=1,aircraft='a')
def rec(route,n,h,flights=5,cheapest=None,by=None,stay=7): return dict(route=route,dep=dd(n).strftime('%Y-%m-%d'),ret=dd(n+stay).strftime('%Y-%m-%d'),checked_at=iso(h),flights=flights,cheapest=cheapest,by_airline=by or {})
def row(route,*dates): return dict(route=route,destination={'code':route[-3:],'name':'x'},price=dates[0]['price'],cheapestDates=list(dates),dropAmount=-100,dropPct=-5.0,dropPrice=dates[0]['price'],firstDetected='t')
def put(*r): open(po.DETAILS,'w').write('\n'.join(json.dumps(x) for x in r)+'\n{broken\n')
q=lambda *a:None
# 1 HKG: price rose, drop disappears, next date becomes cheapest
put(rec('HKG→PEK',0,1,cheapest=fl(2337)))
R=[row('HKG→PEK',cd(0,1627),cd(1,1700))]; po.enrich(R,'HKG',q); r=R[0]
assert r['price']==1700 and r['cheapestDates'][1]['price']==2337 and r['cheapestDates'][1]['history']['1d']['diff']==610
assert r['dropAmount']==-100 and r['dropPrice']==1700
assert pc.next_target() is None   # one page per route per day
put(rec('HKG→PEK',0,21,cheapest=fl(2337))); assert pc.next_target()['dep']==dd(1).strftime('%Y-%m-%d')   # then the new cheapest
# 2 newer calendar price wins, flight not attached when price differs
put(rec('HKG→PEK',0,5,cheapest=fl(2337)))
R=[row('HKG→PEK',cd(0,1627,last_verified=(now-timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')))]; po.enrich(R,'HKG',q); assert R[0]['price']==1627 and R[0]['cheapestDates'][0]['flight'] is None
# 3 SZX: rejected date removed; unconfirmed route hidden; still targeted
put(rec('SZX→SFO',0,1,flights=0))
R=[row('SZX→SFO',cd(0,7589),cd(1,7600)),row('SZX→TPE',cd(0,2556))]; po.enrich(R,'SZX',q)
assert [x['route'] for x in R]==['SZX→TPE']; t=json.load(open(W+'/.page_targets_SZX.json')); assert t[0]['route']=='SZX→SFO' and t[0]['dates'][0]['price']==7600
# 4 SZX: confirmed later date shown, cheaper unconfirmed not
put(rec('SZX→SFO',0,1,flights=0),rec('SZX→SFO',2,1,cheapest=fl(9000,('MU1','MU2'),1)))
R=[row('SZX→SFO',cd(0,7589),cd(1,7600),cd(2,7700),cd(3,9500))]; po.enrich(R,'SZX',q); assert [c['price'] for c in R[0]['cheapestDates']]==[9000,9500]; f=R[0]['cheapestDates'][0]['flight']; assert f['flight_no']=='MU1 + MU2' and f['dep_time']=='17:25' and f['airline']=='MU'
# 4b a week-long pass: rejection and proof both outlive the 36h price
put(rec('SZX→SFO',0,150,flights=0),rec('SZX→SFO',2,100,cheapest=fl(9000)))
R=[row('SZX→SFO',cd(0,7589),cd(1,7600),cd(2,7700),cd(3,9500))]; po.enrich(R,'SZX',q); assert [c['price'] for c in R[0]['cheapestDates']]==[7700,9500] and not R[0]['cheapestDates'][0].get('confirmed')
# 4c pace: normal gap, then 1h/2h/4h rests; survives a restart
import time
def oc(*o): open(pc.OUTCOMES,'w').write('\n'.join(json.dumps({'t':pc.now(),'kind':'page','outcome':x}) for x in o)+'\n'+json.dumps({'t':pc.now(),'kind':'cal','outcome':'throttle'})+'\n')
for o,lo,hi in ((['ok'],1440,2340),(['ok','throttle'],1440,2340),(['throttle']*2,3590,3600),(['throttle']*3,7190,7200),(['throttle']*4,14390,14400),(['throttle']*9,14390,14400),(['throttle']*4+['no_price'],1440,2340)):
    oc(*o); w=pc.pace(1800)[0]-time.time(); assert lo-2<=w<=hi+2,(o,w)
os.remove(pc.OUTCOMES); assert pc.pace(1800)[0]<time.time()
# 5 UO: other airline ignored; higher replaces; lower does not
put(rec('HKG→TPE',0,1,cheapest=fl(500,('CI1',)),by={'UO':fl(1057,('UO114',))}))
R=[row('HKG→TPE',cd(0,1000))]; po.enrich(R,'UO',q); assert R[0]['price']==1057 and R[0]['cheapestDates'][0]['flight']['flight_no']=='UO114'
R=[row('HKG→TPE',cd(0,1100))]; po.enrich(R,'UO',q); assert R[0]['price']==1100 and R[0]['cheapestDates'][0]['confirmed']
R=[row('HKG→TPE',cd(0,1100))]; po.enrich(R,'CX',q); assert 'confirmed' not in R[0]['cheapestDates'][0]
# 6 idempotent + expiry + no file
put(rec('HKG→PEK',0,1,cheapest=fl(2337))); R=[row('HKG→PEK',cd(0,1627))]; po.enrich(R,'HKG',q); a=copy.deepcopy(R); a[0].pop('totalDestinations'); po.enrich(R,'HKG',q); b=copy.deepcopy(R); b[0].pop('totalDestinations'); assert a==b
put(rec('HKG→PEK',0,40,cheapest=fl(2337))); R=[row('HKG→PEK',cd(0,1627))]; po.enrich(R,'HKG',q); assert R[0]['price']==1627
os.remove(po.DETAILS); R=[row('HKG→PEK',cd(0,1627))]; po.enrich(R,'HKG',q); assert R[0]['price']==1627
# 6b order: UO, then CX, once each on their own date; then drops; a check for HKG does not count as theirs
def tg(src,*rs): json.dump([{'route':r,'drop':dr,'dates':[{'key':[r,dd(n).strftime('%Y-%m-%d'),dd(n+7).strftime('%Y-%m-%d')],'price':1,'confirmed':False}]} for r,n,dr in rs],open(f'{W}/.page_targets_{src}.json','w'))
tg('SZX',('SZX→TPE',0,True)); tg('HKG',('HKG→FUK',0,True),('HKG→LAX',0,False)); tg('UO',('HKG→FUK',3,False)); tg('CX',('HKG→LHR',0,False))
put({**rec('HKG→FUK',0,30),'source':'HKG'})
got=[]
for _ in range(9):
    x=pc.next_target()
    if not x: break
    got.append((x['source'],x['route'])); pc.append(pc.OUT,{**x,'checked_at':pc.now()})
assert got==[('UO','HKG→FUK'),('CX','HKG→LHR'),('SZX','SZX→TPE'),('HKG','HKG→LAX')],got
put({**rec('HKG→FUK',3,30),'source':'UO'},{**rec('HKG→LHR',0,30),'source':'CX'}); assert pc.next_target()['source'] in ('SZX','HKG')
for s_ in ('SZX','HKG','UO','CX'): os.remove(f'{W}/.page_targets_{s_}.json')
# 7 real live data does not break
live=sys.argv[1] if len(sys.argv)>1 else None
if live:
    d=json.load(open(live))
    for src,rows in (('HKG',d['results']),('UO',d['uoDrops']),('CX',d['cxDrops'])):
        b=copy.deepcopy(rows); print(src,po.enrich(rows,src,q)); assert [x['route'] for x in b if x['cheapestDates']] and sorted(x['route'] for x in b)==sorted(x['route'] for x in rows)
        assert all(x['price']==y['price'] for x,y in zip(sorted(b,key=lambda z:z['route']),sorted(rows,key=lambda z:z['route'])))
    for _ in range(3): print(pc.next_target())
print('ALL OK')
