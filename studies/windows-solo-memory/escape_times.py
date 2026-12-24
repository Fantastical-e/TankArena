"""Bounded escape test for historical, unreflected fatal rounds.

The projectile trace is an offline label, never visible to the controller. Vary
only the victim's constant input. Ignore other threats, retaliatory shots,
trades, buffs, and whether the shooter would react to an earlier evasion.
"""
from records import *
from math import hypot,cos,sin,atan2
from collections import Counter
from statistics import median

def locate(init,frames,events,death):
    # Recover the ordinary shot when its segment at the impact step can be confirmed.
    t=death['tick']
    owner=death['hits'][0]['owner_id']
    bullet=init['rules']['bullet']
    rate=init['rules']['ticks_per_second']
    radius=bullet['radius']+init['rules']['tank']['radius']
    obs=frames[t]
    existing={s['id']:s for s in obs['projectiles'] if s['kind']=='bullet'
              and s['owner_id']==owner and not s['bounces']}
    matches=[]
    for e in reversed(events):
        if e['tick']>t or e['kind']!='shot' or e['seat']!=owner or e['projectile']!='bullet':continue
        born=e['tick']
        if born<t-bullet['life_ticks']:break
        if born==t:
            if hypot(e['x']-death['x'],e['y']-death['y'])<=radius+bullet['speed']/rate+1e-6:
                matches.append((born,None))
            continue
        s=existing.get(e['id'])
        if not s:continue
        dx,dy=s['vx']/rate,s['vy']/rate
        if base.unit_clearance(s['x'],s['y'],dx,dy,death['x'],death['y'])<=radius**2+1e-6:
            matches.append((born,(e['x'],e['y'],dx,dy)))
    return matches[0] if len(matches)==1 else None

def alt(p,positions,seat,t0,t1,flight):
    x,y,dx,dy=flight
    radius=p.radius+p.bullet_radius
    start=t0
    end=t1+8
    rays={}
    for t in range(start,end+1):
        wall=p.maze.sweep(x,y,dx,dy,p.bullet_radius)
        span=wall.fraction if wall else 1.0
        rays[t]=(x,y,dx*span,dy*span,bool(wall))
        if wall:break
        x+=dx
        y+=dy
    escaped={}
    for delay in (1,0,-2,-4,-6,-9,-12):
        t=start+delay
        if t<0:continue
        tank0=tank(positions[t],seat)
        if not tank0:continue
        state=tank0['x'],tank0['y'],tank0['angle']
        alive=0
        for action in base.CONTROLS:
            pose=state
            for j in range(t,end+1):
                pose=p.step(pose,action,p.radius)
                if j not in rays:continue
                xx,yy,vx,vy,wall=rays[j]
                hit=base.sweep_circle(xx,yy,vx,vy,*pose[:2],radius)
                if base.before_wall(hit,wall):break
            else:alive+=1
        escaped[delay]=alive
    return escaped

def example(part,rec):
    init,frames,events=read(rec)
    seat=rec['seat']
    d=next((e for e in events if e['kind']=='eliminated' and e['seat']==seat and
            len(e['hits'])==1 and e['hits'][0]['projectile']=='bullet' and not e['hits'][0]['bounces']),None)
    if not d:return
    r=dict(part=part,batch=rec['batch'],case=rec['case_no'],seat=seat,death=d['tick'])
    result=locate(init,frames,events,d)
    if result is None:return {**r,'reason':'ambiguous'}
    born,flight=result
    age=d['tick']-born
    shooter=d['hits'][0]['owner_id']
    r.update(age=age,born=born,opponent=shooter,ammo=d['ammo'],crowd=len(frames[born]['tanks']))
    for delta in (0,4,8,12):
        t=born-delta
        if t<0:continue
        myself=tank(frames[t],seat)
        other=tank(frames[t],shooter)
        if not myself or not other:continue
        gap=dist(myself,other)
        error=abs(base.angle_error(other['angle'],atan2(myself['y']-other['y'],myself['x']-other['x'])))
        r['gap'+str(delta)]=round(gap,2)
        r['error'+str(delta)]=round(error,3)
        if delta==0:
            r.update(armed=myself['item'],shield=myself['shield_ticks'],racing=int(bool(frames[t]['boxes'])),
                     speed=round(hypot(myself['vx'],myself['vy']),3))
    if age==0:return {**r,'reason':'immediate'}
    if age>60:return {**r,'reason':'long'}
    p=base.Physics(init['arena'],init['rules'])
    options=alt(p,frames,seat,born,d['tick'],flight)
    earliest=next((k for k,v in options.items() if v),None)
    return {**r,'options':options,'latest':earliest,'reason':'after' if earliest==1 else
            'prior' if earliest is not None else 'no_constant'}

def show(data):
    for filt in ('all','close','crowd','duel'):
        arr=[r for r in data if filt=='all' or (filt=='close' and r.get('gap0',999)<100) or
           (filt=='crowd' and r.get('crowd',0)>=3) or (filt=='duel' and r.get('crowd')==2)]
        ages=[r['age'] for r in arr if 'age' in r]
        print(filt,len(arr),median(ages) if ages else 0,dict(Counter(r['reason'] for r in arr)),
              'at box',sum(v.get('racing',0) for v in arr))
    print('last',dict(Counter(r.get('latest','other') for r in data)))

if __name__=='__main__':
    data=[]
    for part in ('learn','check','duel'):
        for r in subjects(part):
            row=example(part,r)
            if row:data.append(row)
    show(data)
    (root/'escape-times.json').write_text(json.dumps(data,indent=1)+'\n',encoding='utf8',newline='\n')
