"""Controlled v0.17 burst branches. Use both ChatGPT seats if available.

The tested branch receives past observations. At the opponent ChatGPT seat
a new, unfrozen copy of the main policy reacts to the changed action stream.
Public actions are held fixed for the other three seats, with no policy access.
No game here is submitted as a completed lab round.
"""
from contacts import (root, LocalHistory, DEFAULT_DB, Game, arena_from_dict, rules_from_dict, unpack_replay,
                      actions, tank, pose, init, base, batches)
from finals import names
from tankarena.protocol import Action
from hashlib import sha256
from concurrent.futures import ProcessPoolExecutor
from collections import defaultdict,Counter
from copy import deepcopy
from importlib import import_module
import argparse,math,json,statistics,time

def jobs(history,names,finished,versions,config):
    q=defaultdict(list)
    with history.connection() as db:
        for b,n,sid,seat,mirror,t in db.execute("""SELECT l.batch,l.case_no,l.series_id,s.seat,m.seat,e.tick
          FROM lab_series l JOIN round_stats s USING(series_id) JOIN round_stats m USING(series_id)
          JOIN events e USING(series_id)
          WHERE l.owner='ChatGPT' AND l.batch IN ("""+','.join('?'*len(names))+""") AND s.bot_name='Current'
             AND s.bot_sha='32bf1201' AND m.bot_name='Candidate' AND e.kind='pickup'
             AND json_extract(e.detail_json,'$.item')='burst' AND json_extract(e.detail_json,'$.seat')=s.seat
             ORDER BY l.batch,l.case_no,e.tick""",names):
            if (sid,t) in finished:continue
            q[sid].append(dict(batch=b,case_no=n,series_id=sid,seat=seat,mirror=mirror,t=t))
    print('queued',sum(map(len,q.values())),len(q),'cases/games',flush=True)
    for sid,cases in q.items():
        d=history.get_replay_bundle(sid,1)
        yield cases,d['round'],d['series']['rules'],d['replay'],versions,config

def branch(g0,mem,case,stream,penalties,mod,end):
    g=deepcopy(g0)
    seat,mirror=case['seat'],case['mirror']
    bots={seat:mod.Strategy(init(g,seat))}
    live={v['id'] for v in g.snapshot(seat)['tanks']}
    if mirror in live:bots[mirror]=base.Strategy(init(g,mirror))
    for i,b in bots.items():b.opponents=deepcopy(mem[i])
    controls={}
    next_tick=Counter()
    log=Counter()
    log['reactive']=int(mirror in live)
    samples=[]
    t0=g.tick
    while not g.reason and g.tick<end:
        t=g.tick
        a=actions(stream,t)
        for i,b in bots.items():
            if i not in live:continue
            if t>=next_tick[i]:
                o=g.snapshot(i)
                at=time.perf_counter_ns()
                cmd=b.decide(o)
                elapsed=(time.perf_counter_ns()-at)*1e-6
                controls[i]=Action(**cmd)
                next_tick[i]=t+cmd['hold_ticks']
                if i==seat:
                    log['decisions']+=1
                    log['cost']+=elapsed
                    log['max']=max(log['max'],elapsed)
            a[i]=controls[i]
        if seat in live:
            x=a[seat]
            samples.append((x.move,x.turn,x.fire,x.missile_turn))
        for ev in g.step(a,penalties.get(t)):
            k=ev['kind']
            if k=='used' and ev['item']=='burst' and ev['seat']==seat:
                log['delay']=t-t0
                log['launch']=1
            if k=='burst_exploded' and ev['seat']==seat:
                log['exploded']=1
                log['manual']=int(ev['cause']=='manual')
                log['time']=t-t0
            if k=='eliminated':
                hits=[h['projectile'] for h in ev['hits'] if h['owner_id']==seat]
                v=ev['seat']
                live.discard(v)
                if v==seat:
                    log['dead']=1
                    log['self']=int(bool(hits))
                    log['before_launch']=1-log['launch']
                    log['while_armed']=int(log['launch'] and not log['exploded'])
                    log['deadline']=t-t0
                elif hits:
                    log['kills']+=1
                    log['other_ours']+=int(v==mirror)
                    log['item_kills']+=int(any(h in ('burst','frag') for h in hits))
            if k=='shield_blocked' and ev['hit']['owner_id']==seat and ev['hit']['projectile'] in ('frag','burst'):
                log['blocks']+=1
        if log['dead'] and not log['launch']:break
    for k in ('cost','max'):log[k]=round(log[k],3)
    log['ticks']=g.tick-t0
    return dict(log),samples

