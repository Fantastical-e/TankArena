"""Count trigger/action witnesses at recorded pickups of the live candidate.

Re-evaluate two own policies from the same public observations during each observed
holding interval. Timing jitter and omitted hold ticks mean this cannot prove causality.
The logs store counters and the public case number, without hidden controller state.
"""
from contacts import *
from importlib import import_module
from hashlib import sha256
from tankarena.protocol import Action
from copy import deepcopy
from argparse import ArgumentParser

def control(a):
    return a.move,a.turn,bool(a.fire),a.missile_turn

def evaluate(h,meta,mod,item):
    seat=meta['seat']
    g,streams,pens=round_game(h,meta['series_id'])
    setup=init(g,seat)
    tracker=base.Strategy(setup).opponents
    result=Counter()
    result['sample']=1
    trained=None
    due=None
    actual=[]
    while not g.reason:
        t=g.tick
        a=actions(streams,t)
        if t%2==0 or trained is not None:
            o=g.snapshot(seat)
            me=tank(o,seat)
            if not me:break
            if trained is not None and me['item']==item and t>=due:
                if me['item_cooldown_ticks']==0 and not me['fire_latched']:result['ready']=1
                result['attempts']+=1
                main,new=trained
                one,two=Action(**main.decide(o)),Action(**new.decide(o))
                due=t+two.hold_ticks
                x,y,z=control(one),control(two),control(a[seat])
                if x!=y:
                    result['moves_differ']=1
                    if x[:2]!=y[:2]:result['direction']=1
                    if x[2]!=y[2]:result['trigger']=1
                if one.hold_ticks!=two.hold_ticks:result['hold_difference']=1
                if y==z:
                    result['matches']+=1
                    if x!=z:
                        result['witness']=1
                        if not actual:actual=[t,list(x),list(y)]
                elif x==z:
                    result['baseline_match_only']=1
            if t%2==0:tracker.observe(o)
        for ev in g.step(a,pens.get(t)):
            if ev['kind']=='eliminated' and ev['seat']==seat:
                return dict(meta,**result,first=actual)
            if ev['kind']=='pickup' and ev['seat']==seat and ev['item']==item:
                result['picks']+=1
                trained=[m.Strategy(setup) for m in (base,mod)]
                for b in trained:b.opponents=deepcopy(tracker)
                due=t+1
            if ev['kind']=='used' and ev['seat']==seat and ev['item']==item:
                result['uses']+=1
                trained=None
    return dict(meta,**result,first=actual)

def main(name):
    mod=import_module('solo_'+name)
    sha=sha256((root/('solo_'+name+'.py')).read_bytes()).hexdigest()[:8]
    out=root/('trigger-'+name+'.jsonl')
    data=[] if not out.exists() else list(map(json.loads,out.read_bytes().splitlines()))
    assert all(r['sha']==sha for r in data)
    visited={r['series_id'] for r in data}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h,out.open('a',encoding='utf8',newline='\n') as f:
        with h.connection() as db:
            src=list(db.execute("""SELECT l.series_id,l.case_no,l.batch,seat,bot_sha FROM lab_series l
                  JOIN round_stats s USING(series_id)
                  WHERE l.owner='ChatGPT' AND l.batch IN (?,?) AND bot_name='Candidate'
                  AND json_extract(powerup_json,'$.burst.p')>0 ORDER BY l.batch, l.case_no""",
                  (f'win-{name}-a-01',f'win-{name}-b-01')))
        for sid,n,batch,seat,version in src:
            assert sha==version
            if sid in visited:continue
            row=evaluate(h,dict(series_id=sid,batch=batch,case_no=n,seat=seat,sha=sha),mod,'burst')
            print(json.dumps(row,separators=(',',':')),file=f,flush=True)
            data.append(row)
    for batch in sorted(set(r['batch'] for r in data)):
        z=[r for r in data if r['batch']==batch]
        print(batch,len(z),{k:sum(r.get(k,0) for r in z) for k in ('picks','uses','ready','moves_differ','direction','trigger','witness','baseline_match_only')})

if __name__=='__main__':main(sys.argv[1])
