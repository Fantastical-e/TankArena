"""Counterfactual responses to incoming guided rounds from archived public replays.

Each branch gives both of our vehicles a fresh controller. The shooter's pilot
stays fixed. Other seats continue the public action tape up to its end. No
reference to a later hit or the winner is used to choose the starting point.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
import json
from time import perf_counter
from contacts import (root, base, batches, LocalHistory, DEFAULT_DB, Game, init, tank,
                      actions, pose, unpack_replay, arena_from_dict, rules_from_dict)
from tankarena.protocol import Action

def jobs(h, names, versions, done):
    grouped = defaultdict(list)
    with h.connection() as db:
        for b,n,sid,i,j,t in db.execute("""SELECT l.batch,l.case_no,l.series_id,d.seat,a.seat,e.tick
         FROM lab_series l JOIN round_stats d USING(series_id) JOIN round_stats a USING(series_id)
         JOIN events e USING(series_id)
         WHERE l.owner='ChatGPT' AND l.batch IN ("""+','.join('?'*len(names))+""")
           AND d.bot_name IN ('Current','Candidate') AND a.bot_name IN ('Current','Candidate')
           AND d.seat!=a.seat AND (d.elim_tick IS NULL OR d.elim_tick>e.tick)
           AND e.kind='used' AND json_extract(e.detail_json,'$.item')='guided'
           AND json_extract(e.detail_json,'$.seat')=a.seat ORDER BY l.batch,l.case_no,e.tick,a.seat""",names):
            if (sid,j,t) not in done:
                grouped[sid].append(dict(batch=b,case_no=n,series_id=sid,seat=i,pilot=j,launch=t))
    print('launches',sum(map(len,grouped.values())),'games',len(grouped),flush=True)
    for sid,cases in grouped.items():
        d=h.get_replay_bundle(sid,1)
        yield cases,d['round'],d['series']['rules'],d['replay'],versions

def branch(g0,mem,c,mod,streams,pens,end):
    g=deepcopy(g0)
    defender,pilot=c['seat'],c['pilot']
    bots={defender:mod.Strategy(init(g,defender)),pilot:base.Strategy(init(g,pilot))}
    for s,bot in bots.items():
        bot.opponents=deepcopy(mem[s])
    due=Counter()
    current={}
    stats=Counter()
    controls=[]
    start=g.tick
    while not g.reason and g.tick<end:
        t=g.tick
        a=actions(streams,t)
        if t>start and not g.snapshot(pilot)['guided_projectile']:break
        for s,bot in bots.items():
            if t>=due[s]:
                obs=g.snapshot(s)
                clock=perf_counter()
                msg=bot.decide(obs)
                dt=round((perf_counter()-clock)*1e6)
                current[s]=Action(**msg)
                due[s]=t+msg['hold_ticks']
                if s==defender:
                    stats['n']+=1
                    stats['us']+=dt
                    stats['peak']=max(stats['peak'],dt)
            a[s]=current[s]
        controls.append((a[defender].move,a[defender].turn,a[defender].fire,a[defender].missile_turn))
        stop=False
        for e in g.step(a,pens.get(t)):
            if e['kind']=='eliminated':
                if e['seat']==defender:
                    stats['lost']=1
                    stats['guided']=int(any(z['projectile']=='guided' and z['owner_id']==pilot for z in e['hits']))
                    stop=True
                elif any(z['owner_id']==defender for z in e['hits']):
                    stats['kills']+=1
                if e['seat']==pilot:stop=True
            if e['kind']=='shield_blocked' and e['hit']['owner_id']==pilot and e['hit']['projectile']=='guided':
                stats['blocked']=1
        if stop:break
    return dict(stats,ticks=g.tick-start),controls

def work(args):
    cases,row,rules,replay,versions=args
    streams,pens=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    modules={'base':base,**{v:import_module('solo_'+v) for v in versions}}
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    both=(cases[0]['seat'],cases[0]['pilot'])
    mem={s:base.Strategy(init(g,s)).opponents for s in both}
    alive=set(range(len(streams)))
    out=[]
    def step():
        if g.tick%2==0:
            for s in both:
                if s in alive:mem[s].observe(g.snapshot(s))
        for ev in g.step(actions(streams,g.tick),pens.get(g.tick)):
            if ev['kind']=='eliminated':alive.discard(ev['seat'])
    for c in cases:
        d,p=c['seat'],c['pilot']
        g0=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed'])) if g.tick>c['launch']+1 else None
        if g0:
            g=g0
            mem={s:base.Strategy(init(g,s)).opponents for s in both}
            alive=set(range(len(streams)))
        while not g.reason and g.tick<=c['launch']:step()
        r=dict(c,versions=versions)
        out.append(r)
        while not g.reason and d in alive and p in alive:
            shot=g.snapshot(p)['guided_projectile']
            if not shot:break
            o=g.snapshot(d)
            me=tank(o,d)
            gap=base.distance(pose(me),(shot['x'],shot['y']))
            if gap<=285:
                r.update(start=g.tick,gap=round(gap,1),alive=len(alive),shield=me['shield_ticks'])
                end=min(g.tick+shot['life_ticks'],rules['round_limit_ticks'] if len(alive)==2 else row['duration_ticks'])
                ref=None
                for k,m in modules.items():
                    stats,cmd=branch(g,mem,c,m,streams,pens,end)
                    r[k]=stats
                    if ref is None:ref=cmd
                    else:stats['diff']=next((i for i,(x,y) in enumerate(zip(ref,cmd)) if x!=y),None)
                break
            step()
        if 'start' not in r:r['skip']='no active approach'
    return out

def report(records,versions):
    use=[r for r in records if 'start' in r]
    print('included',len(use),'missed',len(records)-len(use),'duels',sum(r['alive']==2 for r in use))
    for key in ['base',*versions]:
        c=Counter()
        for r in use:c.update({k:v for k,v in r[key].items() if k!='diff'})
        print(key,'dead, guided, shield, kills, saved, lost, changed, ms, peak',
              c['lost'],c['guided'],c['blocked'],c['kills'],
              sum(r['base'].get('lost',0)>r[key].get('lost',0) for r in use),
              sum(r['base'].get('lost',0)<r[key].get('lost',0) for r in use),
              sum(r[key].get('diff') is not None for r in use),round(c['us']/max(1,c['n'])*.001,3),
              max((r[key].get('peak',0) for r in use),default=0)*.001,flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('policies',nargs='+')
    p.add_argument('--workers',type=int,default=2)
    p.add_argument('--sample',choices=['pilot','dev','holdout'],default='dev')
    args=p.parse_args()
    selected={'dev':batches,'pilot':batches[:1],
              'holdout':[f'win-{v}-{a}-01' for v in ('edge','hub','fuseguard') for a in 'ab']}[args.sample]
    variants={n:sha256((root/('solo_'+n+'.py')).read_bytes()).hexdigest()[:8] for n in args.policies}
    path=root/('guided-'+args.sample+'-'+'-'.join(variants)+'.jsonl')
    records=list(map(json.loads,path.read_bytes().splitlines())) if path.exists() else []
    assert all(r['versions']==variants for r in records)
    done={(r['series_id'],r['pilot'],r['launch']) for r in records}
    assert len(done)==len(records)
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h,path.open('a',encoding='utf8',newline='\n') as f:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for group in pool.map(work,jobs(h,selected,variants,done)):
                for r in group:
                    print(json.dumps(r,separators=(',',':')),file=f,flush=True)
                    records.append(r)
    report(records,variants)
