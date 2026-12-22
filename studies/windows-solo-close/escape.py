"""Last feasible escape from the *recorded* launch, evaluated offline only.

Plans are regenerated from public observations, using one decision per tick in the
window (not the unknown historical hold cadence). No private information is fed
to Strategy. This probes geometry, not how an opponent would actually react.
"""
import csv, gzip, json, math
from collections import Counter
from contacts import root, cache, scene_key, tank, pose, subject, base, LocalHistory, DEFAULT_DB, unpack_replay, actions

def windows():
    with (root/'contacts.csv').open(encoding='utf8') as f:
        for row in csv.DictReader(f):
            for field in 'seat case_no killer_seat victim_seat alive alive_at_fire fire tick'.split():
                row[field]=int(row[field])
            if row['alive']>=3 or row['alive_at_fire']>=3:
                with gzip.open(cache/(scene_key(row)+'.json.gz'),'rt',encoding='utf8') as data:
                    yield row,json.load(data)

def warm(bot,window,start):
    for obs in window:
        if obs['tick']>=start: break
        bot.opponents.observe(obs)

def track(bot):
    orig=bot.driving.plan
    def record(*args):
        bot.last_plans=orig(*args)
        bot.last_route=args[1].purpose
        bot.rivals=args[4]
        return bot.last_plans
    bot.driving.plan=record

def launch_ray(bot,obs,seat,action):
    p=bot.p
    start=pose(tank(obs,seat))
    pos=p.step(start,(action.move,action.turn),p.radius)
    return bot.gunnery.ray(pos,False)[0]

def misses(bot,path,ray,delay):
    segment=ray
    if delay<0:
        if -delay>=ray.end: return True
        x,y,_,_=ray.segment(-delay,-delay)
        segment=base.Leg(0,ray.end+delay,x,y,ray.vx,ray.vy,0,ray.wall)
    return math.isinf(bot.gunnery.hit_time(segment,path,bot.p.radius+bot.p.bullet_radius,max(0,delay)))

def record(history,r,scene):
    fire=r['fire']
    seat=r['seat']
    sid=r['series_id']
    data=history.get_replay_bundle(sid,1)['replay']
    streams,_=unpack_replay(data['action_blob'],data['forfeits_json'])
    window=scene['window']
    bytick={o['tick']:o for o in window}
    bot=base.Strategy(scene['init'])
    track(bot)
    fire_at=actions(streams,fire)[r['killer_seat']]
    ray=launch_ray(bot,bytick[fire],r['killer_seat'],fire_at)
    start=max(window[0]['tick'],fire-18)
    warm(bot,window,start)
    found={}
    first=None
    detail=[]
    for obs in window:
        t=obs['tick']
        if t<start: continue
        control=bot.decide(obs)
        me=tank(obs,seat)
        plans=list(base.distinct_controls(bot.last_plans))
        top=plans[0]
        chosen=next(plan for plan in plans if plan.control==(control['move'],control['turn']))
        if r['side']=='loss':
            safe=[i for i,p in enumerate(plans) if not p.exposure.contacts and misses(bot,p.path,ray,fire-t)]
            alts=[i for i in safe if 0<i<=2 and plans[i].exposure.margin<=top.exposure.margin+1e-6
                  and plans[i].exposure.soft<=top.exposure.soft+1e-6]
            if safe:
                found['escape']=t
                found['escape_control']=str(plans[safe[0]].control)
            if safe and 0 not in safe and t<=fire:
                found['switch']=t
                if alts:
                    found['top3']=t
                    found['better_control']=str(plans[alts[0]].control)
            if safe and control['fire'] and plans.index(chosen) in safe:
                found['shot_exit']=t
            if t==fire:
                found.update(top_safe=int(0 in safe),first_safe=safe[0] if safe else '',attack=int(control['fire']),
                    route=bot.last_route,attacker_primary=int(bot.target==r['killer_seat']))
            if subject(r):
                detail.append((t,bot.last_route,top.control,chosen.control,int(control['fire']),safe,alts))
    if subject(r):
        print(r['case_no'],found,flush=True)
        if detail:
            (root/f"timeline-{r['case_no']}.txt").write_text('\n'.join(map(str,detail))+'\n',encoding='utf-8')
    return dict(series_id=sid,batch=r['batch'],case_no=r['case_no'],fire=fire,tick=r['tick'],**found)

if __name__=='__main__':
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as history:
        rows=[record(history,r,w) for r,w in windows() if r['side']=='loss']
    with (root/'escape.csv').open('w',encoding='utf8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)),lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    print('loss probes',len(rows))
    for key in ('escape','switch','top3','shot_exit'):
        print(key,Counter('none' if key not in r else 'after' if r[key]>r['fire'] else 'at' if r[key]==r['fire'] else 'before' for r in rows))
    print('route',Counter(r.get('route') for r in rows))
    print('non-primary',sum(r.get('attacker_primary')==0 for r in rows))
