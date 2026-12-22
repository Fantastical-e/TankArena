"""Public burst flight and explosion audit, one row per launch.

Tie each kill to the most recent burst of the owner; the long separation
between boxes ensures fragment lifetimes do not overlap. Only public
observations and the official action stream enter the offline computation.
"""
from contacts import (root, LocalHistory, DEFAULT_DB, Game, arena_from_dict, rules_from_dict, unpack_replay,
                      actions, tank, pose, init, base)
from finals import names
from concurrent.futures import ProcessPoolExecutor
from collections import Counter,defaultdict
import json,math,sys,statistics
from pathlib import Path
out=root/'burst-flight.jsonl'

def jobs(h):
    with h.connection() as db:
        rows=db.execute("""SELECT l.batch,l.case_no,l.series_id,s.seat FROM lab_series l JOIN round_stats s USING(series_id)
          WHERE l.owner='ChatGPT' AND l.batch IN ("""+','.join('?'*len(names))+""") AND s.bot_name='Current'
          AND json_extract(powerup_json,'$.burst.u')>0 ORDER BY l.batch,l.case_no""",names).fetchall()
        for b,n,sid,seat in rows:
            d=h.get_replay_bundle(sid,1)
            yield dict(batch=b,case_no=n,series_id=sid,seat=seat),d['round'],d['series']['rules'],d['replay']

def flight(args):
    data,row,rules,replay=args
    seat=data['seat']
    streams,pens=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    p=base.Strategy(init(g,seat)).p
    r=None
    out=[]
    picked=None
    while not g.reason:
        t=g.tick
        a=actions(streams,t)
        obs=g.snapshot(seat) if (r and r['cause']=='pending') or (a.get(seat) and a[seat].fire) else None
        if obs and r and r['cause']=='pending':
            parent=obs.get('burst_projectile')
            if parent:
                here=parent['x'],parent['y']
                distances=[base.distance(here,pose(e)) for e in obs['tanks'] if e['id']!=seat]
                near=min(distances,default=999.)
                if near<r['closest']:
                    r['closest']=round(near,2)
                    r['closest_tick']=t-r['t']
        evs=g.step(a,pens.get(t))
        for e in evs:
            k=e['kind']
            if k=='pickup' and e['seat']==seat and e['item']=='burst':picked=t
            if k=='used' and e['seat']==seat and e['item']=='burst':
                me=tank(obs,seat)
                origin=p.step(pose(me),(a[seat].move,a[seat].turn),p.radius)
                others=[o for o in obs['tanks'] if o['id']!=seat]
                if others:
                    target=min(others,key=lambda x:base.distance(origin,pose(x)))
                    gap=base.distance(origin,pose(target))
                    angle=abs(base.angle_error(origin[2],base.bearing(origin,pose(target))))
                    clear=p.maze.clear(*origin[:2],*pose(target)[:2],p.burst_radius)
                else:gap,angle,clear=999,0,False
                r=dict(data,t=t,delay=t-picked if picked is not None else None,alive=len(others)+1,
                       gap=round(gap,2),angle=round(angle,3),clear=int(clear),shield=me['shield_ticks'],
                       det=None,range=None,ours=None,cause='pending',closest=999.,closest_tick=None,
                       kills=0,self=0,died=0,blocks=0,travel=None)
                out.append(r)
            if k=='burst_exploded' and e['seat']==seat and r:
                point=e['x'],e['y']
                qs=[(x['id'],p.step(pose(x),(a[x['id']].move,a[x['id']].turn),p.radius)) for x in obs['tanks'] if x['id'] in a]
                near=min((base.distance(point,q) for s,q in qs if s!=seat),default=999.)
                own=min((base.distance(point,q) for s,q in qs if s==seat),default=999.)
                r.update(cause=e['cause'],det=t,range=round(near,2),ours=round(own,2),travel=t-r['t'])
            if k=='eliminated' and r:
                if e['seat']==seat and t<r['t']+150:r['died']=1
                if any(h['owner_id']==seat and h['projectile'] in ('frag','burst') for h in e['hits']):
                    r['self' if e['seat']==seat else 'kills']+=1
            if k=='shield_blocked' and r and e['hit']['owner_id']==seat and e['hit']['projectile'] in ('frag','burst'):
                r['blocks']+=1
    return out

def report(rows):
    print('launched',len(rows),'kills, early deaths, self, blocks',*[sum(r[k] for r in rows) for k in ('kills','died','self','blocks')])
    def grouped(key):
        groups=defaultdict(list)
        for r in rows:groups[key(r)].append(r)
        print({k:[len(g),sum(r['kills'] for r in g),sum(r['died'] for r in g)] for k,g in sorted(groups.items())})
    grouped(lambda r:r['cause'])
    grouped(lambda r:next((a for a in (35,50,70,90,120,160) if r['range'] is not None and r['range']<a),999))
    grouped(lambda r:next((a for a in (25,50,100,180) if r['delay']<a),999))
    grouped(lambda r:next((a for a in (110,150,190,250,340) if r['gap']<a),999))

if __name__=='__main__':
    limit=int(sys.argv[1]) if len(sys.argv)>1 else 500
    workers=int(sys.argv[2]) if len(sys.argv)>2 else 2
    dest=out if limit>=500 else root/'burst-sample.jsonl'
    rows=[]
    if dest.exists():rows=list(map(json.loads,dest.read_bytes().splitlines()))
    done=set(r['series_id'] for r in rows)
    from itertools import islice
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, dest.open('a',encoding='utf8',newline='\n') as f:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for group in pool.map(flight,(job for job in islice(jobs(h),limit) if job[0]['series_id'] not in done)):
                rows+=group
                f.write(''.join(json.dumps(r,separators=(',',':'))+'\n' for r in group))
                f.flush()
    report(rows)
