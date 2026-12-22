"""Rebranch a late box race when both remaining seats belong to us.

Start at a potential drop window using only public past spawn times. The seed
and locations stay within the replay engine. Swap the two controllers and stop
at the first pickup, elimination or horizon. No outcome is added to lab tables.
"""
from contacts import *
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from tankarena.protocol import Action
from types import MethodType
import time

def run(g0,old,players,seat,mod,limit):
    g=deepcopy(g0)
    controllers={s:(mod if seat==s else base).Strategy(init(g,s)) for s in players}
    for s,b in controllers.items():
        b.opponents=deepcopy(old[s])
        if hasattr(b.navigation,'last_drop'):b.navigation.last_drop=limit
    start=g.tick
    r=dict(seat=seat,start=start,visits=0,won=0,lost=0,took=0,rival=0)
    next_at=Counter()
    cmd={}
    tested=False
    def mark(*args):
        r['visits']+=1
        return orig(*args)
    for t in range(start,start+560):
        if g.reason:break
        for s,b in controllers.items():
            if t<next_at[s]:continue
            obs=g.snapshot(s)
            if s==seat and not tested:
                n=b.navigation
                orig=n.station_route
                n.station_route=mark
                before=deepcopy(n.flank),deepcopy(n.anchor)
            out=b.decide(obs)
            if s==seat and not tested:
                del n.station_route
                if r['visits']:
                    # Compare route, not a hypothetical final outcome. A second
                    # controller only sees the current public state.
                    tested=True
                    e=list(b.opponents.tracks.values())
                    me=tank(obs,s)
                    others=[mod.Enemy(k,v) for k,v in b.opponents.tracks.items()]
                    others.sort(key=lambda x:(x.seat!=b.target,base.distance(pose(me),x.pose)))
                    shadow=base.Navigation(b.p)
                    shadow.flank,shadow.anchor=before
                    regular=shadow.plan(pose(me),me,others,obs)
                    r['first']=t-start
                    r['new_point']=int(base.distance(regular.waypoint,n.station)>1.)
            cmd[s]=Action(**out)
            next_at[s]=t+cmd[s].hold_ticks
        stop=False
        for ev in g.step(cmd):
            if ev['kind']=='box_spawned':
                r['spawn']=t-start
                r['item']=ev['item']
            if ev['kind']=='pickup':
                r['took' if ev['seat']==seat else 'rival']=1
                r['pickup']=t-start
                stop=True
            if ev['kind']=='eliminated':
                r['lost' if ev['seat']==seat else 'won']=1
                stop=True
        if stop:break
    r['end']=g.tick-start
    return r

def report(q):
    counts=Counter()
    for r in q:
        if 'arms' not in r:continue
        for v in r['arms']:
            for key in ('took','rival','won','lost','new_point'):counts[key]+=v.get(key,0)
            counts['active']+=int(bool(v['visits']))
            counts['spawn']+=int('spawn' in v)
            counts['arms']+=1
    print('sources',len(q),dict(counts),flush=True)

def main(name,nmax):
    mod=import_module('solo_'+name)
    sha=sha256((root/('solo_'+name+'.py')).read_bytes()).hexdigest()[:8]
    out=root/('contest-'+name+'.jsonl')
    games=[r for r in map(json.loads,(root/'finals.jsonl').read_bytes().splitlines()) if r['role']=='Current' and r['foe']=='Candidate']
    records=[] if not out.exists() else list(map(json.loads,out.read_bytes().splitlines()))
    assert all(x['sha']==sha for x in records)
    seen={x['series_id'] for x in records}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, out.open('a',encoding='utf8',newline='\n') as f:
        for event in games[:nmax]:
            sid=event['series_id']
            if sid in seen:continue
            row=dict(series_id=sid,batch=event['batch'],case_no=event['case_no'],sha=sha)
            g,streams,pens=round_game(h,sid)
            seats=[event['seat'],event['other']]
            warm={s:base.Strategy(init(g,s)).opponents for s in seats}
            last=0
            while not g.reason:
                t=g.tick
                if t>=event['t']:
                    o=g.snapshot(seats[0])
                    if len(o['tanks'])<2:break
                    if not o['boxes'] and 485<=t-last<=600 and o['time_left_ticks']>560:
                        row['arms']=[run(g,warm,seats,s,mod,last) for s in seats]
                        break
                if t%2==0:
                    for s in seats:warm[s].observe(g.snapshot(s))
                for e in g.step(actions(streams,t),pens.get(t)):
                    if e['kind']=='box_spawned':last=e['tick']
            print(json.dumps(row,separators=(',',':')),file=f,flush=True)
            records.append(row)
            if len(records)%40==0:report(records)
    report(records)

if __name__=='__main__':main(sys.argv[1],int(sys.argv[2]) if len(sys.argv)>2 else 187)
