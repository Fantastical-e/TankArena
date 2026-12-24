"""Opening comparison from step 350. Historical vehicles keep recorded controls."""
from records import *
from tankarena.protocol import Action
from importlib import import_module
from hashlib import sha256
from copy import deepcopy
from collections import Counter
import time, csv

def choose(name):
    if name=='main':return base
    if name=='front':
        older=root.parent/'close'
        assert sha256((older/'solo_front.py').read_bytes()).hexdigest().startswith('829a4479')
        sys.path.insert(0,str(older))
    return import_module('solo_'+name)

def trial(batch,version):
    rec,init,frames,start,streams,penalties=batch
    seat=rec['seat']
    mod=choose(version)
    mod.perf_counter=lambda:0.
    game=deepcopy(start)
    bot=mod.Strategy(init)
    for t in range(0,game.tick,2):bot.opponents.observe(frames[t])
    previous=controls(streams,game.tick-1)[seat]
    bot.driving.last=previous.move,previous.turn
    last=next((t for t in range(game.tick-1,max(0,game.tick-16),-1)
               if controls(streams,t)[seat].fire and not controls(streams,t-1)[seat].fire),None)
    if last:
        bot.last_fire=last
        bot.last_angle=tank(frames[last+1],seat)['angle']
    m=Counter()
    m.update({k:0 for k in 'prepared calls slow ms peak peek dead self kills got picked first first_t due_frozen before_race'.split()})
    m['first']=-1
    old=bot.navigation.plan
    def move(*args):
        route=old(*args)
        m['prepared']+=int(route.purpose in ('prepare','stage'))
        return route
    bot.navigation.plan=move
    inputs=[]
    kind=''
    due=game.tick
    horizon=960
    while not game.reason and game.tick<horizon:
        t=game.tick
        controls_now=controls(streams,t)
        if any(v['id']!=seat and v['id'] not in controls_now for v in game.snapshot(seat)['tanks']):
            m['due_frozen']+=1
        if t>=due:
            obs=game.snapshot(seat)
            mark=time.perf_counter_ns()
            action=Action(**bot.decide(obs))
            elapsed=(time.perf_counter_ns()-mark)/1e6
            m['calls']+=1
            m['ms']+=elapsed
            m['peak']=max(m['peak'],elapsed)
            m['slow']+=int(elapsed>30)
            due=t+action.hold_ticks
        controls_now[seat]=action
        inputs.append((action.move,action.turn,action.fire,action.missile_turn))
        for e in game.step(controls_now,penalties.get(t)):
            if e['kind']=='box_spawned':
                kind=e['item']
                own=tank(game.snapshot(seat),seat)
                if own:m['peek']=round(dist(own,e),1)
            if e['kind']=='pickup' and m['first']==-1:
                m['first']=e['seat']
                m['first_t']=t
                m['got']=int(e['seat']==seat)
                m['picked']=1
                horizon=min(horizon,t+91)
            if e['kind']=='eliminated':
                ours=any(h['owner_id']==seat for h in e['hits'])
                if e['seat']==seat:
                    m['dead']=1
                    m['self']=int(ours)
                    m['before_race']=int(t<600)
                elif ours:m['kills']+=1
        if m['dead']:break
    return dict(batch=rec['batch'],case=rec['case_no'],arm=rec.get('arm',''),seat=seat,version=version,item=kind,
                **{k:round(v,3) for k,v in m.items()}),inputs

def run(rec,versions):
    init,frames,_=read(rec)
    if len(frames)<=350:return []
    g,streams,pens,_=game_info(rec['series_id'])
    while g.tick<350 and not g.reason:
        g.step(controls(streams,g.tick),pens.get(g.tick))
    data=[]
    for i,name in enumerate(versions):
        row,actions=trial((rec,init,frames,g,streams,pens),name)
        if i==0:current=actions
        row['first_change']=next((t+350 for t,(a,b) in enumerate(zip(current,actions)) if a!=b),0)
        data.append(row)
    return data

if __name__=='__main__':
    part,*labels=sys.argv[1:]
    versions=['main']+labels
    output=root/('opening-'+part+'-'+labels[-1]+'.csv')
    all_rows=[]
    if output.exists():
        with output.open(encoding='utf8') as f:all_rows=list(csv.DictReader(f))
    done={(r['batch'],int(r['case']),r['version']) for r in all_rows}
    for i,rec in enumerate(subjects(part)):
        if all((rec['batch'],rec['case_no'],v) in done for v in versions):continue
        rows=run(rec,versions)
        if not rows:continue
        with output.open('a',encoding='utf8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n')
            if not all_rows:writer.writeheader()
            writer.writerows(rows)
        all_rows.extend(rows)
        if i%10==0:print(part,i+1,len(all_rows),flush=True)
    for v in versions:
        rows=[r for r in all_rows if r['version']==v]
        print(part,v,len(rows),'prepared changed got kills dead self missing',
              *(sum(int(r[k])!=0 for r in rows) for k in ('prepared','first_change')),
              *(sum(int(r[k]) for r in rows) for k in ('got','kills','dead','self')),
              sum(int(r['due_frozen'])>0 for r in rows))
