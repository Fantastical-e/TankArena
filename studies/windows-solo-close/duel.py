"""Fork short, reactive public-observation scenarios from archived duels.
Both controllers are ChatGPT variants. No branch is counted as a completed lab game.
"""
from collections import Counter,deque
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from time import perf_counter
import sys,json
from tankarena.lab import LocalHistory,DEFAULT_DB
from tankarena.protocol import Action
from tankarena.replay import Game,arena_from_dict,rules_from_dict,unpack_replay,decode_action
from bots import bot_chatgpt as base

root=Path(__file__).resolve().parent

def scene(h,sid,mode):
    d=h.get_replay_bundle(sid,1)
    row,series,b=d['round'],d['series'],d['replay']
    streams,penalties=unpack_replay(b['action_blob'],b['forfeits_json'])
    if penalties:
        return
    g=Game(arena_from_dict(row['arena']),rules_from_dict(series['rules']),range(2),int(row['item_seed']))
    init=dict(arena=g.arena.public(),rules=g.rules.public())
    maze=base.Physics(init['arena'],init['rules']).maze
    memory=deque(maxlen=105)
    while not g.reason and len(g.alive())==2:
        t=g.tick
        obs=g.snapshot(0)
        a,b=obs['tanks']
        x,y=a['x'],a['y']
        u,v=b['x'],b['y']
        gap=base.hypot(x-u,y-v)
        if mode=='rush':
            trigger=gap<185 and maze.clear(x,y,u,v,2) and not obs['boxes']
        elif mode=='box':
            trigger=bool(obs['boxes'])
        elif mode=='late':
            trigger=gap<180 and t>300 and maze.clear(x,y,u,v,2) and not obs['boxes']
        if trigger:
            return g,init,memory
        if t%2==0:
            memory.append((obs,g.snapshot(1)))
        g.step({i:decode_action(buf[t]) for i,buf in enumerate(streams) if t<len(buf)})

def branch(state,candidate,seat,limit):
    original,init,history=state
    g=deepcopy(original)
    bots=[(candidate if i==seat else base).Strategy(dict(init,self_id=i)) for i in range(2)]
    for pair in history:
        for i,bot in enumerate(bots):
            bot.opponents.observe(pair[i])
    t0=g.tick
    due=[t0,t0]
    control={}
    stats=[Counter(),Counter()]
    while not g.reason and g.tick<t0+limit:
        for i,bot in enumerate(bots):
            if g.tick<due[i] or g.tanks[i].state!='alive':
                continue
            obs=g.snapshot(i)
            start=perf_counter()
            msg=bot.decide(obs)
            stats[i]['peak_us']=max(stats[i]['peak_us'],round((perf_counter()-start)*1e6))
            ms=(perf_counter()-start)*1000
            stats[i]['ms']+=ms
            stats[i]['decisions']+=1
            control[i]=Action(**msg)
            due[i]=g.tick+msg['hold_ticks']
        for i in (0,1):
            own=next((r for r in g.snapshot(i)['tanks'] if r['id']==i),None)
            if own:
                stats[i]['live']+=1
                if not own['ammo']:stats[i]['dry']+=1
        for e in g.step(control):
            if e['kind']=='shot' and e['projectile']=='bullet':
                stats[e['seat']]['shots']+=1
            if e['kind']=='eliminated':
                stats[e['seat']]['lost']=1
                stats[e['seat']]['empty']=int(e['ammo']==0)
            if e['kind']=='pickup':
                stats[e['seat']]['box']+=1
            if e['kind']=='used':
                stats[e['seat']]['used']+=1
    for s in stats:
        s['ms']=round(s['ms'],2)
    return dict(seat=seat,ticks=g.tick-t0,candidate=stats[seat],baseline=stats[1-seat])

def report(path):
    rows=list(map(json.loads,path.read_bytes().splitlines()))
    out=[]
    for arm in ('candidate','baseline'):
        c=Counter()
        for r in rows:
            c.update(r[arm])
        out.append((c['lost'],c['empty'],c['shots'],c['live'],c['dry'],c['box'],round(c['ms']/max(1,c['decisions']),3)))
    print(path.stem,len(rows),*out,flush=True)

if __name__=='__main__':
    mode,limit,*names=sys.argv[1:]
    paths={n:root/f'{mode}-{n}.jsonl' for n in names}
    done={n:{(r['series'],r['seat']) for r in map(json.loads,p.read_bytes().splitlines())} if p.exists() else set() for n,p in paths.items()}
    for n in names:
        if paths[n].exists():
            current=sha256((root/('solo_'+n+'.py')).read_bytes()).hexdigest()[:8]
            if not all(r['sha']==current for r in map(json.loads,paths[n].read_bytes().splitlines())):
                raise ValueError('changed variant '+n)
    modules={n:import_module('solo_'+n) for n in names}
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h:
        with h.connection() as db:
            ids=[s[0] for s in db.execute("SELECT series_id FROM lab_series WHERE owner='ChatGPT' AND batch='duel10' ORDER BY case_no")]
        for ix,sid in enumerate(ids[:int(limit)]):
            remaining=[(name,seat) for seat in range(2) for name in names if (sid,seat) not in done[name]]
            if not remaining:
                continue
            state=scene(h,sid,mode)
            if state is None:
                continue
            for name,seat in remaining:
                row=branch(state,modules[name],seat,210 if mode=='box' else 165)
                row.update(series=sid,start=state[0].tick,sha=sha256(Path(modules[name].__file__).read_bytes()).hexdigest()[:8])
                with paths[name].open('a',encoding='utf8') as f:
                    print(json.dumps(row),file=f)
            if (ix+1)%10==0:
                for p in paths.values():
                    report(p)
        for p in paths.values():
            if p.exists():
                report(p)
