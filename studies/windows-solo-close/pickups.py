"""Offline branch comparisons at item pickups, with fixed recorded actions for others.

No private strategy state is used. The parent reads public settled trials, worker
processes run only the local v0.17 engine and our own policy. Each branch begins
before a visible pickup, including controls in which we won the race. Selection
uses historical outcomes; only held-out new-map matches measure strength.
"""
import argparse, copy, importlib, time, sys, json, os
from concurrent.futures import ProcessPoolExecutor
from collections import Counter, defaultdict
from hashlib import sha256
from tankarena.protocol import Action
from contacts import (root, LocalHistory, DEFAULT_DB, Game, arena_from_dict, rules_from_dict, unpack_replay,
                      actions, tank, pose, init, base, batches)

def branch(game,streams,penalties,obs_history,arena,seat,case,end,mod):
    g=copy.deepcopy(game)
    bot=mod.Strategy(arena)
    bot.opponents=copy.deepcopy(obs_history)
    meter=Counter()
    if hasattr(bot.defense,'pickup_lines'):
        original=bot.defense.pickup_lines
        def watch(*args):
            rays=original(*args)
            if rays:
                meter['anticipated']+=1
            return rays
        bot.defense.pickup_lines=watch
    due=g.tick
    controls=[]
    own=False
    cause=''
    elapsed=[]
    while not g.reason and g.tick<end:
        t=g.tick
        inputs=actions(streams,t)
        if not meter['dead']:
            if t>=due:
                obs=g.snapshot(seat)
                start=time.perf_counter_ns()
                cmd=bot.decide(obs)
                elapsed.append((time.perf_counter_ns()-start)/1e6)
                a=Action(**cmd)
                meter['decisions']+=1
                due=t+a.hold_ticks
            inputs[seat]=a
            controls.append((a.move,a.turn,a.fire,a.missile_turn))
        for ev in g.step(inputs,penalties.get(t)):
            if ev['kind']=='pickup' and ev['seat']==seat and ev['item']==case['item']:
                meter['won_box']+=1
                own=True
            if ev['kind']=='used' and ev['seat']==seat: meter['used']+=1
            if ev['kind']=='eliminated':
                ours=any(h['owner_id']==seat for h in ev['hits'])
                if ev['seat']==seat:
                    meter['dead']=1
                    meter['self']=int(ours)
                    cause=ev['hits'][0]['projectile']
                    meter['by_item']=int(cause==case['item'])
                elif ours:
                    meter['kills']+=1
                    meter['item_kills']+=int(own and any(h['owner_id']==seat and h['projectile']==case['item'] for h in ev['hits']))
    return dict(meter,cause=cause,ms=round(sum(elapsed),3),peak=round(max(elapsed,default=0),3)),controls

def simulate(args):
    cases,row,rules,replay,names,start_offset,tail=args
    modules=[base]+[importlib.import_module('solo_'+name) for name in names]
    seat=cases[0]['seat']
    streams,penalties=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    arena=init(g,seat)
    warm=base.Strategy(arena).opponents
    out=[]
    for case in cases:
        tick=case['tick']
        start=max(0,tick-start_offset)
        while not g.reason and g.tick<start:
            if g.tick%2==0: warm.observe(g.snapshot(seat))
            g.step(actions(streams,g.tick),penalties.get(g.tick))
        obs=g.snapshot(seat)
        if g.reason or not tank(obs,seat): raise ValueError(('inactive',case))
        alive=len(obs['tanks'])
        box=next((b for b in obs['boxes'] if b['id']==case['id']),None)
        dist=round(base.distance(pose(tank(obs,seat)),(box['x'],box['y'])),1) if box else None
        result=dict(case,phase=alive,dist=dist)
        for name,mod in zip(['base']+names,modules):
            stats,controls=branch(g,streams,penalties,warm,arena,seat,case,min(tick+tail,max(map(len,streams))),mod)
            if name=='base':
                original=controls
            else:
                first=next((i for i,(p,q) in enumerate(zip(original,controls)) if p!=q),None)
                stats['changed']=int(first is not None)
                stats['first']=None if first is None else start+first-tick
            result[name]=stats
        out.append(result)
    return out

