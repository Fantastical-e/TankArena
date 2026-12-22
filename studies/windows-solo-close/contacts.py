"""Audit zero-bank short-range encounters using archived action streams, no bot I/O.

Run at repository root with PYTHONPATH=<root>. Writes a small public CSV plus
local-only compressed observations for counterfactual screening. No strategy has
access to future actions or referee internals during play.
"""
from collections import defaultdict, deque, Counter
from pathlib import Path
import csv, json, gzip, math, sys
from tankarena.replay import Game, arena_from_dict, rules_from_dict, unpack_replay, decode_action
from tankarena.lab import LocalHistory, DEFAULT_DB
from bots import bot_chatgpt as base

root=Path(__file__).resolve().parent
cache=root/'cache'
batches=[f'win-{name}-{arm}-01' for name in ['parry','spacing','quick'] for arm in 'ab']
examples=[64,75,4,87]

def round_game(history,sid):
    data=history.get_replay_bundle(sid,1)
    row,series,replay=data['round'],data['series'],data['replay']
    streams,penalties=unpack_replay(replay['action_blob'],replay['forfeits_json'])
    g=Game(arena_from_dict(row['arena']),rules_from_dict(series['rules']),range(len(streams)),int(row['item_seed']))
    return g,streams,penalties

def actions(streams,t):
    return {s:decode_action(buf[t]) for s,buf in enumerate(streams) if t<len(buf)}

def init(g,seat):
    return dict(arena=g.arena.public(),rules=g.rules.public(),self_id=seat)

def tank(obs,seat):
    return next((t for t in obs['tanks'] if t['id']==seat),None)

def pose(t):
    return t['x'],t['y'],t['angle']

def subject(x):
    return (x['batch']=='win-parry-a-01' and x['case_no'] in examples)

def load_cases(history):
    with history.connection() as db:
        items=db.execute("""SELECT batch,case_no,s.series_id,s.seat,e.tick,e.victim_seat,e.killer_seat,
                e.shooter_dist,e.victim_ammo,e.victim_item,e.victim_controlling
          FROM lab_series l JOIN round_stats s USING(series_id) JOIN eliminations e USING(series_id)
          WHERE l.owner='ChatGPT' AND l.batch IN ("""+','.join('?'*len(batches))+""")
            AND s.bot_sha='32bf1201' AND (s.seat=e.victim_seat OR s.seat=e.killer_seat)
            AND e.weapon='bullet' AND e.bounces=0 AND e.shooter_dist<=80 AND e.is_self_kill=0
          ORDER BY batch,case_no,tick""",batches).fetchall()
    return sorted([dict(r) for r in items],key=lambda x: (not subject(x),x['batch'],x['case_no'],x['tick']))

def match_hits(obs,events,e,shots,p):
    # Identify the lethal round using only emitted shot/kill positions, public
    # velocities and the step's swept intersection. Include shots fired on this step.
    v,a=e['victim_seat'],e['killer_seat']
    dead=next(x for x in events if x['kind']=='eliminated' and x['seat']==v)
    count=sum(x['owner_id']==a and x['projectile']=='bullet' and x['bounces']==0 for x in dead['hits'])
    if not count:
        return []
    starts=[(s['id'],s['x'],s['y'],s['vx']/p.rate,s['vy']/p.rate) for s in obs['projectiles']
            if s['owner_id']==a and s['kind']=='bullet' and not s['bounces']]
    for x in events:
        if x['kind']=='shot' and x['seat']==a and x['projectile']=='bullet':
            t,at=shots[x['id']]
            starts.append((x['id'],x['x'],x['y'],p.bullet_step*math.cos(at),p.bullet_step*math.sin(at)))
    hits=[]
    for key,x,y,dx,dy in starts:
        f=base.sweep_circle(x,y,dx,dy,dead['x'],dead['y'],p.radius+p.bullet_radius)
        if f is not None:
            wall=p.maze.sweep(x,y,dx,dy,p.bullet_radius)
            if wall is None or f<wall.fraction-base.EPS:
                hits.append((f,key))
    # A shield may have taken a first hit by the same shooter. Flag ambiguity.
    hits.sort()
    if len(hits)<count:
        raise ValueError((e,len(hits),count))
    return [shots[key][0] for f,key in hits[-count:]]

