"""Replay-derived box courses. Only the tested tank moves, with no opponents or hazards.
A failure to arrive is charged 420 ticks. These are not match results.
"""
from pathlib import Path
from importlib import import_module
from statistics import median,mean
from time import perf_counter
import json,sys
from tankarena.lab import DEFAULT_DB,LocalHistory
from tankarena.replay import Game,arena_from_dict,rules_from_dict,decode_action,unpack_replay
from bots import bot_chatgpt as baseline

root=Path(__file__).resolve().parent

def recover(h,sid,seat):
    data=h.get_replay_bundle(sid,1)
    r,s,b=data['round'],data['series'],data['replay']
    streams,penalty=unpack_replay(b['action_blob'],b['forfeits_json'])
    if penalty:
        return
    g=Game(arena_from_dict(r['arena']),rules_from_dict(s['rules']),range(len(streams)),int(r['item_seed']))
    while not g.reason and g.tanks[seat].state=='alive' and g.tick<1250:
        t=g.tick
        g.step({i:decode_action(buf[t]) for i,buf in enumerate(streams) if t<len(buf)})
        if g.boxes and g.tanks[seat].state=='alive':
            obs=g.snapshot(seat)
            me=next(t for t in obs['tanks'] if t['id']==seat)
            return dict(series=sid,seat=seat,tick=g.tick,start=[me[k] for k in ['x','y','angle']],box=obs['boxes'][0])

def course(module,init,scene):
    s=module.Strategy(init)
    pose=tuple(scene['start'])
    box=scene['box']
    target=box['x'],box['y']
    p=s.p
    empty=module.Hazards([[] for _ in range(module.DODGE_TICKS+1)],[],[],[],False,False)
    tick=due=decisions=0
    started=perf_counter()
    while tick<420:
        if due==tick:
            route=s.navigation.box(pose,[],dict(box,life_ticks=720),False)
            if not route:
                break
            plan=s.driving.plan(pose,route,None,empty,[],0,float('inf'))[0]
            hold=plan.max_hold
            s.driving.remember(plan,hold)
            due=tick+hold
            decisions+=1
        nxt=p.step(pose,plan.control,p.radius)
        if module.unit_clearance(*pose[:2],nxt[0]-pose[0],nxt[1]-pose[1],*target)<=(p.radius+p.box_radius)**2:
            return tick+1,decisions,round(1000*(perf_counter()-started),3)
        tick+=1
        pose=nxt
    return 420,decisions,round(1000*(perf_counter()-started),3)

def run(names,limit):
    courses=root/'routes.jsonl'
    scenes=[json.loads(l) for l in courses.read_bytes().splitlines()] if courses.exists() else []
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h:
        if len(scenes)<limit:
            with h.connection() as db:
                rows=db.execute("""SELECT series_id,seat FROM round_stats
                    WHERE bot_sha='32bf1201' AND series_id LIKE 'chatgpt-%' AND survival_ticks>610
                    ORDER BY substr(series_id,-2),series_id""").fetchall()
            done={r['series'] for r in scenes}
            with courses.open('a',encoding='utf8') as f:
                for sid,seat in rows:
                    if len(scenes)>=limit:
                        break
                    if sid not in done:
                        scene=recover(h,sid,seat)
                        if scene:
                            scenes.append(scene)
                            print(json.dumps(scene),file=f,flush=True)
        for name in names:
            module=baseline if name=='main' else import_module('solo_'+name)
            out=root/('routes-'+name+'.jsonl')
            saved={r['series']:r for r in map(json.loads,out.read_bytes().splitlines())} if out.exists() else {}
            with out.open('a',encoding='utf8') as f:
                for scene in scenes[:limit]:
                    sid=scene['series']
                    if sid not in saved:
                        d=h.get_replay_bundle(sid,1)
                        r,s=d['round'],d['series']
                        init=dict(arena=r['arena'],rules=s['rules'],self_id=scene['seat'])
                        ticks,n,ms=course(module,init,scene)
                        saved[sid]=dict(series=sid,ticks=ticks,decisions=n,ms=ms)
                        print(json.dumps(saved[sid]),file=f,flush=True)
            times=[saved[r['series']]['ticks'] for r in scenes[:limit]]
            if name=='main':
                base=times
            diff=[x-y for x,y in zip(times,base)]
            print(name,len(times),round(mean(times),2),median(times),times.count(420),
                  'faster',sum(x<0 for x in diff),'slower',sum(x>0 for x in diff),
                  'median difference',median(diff),flush=True)
if __name__=='__main__':
    run(['main']+sys.argv[2:],int(sys.argv[1]))