def selection(h,kind,source):
    groups=defaultdict(list)
    names=[b for b in batches if source=='all' or ('quick' in b)==(source=='holdout')]
    with h.connection() as db:
        for sid,batch,num,seat,detail in db.execute("""SELECT s.series_id,l.batch,l.case_no,s.seat,e.detail_json
                FROM lab_series l JOIN round_stats s USING(series_id) JOIN events e USING(series_id)
                WHERE l.owner='ChatGPT' AND s.bot_sha='32bf1201' AND e.kind='pickup'
                AND e.tick<s.survival_ticks AND l.batch IN ("""+','.join('?'*len(names))+""")
                AND json_extract(e.detail_json,'$.item')=? ORDER BY l.batch,l.case_no,e.tick""",[*names,kind]):
            ev=json.loads(detail)
            groups[sid].append(dict(series_id=sid,batch=batch,case_no=num,seat=seat,tick=ev['tick'],id=ev['id'],
                                    collector=ev['seat'],item=kind,own=int(seat==ev['seat'])))
    return groups

def job(h,groups,names,m,n):
    for sid,cases in groups.items():
        data=h.get_replay_bundle(sid,1)
        yield cases,data['round'],data['series']['rules'],data['replay'],names,m,n

def report(results,names):
    for own in (0,1):
        g=[r for r in results if r['own']==own]
        print('own',own,'clips',len(g),'unique',len({r['series_id'] for r in g}))
        for name in ['base']+names:
            stats=Counter()
            for r in g: stats.update({k:v for k,v in r[name].items() if isinstance(v,(float,int))})
            print(name,{k:stats[k] for k in ('dead','by_item','kills','self','won_box','changed')},
                  'ms',round(stats['ms']/max(1,stats['decisions']),3))
            if name!='base':
                print('changed unique',len({r['series_id'] for r in g if r[name].get('changed')}),
                    'saved / lost',sum(r['base'].get('dead',0)>r[name].get('dead',0) for r in g),
                    sum(r['base'].get('dead',0)<r[name].get('dead',0) for r in g),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('names',nargs='+')
    parser.add_argument('--source',choices=['dev','holdout','all'],default='dev')
    parser.add_argument('--item',default='laser')
    parser.add_argument('--start',type=int,default=12)
    parser.add_argument('--tail',type=int,default=32)
    parser.add_argument('--workers',type=int,default=2)
    args=parser.parse_args()
    suffix=f'{args.source}-{args.item}-{args.start}-{args.tail}-'+'-'.join(args.names)
    path=root/f'pickup-{suffix}.jsonl'
    shas={n:sha256((root/f'solo_{n}.py').read_bytes()).hexdigest()[:8] for n in args.names}
    records=[]
    if path.exists():records=[json.loads(s) for s in path.read_text(encoding='utf8').splitlines()]
    if not all(r['sha']==shas for r in records):raise ValueError('changed source')
    done={(r['series_id'],r['tick']) for r in records}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, path.open('a',encoding='utf8') as out:
        groups=selection(h,args.item,args.source)
        remaining={s:[c for c in x if (s,c['tick']) not in done] for s,x in groups.items()}
        jobs=job(h,{s:x for s,x in remaining.items() if x},args.names,args.start,args.tail)
        print('selected',sum(map(len,groups.values())),len(groups),'previous',len(done),flush=True)
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for group in pool.map(simulate,jobs,chunksize=1):
                for r in group:
                    r['sha']=shas
                    print(json.dumps(r,separators=(',',':')),file=out,flush=True)
                    records.append(r)
                    if len(records)%40==0:print('done',len(records),flush=True)
    report(records,args.names)
