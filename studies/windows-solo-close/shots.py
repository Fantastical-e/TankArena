"""Straight shots in archived matches. Only public actions are replayed offline.

An intercept is a geometric overlap on the first segment with the target path.
An earlier interception by another tank may prevent a real damage event.
The table tests aiming assumptions and does not count hits as kills.
"""
from contacts import (root, LocalHistory, DEFAULT_DB, Game, arena_from_dict, rules_from_dict,
                      unpack_replay, actions, tank, pose, init, base, batches)
from tankarena.replay import decode_action
from concurrent.futures import ProcessPoolExecutor
from collections import Counter
from math import cos,sin,inf
from argparse import ArgumentParser
import csv,json

def sample(arena,gun,obs,prev,action,seat,streams,ends):
    p=gun.p
    me=tank(obs,seat)
    our=p.step(pose(me),(action.move,action.turn),p.radius)
    rays=gun.ray(our,False)
    if not rays: return
    leg=rays[0]
    targets=[]
    for other in obs['tanks']:
        if other['id']==seat:continue
        point=pose(other)
        gap=base.distance(our,point)
        err=base.angle_error(our[2],base.bearing(our,point))
        if gap>215 or abs(err)>.55:continue
        if gap>leg.end*p.bullet_step+p.muzzle_offset+28:continue
        if not p.maze.clear(*our[:2],*point[:2],0):continue
        targets.append((gap+gap*abs(sin(err))*1.6,other['id'],gap,err))
    if not targets:return
    _,rival,gap,err=min(targets)
    other=tank(obs,rival)
    point=pose(other)
    old=tank(prev,rival) if prev else None
    t=obs['tick']
    turn=round(base.angle_error(old['angle'],point[2])/p.turn_step) if old else 0
    turn=max(-1,min(turn,1))
    drive=p.movement(other['vx'],other['vy'],point[2])
    horizon=min(65,int(leg.end)+1)
    radius=p.radius+p.bullet_radius
    def intercept(path):
        hit=gun.hit_time(leg,path,radius)
        return 0 if hit==inf else base.impact_tick(hit)
    actual=[point]
    for i in range(t,min(t+horizon,len(streams[rival]),ends[rival])):
        a=decode_action(streams[rival][i])
        actual.append(p.step(actual[-1],(a.move,a.turn),p.radius))
    at=intercept(actual)
    near=base.distance(our,actual[-1])
    left=int(not at and len(actual)-1<horizon and
             (len(actual)-1)*p.bullet_step+p.muzzle_offset<near+radius)
    moving=drive or 1
    paths=[((drive,turn),13,(drive,0)),((drive,0),7,(0 if drive else 1,0)),
           ((drive,0),5,(-moving,0)),((moving,-1),14,(moving,0)),((moving,1),14,(moving,0))]
    reaction=[((drive,turn),1,(m,s)) for m in (-1,0,1) for s in ((-1,0,1) if m else (0,))]
    patterns=[intercept(p.path(point,c,horizon,p.radius,(duration,after))) for c,duration,after in paths+reaction]
    align=point[2]-our[2]
    return dict(tick=t,alive=len(obs['tanks']),seat=seat,rival=rival,gap=round(gap,1),error=round(err,3),
                broadside=round(abs(sin(align)),2),nose=round(cos(align),2),ammo=me['ammo'],shield=me['shield_ticks'],
                foe_shield=other['shield_ticks'],drive=drive,turn=turn,
                first=patterns[0],old=sum(int(bool(h))*w for h,w in zip(patterns,(42,18,15,13,12))),
                control=''.join('1' if v else '0' for v in patterns[5:]),safe=sum(not v for v in patterns[5:]),
                time=at,unfinished=left)

def simulate(args):
    case,row,rules,replay,seat,ends=args
    streams,penalties=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(rules),range(len(streams)),int(row['item_seed']))
    arena=init(g,seat)
    gun=base.Strategy(arena).gunnery
    out=[]
    prev=None
    count=0
    while not g.reason and g.tick<ends[seat]:
        t=g.tick
        inputs=actions(streams,t)
        act=inputs.get(seat)
        next_fire=t+1<len(streams[seat]) and decode_action(streams[seat][t+1]).fire
        obs=g.snapshot(seat) if act and (act.fire or next_fire) else None
        events=g.step(inputs,penalties.get(t))
        if act and act.fire and any(e['kind']=='shot' and e['seat']==seat and e['projectile']=='bullet' for e in events):
            count+=1
            row2=sample(arena,gun,obs,prev,act,seat,streams,ends)
            if row2:out.append(dict(case,**row2))
        prev=obs
    return case,count,out

def jobs(h,skip,limit):
    with h.connection() as db:
        rows=db.execute("""SELECT l.batch,l.case_no,s.series_id,s.seat FROM lab_series l
        JOIN round_stats s USING(series_id) WHERE l.owner='ChatGPT' AND s.bot_sha='32bf1201'
        AND l.batch IN ("""+','.join('?'*len(batches))+""") ORDER BY l.batch,l.case_no""",batches).fetchall()
        for batch,n,sid,seat in rows[:limit]:
            if sid in skip:continue
            ends=dict(db.execute("SELECT seat,survival_ticks FROM round_stats WHERE series_id=?",(sid,)))
            data=h.get_replay_bundle(sid,1)
            yield dict(batch=batch,case_no=n,series_id=sid),data['round'],data['series']['rules'],data['replay'],seat,ends

def summary(path):
    with path.open(encoding='utf8') as f:items=list(csv.DictReader(f))
    print('rows',len(items),'censored',sum(int(x['unfinished']) for x in items))
    for source in ('dev','holdout'):
        ok=[r for r in items if ('quick' in r['batch'])==(source=='holdout') and not int(r['unfinished'])]
        print(source,'n, projected %, path hit %')
        for k in (0,1,2,3,4,5,6,7):
            rows=[r for r in ok if int(r['safe'])==k]
            if not rows:continue
            print(k,len(rows),round(sum(int(x['old']) for x in rows)/len(rows),1),
                  round(100*sum(int(x['time'])>0 for x in rows)/len(rows),1))

if __name__=='__main__':
    parser=ArgumentParser()
    parser.add_argument('--workers',type=int,default=2)
    parser.add_argument('--limit',type=int,default=600)
    args=parser.parse_args()
    path=root/'shots.csv'
    progress=root/'shots-index.jsonl'
    skip=set()
    if progress.exists():
        skip={json.loads(line)['series_id'] for line in progress.read_text().splitlines()}
    if path.exists():
        with path.open(encoding='utf8') as f:
            values=list(csv.DictReader(f))
        if any(r['series_id'] not in skip for r in values):
            raise ValueError('incomplete last series in CSV, verify against index before retry')
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as h, path.open('a',encoding='utf8',newline='') as f, progress.open('a',encoding='utf8') as log:
        with ProcessPoolExecutor(max_workers=args.workers) as workers:
            for case,n,rows in workers.map(simulate,jobs(h,skip,args.limit)):
                if rows:
                    writer=csv.DictWriter(f,fieldnames=rows[0],lineterminator='\n')
                    if not f.tell():writer.writeheader()
                    writer.writerows(rows)
                    f.flush()
                print(json.dumps(dict(case,bullets=n,samples=len(rows)),separators=(',',':')),file=log,flush=True)
                skip.add(case['series_id'])
                if len(skip)%50==0: print(len(skip),flush=True)
    if path.exists():summary(path)