def analyse(g,history,e,events,shots,p,streams):
    obs=history[-1]
    v,a=e['victim_seat'],e['killer_seat']
    launched=match_hits(obs,events,e,shots,p)
    if not launched:
        return
    fire=launched[0]
    seen={o['tick']:o for o in history}
    at=seen[fire]
    victim,shooter=tank(at,v),tank(at,a)
    our=tank(at,e['seat'])
    if our is None:
        return
    pre=pose(shooter)
    act=actions(streams,fire)[a]
    post=p.step(pre,(act.move,act.turn),p.radius)
    vp=pose(victim)
    v_act=actions(streams,fire)[v]
    v_next=p.step(vp,(v_act.move,v_act.turn),p.radius)
    b=base.bearing(pre,vp)
    item=our['item']
    result=dict(e,side='loss' if v==e['seat'] else 'kill',fire=fire,flights=e['tick']-fire+1,
        simultaneous=len(launched),all_fires='+'.join(map(str,launched)),
        alive=len(obs['tanks']),alive_at_fire=len(at['tanks']),
        launch_dist=round(base.distance(pre,vp),2),shield=our['shield_ticks'],foe_shield=tank(at,a if v==e['seat'] else v)['shield_ticks'],
        ammo=our['ammo'],latched=int(our['fire_latched']),item=item or '',control='guided' if at['guided_projectile'] else 'burst' if at['burst_projectile'] else '',
        aim_deg=round(math.degrees(base.angle_error(pre[2],b)),2),
        after_deg=round(math.degrees(base.angle_error(post[2],base.bearing(post,v_next))),2),turn=act.turn,
        victim_deg=round(math.degrees(base.angle_error(vp[2],base.bearing(vp,pre))),2),
        victim_fire=int(v_act.fire),cover=int(not p.maze.clear(*pre[:2],*vp[:2],p.bullet_radius)),
        straight_miss=0)
    # Would the public victim path also have been hit before impact by a straight
    # launch from this tick without the final turn? No assumption about later AI.
    flat=p.step(pre,(act.move,0),p.radius)
    start=p.muzzle(flat,p.bullet_radius)
    dx,dy=p.bullet_step*math.cos(flat[2]),p.bullet_step*math.sin(flat[2])
    hit=False
    if start:
        x,y=start
        for tick in range(fire,e['tick']+1):
            if tick<e['tick']:
                loc=pose(tank(seen[tick+1],v))
            else:
                loc=next((event['x'],event['y']) for event in events if event['kind']=='eliminated' and event['seat']==v)
            wall=p.maze.sweep(x,y,dx,dy,p.bullet_radius)
            f=base.sweep_circle(x,y,dx,dy,*loc[:2],p.radius+p.bullet_radius)
            if f is not None and (wall is None or f<wall.fraction-base.EPS):
                hit=True
                break
            if wall: break
            x+=dx
            y+=dy
    result['straight_miss']=int(not hit)
    # Store only this participant's public observations in a short local slice.
    window=[o for o in history if o['tick']>=fire-48]
    name=scene_key(e)
    path=cache/(name+'.json.gz')
    with gzip.open(path,'wt',encoding='utf8',compresslevel=2) as f:
        json.dump(dict(init=init(g,e['seat']),window=window),f,separators=(',',':'))
    return result

def scene_key(e):
    return f"{e['batch']}-{e['case_no']}-{e['tick']}-{e['victim_seat']}"

def main():
    cache.mkdir(exist_ok=True)
    fixture='--examples' in sys.argv
    out=root/('examples.csv' if fixture else 'contacts.csv')
    groups=defaultdict(list)
    with LocalHistory(DEFAULT_DB,lab=True,keep_open=True) as history:
        for e in load_cases(history):
            if not fixture or subject(e):
                groups[e['series_id']].append(e)
        results=[]
        with out.open('w',encoding='utf8',newline='') as f:
            for j,(sid,group) in enumerate(groups.items()):
                seat=group[0]['seat']
                g,streams,penalties=round_game(history,sid)
                phys=base.Physics(g.arena.public(),g.rules.public())
                shots={}
                scenes=deque(maxlen=160)
                by_tick=defaultdict(list)
                for e in group: by_tick[e['tick']].append(e)
                while not g.reason and g.tick<=max(by_tick):
                    t=g.tick
                    a=actions(streams,t)
                    capture=any(0<=tick-t<160 for tick in by_tick)
                    if capture: scenes.append(g.snapshot(seat))
                    evs=g.step(a,penalties.get(t))
                    if not capture: continue
                    for event in evs:
                        if event['kind']=='shot' and event['projectile']=='bullet':
                            owner=event['seat']
                            h=tank(scenes[-1],owner)['angle'] + phys.turn_step*a[owner].turn
                            shots[event['id']]=(t,h)
                    for e in by_tick.get(t,()):
                        r=analyse(g,scenes,e,evs,shots,phys,streams)
                        if not r: raise ValueError(e)
                        if not results:
                            writer=csv.DictWriter(f,fieldnames=list(r),lineterminator='\n')
                            writer.writeheader()
                        writer.writerow(r)
                        results.append(r)
                        if subject(e):
                            print(r['case_no'],r['tick'],r['side'],'at',r['all_fires'],'flight',r['flights'],
                                'gap',r['launch_dist'],'turn',r['turn'],'miss if straight',r['straight_miss'],
                                'ours ammo,latched,shield,foe shield',r['ammo'],r['latched'],r['shield'],r['foe_shield'],flush=True)
                if (j+1)%40==0:
                    f.flush()
                    print('scenes',len(results),flush=True)
    for side in ('loss','kill'):
        group=[x for x in results if x['side']==side]
        for phase in ((2,),(3,),(4,5)):
            pool=[r for r in group if r['alive'] in phase]
            print(side,phase,len(pool),'flight<=2',sum(r['flights']<=2 for r in pool),
                'turn',sum(bool(r['turn']) for r in pool),'needed',sum(r['straight_miss'] for r in pool),
                'shielded foe',sum(r['foe_shield']>0 for r in pool))
if __name__=='__main__':main()