def work(args):
    cases,row,rules,replay,versions,config=args
    mods={'base':base,**{n:import_module('solo_'+n) for n in versions}}
    streams,pens=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    seat,mirror=cases[0]['seat'],cases[0]['mirror']
    mem={s:base.Strategy(init(g,s)).opponents for s in (seat,mirror)}
    out=[]
    mirror_alive=True
    for c in cases:
        while not g.reason and g.tick<=c['t']:
            if g.tick%2==0:
                mem[seat].observe(g.snapshot(seat))
                if mirror_alive:mem[mirror].observe(g.snapshot(mirror))
            for ev in g.step(actions(streams,g.tick),pens.get(g.tick)):
                if ev['kind']=='eliminated' and ev['seat']==mirror:mirror_alive=False
        o=g.snapshot(seat)
        me=tank(o,seat)
        r=dict(c,versions=versions,limit=config['ticks'])
        if g.reason or not me or me['item']!='burst':
            r['skip']='no held burst after pickup'
            out.append(r)
            continue
        pair=bool(mirror_alive and len(o['tanks'])==2)
        end=min(g.tick+config['ticks'],g.rules.max_ticks if pair and hasattr(g.rules,'max_ticks') else row['duration_ticks'])
        r.update(alive=len(o['tanks']),pair=pair,horizon=end-g.tick)
        first=None
        for key,mod in mods.items():
            sample,controls=branch(g,mem,c,streams,pens,mod,end)
            r[key]=sample
            if first is None:first=controls
            else:
                r[key]['diff']=next((i for i,(x,y) in enumerate(zip(first,controls)) if x!=y),None)
        out.append(r)
    return out

def report(rows,versions):
    cases=[r for r in rows if 'skip' not in r]
    print('usable',len(cases),'skip',len(rows)-len(cases),'reactive',sum(r['base']['reactive'] for r in cases))
    for v in ['base',*versions]:
        c=Counter()
        for r in cases:c.update({k:n for k,n in r[v].items() if k!='diff'})
        delays=[r[v]['delay'] for r in cases if r[v].get('launch')]
        save=sum(r['base'].get('dead',0)>r[v].get('dead',0) for r in cases)
        lose=sum(r['base'].get('dead',0)<r[v].get('dead',0) for r in cases)
        print(v,'kills, by burst, mirror, died, self, before launch, fired, median wait, ms, saved, lost, diff',
              *[c[k] for k in ('kills','item_kills','other_ours','dead','self','before_launch','launch')],
              statistics.median(delays) if delays else None,round(c['cost']/max(1,c['decisions']),3),save,lose,
              len({r['series_id'] for r in cases if r[v].get('diff') is not None}),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('policies',nargs='+')
    p.add_argument('--sample',choices=['dev','holdout','pilot'],default='dev')
    p.add_argument('--workers',type=int,default=3)
    p.add_argument('--ticks',type=int,default=300)
    args=p.parse_args()
    variants={n:sha256((root/('solo_'+n+'.py')).read_bytes()).hexdigest()[:8] for n in args.policies}
    selected={'dev':batches,'holdout':[n for n in names if n not in batches],'pilot':batches[:1]}[args.sample]
    result=root/('react-'+args.sample+'-'+str(args.ticks)+'-'+'-'.join(variants)+'.jsonl')
    lines=[]
    if result.exists():
        lines=list(map(json.loads,result.read_bytes().splitlines()))
        assert all(r['versions']==variants and r['limit']==args.ticks for r in lines)
    done={(r['series_id'],r['t']) for r in lines}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, result.open('a',encoding='utf8',newline='\n') as f:
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for group in pool.map(work,jobs(h,selected,done,variants,dict(ticks=args.ticks))):
                f.write(''.join(json.dumps(r,separators=(',',':'))+'\n' for r in group))
                f.flush()
                lines+=group
                if len(lines)%30==0:print('cases',len(lines),flush=True)
    report(lines,variants)
